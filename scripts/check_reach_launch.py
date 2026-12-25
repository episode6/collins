#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check for the namespace launch of client reach: a session that
can use a client's network (client-reach spec, section 3.5).

A real service, a real keeper and a real launch (`collins/reachrun.py`: pasta,
the namespace's own uid 0, nftables, the join) around a stand-in `claude`, and
a client written here (`Stub`) that offers a subnet and answers each
`reach.open` with bytes of its own. No window: what a window dials is
`reachclient`'s and has its own tests. The addresses are TEST-NET-1
(192.0.2.0/24, RFC 5737), where nothing answers: bytes that come back came
from the stub.

- the session reads `starting` from its launch and then starts able to route, to
  the client that made it and to one that attaches meanwhile; it reads so again
  after each *Restart*, and as its forwarder dies under it; a program it runs connects
  to an address of the offered subnet and reads the stub's bytes, with its own
  uid, in a network namespace that is not the service's;
- a program of it that says it is its forwarder, or opens a connection past it,
  is refused, and the session goes on routing;
- the routes withdrawn, the same connect goes the ordinary way and fails, and
  the stub is asked for nothing;
- the service is stopped and started under it: the first connect works again;
- a cooked-mode program of the session takes a Ctrl+C, and the session has its
  network afterwards;
- `collins-client true`, run inside it, runs on the client; `client_access`
  says `ready` and the routes;
- a plain session beside it is what it was: this machine's own network; then
  *Restart* makes it one that can route, and back;
- the variables of a client's network are the agent's when its launch joined the
  namespace, restarted into it included, and not after a restart out of it; none
  of the launcher's own processes has them;
- the same inside a sandboxed session's box, where one can be built;
- the sessions closed, nothing of a launch is left: no process, no config.

Exits 77 (a skip) with the reason when `check_reach_probe.py` does, on a
machine that cannot make the namespace: CI's container is one. That probe's
other failures fail this check too.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_reach_launch.py

Staged under ~/.cache rather than /tmp, as every check with a real box is:
/tmp is shared into it.
"""

import atexit
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
SKIP_EXIT = 77  # scripts/run_e2e.py reads this as "skipped", not "passed"

asked = subprocess.run([sys.executable, f"{HERE}/check_reach_probe.py"], capture_output=True, text=True)
if asked.returncode == SKIP_EXIT:
    print("skipped: this machine cannot launch a session able to route. check_reach_probe.py said:")
    print((asked.stdout + asked.stderr).strip())
    sys.exit(SKIP_EXIT)
if asked.returncode:
    print("FAIL  check_reach_probe.py failed, so nothing here can be relied on:")
    print((asked.stdout + asked.stderr).strip())
    sys.exit(1)

STAGE = os.path.join(os.path.expanduser("~"), ".cache", "collins-e2e")
os.makedirs(STAGE, exist_ok=True)
E2E = tempfile.mkdtemp(prefix="reach-launch-", dir=STAGE)
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())
HOME = f"{E2E}/home"


def clear_tree() -> None:
    """Remove the scratch tree, never through a mount."""
    with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as fh:
        if any(f" {E2E}/" in line for line in fh):
            print(f"not removing {E2E}: still mounted", file=sys.stderr)
            return
    shutil.rmtree(E2E, ignore_errors=True)


atexit.register(clear_tree)

os.environ["HOME"] = HOME
os.environ["SHELL"] = "/bin/bash"
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = APP_ID = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{HOME}/.claude/projects"  # where a box has it too
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_SANDBOX_ROOT"] = f"{E2E}/sbx"
os.environ["COLLINS_PTY_STATE_DIR"] = f"{E2E}/pty"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ["XDG_DATA_HOME"] = f"{HOME}/.local/share"
for var in ("COLLINS_KEEPER", "COLLINS_BWRAP", "COLLINS_PASTA", "COLLINS_NFT", "TMPDIR"):
    os.environ.pop(var, None)
for var in list(os.environ):
    if var.startswith("CLAUDE_"):
        del os.environ[var]

READY, PLAIN, BOXED = (f"{E2E}/dev/{name}" for name in ("ready", "plain", "boxed"))
for path in (os.environ["COLLINS_PROJECTS_DIR"], f"{E2E}/chats", f"{E2E}/bin", READY, PLAIN, BOXED):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    json.dump({"projects": {path: {"hasTrustDialogAccepted": True} for path in (READY, PLAIN, BOXED)}}, fh)
os.makedirs(f"{E2E}/config/collins", exist_ok=True)
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    settings = {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none"}
    settings["reach_session_env"] = ["E2E_NET=lent-{port}"]
    json.dump({"settings": settings}, fh)

# The stand-in: the CLI's box, a transcript so the session gets its id, and a
# prompt that is run as a shell command, as an agent's tool would run it. Two
# more: `cooked` waits in the terminal's cooked mode for a Ctrl+C, and two of
# them at the box end it, as they end the CLI.
_SHIM = r"""#!/usr/bin/env python3
import json, os, signal, subprocess, sys, termios, time, tty, uuid
if "--help" in sys.argv:
    print("  --session-id <uuid>")
    sys.exit(0)
if sys.argv[1:2] == ["agents"]:
    print("[]")
    sys.exit(0)
if "-p" in sys.argv or "--version" in sys.argv:
    sys.exit(0)
cwd = os.getcwd()
encoded = "".join(c if c.isalnum() else "-" for c in cwd)
folder = os.path.join(os.environ["COLLINS_PROJECTS_DIR"], encoded)
os.makedirs(folder, exist_ok=True)
if "--resume" in sys.argv:
    sid = sys.argv[sys.argv.index("--resume") + 1]
else:
    if "--session-id" in sys.argv:
        sid = sys.argv[sys.argv.index("--session-id") + 1]
    else:
        sid = str(uuid.uuid4())
    now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    with open(os.path.join(folder, sid + ".jsonl"), "w") as fh:
        fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                             "message": {"role": "user", "content": "run things"}}) + "\n")
cooked = termios.tcgetattr(0)
tty.setraw(0)
text = ""
def draw():
    sys.stdout.write("\r\x1b[K❯ " + text)
    sys.stdout.flush()
def cooked_mode():
    termios.tcsetattr(0, termios.TCSADRAIN, cooked)
    took = []
    signal.signal(signal.SIGINT, lambda *_a: took.append(1))
    print("waiting for it", flush=True)
    deadline = time.monotonic() + 20
    while not took and time.monotonic() < deadline:
        time.sleep(0.05)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    tty.setraw(0)
    return "took it\n" if took else "nothing came\n"
draw()
while True:
    chunk = os.read(0, 4096)
    if not chunk or chunk.count(b"\x03") >= 2:
        sys.stdout.write("\r\n")
        sys.stdout.flush()
        termios.tcsetattr(0, termios.TCSADRAIN, cooked)
        break
    for b in chunk:
        if b == 0x0D:
            draw()
            sys.stdout.write("\r\n")
            sys.stdout.flush()
            if text == "cooked":
                said = cooked_mode() + "[agent 0]"
            else:
                done = subprocess.run(["sh", "-c", text], stdin=subprocess.DEVNULL, capture_output=True, text=True)
                said = done.stdout + done.stderr + "[agent %d]" % done.returncode
            sys.stdout.write(said.replace("\n", "\r\n") + "\r\n")
            text = ""
        elif 0x20 <= b < 0x7F:
            text += chr(b)
    draw()
"""
# What the session runs: connect, say something, print what came back.
_REACH = r"""#!/usr/bin/env python3
import socket, sys
try:
    link = socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=float(sys.argv[3]))
    link.sendall(b"ping")
    link.shutdown(socket.SHUT_WR)
    said = b""
    while True:
        data = link.recv(65536)
        if not data:
            break
        said += data
    print("read <%s>" % said.decode() if len(said) < 200 else "read %d" % len(said))
except OSError as err:
    print("no connection")
    sys.exit(3)
"""
# A program of the session that asks what only the holder of its namespace may:
# to be the forwarder of its own pty, and a connection past the forwarder.
_CLAIM = r"""#!/usr/bin/env python3
import json, os, socket, sys
for op, rest in (("forwarder", {}), ("tcp", {"host": sys.argv[2], "port": 80})):
    link = socket.socket(socket.AF_UNIX)
    link.settimeout(5)
    link.connect(os.environ["COLLINS_REACH_SOCKET"])
    link.sendall(json.dumps({"v": 1, "op": op, "pty": int(sys.argv[1]), **rest}).encode() + b"\n")
    said = json.loads(link.makefile().readline())
    print(op, "taken" if said["ok"] else said["reason"])
"""
for name, text in (("claude", _SHIM), ("reach-to", _REACH), ("claim", _CLAIM)):
    with open(f"{E2E}/bin/{name}", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(f"{E2E}/bin/{name}", 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"
# In a box only what it shares is there: the project itself is.
for name in ("reach-to", "claim"):
    shutil.copy2(f"{E2E}/bin/{name}", f"{BOXED}/{name}")

sys.path.insert(0, os.path.dirname(HERE))

import e2e_service  # noqa: E402

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}", flush=True)
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail!r}", flush=True)


def watchdog() -> None:
    time.sleep(110)
    print("timed out", file=sys.stderr)
    e2e_service._stop_all()
    clear_tree()
    os._exit(3)


threading.Thread(target=watchdog, daemon=True).start()

from collins import apilink, sandboxplan  # noqa: E402
from collins.api import protocol  # noqa: E402
from collins.api import server as api_server  # noqa: E402
from collins.api.client import SocketLink  # noqa: E402

SUBNET, HOST = "192.0.2.0/24", "192.0.2.7"
BIG = 300_000  # more than a stream's window holds unacknowledged


class Stub:
    """A client that lends what it is told to and serves it by hand. Its
    streams are answered on the link's own thread, where they arrive."""

    def __init__(self) -> None:
        self.opened: list[tuple] = []  # (kind, address or argv, pty)
        self.said: dict[int, dict] = {}  # pty: its last `reach` event
        self.stood: dict[int, list[str]] = {}  # pty: "ready" or the reason, each time it moved
        self.streams: dict[int, dict] = {}
        self.link = SocketLink(api_server.socket_path(APP_ID), app_id=APP_ID, device="the stub")
        self.link.on_reach_event = self._event
        self.link.on_reach_frame = self._frame
        self.link.connect()
        apilink.set_current(self.link)
        self.ptys = self.link.pty_client(lambda *_a: None, self._on_event)
        self.serves_commands = protocol.CAP_REACH_EXEC in (self.link.hello.get("caps") or ())
        if not self.link.open_reach():
            raise RuntimeError("the reach channel did not open")

    def _on_event(self, event: dict) -> None:
        if event.get("t") == "reach":
            self.said[event["pty"]] = event
            stood = self.stood.setdefault(event["pty"], [])
            now = "ready" if event["ready"] else event["reason"]
            if stood[-1:] != [now]:
                stood.append(now)

    def offer(self, pty: int, routes: list[str], commands: bool = False) -> None:
        self.link.send_event(
            {"t": "reach.offer", "pty": pty, "net": bool(routes), "routes": routes, "exec": commands}
        )

    def _event(self, message: dict) -> None:
        kind, number = message["t"], message["stream"]
        if kind == "reach.open":
            what = (message.get("host"), message.get("port")) if message["kind"] == "tcp" else message["argv"]
            self.opened.append((message["kind"], what, message["pty"]))
            self.streams[number] = {"open": message, "read": b"", "sent": 0, "credit": protocol.REACH_WINDOW}
            self.link.send_reach_event({"t": "reach.result", "stream": number, "ok": True})
            if message["kind"] == "exec":
                self.link.send_reach_event({"t": "reach.close", "stream": number, "reason": "exit", "code": 0})
        elif kind == "reach.credit" and number in self.streams:
            self.streams[number]["credit"] += message["bytes"]
            self._answer(number)
        elif kind == "reach.close":
            self.streams.pop(number, None)

    def _frame(self, number: int, flags: int, data: bytes) -> None:
        stream = self.streams.get(number)
        if stream is None:
            return
        stream["read"] += data
        if data:
            self.link.send_reach_event({"t": "reach.credit", "stream": number, "bytes": len(data)})
        if flags & protocol.FLAG_REACH_EOF:
            message = stream["open"]
            stream["answer"] = f"{stream['read'].decode()} at {message['host']} port {message['port']}".encode()
            if message["port"] == 9:
                stream["answer"] = b"x" * BIG
            self._answer(number)

    def _answer(self, number: int) -> None:
        stream = self.streams[number]
        while stream.get("answer") is not None:
            data = stream["answer"][: min(stream["credit"], protocol.REACH_FRAME_MAX)]
            if not data and stream["answer"]:
                return  # the rest when it is credited
            if data:
                self.link.send_reach_frame(number, 0, stream["sent"], data)
                stream["sent"] += len(data)
                stream["credit"] -= len(data)
                stream["answer"] = stream["answer"][len(data) :]
                continue
            stream["answer"] = None
            self.link.send_reach_frame(number, protocol.FLAG_REACH_EOF, stream["sent"], b"")
            self.link.send_reach_event({"t": "reach.close", "stream": number, "reason": "eof"})
            return


def wait(predicate, seconds: float = 15.0) -> bool:
    return e2e_service.wait_until(predicate, timeout_s=seconds)


def screen(stub: Stub, pty: int) -> str:
    """The pty's text without white space: a terminal wraps where it likes."""
    return "".join(stub.ptys.request({"t": "pty.capture", "pty": pty})["text"].split())


def at_the_box(stub: Stub, pty: int) -> bool:
    return screen(stub, pty).endswith("❯")


def start(stub: Stub, cwd: str, seen_by: Stub | None = None, **how) -> int:
    pty = stub.ptys.request({"t": "spawn", "kind": "agent", "cwd": cwd, "cols": 160, "rows": 40, **how})["pty"]
    for each in (stub, seen_by):
        if each is not None:
            each.ptys.request({"t": "attach", "pty": pty, "cols": 160, "rows": 40})
    stub.ptys.send_input(pty, b"\x7f")  # used, or it is given no transcript
    wait(lambda: at_the_box(stub, pty))
    return pty


def run(stub: Stub, pty: int, command: str, keys: bytes = b"") -> str:
    """What *command*, run by the session's agent, printed, and its status."""
    before = screen(stub, pty).count("[agent")
    stub.ptys.send_input(pty, command.encode() + b"\r")
    if keys:
        wait(lambda: "waitingforit" in screen(stub, pty).rpartition("[agent")[2])
        stub.ptys.send_input(pty, keys)
    wait(lambda: screen(stub, pty).count("[agent") > before and at_the_box(stub, pty), 25)
    return screen(stub, pty).rpartition("❯")[0].rpartition(command.replace(" ", ""))[2]


def word(stub: Stub, pty: int) -> tuple:
    said = stub.said.get(pty) or {}
    return said.get("ready"), said.get("reason"), said.get("net"), tuple(said.get("routes") or ())


ROUTED = (True, "", True, (SUBNET,))
CONNECT = f"reach-to {HOST} 80 5"
READ = f"read<pingat{HOST}port80>[agent0]"
REFUSED = "forwardererrortcperror[agent0]"
# The agent's own environment: a command of it is its child.
VARIABLE = "tr '\\0' '\\n' < /proc/$PPID/environ | grep ^E2E_NET="
OURS = os.readlink("/proc/self/ns/net")


def processes_of(directory: str) -> list[str]:
    """The live processes a launch's config is named to."""
    found = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open(f"/proc/{name}/cmdline", "rb") as fh:
                    line = fh.read().replace(b"\0", b" ").decode(errors="replace")
            except OSError:
                continue
            if directory in line:
                found.append(f"{name}: {line[:160]}")
    return found


def variable_holders(config: str) -> tuple[bool, list[str]]:
    """Whether the supervisor and the holder of the launch on *config* were
    looked at, and its processes that have the variable. (pasta closes its own
    to everybody: the holder is its child and has what it has.)"""
    looked, found = set(), []
    for line in processes_of(config):
        try:
            with open(f"/proc/{line.partition(':')[0]}/environ", "rb") as fh:
                environ = fh.read()
        except OSError:
            continue
        looked.add("holder" if " --holder " in line else "supervisor")
        if b"E2E_NET=" in environ:
            found.append(line)
    return looked == {"holder", "supervisor"}, found


def restart(stub: Stub, pty: int, ready: bool) -> None:
    """*Restart*, waited for to the new process's box: the old one's box is
    the last thing on the screen until the shell has its prompt back."""
    said = screen(stub, pty).count("restartingthesession")
    stub.link.call({"t": "reach.restart", "pty": pty, "ready": ready})
    wait(lambda: screen(stub, pty).count("restartingthesession") > said and at_the_box(stub, pty))
    wait(lambda: bool(word(stub, pty)[0]) is ready)


def main() -> None:
    service = e2e_service.start_service()
    stub = Stub()
    status = {}

    def probed() -> bool:
        status.update(stub.link.call({"t": "service.status"}))
        return bool(status.get("reach"))

    wait(probed)
    check("the service says a session can be launched so", status.get("reach") == "available", status.get("reach"))

    # -- the launch ----------------------------------------------------------------------
    second = Stub()
    pty = start(stub, READY, reach=True, seen_by=second)
    check("a session comes up behind the launcher", at_the_box(stub, pty), screen(stub, pty)[-400:])
    wait(lambda: word(stub, pty)[0])
    check("…able to route, with nothing lent to it", word(stub, pty) == (True, "", False, ()), stub.said.get(pty))
    check("…and starting until it was", stub.stood[pty] == ["starting", "ready"], stub.stood[pty])
    wait(lambda: word(second, pty)[0])
    check("…to another client too, which attached meanwhile", second.stood[pty] == ["starting", "ready"], second.stood[pty])
    second.link.close()
    apilink.set_current(stub.link)
    said = run(stub, pty, "readlink /proc/self/ns/net; id -u")
    check("…in a network namespace of its own, as its user",
          said.endswith(f"{os.getuid()}[agent0]") and "net:[" in said and OURS not in said, said)
    said = run(stub, pty, VARIABLE)
    lent = said.removeprefix("E2E_NET=lent-").removesuffix("[agent0]")
    check("…with the variables of a client's network", lent.isdigit() and int(lent) > 0, said)
    config = stub.link.call({"t": "debug.session.get", "pty": pty, "name": "options.reach_config"})["value"]
    others = variable_holders(config)
    check("…which none of the launcher's own processes has", others == (True, []), others)
    stub.offer(pty, [SUBNET])
    wait(lambda: word(stub, pty) == ROUTED)
    check("a client lends it a subnet", word(stub, pty) == ROUTED, stub.said.get(pty))
    said = run(stub, pty, CONNECT)
    check("a program of it reads the client's bytes", said == READ, said)
    check("…the client asked for that address", stub.opened == [("tcp", (HOST, 80), pty)], stub.opened)
    said = run(stub, pty, f"reach-to {HOST} 9 5")
    check("…and as many as do not fit in one window", said == f"read{BIG}[agent0]", said)

    # -- a program that says it is the forwarder ---------------------------------------------
    stub.opened.clear()
    said = run(stub, pty, f"claim {pty} {HOST}")
    check("a program of it can't be its forwarder, nor open a connection past it", said == REFUSED, said)
    check("…the session is able to route still", word(stub, pty) == ROUTED, stub.said.get(pty))
    said = run(stub, pty, CONNECT)
    check("…and does", (said, stub.opened) == (READ, [("tcp", (HOST, 80), pty)]), (said, stub.opened))

    # -- withdrawn ------------------------------------------------------------------------
    stub.opened.clear()
    stub.offer(pty, [])
    wait(lambda: word(stub, pty) == (True, "", False, ()))
    said = run(stub, pty, f"reach-to {HOST} 80 1")
    check("taken back, the same connect fails as anywhere", said == "noconnection[agent3]", said)
    check("…and the client heard nothing of it", stub.opened == [], stub.opened)

    # -- the service restarted under it ----------------------------------------------------
    stub.offer(pty, [SUBNET])
    wait(lambda: word(stub, pty) == ROUTED)
    before = e2e_service.core_call("debug_reach_snapshot", pty)
    stub.link.close()
    e2e_service.stop_service(service)
    e2e_service.start_service()
    stub = Stub()
    stub.ptys.request({"t": "attach", "pty": pty, "cols": 160, "rows": 40})
    stub.offer(pty, [SUBNET])
    wait(lambda: word(stub, pty) == ROUTED)
    check("the next service has it back, able to route", word(stub, pty) == ROUTED, (before, stub.said.get(pty)))
    # Its forwarder tries every other second: it may be back before the attach.
    check("…and starting until it was", stub.stood[pty] in (["starting", "ready"], ["ready"]), stub.stood[pty])
    said = run(stub, pty, CONNECT)
    check("…and the first connect works", said == READ, said)

    # -- a Ctrl+C ----------------------------------------------------------------------------
    said = run(stub, pty, "cooked", b"\x03")
    check("a program in cooked mode takes a Ctrl+C", said.endswith("tookit[agent0]"), said)
    said = run(stub, pty, CONNECT)
    check("…and the session has its network still", said == READ, said)

    # -- a command, from inside ----------------------------------------------------------------
    stub.offer(pty, [SUBNET], commands=True)
    if stub.serves_commands:
        wait(lambda: stub.said[pty].get("exec"))
        stub.opened.clear()
        said = run(stub, pty, "collins-client true")
        check("a command asked for in there runs on the client", said == "[agent0]", said)
        check("…that command", stub.opened == [("exec", ["true"], pty)], stub.opened)
    else:
        print("SKIP  a command from inside: this kernel cannot pin who asks (Linux 6.5)", flush=True)
    shell = stub.ptys.request({"t": "pty.info", "pty": pty})["shell_pid"]
    ok, text = e2e_service.call_tool(shell, "client_access", {})
    access = json.loads(text) if ok else {}
    check("client_access says so", (access.get("ready"), access.get("routes")) == (True, [SUBNET]), text)

    # -- a plain session, and its restart ----------------------------------------------------------
    plain = start(stub, PLAIN)
    stub.offer(plain, [SUBNET])
    wait(lambda: word(stub, plain)[2])
    check("a plain session is lent it and cannot use it", word(stub, plain)[:2] == (False, "off"), stub.said.get(plain))
    said = run(stub, plain, "readlink /proc/self/ns/net")
    check("…being on this machine's own network", said == f"{OURS}[agent0]", said)
    line = stub.ptys.request({"t": "pty.capture", "pty": plain})["text"]
    check("…with nothing of a launcher on its line", "reachrun" not in line, line[:400])
    said = run(stub, plain, VARIABLE)
    check("…and no variable of a client's network", said == "[agent1]", said)

    def resolved() -> bool:
        return bool(stub.link.call({"t": "debug.session.get", "pty": plain, "name": "session_id"})["value"])

    wait(resolved)
    restart(stub, plain, True)
    said = run(stub, plain, CONNECT)
    check("restarted, it can", said == READ, said)
    said = run(stub, plain, VARIABLE)
    check("…and has the variables, in the same terminal", said.startswith("E2E_NET=lent-"), said)
    check("…having been starting from the restart until it could", stub.stood[plain] == ["off", "starting", "ready"], stub.stood[plain])
    e2e_service.core_call("debug_patch", "collins.service.reach", "READY_GRACE_S", 2)
    config = stub.link.call({"t": "debug.session.get", "pty": plain, "name": "options.reach_config"})["value"]
    holders = [line for line in processes_of(config) if " --holder " in line and "/bin/sh" not in line]
    check("its forwarder is one process", len(holders) == 1, processes_of(config))
    os.kill(int(holders[0].partition(":")[0]), signal.SIGKILL)
    wait(lambda: stub.stood[plain][-1] == "failed")
    lost = stub.stood[plain][3:]
    check("killed, it may come back, until it has not", lost == ["starting", "failed"], lost)
    restart(stub, plain, False)
    said = run(stub, plain, "readlink /proc/self/ns/net")
    check("…and restarted plainly it is as it was", said == f"{OURS}[agent0]", said)
    check("…and says so", word(stub, plain)[:2] == (False, "off"), stub.stood[plain])
    said = run(stub, plain, VARIABLE)
    check("…without the variables again", said == "[agent1]", said)

    # -- in a box ---------------------------------------------------------------------------------
    ptys = [pty, plain]
    if reason := ("" if sandboxplan.available() else sandboxplan.probe_reason()):
        print(f"SKIP  the sandboxed session: no box can be built here: {reason}", flush=True)
    else:
        boxed = start(stub, BOXED, reach=True, sandbox=True)
        ptys.append(boxed)
        stub.offer(boxed, [SUBNET])
        wait(lambda: word(stub, boxed) == ROUTED)
        check("a sandboxed session is able to route too", word(stub, boxed) == ROUTED, stub.said.get(boxed))
        said = run(stub, boxed, f"./{CONNECT}; ls -d {READY} 2>/dev/null")
        check("…from inside its box", said == f"read<pingat{HOST}port80>[agent2]", said)
        said = run(stub, boxed, VARIABLE)
        check("…with the variables", said.startswith("E2E_NET=lent-"), said)
        said = run(stub, boxed, f"./claim {boxed} {HOST}")
        check("…where no program can be its forwarder either", said == REFUSED, said)
        check("…which stays the one", word(stub, boxed) == ROUTED, stub.said.get(boxed))

    # -- the end -----------------------------------------------------------------------------------
    configs = sandboxplan.reach_config_dir(APP_ID)
    running = processes_of(configs)
    check("the launches' own processes were found", len(running) >= 3 * (len(ptys) - 1), running)
    for each in ptys:
        stub.ptys.request({"t": "close", "pty": each, "mode": "kill"})
    wait(lambda: not processes_of(configs) and not os.listdir(configs))
    check("the sessions closed, no process of a launch is left", processes_of(configs) == [], processes_of(configs))
    check("…and no config", os.listdir(configs) == [], os.listdir(configs))
    stub.link.close()


try:
    main()
except Exception:
    traceback.print_exc()
    FAILED += 1
print(f"{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED else 0)
