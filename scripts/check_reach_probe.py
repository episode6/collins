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

Exit status: 0 when the machine can do it, 77 with a printed reason when
it cannot (no pasta, no nft, a refusal from AppArmor or the container), 1
when the probe itself went wrong. scripts/run_e2e.py runs it with every
other check (it finds them by name) and reads 77 as a skip: that is what
CI's container gets, which has no pasta and may make no user namespace.

    python3 scripts/check_reach_probe.py [--pasta-flags "..."]

Everything it starts is tied to a pipe this process holds: the holder
leaves when the pipe closes, pasta leaves with its command, and the
namespace and its nftables table go with them, however this process ends.
The addresses are TEST-NET-1 (192.0.2.0/24, RFC 5737): nothing real.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import select
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

SKIP_EXIT = 77  # scripts/run_e2e.py reads this as "skipped", not "passed"
HERE = os.path.abspath(__file__)

# The flags section 3.5.2 settles on (PR-R0, item 5): the gateway's address
# stays the gateway's, and a connection from the machine's loopback lands on
# the namespace's loopback.
PASTA_FLAGS = ["--config-net", "--quiet", "--no-map-gw", "--host-lo-to-ns-lo"]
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


def holder(nft: str) -> int:
    """The forwarder's stand-in. Reports on stdout, one JSON object a line;
    reads `routes` lines on stdin and leaves when stdin closes."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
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
    run = subprocess.run(
        [nft, "-f", "-"], input=rules(forwarder.getsockname()[1], [ROUTED]),
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    report.update(
        nft=run.returncode,
        nft_error=run.stderr.strip()[-300:],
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
                subprocess.run([nft, "delete", "table", "ip", TABLE], capture_output=True, check=False)
                return 0
            buffered += data
            while b"\n" in buffered:
                line, buffered = buffered.split(b"\n", 1)
                words = line.decode().split()
                if words[:1] == ["routes"]:
                    routed = [ipaddress.ip_network(w) for w in words[1:]]
                    run = subprocess.run(
                        [nft, "-f", "-"], input=replace_routes(words[1:]),
                        capture_output=True, text=True, check=False,
                    )  # fmt: skip
                    answer = {"nft": run.returncode, "nft_error": run.stderr.strip()[-300:]}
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
    *targets* (`host:port`) answers."""
    report = {
        "uid": os.getuid(),
        "gid": os.getgid(),
        "ns": {name: os.readlink(f"/proc/self/ns/{name}") for name in ("user", "net", "pid", "mnt")},
        "fetched": {},
    }
    for target in targets:
        host, _, port = target.rpartition(":")
        # A TEST-NET address that is not redirected answers nothing: a short wait.
        timeout = 1.0 if host.startswith("192.0.2.") else 2.0
        report["fetched"][target] = fetch(host, int(port), timeout=timeout)
    print(json.dumps(report))
    return 0


# -- the probe ---------------------------------------------------------------------


class Cannot(Exception):
    """The machine cannot do it: the reason, printed, exit 77."""


class Wrong(Exception):
    """The probe saw something the design does not allow for: exit 1."""


def fact(text: str) -> None:
    print(f"ok    {text}", flush=True)


def note(text: str) -> None:
    print(f"note  {text}", flush=True)


def which(name: str) -> str | None:
    """*name* on PATH, or in the sbin directories a user's PATH may lack
    (nft lives in /usr/sbin)."""
    path = os.environ.get("PATH", "") + os.pathsep + "/usr/sbin:/sbin:/usr/bin:/bin"
    return shutil.which(name, path=path)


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


def read_line(fd: int, seconds: float) -> bytes:
    """One line from *fd* within *seconds*; what arrived when it closed or
    the time ran out."""
    line = b""
    end = time.monotonic() + seconds
    while not line.endswith(b"\n"):
        left = end - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            break
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        line += chunk
    return line


def last_line(path: str) -> str:
    """What pasta said last in the file at *path*; for a refused option, the
    line before the usage text it prints after it."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = [ln.strip() for ln in fh if ln.strip()]
    except OSError:
        return ""
    for index, line in enumerate(lines):
        if line.startswith("Usage:"):
            lines = lines[:index]
            break
    return lines[-1][:200] if lines else ""


class Namespace:
    """pasta and the holder, tied to a pipe this process holds."""

    def __init__(self, tools: dict[str, str], flags: list[str]) -> None:
        self.tools = tools
        self.errors = tempfile.NamedTemporaryFile(prefix="reach-probe-", suffix=".err", delete=False)
        life_read, self.life = os.pipe()
        self.status, status_write = os.pipe()
        self.pasta = os.fork()
        if self.pasta == 0:
            try:
                os.setsid()
                os.dup2(life_read, 0)
                os.dup2(status_write, 1)
                os.dup2(self.errors.fileno(), 2)
                argv = [tools["pasta"], *flags, "--", "/bin/sh", "-c", 'exec "$0" "$@"',
                        sys.executable, HERE, "--holder", tools["nft"]]  # fmt: skip
                os.execv(argv[0], argv)
            finally:
                os._exit(127)
        os.close(life_read)
        os.close(status_write)
        self.holder: int | None = None

    def hello(self) -> dict:
        line = read_line(self.status, 10)
        if not line.endswith(b"\n"):
            said = last_line(self.errors.name)
            raise Cannot(f"pasta did not start a namespace: {said or 'no holder came up within 10 s'}")
        report = json.loads(line)
        kids = children(self.pasta)
        if len(kids) != 1:
            raise Wrong(f"pasta has {len(kids)} children, not the one holder")
        self.holder = kids[0]
        return report

    def ask(self, line: str) -> dict:
        os.write(self.life, line.encode() + b"\n")
        answer = read_line(self.status, 10)
        if not answer.endswith(b"\n"):
            raise Wrong(f"the holder did not answer {line!r}")
        return json.loads(answer)

    def join(self, targets: list[str]) -> dict:
        """Run the client the way a session is launched: joined by pid, then
        mapped back to this user."""
        argv = [
            self.tools["nsenter"], "-U", "-n", "--preserve-credentials", "-t", str(self.holder), "--",
            self.tools["unshare"], "-U", f"--map-user={os.getuid()}", f"--map-group={os.getgid()}", "--",
            sys.executable, HERE, "--client", *targets,
        ]  # fmt: skip
        run = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
        if run.returncode != 0:
            said = (run.stderr.strip().splitlines() or ["no message"])[-1][:200]
            raise Cannot(f"the namespace cannot be joined from outside: {said}")
        return json.loads(run.stdout)

    def close(self) -> bool:
        """End everything; whether pasta and the holder left by themselves."""
        for fd in (self.life, self.status):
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
        self.errors.close()
        try:
            os.unlink(self.errors.name)
        except OSError:
            pass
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


def probe(flags: list[str]) -> None:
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
    fact(f"pasta {tools['pasta']} ({release}), flags {' '.join(flags)}")
    fact(f"nft {tools['nft']}, nsenter {tools['nsenter']}, unshare {tools['unshare']}")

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
        if got.get("data"):
            raise Wrong(f"{unrouted} is outside the set and was relayed: {got}")
        fact(f"outside the set: {unrouted} is not redirected ({got.get('error', 'no data')})")

        answer = space.ask("routes")
        if answer["nft"] != 0:
            raise Wrong(f"the set could not be emptied: {answer['nft_error']}")
        got = space.join([routed])["fetched"][routed]
        if got.get("data"):
            raise Wrong(f"{routed} was relayed after the routes were withdrawn: {got}")
        answer = space.ask(f"routes {ROUTED}")
        got = space.join([routed])["fetched"][routed]
        if answer["nft"] != 0 or got.get("data") != want:
            raise Wrong(f"{routed} was not relayed after the routes came back: {answer}, {got}")
        fact("routes: an emptied set stops the redirect and a refilled one brings it back (one nft run each)")

        got = seen["fetched"][outside]
        if got.get("data") == "outside\n":
            note("this machine's loopback from inside: reachable")
        else:
            note(f"this machine's loopback from inside: not reachable ({got})")
        start = time.monotonic()
        reached = False
        while time.monotonic() - start < 5 and not reached:
            reached = fetch("127.0.0.1", hello["inside_port"], timeout=1.0).get("data") == "inside\n"
            if not reached:
                time.sleep(0.2)
        if reached:
            waited = time.monotonic() - start
            note(f"a server inside from this machine's loopback: reachable after {waited:.1f} s")
        else:
            note("a server inside from this machine's loopback: not reachable within 5 s")
        said = last_line(space.errors.name)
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
        "--pasta-flags", default=shlex.join(PASTA_FLAGS),
        help="pasta's options, as one string (default: %(default)s)",
    )  # fmt: skip
    options = parser.parse_args(argv)

    def late(_signum, _frame) -> None:
        raise Wrong(f"not done after {DEADLINE_S} s")

    signal.signal(signal.SIGALRM, late)
    signal.alarm(DEADLINE_S)
    try:
        probe(shlex.split(options.pasta_flags))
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
