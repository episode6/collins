#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""Can this machine run the namespace launch of client reach?

Client reach (~/specs/collins/client-reach.md, section 3.5) runs a session
in a network namespace whose nftables rule redirects TCP for the subnets a
client offered to a forwarder. This is the measuring half of that design
(PR-R0): no `App`, no GTK, no service, nothing of Collins imported. It
builds the launch's shape with throwaway parts and prints one line per
fact:

    pasta (own session, no terminal) -> the holder: uid 0 of the namespace,
        an nftables redirect to a listener of its own
    this script -> nsenter into the holder's user and network namespaces
        -> unshare back to the caller's uid -> a client that connects

- `pasta` starts the namespace beside the session, never above it: with
  pasta in the terminal's foreground group a Ctrl+C at a cooked-mode
  program ends pasta and the session's network, its command becomes pid 1
  of a new pid namespace, and its AppArmor profile scrubs the environment
  of what it starts.
- The session joins by pid (`nsenter -U -n --preserve-credentials`) and
  maps itself back to the user (`unshare -U --map-user --map-group`), so
  only its user and network namespaces differ from a plain launch's.
- pasta's AppArmor profile lets it start programs under /bin and /usr/bin
  only, so the holder is started through `/bin/sh -c 'exec "$0" "$@"'`.

Exit status: 0 when the machine can do it; 77 with a printed reason when
a tool is missing or refuses (no pasta, no nft; pasta, nsenter, unshare
or nft stopped by AppArmor, the kernel or the container); 1 when the
machine does something the design does not allow for, or when the probe
itself is broken. The two halves it starts each print a first line before
they do anything else, which is how a refusal (no such line: the tools
never ran the probe's code) is told from a broken probe (the line, then
a failure). scripts/run_e2e.py runs it with every other check (it finds
them by name) and reads 77 as a skip: that is what CI's container gets,
which has no pasta and may make no user namespace.

    python3 scripts/check_reach_probe.py [--pasta-flags "..."]

Without `--pasta-flags` pasta gets the options section 3.5.2 names, less
any its `--help` does not list (noble's pasta has no
`--host-lo-to-ns-lo`), and the two loopback directions those options are
chosen for are facts like the rest: either one failing is exit 1. With
`--pasta-flags` they are notes, since other options mean other answers.

Everything it starts is tied to pipes this process holds: the holder
leaves when its pipe closes, pasta leaves with its command, and the
namespace and its nftables table go with them, however this process ends.
It writes no file. The addresses are TEST-NET-1 (192.0.2.0/24, RFC 5737),
which no host should answer for: a redirected connect never leaves the
namespace, and one that is not redirected leaves through pasta as a few
real SYNs to an address of that range.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import select
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

SKIP_EXIT = 77  # scripts/run_e2e.py reads this as "skipped", not "passed"
HERE = os.path.abspath(__file__)

# The options section 3.5.2 settles on (PR-R0, item 5): the gateway's address
# stays the gateway's, and a connection from the machine's loopback lands on
# the namespace's loopback. The launch passes each one this pasta lists in
# its `--help` (launch_flags); the first is the only one it cannot do
# without. Noble's pasta (2024-02) has no --host-lo-to-ns-lo and lands such
# a connection on the namespace's loopback without it (section 2.6, item 5).
PASTA_FLAGS = ["--config-net", "--quiet", "--no-map-gw", "--host-lo-to-ns-lo"]
# Each half's first line, written before anything of the probe's can fail.
HOLDER_UP = "holder up"
CLIENT_UP = "client up"
ROUTED = "192.0.2.0/25"  # the set the "client" offered
INSIDE_SET = ("192.0.2.50", 8080)
OUTSIDE_SET = ("192.0.2.200", 8080)
SO_ORIGINAL_DST = 80
TABLE = "collins_reach_probe"
DEADLINE_S = 60


def rules(port: int, routes: list[str]) -> str:
    """The table of section 3.5.3, as `nft -f -` reads it: a rule ends at a
    newline or a semicolon, never at the chain's closing brace."""
    elements = f" elements = {{ {', '.join(routes)} }}" if routes else ""
    return (
        f"table ip {TABLE} {{\n"
        f"  set routed {{ type ipv4_addr; flags interval;{elements} }}\n"
        "  chain out {\n"
        "    type nat hook output priority -100;\n"
        f"    ip daddr @routed meta l4proto tcp redirect to :{port}\n"
        "  }\n"
        "}\n"
    )


def replace_routes(routes: list[str]) -> str:
    text = f"flush set ip {TABLE} routed\n"
    if routes:
        text += f"add element ip {TABLE} routed {{ {', '.join(routes)} }}\n"
    return text


# -- inside pasta's namespace: the holder ----------------------------------------


def original_dst(conn: socket.socket) -> tuple[str, int]:
    raw = conn.getsockopt(socket.SOL_IP, SO_ORIGINAL_DST, 16)
    (port,) = struct.unpack("!H", raw[2:4])
    return socket.inet_ntoa(raw[4:8]), port


def run_nft(nft: str, *args: str, text: str | None = None) -> tuple[int, str]:
    """nft's exit status and what it said. Being refused the start of nft
    is the machine's answer too, not a fault of the probe."""
    try:
        run = subprocess.run([nft, *args], input=text, capture_output=True, text=True, check=False)
    except OSError as err:
        return 126, f"{type(err).__name__}: {err}"[:300]
    return run.returncode, run.stderr.strip()[-300:]


def holder(nft: str) -> int:
    """The forwarder's stand-in. Says HOLDER_UP, then reports on stdout, one
    JSON object a line; reads `routes` lines on stdin and leaves when stdin
    closes. (It handles no signal: it has no terminal, and as pid 1 of
    pasta's pid namespace it ignores what it has no handler for.)"""
    os.write(1, (HOLDER_UP + "\n").encode())
    report = {"uid": os.getuid(), "capeff": "", "label": ""}
    try:
        with open("/proc/self/status", encoding="utf-8") as fh:
            report["capeff"] = next(ln.split()[1] for ln in fh if ln.startswith("CapEff:"))
        with open("/proc/self/attr/current", encoding="utf-8") as fh:
            report["label"] = fh.read().strip()
    except (OSError, StopIteration):
        pass
    forwarder = socket.socket()
    forwarder.bind(("127.0.0.1", 0))
    forwarder.listen(16)
    inside = socket.socket()  # a server inside, for the machine's loopback to reach
    inside.bind(("127.0.0.1", 0))
    inside.listen(16)
    routed = [ipaddress.ip_network(ROUTED)]
    status, said = run_nft(nft, "-f", "-", text=rules(forwarder.getsockname()[1], [ROUTED]))
    report.update(
        nft=status,
        nft_error=said,
        port=forwarder.getsockname()[1],
        inside_port=inside.getsockname()[1],
    )
    os.write(1, (json.dumps(report) + "\n").encode())
    own_hits = 0
    buffered = b""
    while True:
        ready, _, _ = select.select([0, forwarder, inside], [], [])
        if inside in ready:
            conn, _peer = inside.accept()
            conn.sendall(b"inside\n")
            conn.close()
        if forwarder in ready:
            conn, _peer = forwarder.accept()
            host, port = original_dst(conn)
            if (host, port) == conn.getsockname():
                own_hits += 1  # I-ns: not a redirected connection; closed unread
            elif any(ipaddress.ip_address(host) in net for net in routed):
                conn.sendall(f"relayed {host} {port}\n".encode())
            conn.close()
        if 0 in ready:
            data = os.read(0, 4096)
            if not data:
                run_nft(nft, "delete", "table", "ip", TABLE)
                return 0
            buffered += data
            while b"\n" in buffered:
                line, buffered = buffered.split(b"\n", 1)
                words = line.decode().split()
                if words[:1] == ["routes"]:
                    routed = [ipaddress.ip_network(w) for w in words[1:]]
                    status, said = run_nft(nft, "-f", "-", text=replace_routes(words[1:]))
                    answer = {"nft": status, "nft_error": said}
                else:
                    answer = {"own_hits": own_hits}
                os.write(1, (json.dumps(answer) + "\n").encode())


# -- joined from outside: the client ---------------------------------------------


def fetch(host: str, port: int, timeout: float = 2.0) -> dict:
    try:
        conn = socket.create_connection((host, port), timeout=timeout)
    except OSError as err:
        return {"error": type(err).__name__}
    try:
        conn.settimeout(timeout)
        peer = conn.getpeername()
        data = conn.recv(100)
        return {"data": data.decode(errors="replace"), "peer": [peer[0], peer[1]]}
    except OSError as err:
        return {"error": type(err).__name__}
    finally:
        conn.close()


def client(targets: list[str]) -> int:
    """What a session's program sees: who it is, where it is, what each of
    *targets* (`host:port`) answers. Says CLIENT_UP first."""
    print(CLIENT_UP, flush=True)
    report = {
        "uid": os.getuid(),
        "gid": os.getgid(),
        "ns": {name: os.readlink(f"/proc/self/ns/{name}") for name in ("user", "net", "pid", "mnt")},
        "fetched": {},
    }
    for target in targets:
        host, _, port = target.rpartition(":")
        # A TEST-NET address that is not redirected leaves through pasta as
        # a real SYN that nothing should answer: a short wait.
        timeout = 1.0 if host.startswith("192.0.2.") else 2.0
        report["fetched"][target] = fetch(host, int(port), timeout=timeout)
    print(json.dumps(report))
    return 0


# -- the probe ---------------------------------------------------------------------


class Cannot(Exception):
    """The machine cannot do it: the reason, printed, exit 77."""


class Wrong(Exception):
    """The probe saw something the design does not allow for, or is broken
    itself: exit 1."""


def fact(text: str) -> None:
    print(f"ok    {text}", flush=True)


def note(text: str) -> None:
    print(f"note  {text}", flush=True)


def which(name: str) -> str | None:
    """*name* on PATH, or in the sbin directories a user's PATH may lack
    (nft lives in /usr/sbin)."""
    path = os.environ.get("PATH", "") + os.pathsep + "/usr/sbin:/sbin:/usr/bin:/bin"
    return shutil.which(name, path=path)


def launch_flags(help_text: str) -> tuple[list[str], list[str]]:
    """PASTA_FLAGS as this pasta takes them: the ones its `--help` lists,
    and the ones it does not (an option pasta does not know ends it with
    its usage text, so an older pasta must not be handed a newer one's)."""
    listed, missing = [], []
    for flag in PASTA_FLAGS:
        known = re.search(rf"^\s*(?:-\w, )?{re.escape(flag)}(?:\s|$)", help_text, re.MULTILINE)
        (listed if known else missing).append(flag)
    return listed, missing


def children(pid: int) -> list[int]:
    try:
        with open(f"/proc/{pid}/task/{pid}/children", encoding="utf-8") as fh:
            return [int(word) for word in fh.read().split()]
    except OSError:
        pass
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", encoding="utf-8") as fh:
                if int(fh.read().rsplit(")", 1)[1].split()[1]) == pid:
                    found.append(int(entry))
        except (OSError, ValueError, IndexError):
            continue
    return found


def alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


class Lines:
    """A pipe's lines, one at a time, each within a bound."""

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.buffered = b""

    def next(self, seconds: float) -> str | None:
        """The next line, or None when the pipe closed or the time ran out
        before one was whole."""
        end = time.monotonic() + seconds
        while b"\n" not in self.buffered:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.fd], [], [], left)[0]:
                return None
            chunk = os.read(self.fd, 4096)
            if not chunk:
                return None
            self.buffered += chunk
        line, self.buffered = self.buffered.split(b"\n", 1)
        return line.decode(errors="replace")


class Said:
    """What pasta and the holder write to stderr: a pipe, read on a thread
    as it comes (a file would be left behind by a probe that is killed, and
    a pipe nobody reads stops its writer when it is full)."""

    KEEP = 65536  # the end of it; pasta's usage text is under 10 kB

    def __init__(self, fd: int) -> None:
        self.data = b""
        self.thread = threading.Thread(target=self._read, args=(fd,), daemon=True)
        self.thread.start()

    def _read(self, fd: int) -> None:
        while True:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            self.data = (self.data + chunk)[-self.KEEP :]
        os.close(fd)

    def last(self, wait: float = 0.0) -> str:
        """The last line so far, waiting up to *wait* seconds for the pipe's
        end first; for a refused option, the line before the usage text
        pasta prints after it."""
        self.thread.join(wait)
        lines = [ln.strip() for ln in self.data.decode(errors="replace").splitlines() if ln.strip()]
        for index, line in enumerate(lines):
            if line.startswith("Usage:"):
                lines = lines[:index]
                break
        return lines[-1][:200] if lines else ""


class Namespace:
    """pasta and the holder, tied to pipes this process holds."""

    def __init__(self, tools: dict[str, str], flags: list[str]) -> None:
        self.tools = tools
        life_read, self.life = os.pipe()
        status_read, status_write = os.pipe()
        said_read, said_write = os.pipe()
        self.pasta = os.fork()
        if self.pasta == 0:
            try:
                os.setsid()
                os.dup2(life_read, 0)
                os.dup2(status_write, 1)
                os.dup2(said_write, 2)
                argv = [tools["pasta"], *flags, "--", "/bin/sh", "-c", 'exec "$0" "$@"',
                        sys.executable, HERE, "--holder", tools["nft"]]  # fmt: skip
                os.execv(argv[0], argv)
            finally:
                os._exit(127)
        os.close(life_read)
        os.close(status_write)
        os.close(said_write)
        self.status = Lines(status_read)
        self.said = Said(said_read)
        self.holder: int | None = None

    def hello(self) -> dict:
        """The holder's report. Cannot when it never said HOLDER_UP (pasta
        made no namespace or could not start it); Wrong when it did and
        then failed, which is the probe's own fault."""
        line = self.status.next(10)
        if line is None:
            said = self.said.last(wait=1.0)
            raise Cannot(f"pasta did not start a namespace: {said or 'no holder came up within 10 s'}")
        if line != HOLDER_UP:
            raise Wrong(f"the holder's first line was {line[:200]!r}")
        line = self.status.next(10)
        if line is None:
            said = self.said.last(wait=1.0)
            raise Wrong(f"the holder started and then failed: {said or 'no report within 10 s'}")
        report = json.loads(line)
        kids = children(self.pasta)
        if len(kids) != 1:
            raise Wrong(f"pasta has {len(kids)} children, not the one holder")
        self.holder = kids[0]
        return report

    def ask(self, line: str) -> dict:
        os.write(self.life, line.encode() + b"\n")
        answer = self.status.next(10)
        if answer is None:
            said = self.said.last(wait=1.0)
            raise Wrong(f"the holder did not answer {line!r}: {said or 'nothing on stderr'}")
        return json.loads(answer)

    def join(self, targets: list[str]) -> dict:
        """Run the client the way a session is launched: joined by pid, then
        mapped back to this user. Cannot when nsenter or unshare was refused
        (the client never said CLIENT_UP); Wrong when the client ran and
        then failed."""
        argv = [
            self.tools["nsenter"], "-U", "-n", "--preserve-credentials", "-t", str(self.holder), "--",
            self.tools["unshare"], "-U", f"--map-user={os.getuid()}", f"--map-group={os.getgid()}", "--",
            sys.executable, HERE, "--client", *targets,
        ]  # fmt: skip
        try:
            run = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
        except subprocess.TimeoutExpired:
            raise Wrong("the joined client was not done after 30 s") from None
        lines = run.stdout.splitlines()
        said = (run.stderr.strip().splitlines() or ["no message"])[-1][:200]
        if lines[:1] != [CLIENT_UP]:
            if run.returncode == 0:
                raise Wrong(f"the join's command ran and was not the client: {run.stdout[:200]!r}")
            raise Cannot(f"the namespace cannot be joined from outside: {said}")
        if run.returncode != 0 or len(lines) != 2:
            raise Wrong(f"the client started in the namespace and then failed: {said}")
        return json.loads(lines[1])

    def close(self) -> bool:
        """End everything; whether pasta and the holder left by themselves."""
        for fd in (self.life, self.status.fd):
            try:
                os.close(fd)
            except OSError:
                pass
        clean = True
        end = time.monotonic() + 5
        while True:
            try:
                done, _status = os.waitpid(self.pasta, os.WNOHANG)
            except ChildProcessError:
                break
            if done:
                break
            if time.monotonic() >= end:
                clean = False
                for pid in (self.holder, self.pasta):
                    if pid:
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                os.waitpid(self.pasta, 0)
                break
            time.sleep(0.02)
        if self.holder and alive(self.holder):
            clean = False
            try:
                os.kill(self.holder, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.said.thread.join(1.0)  # its pipe ends with the last of them
        return clean


def loopback_server() -> socket.socket:
    """A server socket on this machine's loopback, bound before pasta starts
    so its port is one pasta forwards from the first moment."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    return server


def serve_loopback(server: socket.socket) -> None:
    """Answer on *server* from a thread (started after the fork: a forked
    child of a threaded process is one Python warns about)."""

    def serve() -> None:
        while True:
            try:
                conn, _peer = server.accept()
            except OSError:
                return
            try:
                conn.sendall(b"outside\n")
            except OSError:
                pass
            conn.close()

    threading.Thread(target=serve, daemon=True).start()


def relayed(got: dict) -> bool:
    """Whether a fetch was answered by the forwarder. (Any other answer from
    a TEST-NET address is the network's own, a proxy's banner say: odd, and
    not a redirect.)"""
    return got.get("data", "").startswith("relayed ")


def probe(flags: list[str] | None) -> None:
    """Run the launch's shape with pasta's options *flags*; None is the
    launch's own choice, under which the loopback directions are facts."""
    if os.getuid() == 0:
        raise Cannot("running as root; the launch is for an ordinary user's service")
    tools = {}
    for name in ("pasta", "nft", "nsenter", "unshare"):
        found = which(name)
        if not found:
            raise Cannot(f"{name} is not installed")
        tools[name] = found
    version = subprocess.run([tools["pasta"], "--version"], capture_output=True, text=True, check=False)
    words = (version.stdout + version.stderr).split()
    release = words[1] if len(words) > 1 else "version unknown"
    chosen = flags is None
    missing: list[str] = []
    if flags is None:
        usage = subprocess.run([tools["pasta"], "--help"], capture_output=True, text=True, check=False)
        flags, missing = launch_flags(usage.stdout + usage.stderr)
        if PASTA_FLAGS[0] in missing:
            said = (usage.stdout + usage.stderr).strip().splitlines() or ["it printed nothing"]
            raise Cannot(f"`pasta --help` lists no {PASTA_FLAGS[0]}: {said[-1][:200]}")
    fact(f"pasta {tools['pasta']} ({release}), flags {' '.join(flags)}")
    if missing:
        note(f"this pasta does not list {' '.join(missing)}: started without")
    fact(f"nft {tools['nft']}, nsenter {tools['nsenter']}, unshare {tools['unshare']}")

    def loopback(text: str, reachable: bool, detail: str = "") -> None:
        if reachable:
            (fact if chosen else note)(f"{text}: reachable{detail}")
        elif chosen:
            raise Wrong(f"{text}: not reachable{detail}, with the launch's own flags")
        else:
            note(f"{text}: not reachable{detail}")

    server = loopback_server()
    outside_port = server.getsockname()[1]
    space = Namespace(tools, flags)
    serve_loopback(server)
    clean = True
    try:
        hello = space.hello()
        if hello["uid"] != 0:
            raise Wrong(f"the holder is uid {hello['uid']}, not 0")
        fact(
            f"pasta started a namespace: the holder is uid 0 with CapEff {hello['capeff']}"
            + (f", AppArmor {hello['label']}" if hello["label"] else "")
        )
        if hello["nft"] != 0:
            raise Cannot(f"nftables cannot be set up in the namespace: {hello['nft_error'] or 'nft failed'}")
        fact("nftables: a table, an interval set and a nat output chain loaded in one `nft -f -`")

        forwarder = f"127.0.0.1:{hello['port']}"
        routed = f"{INSIDE_SET[0]}:{INSIDE_SET[1]}"
        unrouted = f"{OUTSIDE_SET[0]}:{OUTSIDE_SET[1]}"
        outside = f"127.0.0.1:{outside_port}"
        seen = space.join([routed, forwarder, unrouted, outside])
        mine = {name: os.readlink(f"/proc/self/ns/{name}") for name in ("user", "net", "pid", "mnt")}
        theirs = os.readlink(f"/proc/{space.holder}/ns/net")
        if (seen["uid"], seen["gid"]) != (os.getuid(), os.getgid()):
            raise Wrong(f"joined as uid {seen['uid']} gid {seen['gid']}, not this user")
        if seen["ns"]["net"] != theirs or seen["ns"]["net"] == mine["net"]:
            raise Wrong("the joined process is not in the holder's network namespace")
        if seen["ns"]["pid"] != mine["pid"] or seen["ns"]["mnt"] != mine["mnt"]:
            raise Wrong("joining changed the pid or mount namespace")
        fact(
            f"joined by pid and mapped back: uid {seen['uid']}, the holder's network namespace, "
            "this process's own pid and mount namespaces"
        )

        got = seen["fetched"][routed]
        want = f"relayed {INSIDE_SET[0]} {INSIDE_SET[1]}\n"
        if got.get("data") != want or got.get("peer") != list(INSIDE_SET):
            raise Wrong(f"a connect to {routed} was not redirected as designed: {got}")
        fact(f"redirect: {routed} landed on the forwarder; SO_ORIGINAL_DST and getpeername say {routed}")

        got = seen["fetched"][forwarder]
        hits = space.ask("hits")["own_hits"]
        if got.get("data") or hits != 1:
            raise Wrong(f"a direct connection to the forwarder was not told apart: {got}, {hits} seen")
        fact("I-ns: a direct connection to the forwarder's port reads as its own address; closed unread")

        got = seen["fetched"][unrouted]
        if relayed(got):
            raise Wrong(f"{unrouted} is outside the set and was relayed: {got}")
        how = got.get("error") or "answered by the network"
        fact(f"outside the set: {unrouted} is not redirected ({how})")

        answer = space.ask("routes")
        if answer["nft"] != 0:
            raise Wrong(f"the set could not be emptied: {answer['nft_error']}")
        got = space.join([routed])["fetched"][routed]
        if relayed(got):
            raise Wrong(f"{routed} was relayed after the routes were withdrawn: {got}")
        answer = space.ask(f"routes {ROUTED}")
        got = space.join([routed])["fetched"][routed]
        if answer["nft"] != 0 or got.get("data") != want:
            raise Wrong(f"{routed} was not relayed after the routes came back: {answer}, {got}")
        fact("routes: an emptied set stops the redirect and a refilled one brings it back (one nft run each)")

        # The two directions the options are chosen for (section 3.5.2): a
        # session reaches what listens on this machine's loopback, as a plain
        # one does, and a shell outside reaches a server the session bound
        # to 127.0.0.1 (its own adb server, section 2.6 item 11). pasta
        # learns of a port bound inside by scanning, about once a second.
        got = seen["fetched"][outside]
        reached = got.get("data") == "outside\n"
        loopback("this machine's loopback from inside", reached, "" if reached else f" ({got})")
        start = time.monotonic()
        reached = False
        while time.monotonic() - start < 5 and not reached:
            reached = fetch("127.0.0.1", hello["inside_port"], timeout=1.0).get("data") == "inside\n"
            if not reached:
                time.sleep(0.2)
        waited = f" after {time.monotonic() - start:.1f} s" if reached else " within 5 s"
        loopback("a server bound to 127.0.0.1 inside, from this machine's loopback", reached, waited)
        said = space.said.last()
        if said:
            note(f"pasta said: {said}")
    finally:
        server.close()
        clean = space.close()
    if not clean:
        raise Wrong("pasta or the holder had to be killed")
    fact("cleaned up: closing the pipe ended the holder, pasta and the namespace")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--holder"]:
        return holder(argv[1])
    if argv[:1] == ["--client"]:
        return client(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--pasta-flags",
        help=f"pasta's options, as one string (default: those of {shlex.join(PASTA_FLAGS)!r} "
        "that this pasta's --help lists)",
    )  # fmt: skip
    options = parser.parse_args(argv)

    def late(_signum, _frame) -> None:
        raise Wrong(f"not done after {DEADLINE_S} s")

    signal.signal(signal.SIGALRM, late)
    signal.alarm(DEADLINE_S)
    try:
        probe(None if options.pasta_flags is None else shlex.split(options.pasta_flags))
    except Cannot as reason:
        print(f"cannot: {reason}", flush=True)
        return SKIP_EXIT
    except Wrong as what:
        print(f"FAIL  {what}", flush=True)
        return 1
    finally:
        signal.alarm(0)
    print("can: this machine can run the client-network namespace launch", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
