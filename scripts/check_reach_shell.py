#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check for a panel shell in its session's client network
(client-network-terminals spec, sections 3.2 to 3.5).

A real service, a real keeper, a real launch and a real join
(`collins/reachrun.py --join`: the holder's namespaces by descriptor, nsenter,
unshare) around a stand-in `claude`, and a client written here (`Stub`) that
offers a subnet and answers each `reach.open` with bytes of its own, as in
`check_reach_launch.py`. Nothing in CI makes a namespace, so what is held here
is held nowhere else: that the shell *is* in the session's network, that a
launch's end is its end, and that a join which fails starts no shell. The
addresses are TEST-NET-1 (192.0.2.0/24, RFC 5737), where nothing answers.

- a shell asked for with the network before it can be is refused, and nothing
  of it is made: in a session nobody lends anything, in a plain one, in none;
- a joined shell is in the session's network namespace and not the service's, as
  the user, and its shell is the pty's own child; a connect from it reads the
  stub's bytes, and one from an ordinary shell beside it does not;
- `collins-client true` in it runs on the client, for its session;
- the routes withdrawn, its connect is not asked for;
- the service stopped and started under it, it is `joined` still and connects;
- the agent restarted, it is `ended` within 2 s of the holder's end: no route at
  all, and alive. Asked for again and again from the restart on, a shell is
  refused or is in a namespace of the session's, old or new, and never in the
  service's;
- the agent killed, its shells are alive, `ended` and listed; the session
  resumed, they are its new agent's and `collins-client` in one of them runs on
  the client again, `ended` still and in no new namespace; a new one joins it;
- a join that names the holder with another start time says so, starts nothing
  and leaves with 69 on Enter;
- the session closed by a client, nothing of it is left, its shells included.

Exits 77 (a skip) with the reason when `check_reach_probe.py` does, on a
machine that cannot make the namespace: CI's container is one. That probe's
other failures fail this check too.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_reach_shell.py
"""

import atexit
import contextlib
import json
import os
import re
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
E2E = tempfile.mkdtemp(prefix="reach-shell-", dir=STAGE)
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

READY, PLAIN = (f"{E2E}/dev/{name}" for name in ("ready", "plain"))
for path in (os.environ["COLLINS_PROJECTS_DIR"], f"{E2E}/chats", f"{E2E}/bin", READY, PLAIN):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    json.dump({"projects": {path: {"hasTrustDialogAccepted": True} for path in (READY, PLAIN)}}, fh)
os.makedirs(f"{E2E}/config/collins", exist_ok=True)
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    settings = {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none"}
    settings["reach_session_env"] = ["E2E_NET=lent-{port}"]
    json.dump({"settings": settings}, fh)

# The stand-in: the CLI's box, a transcript so the session gets its id, and a
# prompt that is run as a shell command, as an agent's tool would run it. Two
# Ctrl+C at the box end it, as they end the CLI.
_SHIM = r"""#!/usr/bin/env python3
import json, os, subprocess, sys, termios, time, tty, uuid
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
            quiet = subprocess.DEVNULL
            done = subprocess.run(["sh", "-c", text], stdin=quiet, capture_output=True, text=True)
            said = done.stdout + done.stderr + "[agent %d]" % done.returncode
            sys.stdout.write(said.replace("\n", "\r\n") + "\r\n")
            text = ""
        elif 0x20 <= b < 0x7F:
            text += chr(b)
    draw()
"""
# What a shell runs: connect, say something, print what came back or why not.
_REACH = r"""#!/usr/bin/env python3
import errno, socket, sys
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
    print("read <%s>" % said.decode())
except OSError as err:
    print("no connection", errno.errorcode.get(err.errno, type(err).__name__))
    sys.exit(3)
"""
for name, text in (("claude", _SHIM), ("reach-to", _REACH)):
    with open(f"{E2E}/bin/{name}", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(f"{E2E}/bin/{name}", 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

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

from collins import apilink, proctree, providers, reachrun, sandboxplan  # noqa: E402
from collins.api import protocol  # noqa: E402
from collins.api import server as api_server  # noqa: E402
from collins.api.client import SocketLink  # noqa: E402
from collins.service import reach  # noqa: E402

SUBNET, HOST = "192.0.2.0/24", "192.0.2.7"
GRID = {"cols": 200, "rows": 50}


class Stub:
    """A client that lends what it is told to and serves it by hand, on the
    link's own thread, where a stream's messages arrive."""

    def __init__(self) -> None:
        self.opened: list[tuple] = []  # (kind, address or argv, pty)
        self.said: dict[int, dict] = {}  # agent pty: its last `reach` event
        self.told: dict[int, list] = {}  # pty: its `reach` as attached and as its events say, as it moves
        self.streams: dict[int, dict] = {}
        self.link = SocketLink(api_server.socket_path(APP_ID), app_id=APP_ID, device="the stub")
        self.link.on_reach_event = self._event
        self.link.on_reach_frame = self._frame
        self.link.connect()
        apilink.set_current(self.link)
        self.ptys = self.link.pty_client(lambda *_a: None, self._on_event)
        if not self.link.open_reach():
            raise RuntimeError("the reach channel did not open")

    def ask(self, request: str, **fields) -> dict:
        return self.ptys.request({"t": request, **fields})

    def attach(self, pty: int) -> str | None:
        """Attach, and what that says of *pty*'s place in a client's network."""
        self._heard(pty, reach := self.ask("attach", pty=pty, **GRID).get("reach"))
        return reach

    def _heard(self, pty: int, reach: str | None) -> None:
        told = self.told.setdefault(pty, [])
        if told[-1:] != [reach]:
            told.append(reach)

    def _on_event(self, event: dict) -> None:
        if event.get("t") == "reach":
            self.said[event["pty"]] = event
        elif event.get("t") == "pty":
            self._heard(event["pty"], event.get("reach"))

    def offer(self, pty: int, routes: list[str]) -> None:
        self.link.send_event(
            {"t": "reach.offer", "pty": pty, "net": bool(routes), "routes": routes, "exec": bool(routes)}
        )

    def lent(self, pty: int) -> bool:
        said = self.said.get(pty) or {}
        return (said.get("ready"), said.get("routes")) == (True, [SUBNET])

    def lend(self, pty: int) -> bool:
        self.offer(pty, [SUBNET])
        return wait(lambda: self.lent(pty))

    def _event(self, message: dict) -> None:
        kind, number = message["t"], message["stream"]
        if kind == "reach.open":
            what = (message.get("host"), message.get("port")) if message["kind"] == "tcp" else message["argv"]
            self.opened.append((message["kind"], what, message["pty"]))
            self.streams[number] = message
            self.link.send_reach_event({"t": "reach.result", "stream": number, "ok": True})
            if message["kind"] == "exec":
                self.link.send_reach_event(
                    {"t": "reach.close", "stream": number, "reason": "exit", "code": 0}
                )
        elif kind == "reach.close":
            self.streams.pop(number, None)

    def _frame(self, number: int, flags: int, _data: bytes) -> None:
        if flags & protocol.FLAG_REACH_EOF and number in self.streams:
            said = f"the client at {self.streams[number]['host']}".encode()
            self.link.send_reach_frame(number, 0, 0, said)
            self.link.send_reach_frame(number, protocol.FLAG_REACH_EOF, len(said), b"")
            self.link.send_reach_event({"t": "reach.close", "stream": number, "reason": "eof"})


def wait(predicate, seconds: float = 15.0) -> bool:
    return e2e_service.wait_until(predicate, timeout_s=seconds)


def text_of(stub: Stub, pty: int) -> str:
    return stub.ask("pty.capture", pty=pty)["text"]


def at_the_box(stub: Stub, pty: int) -> bool:
    return text_of(stub, pty).rstrip().endswith("❯")


def start(stub: Stub, cwd: str, **how) -> tuple[int, str]:
    """An agent with a tab on it: its pty and its handle."""
    reply = stub.ask("spawn", kind="agent", cwd=cwd, **GRID, **how)
    pty = reply["pty"]
    stub.attach(pty)
    wait(lambda: at_the_box(stub, pty))
    return pty, reply["handle"]


def agent_says(stub: Stub, pty: int, command: str) -> str:
    """What *command*, run by the session's agent, printed."""
    before = text_of(stub, pty).count("[agent ")
    stub.ptys.send_input(pty, command.encode() + b"\r")
    wait(lambda: text_of(stub, pty).count("[agent ") > before and at_the_box(stub, pty))
    return text_of(stub, pty).rpartition("❯ " + command)[2].partition("[agent ")[0].strip()


MADE: list[int] = []  # the shells `refusal` was not given a refusal for


def refusal(stub: Stub, **fields) -> tuple[str, dict]:
    """Why a shell in its session's network was refused, ("", {}) for one that was not."""
    try:
        reply = stub.ask("spawn", kind="shell", cwd=READY, reach=True, **GRID, **fields)
    except protocol.RequestRefused as refused:
        return refused.msgid if refused.error == protocol.ERROR_REFUSED else refused.error, refused.details
    MADE.append(reply["pty"])
    return "", {}


def shell(stub: Stub, handle: str, **fields) -> tuple[int, tuple]:
    """A panel shell with a page on it: its pty, and what the replies to its
    spawn and its attach say of its network."""
    reply = stub.ask("spawn", kind="shell", cwd=READY, handle=handle, **GRID, **fields)
    return reply["pty"], (reply.get("reach"), stub.attach(reply["pty"]))


NUMBER = iter(range(1, 1000))


def shell_says(stub: Stub, pty: int, command: str, seconds: float = 15.0) -> str:
    """What *command*, typed into a shell, printed, and its status."""
    number = next(NUMBER)
    stub.ptys.send_input(pty, f'{command}; echo "<{number}:$?>"\r'.encode())
    done = re.compile(rf"^(.*)<{number}:(\d+)>$", re.M)
    wait(lambda: done.search(text_of(stub, pty)), seconds)
    said = text_of(stub, pty).rpartition(f'echo "<{number}:$?>"')[2]
    said, mark, rest = said.partition(f"<{number}:")
    return " ".join(f"{said} <{rest.partition('>')[0]}>".split()) if mark else said


def listed(stub: Stub, **by) -> dict[int, str | None]:
    return {entry["pty"]: entry.get("reach") for entry in stub.ask("panel.list", **by)["shells"]}


def netns(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/ns/net")
    except OSError:
        return ""


def files_of(pid: int) -> set[str]:
    """What the process has open."""
    found = set()
    for fd in os.listdir(f"/proc/{pid}/fd"):
        with contextlib.suppress(OSError):  # closed since it was listed
            found.add(os.readlink(f"/proc/{pid}/fd/{fd}"))
    return found


def child_of(stub: Stub, pty: int) -> int:
    return stub.ask("pty.info", pty=pty)["child_pid"]


def shell_in(stub: Stub, pty: int) -> str | None:
    """The network namespace the pty's shell is in, or None while its child is
    a launcher still: it joins first and is the shell after."""
    pid = child_of(stub, pty)
    argv = proctree.process_argv(pid) or [""]
    return netns(pid) if os.path.basename(argv[0]).lstrip("-") == "bash" else None


def session_of(stub: Stub, pty: int) -> str:
    return stub.link.call({"t": "debug.session.get", "pty": pty, "name": "session_id"})["value"] or ""


def handle_of(stub: Stub, pty: int) -> str:
    """The handle of its session, which each service names anew."""
    return stub.link.call({"t": "debug.session.get", "pty": pty, "name": "handle"})["value"]


def config_of(stub: Stub, pty: int) -> str:
    return stub.link.call({"t": "debug.session.get", "pty": pty, "name": "options.reach_config"})["value"]


def holder_of(pty: int) -> tuple[int, int] | None:
    """The holder of the session's namespace, as the service has it."""
    held = e2e_service.core_call("_reach_holder_alive", pty)
    return tuple(held) if held else None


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


OURS = netns(os.getpid())
CONNECT = f"reach-to {HOST} 80 5"
READ = f"read <the client at {HOST}> <0>"
UNREACHABLE = "no connection ENETUNREACH <3>"
NOT_READY, NOT_LENT = reach.REACH_SHELL_NOT_READY_MSGID, reach.REACH_SHELL_NOT_LENT_MSGID


def child_of_agent(stub: Stub, agent: int) -> int:
    """A process of the session's own, in its namespace."""
    return int(agent_says(stub, agent, "echo $PPID"))


def join_by_hand(stub: Stub, agent: int) -> None:
    """The launcher itself, told of a holder that started at another moment:
    the number is a live process's, and it is not the one that was meant."""
    pid, began = holder_of(agent)
    ran = f"{E2E}/ran"
    argv = providers.reach_join_argv(config_of(stub, agent), pid, began + 1, ["touch", ran])
    child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    said = child.stdout.readline() + child.stdout.readline()
    why = reachrun.JOIN_LINE.format(why=reachrun.JOIN_ENDED)
    check(
        "a join with another start time says there is no shell",
        said.decode() == f"{why}\n{reachrun.JOIN_KEY}\n",
        said,
    )
    time.sleep(0.3)
    check("…and stays for as long as it is not read", child.poll() is None, child.returncode)
    out, _err = child.communicate(b"\n", timeout=10)
    check(
        "…and starts none",
        (child.returncode, out, os.path.exists(ran)) == (reachrun.JOIN_FAILED, b"", False),
        (child.returncode, out),
    )
    argv = providers.reach_join_argv(config_of(stub, agent), pid, began, ["readlink", "/proc/self/ns/net"])
    done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
    check(
        "…the same line with the right one joins",
        done.stdout.strip() == netns(child_of_agent(stub, agent)),
        done,
    )


def main() -> None:
    service = e2e_service.start_service()
    stub = Stub()
    status = {}

    def probed() -> bool:
        status.update(stub.link.call({"t": "service.status"}))
        return bool(status.get("reach"))

    wait(probed)
    check(
        "the service says a session can be launched so",
        status.get("reach") == "available",
        status.get("reach"),
    )
    check(
        "…and that a shell can be started so",
        protocol.CAP_REACH_SHELL in stub.link.families,
        stub.link.families,
    )

    # -- refused -------------------------------------------------------------------------
    agent, handle = start(stub, READY, reach=True)
    wait(lambda: (stub.said.get(agent) or {}).get("ready"))
    ordinary, handle_2 = start(stub, PLAIN)
    ptys = stub.link.call({"t": "service.status"})["ptys"]
    check(
        "with nobody lending the session a network, none is started",
        refusal(stub, handle=handle) == (NOT_LENT, {}),
        stub.said,
    )
    stub.offer(ordinary, [SUBNET])
    check(
        "nor in a session that is on none", refusal(stub, handle=handle_2) == (NOT_READY, {"reason": "off"})
    )
    check("nor in no session", refusal(stub)[0] == reach.REACH_SHELL_SESSION_MSGID)
    check(
        "…and nothing was made", (MADE, stub.link.call({"t": "service.status"})["ptys"]) == ([], ptys), MADE
    )

    # -- joined --------------------------------------------------------------------------
    stub.lend(agent)
    joined, attached = shell(stub, handle, reach=True)
    plain, plainly = shell(stub, handle)
    check("a shell starts in the session's network, and says so", attached == ("joined", "joined"), attached)
    check("…an ordinary one beside it says nothing", plainly == (None, None), plainly)
    check(
        "…to who looks for them either",
        listed(stub, pty=agent) == {joined: "joined", plain: None},
        listed(stub, pty=agent),
    )
    inside = agent_says(stub, agent, "readlink /proc/self/ns/net")
    said = shell_says(stub, joined, "readlink /proc/self/ns/net; id -u")
    check(
        "it is in the session's namespace, as its user",
        said == f"{inside} {os.getuid()} <0>" and inside != OURS,
        (said, inside),
    )
    said = shell_says(stub, plain, "readlink /proc/self/ns/net")
    check("…and the ordinary one in this machine's", said == f"{OURS} <0>", said)
    pid = child_of(stub, joined)
    said = shell_says(stub, joined, "echo $$")
    check("the shell is the pty's own child", said == f"{pid} <0>", (said, pid))
    # (Its prompt's own hooks open a pipe each for a moment, after the command's
    # last line. What it was started with stays.)
    wait(lambda: len(files_of(pid)) == 1)
    has = files_of(pid)
    check("…which has its terminal and nothing else open", len(has) == 1 and "/pts/" in str(has), has)
    check(
        "…at its prompt, and where it was asked for",
        not stub.ask("pty.info", pty=joined)["running_command"]
        and stub.ask("pty.info", pty=joined)["process_cwd"] == READY,
        stub.ask("pty.info", pty=joined),
    )
    said = shell_says(stub, joined, CONNECT)
    check("a program of it reads the client's bytes", said == READ, said)
    check(
        "…the client asked for that address, for the session",
        stub.opened == [("tcp", (HOST, 80), agent)],
        stub.opened,
    )
    stub.opened.clear()
    said = shell_says(stub, plain, f"reach-to {HOST} 80 1")
    check(
        "a program of the ordinary one does not",
        said.startswith("no connection") and stub.opened == [],
        (said, stub.opened),
    )
    said = shell_says(stub, joined, "echo ${E2E_NET%%-*}")
    check("it has the variables of a client's network", said == "lent <0>", said)
    commands = protocol.CAP_REACH_EXEC in stub.link.families
    if commands:
        said = shell_says(stub, joined, "collins-client true")
        check(
            "a command asked for in it runs on the client",
            (said, stub.opened) == ("<0>", [("exec", ["true"], agent)]),
            (said, stub.opened),
        )
    else:
        print("SKIP  a command from inside: this kernel cannot pin who asks (Linux 6.5)", flush=True)

    # -- withdrawn ------------------------------------------------------------------------
    stub.opened.clear()
    stub.offer(agent, [])
    wait(lambda: not stub.lent(agent))
    said = shell_says(stub, joined, f"reach-to {HOST} 80 1")
    check(
        "taken back, its connect is not asked for",
        said.startswith("no connection") and stub.opened == [],
        (said, stub.opened),
    )
    check(
        "…and it is in the session's network still",
        listed(stub, pty=agent)[joined] == "joined",
        listed(stub, pty=agent),
    )

    # -- the service restarted under it ----------------------------------------------------
    held = holder_of(agent)
    stub.link.close()
    e2e_service.stop_service(service)
    e2e_service.start_service()
    stub = Stub()
    stub.attach(agent)
    handle = handle_of(stub, agent)
    attached = stub.attach(joined)
    check("the next service has it back, joined", attached == "joined", attached)
    check(
        "…and lists it so",
        listed(stub, pty=agent) == {joined: "joined", plain: None},
        listed(stub, pty=agent),
    )
    stub.lend(agent)
    said = shell_says(stub, joined, CONNECT)
    check("…and it connects again", said == READ, said)
    check("…over the holder that was there, known again", holder_of(agent) == held, (held, holder_of(agent)))
    second, _attached = shell(stub, handle, reach=True)
    said = shell_says(stub, second, "readlink /proc/self/ns/net")
    check("…which another shell joins", said == f"{inside} <0>", said)

    # -- the start time --------------------------------------------------------------------
    join_by_hand(stub, agent)

    # -- the agent restarted ----------------------------------------------------------------
    answers: list[str] = []
    ended_after = -1.0
    gone_at = 0.0
    MADE.clear()

    def look() -> bool:
        """Ask for a shell, over and over from the restart on, until one joins
        the next launch: for another if one says it could not join, or was
        quick enough to join the launch that is on its way out."""
        nonlocal gone_at, ended_after
        if not gone_at and proctree.process_start_time(held[0]) != held[1]:
            gone_at = time.monotonic()
        if gone_at and ended_after < 0 and all(stub.told[pty][-1:] == ["ended"] for pty in (joined, second)):
            ended_after = time.monotonic() - gone_at
        last = shell_in(stub, MADE[-1]) if MADE else inside
        if last == inside or "No shell was started" in text_of(stub, MADE[-1]):
            answers.append(refusal(stub, handle=handle)[0])
        return ended_after >= 0 and last not in (None, inside)

    stub.link.call({"t": "reach.restart", "pty": agent, "ready": True})
    wait(look, 20)
    check(
        "the agent restarted, its shells are ended",
        (stub.told[joined], stub.told[second]) == (["joined", "ended"],) * 2,
        (stub.told[joined], stub.told[second]),
    )
    check("…within 2 s of their network's end", 0 <= ended_after < 2, ended_after)
    check("a shell asked for meanwhile is refused", NOT_READY in answers, answers)
    where = [shell_in(stub, pty) for pty in MADE]
    check("…until one joins the next launch", where[-1:] and where[-1] not in (None, inside, OURS), where)
    check("…and none is started in this machine's own", OURS not in where, where)
    said = shell_says(stub, joined, CONNECT)
    check("an ended shell has no network at all", said == UNREACHABLE, said)
    said = shell_says(stub, joined, "echo still $$")
    check("…and is the shell it was", said == f"still {pid} <0>", said)
    got = listed(stub, pty=agent)
    check("…listed as what it is, with the ordinary one", (got[joined], got[plain]) == ("ended", None), got)
    third = MADE[-1]
    for pty in MADE[:-1]:
        stub.ask("close", pty=pty, mode="kill")

    # -- the agent killed, and the session resumed --------------------------------------------
    sid = session_of(stub, agent)
    check("the session has its id", bool(sid), sid)
    stub.attach(third)
    os.kill(child_of(stub, agent), signal.SIGKILL)
    want = {joined: "ended", second: "ended", third: "ended", plain: None}
    wait(lambda: listed(stub, session=sid) == want)
    check(
        "the agent killed, its shells are there, ended",
        listed(stub, session=sid) == want,
        listed(stub, session=sid),
    )
    said = shell_says(stub, third, CONNECT)
    check("…and alive", said == UNREACHABLE, said)
    again, handle = start(stub, READY, session=sid, reach=True)
    stub.lend(again)
    check(
        "the session resumed, they are its new agent's",
        listed(stub, pty=again) == want,
        listed(stub, pty=again),
    )
    now = agent_says(stub, again, "readlink /proc/self/ns/net")
    said = shell_says(stub, joined, "readlink /proc/self/ns/net")
    check("…and in no new namespace", said == f"{inside} <0>" and now not in (inside, OURS), (said, now))
    if commands:
        stub.opened.clear()
        said = shell_says(stub, joined, "collins-client true")
        check(
            "…with a command in one run on the client, for the new agent",
            (said, stub.opened) == ("<0>", [("exec", ["true"], again)]),
            (said, stub.opened),
        )
    fourth, _attached = shell(stub, handle, reach=True)
    said = shell_says(stub, fourth, "readlink /proc/self/ns/net")
    check("a new one is in the new namespace", said == f"{now} <0>", said)

    # -- the end -------------------------------------------------------------------------------
    configs = sandboxplan.reach_config_dir(APP_ID)
    pids = [child_of(stub, pty) for pty in (joined, second, third, plain, fourth)]
    stub.ask("close", pty=again, mode="kill")
    wait(lambda: listed(stub, session=sid) == {} and not processes_of(configs) and not os.listdir(configs))
    check(
        "the session closed, its shells are gone with it",
        listed(stub, session=sid) == {},
        listed(stub, session=sid),
    )
    wait(lambda: not any(os.path.exists(f"/proc/{pid}") for pid in pids))
    check("…every process of them", not any(os.path.exists(f"/proc/{pid}") for pid in pids), pids)
    check(
        "…and nothing of a launch",
        (processes_of(configs), os.listdir(configs)) == ([], []),
        processes_of(configs),
    )
    stub.link.close()


try:
    main()
except Exception:
    traceback.print_exc()
    FAILED += 1
print(f"{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED else 0)
