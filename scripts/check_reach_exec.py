#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check for commands on a client: `collins-client` in a real
session's shells, run by this check's own window.

The window is made what a window over ssh is (`e2e_service.drop_local`), a
session of a stand-in `claude` is started, and its Commands is switched on
through `app.reach_client`, as the chip does (`check_reach_chip.py` is the
chip's own check). Then, on the service's side:

- `collins-client` typed into a panel shell, and run by the agent itself:
  the three streams and the exit status;
- the switch off (the refusal, and a running `sleep` ended with no process
  left), and the service's own `reach_exec` off under another;
- whose shell it is: a fork of the running session, a shell in each tab,
  Commands on for one of the two at a time; and a shell that belongs to
  nobody;
- a sandboxed session: the helper inside the box, and again in the same box
  after the service was restarted under it. Printed as skipped, and the
  check still passes, where no box can be built or no keeper runs;
- **with no tab** (client-reach spec D29, D30): a command a session started
  runs on, and to its end, while the window shows another session, its row
  marked; *Stop Client Access* on the row ends one that is running; a session
  the agent starts with `start_session` runs commands here with no tab ever
  opened on it, keeps that when it is taken back from the one that started it
  (the window says how many still have access) and loses it on its own row, and
  is refused when that one was lent nothing.
  Archiving their project stops both. One started in an archived project
  has no row, and keeps what it inherited only
  while the archive is shown; one whose CLI left its shell to another client
  has none either, and is lent nothing a while later;
- last, the window's quit with a command running: `ReachClient.shutdown`,
  then the connection stopped, as `App.do_shutdown` has them.

Beside them, the guard (`reachguard`, for a window that dies): none before
Commands is ticked, one from the first command on, none after the quit. **No
step here kills a window**: this check *is* the window (`App()` runs in its own
process, and its service dies with it), a second `collins` on the same app id
only activates the first, and one on another has another service. The kills
are tests/test_reach_guard.py's, on the real client and the real guard.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_reach_exec.py

Staged under ~/.cache rather than /tmp, as every check with a real box is:
/tmp is shared into it.
"""

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback

STAGE = os.path.join(os.path.expanduser("~"), ".cache", "collins-e2e")
os.makedirs(STAGE, exist_ok=True)
E2E = tempfile.mkdtemp(prefix="reach-", dir=STAGE)
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())
HOME = f"{E2E}/home"


def mounts_under(tree: str) -> list[str]:
    found = []
    with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            fields = line.split(" ")
            if len(fields) > 4:
                point = fields[4].replace("\\040", " ")
                if point == tree or point.startswith(tree + "/"):
                    found.append(point)
    return sorted(found, key=len, reverse=True)


def clear_tree() -> None:
    """Remove the scratch tree, never through a mount."""
    for point in mounts_under(E2E):
        subprocess.run(["fusermount3", "-u", "-z", point], check=False, capture_output=True)
    if mounts_under(E2E):
        print(f"not removing {E2E}: still mounted", file=sys.stderr)
        return
    shutil.rmtree(E2E, ignore_errors=True)


atexit.register(clear_tree)

os.environ["HOME"] = HOME
os.environ["SHELL"] = "/bin/bash"
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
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
for var in ("COLLINS_KEEPER", "COLLINS_BWRAP", "TMPDIR"):
    os.environ.pop(var, None)
for var in list(os.environ):
    if var.startswith("CLAUDE_"):
        del os.environ[var]

PLAIN = f"{E2E}/dev/plain"
BOXED = f"{E2E}/dev/boxed"
for path in (os.environ["COLLINS_PROJECTS_DIR"], f"{E2E}/chats", f"{E2E}/bin", PLAIN, BOXED):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
os.makedirs(f"{E2E}/config/collins", exist_ok=True)
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    settings = {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none"}
    json.dump({"settings": settings, "project_sandbox": {"boxed": True}}, fh)

# The stand-in: the CLI's box, a transcript so the row resolves, and a
# prompt that is run as a shell command, as an agent's tool would run it:
# with no terminal of its own, in the agent's process tree.
_SHIM = r"""#!/usr/bin/env python3
import json, os, subprocess, sys, time, tty, uuid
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
sid = str(uuid.uuid4())
if "--session-id" in sys.argv:  # a new session's, and a fork's
    sid = sys.argv[sys.argv.index("--session-id") + 1]
now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
with open(os.path.join(folder, sid + ".jsonl"), "w") as fh:
    fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                         "message": {"role": "user", "content": "run things"}}) + "\n")
tty.setraw(0)
text = ""
def draw():
    sys.stdout.write("\r\x1b[K❯ " + text)
    sys.stdout.flush()
draw()
while True:
    chunk = os.read(0, 4096)
    if not chunk:
        break
    for b in chunk:
        if b == 0x0D:
            sys.stdout.write("\r\n")
            sys.stdout.flush()
            done = subprocess.run(["sh", "-c", text], stdin=subprocess.DEVNULL, capture_output=True, text=True)
            said = done.stdout + done.stderr + "[agent %d]" % done.returncode
            sys.stdout.write(said.replace("\n", "\r\n") + "\r\n")
            text = ""
        elif 0x20 <= b < 0x7F:
            text = (text + chr(b)).replace("[200~", "").replace("[201~", "")  # a paste's marks
    draw()
"""
SHIM = f"{E2E}/bin/claude"
with open(SHIM, "w", encoding="utf-8") as fh:
    fh.write(_SHIM)
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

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

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
from gi.repository import GLib  # noqa: E402

from collins import i18n, mcptools, reachclient, reachexec, reachstatus, sandboxstatus, trust  # noqa: E402
from collins.api import server as api_server  # noqa: E402
from collins.api.client import SocketLink  # noqa: E402
from collins.app import App  # noqa: E402
from collins.connection import CONNECTED  # noqa: E402
from collins.state import AppState  # noqa: E402
from collins.window import MainWindow  # noqa: E402

i18n.init(AppState().get_setting("language"))
trust.trust_dir(PLAIN)
trust.trust_dir(BOXED)
STUBS = {"pins_callers": True}  # commands allowed on any kernel
service = e2e_service.start_service(stubs=STUBS)
# Several sessions' shells are typed into side by side; the switch that puts a
# tab away is held where it is the subject (`tabless`).
MainWindow.SINGLE_SESSION_TAB = False
app = App()

NOT_A_SESSION = f"collins-client: {reachexec.NOT_A_SESSION}"
DISABLED = f"collins-client: {reachexec.DISABLED}"
CUT_OFF = f"collins-client: {reachexec.CUT_OFF}"

_marks = iter(range(1, 1000))
_naps = iter(range(1, 1000))


def packed(text: str) -> str:
    """*text* without its white space: a terminal wraps where it likes."""
    return "".join(text.split())


def commands_on(tab) -> bool | None:
    """What the last `reach` event for *tab*'s pty said, as its chip keeps it."""
    return (tab._reach_chip._event or {}).get("exec")


def offer(tab, on: bool) -> None:
    app.reach_client.set_session(tab.pty_id, tab.session_id, exec_=on)


def wait(predicate, seconds: float = 15.0):
    """Wait, in a `yield from`, for *predicate*; its last word."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        yield 50
    return bool(predicate())


class Typed:
    """A command typed into a shell, and what the service's screen of it has
    shown since: *capture* is that shell's `pty.capture`."""

    def __init__(self, type_line, capture, command: str) -> None:
        self.mark = f"m{next(_marks)}"
        self.capture = capture
        type_line(f'echo "[{self.mark}]"; {command}; echo "[{self.mark}:$?]"')

    def said(self) -> str:
        """What the command printed, white space gone, its status last."""
        text = packed(self.capture())
        return text.rpartition(f"[{self.mark}]")[2] if f"[{self.mark}]" in text else ""

    def status(self) -> int | None:
        found = self.said().rpartition(f"[{self.mark}:")[2].partition("]")[0]
        return int(found) if found.isdigit() else None

    def over(self) -> bool:
        return self.status() is not None

    def output(self) -> str:
        return self.said().rpartition(f"[{self.mark}:")[0]


def in_shell(shell, command: str) -> Typed:
    return Typed(shell.run_command, shell.capture_contents, command)


def nap() -> tuple[str, str]:
    """A `sleep` of a minute nothing else on the machine runs: the command,
    and its argument to find it by."""
    seconds = f"60.{os.getpid()}{next(_naps):03}"
    return f"collins-client sleep {seconds}", seconds


def sleeping(seconds: str) -> list[int]:
    """The live processes running that `sleep` (a zombie nobody reaps, as in
    a container without an init, has ended)."""
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as fh:
                argv = fh.read().split(b"\0")[:-1]
            with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as fh:
                state = fh.read().rpartition(")")[2].split()[0]
        except (OSError, IndexError):
            continue
        if argv == [b"sleep", seconds.encode()] and state != "Z":
            found.append(int(name))
    return found


def process(pid: int) -> tuple[str, int] | None:
    """*pid*'s state and its parent; None when there is no such process."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
            state, parent = fh.read().rpartition(")")[2].split()[:2]
    except OSError:
        return None
    return state, int(parent)


def in_agent(tab, command: str):
    """*command* run by the session's agent, in a `yield from`: what it
    printed and its status, white space gone."""
    return (yield from in_agent_of(tab._client, tab.pty_id, command))


def in_agent_of(client, pty: int, command: str):
    """The same of any session, one with no tab included."""

    def shown() -> str:
        return packed(client.request({"t": "pty.capture", "pty": pty})["text"])

    before = shown().count("[agent")
    client.send_input(pty, command.encode() + b"\r")
    yield from wait(lambda: shown().count("[agent") > before)
    return shown().rpartition("❯")[0].rpartition("❯")[2]


def tabs_of(win) -> list:
    return [win.tab_view.get_nth_page(i).get_child() for i in range(win.tab_view.get_n_pages())]


def ready(tab) -> bool:
    return bool(tab.pty_id and tab.takes_prompt())


def steps():
    global service
    yield from wait(lambda: app.get_active_window() and sandboxstatus.probe_reason() is not None)
    win = app.get_active_window()
    e2e_service.drop_local(app._service_link)
    path = mcptools.reach_socket_path(os.environ["COLLINS_APP_ID"])
    check(f"the socket is there ({len(path.encode())} bytes)", os.path.exists(path), path)

    origin = win.start_background_session(PLAIN)
    origin.feed_child_text("\x7f")  # used, or it is given no transcript
    yield from wait(lambda: ready(origin) and origin.session_id)
    check("a session started", ready(origin) and bool(origin.session_id))
    shell = origin.open_panel_shell()
    run = in_shell(shell, "command -v collins-client")
    yield from wait(run.over)
    bin_dir = mcptools.reach_bin_dir(os.environ["COLLINS_APP_ID"])
    check("collins-client is on a panel shell's PATH", run.output() == f"{bin_dir}/collins-client", run.said())
    run = in_shell(shell, "collins-client true")
    yield from wait(run.over)
    check("before anything was allowed it is refused", run.status() == 255, run.said())
    check("…saying what would allow it", run.output() == packed(DISABLED), run.said())

    check("no guard runs yet", app.reach_client._guard_held is None, app.reach_client._guard_held)

    # -- the switch on ---------------------------------------------------------------
    offer(origin, True)
    yield from wait(lambda: commands_on(origin))
    check("the session is told commands are on", commands_on(origin) is True, origin._reach_chip._event)
    run = in_shell(shell, "printf hello | collins-client sh -c 'cat; exit 4'")
    yield from wait(run.over)
    check("standard input goes over and comes back", run.output() == "hello", run.said())
    check("…and the status is the command's", run.status() == 4, run.said())
    run = in_shell(shell, "collins-client sh -c 'echo out; echo err >&2'")
    yield from wait(run.over)
    both = run.output() in ("outerr", "errout") and run.status() == 0
    check("both output streams come back", both, run.said())
    run = in_shell(shell, "collins-client sh -c 'echo out; echo err >&2' 2>/dev/null")
    yield from wait(run.over)
    check("…each on its own", run.output() == "out", run.said())
    text = yield from in_agent(origin, "collins-client sh -c 'echo from-here; exit 4'")
    check("the agent runs one itself", text.endswith("from-here[agent4]"), text)

    # -- the switch off, and the service's own ------------------------------------------
    line, seconds = nap()
    run = in_shell(shell, line)
    yield from wait(lambda: sleeping(seconds))
    check("a command is running here", len(sleeping(seconds)) == 1, sleeping(seconds))
    guard = app.reach_client._guard_held
    guard_pid = guard.pid if guard is not None else 0
    check("…a guard beside it, this window's child", (process(guard_pid) or ("", 0))[1] == os.getpid(), guard_pid)
    with open(f"/proc/{guard_pid}/cmdline", "rb") as fh:
        argv = [os.fsdecode(arg) for arg in fh.read().split(b"\0")[:-1]]
    module = os.path.join(os.path.dirname(reachclient.__file__), "reachguard.py")
    check("…run by its path, isolated", argv == [sys.executable, "-I", module], argv)
    offer(origin, False)
    yield from wait(run.over)
    check("switched off, it ends", run.status() == 255, run.said())
    check("…and says the window ended it", run.output().endswith(packed(CUT_OFF)), run.said())
    yield from wait(lambda: not sleeping(seconds), reachclient.REACH_KILL_S + 1)
    check("…with nothing of it left", sleeping(seconds) == [], sleeping(seconds))
    run = in_shell(shell, "collins-client true")
    yield from wait(run.over)
    check("the next is refused", (run.status(), run.output()) == (255, packed(DISABLED)), run.said())

    offer(origin, True)
    yield from wait(lambda: commands_on(origin))
    line, seconds = nap()
    run = in_shell(shell, line)
    yield from wait(lambda: sleeping(seconds))
    check("another is running", len(sleeping(seconds)) == 1, sleeping(seconds))
    app.state.set_setting("reach_exec", False)
    yield from wait(run.over)
    ended = (run.status(), run.output().endswith(packed(CUT_OFF)))
    check("the service's switch ends it the same way", ended == (255, True), run.said())
    yield from wait(lambda: not sleeping(seconds), reachclient.REACH_KILL_S + 1)
    check("…with nothing of it left", sleeping(seconds) == [], sleeping(seconds))
    app.state.set_setting("reach_exec", True)
    yield from wait(lambda: commands_on(origin))

    # -- whose shell it is ----------------------------------------------------------------
    before = tabs_of(win)
    win.open_session(win.store.get_session(origin.session_id), fork=True)
    fork = next((tab for tab in tabs_of(win) if tab not in before), None)
    if fork is None:
        check("the running session was forked", False)
        app.quit()
        return
    typed = fork.probe("initial_command") or ""
    check("the running session was forked", f"--resume {origin.session_id} --fork-session --session-id" in typed, typed)
    yield from wait(lambda: ready(fork))
    fork_shell = fork.open_panel_shell()
    shells = {"origin": (origin, shell), "fork": (fork, fork_shell)}
    for lent, other in (("fork", "origin"), ("origin", "fork")):
        offer(shells[other][0], False)
        offer(shells[lent][0], True)
        yield from wait(lambda lent=lent, other=other: commands_on(shells[lent][0]) and not commands_on(shells[other][0]))
        ran = len(app.reach_client.commands(shells[other][0].pty_id))
        run = in_shell(shells[lent][1], "collins-client true")
        refused = in_shell(shells[other][1], "collins-client true")
        yield from wait(lambda run=run, refused=refused: run.over() and refused.over())
        check(f"with the {lent} alone allowed, its shell runs one", run.status() == 0, run.said())
        said_no = (refused.status(), refused.output()) == (255, packed(DISABLED))
        check(f"…and the {other}'s is refused", said_no, refused.said())
        now = len(app.reach_client.commands(shells[other][0].pty_id))
        check(f"…nothing having run here for the {other}", now == ran, (ran, now))

    mine = app._service_link.pty_client(lambda *_a: None, lambda *_a: None)
    size = {"cols": 100, "rows": 24}
    lone = mine.request({"t": "spawn", "kind": "shell", "cwd": PLAIN, **size})["pty"]
    run = Typed(
        lambda text: mine.send_input(lone, text.encode() + b"\r"),
        lambda: mine.request({"t": "pty.capture", "pty": lone})["text"],
        "collins-client true",
    )
    yield from wait(run.over)
    nobody = (run.status(), run.output()) == (255, packed(NOT_A_SESSION))
    check("a shell that is no session's is refused as one", nobody, run.said())
    mine.request({"t": "close", "pty": lone, "mode": "kill"})
    mine.close()

    # -- a box, and the same box under the next service ------------------------------------
    reason = sandboxstatus.probe_reason()
    if reason:
        print(f"SKIP  the sandboxed session: no box can be built here: {reason}", flush=True)
    else:
        boxed = win.start_background_session(BOXED)
        boxed.feed_child_text("\x7f")  # used, or it is given no transcript
        yield from wait(lambda: ready(boxed) and boxed.session_id)
        check("a sandboxed session started", ready(boxed) and boxed.sandboxed, boxed.sandboxed)
        offer(boxed, True)
        yield from wait(lambda: commands_on(boxed))
        text = yield from in_agent(boxed, "command -v collins-client && collins-client true")
        want = packed(f"{bin_dir}/collins-client[agent0]")
        check("the helper is in the box, and runs one", text.endswith(want), text)
        inside = yield from in_agent(boxed, f"ls -A {os.path.dirname(path)}; touch {bin_dir}/x 2>/dev/null || echo read-only")
        check("…the socket's directory holding it alone, the helper's read-only", inside.endswith("reach.sockread-only[agent0]"), inside)
        yield from restarted(boxed)

    # -- with no tab ------------------------------------------------------------------------
    origin = yield from tabless(win, origin)
    shell = origin.open_panel_shell()

    # -- the quit --------------------------------------------------------------------------
    offer(origin, True)
    yield from wait(lambda: commands_on(origin))
    line, seconds = nap()
    # Read by a client of its own from here: the window's connection goes.
    reader = SocketLink(api_server.socket_path(os.environ["COLLINS_APP_ID"]), device="reader")
    reader.connect()
    pty = shell._view.pty
    run = Typed(shell.run_command, lambda: reader.call({"t": "pty.capture", "pty": pty})["text"], line)
    yield from wait(lambda: sleeping(seconds) or run.over())
    check("one more is running", len(sleeping(seconds)) == 1, run.said())
    held = app.reach_client._guard_held
    check("…beside the guard there was", held is not None and held.pid == guard_pid, held)
    started = time.monotonic()
    app.reach_client.shutdown()
    took = time.monotonic() - started
    check("the quit's shutdown returns inside the kill bound", took < reachclient.REACH_KILL_S + 1, took)
    check("…with nothing of the command left", sleeping(seconds) == [], sleeping(seconds))
    check("…nor of the guard", process(guard_pid) is None, process(guard_pid))
    app._connection.stop()
    yield from wait(run.over)
    ended = (run.status(), run.output().endswith(packed(CUT_OFF)))
    check("…and the shell reads that it was ended", ended == (255, True), run.said())
    reader.shutdown()
    app.quit()


def tabless(win, tab):
    """What *tab*'s session is lent, with the window showing another; its
    next tab, at the end."""
    sid, pty = tab.session_id, tab.pty_id
    gate, seen = f"{E2E}/gate", f"{E2E}/finished"
    offer(tab, True)
    yield from wait(lambda: commands_on(tab))
    other = win.start_background_session(PLAIN)
    other.feed_child_text("\x7f")
    yield from wait(lambda: ready(other) and other.session_id)
    for one in [one for one in tabs_of(win) if one not in (tab, other)]:
        win.detach_page(win.tab_view.get_page(one))
    win.tab_view.set_selected_page(win.tab_view.get_page(tab))
    yield 200
    # In the agent, as a tool of its would: a busy terminal panel keeps its tab.
    line = f"until [ -e {gate} ]; do sleep 0.1; done; touch {seen}; echo to-the-end; exit 6"
    tab.feed_child_text(f"collins-client sh -c '{line}'\r")
    yield from wait(lambda: any(row["code"] is None for row in app.reach_client.commands(pty)))
    MainWindow.SINGLE_SESSION_TAB = True
    win.tab_view.set_selected_page(win.tab_view.get_page(other))
    yield from wait(lambda: tabs_of(win) == [other])
    check("the window shows another session", tabs_of(win) == [other], tabs_of(win))

    def marked() -> bool:  # the row of now: a refresh may have built it again
        return win.sidebar._rows[sid]._lent_mark.get_visible()

    yield from wait(marked)
    check("…the first one's row marked", marked(), win.sidebar._rows[sid].item.lent)
    yield int(reachclient.REACH_KILL_S * 1000) + 500
    running = [one["code"] for one in app.reach_client.commands(pty)][-1] is None
    check("…its command running on", running and not os.path.exists(seen), app.reach_client.commands(pty))
    with open(gate, "w", encoding="utf-8"):
        pass
    client = app._service_link.pty_client(lambda *_a: None, lambda *_a: None)

    def shown(of: int) -> str:
        return packed(client.request({"t": "pty.capture", "pty": of})["text"])

    yield from wait(lambda: "to-the-end[agent6]" in shown(pty))
    check("…to its end, its output and status the session's", "to-the-end[agent6]" in shown(pty), shown(pty)[-200:])

    nap_line, seconds = nap()
    client.send_input(pty, nap_line.encode() + b"\r")
    yield from wait(lambda: sleeping(seconds))
    check("another started with no tab at all", len(sleeping(seconds)) == 1, sleeping(seconds))
    win.activate_action("win.stop-client-access", GLib.Variant("s", sid))
    yield from wait(lambda: not sleeping(seconds), reachclient.REACH_KILL_S + 1)
    check("Stop Client Access on the row ends it", sleeping(seconds) == [], sleeping(seconds))
    yield from wait(lambda: packed(CUT_OFF) in shown(pty))
    check("…and the session reads why", packed(CUT_OFF) in shown(pty), shown(pty)[-200:])
    yield from wait(lambda: not marked())
    check("…the row's mark gone", not marked(), win.sidebar._rows[sid].item.lent)

    # -- a session it starts -------------------------------------------------------------
    agent = client.request({"t": "pty.info", "pty": pty})["child_pid"]
    app.take_back_access(list(app.reach_client.lent()))  # (the boxed one, still: the toast counts)
    for lending in (True, False):
        word = "lent" if lending else "not lent"
        app.reach_client.set_session(pty, sid, exec_=lending)
        # The offer goes on the primary and the call below on the sync channel,
        # which can overtake it: the service would tell this window of no child.
        yield from wait(
            lambda lending=lending: e2e_service.core_call("debug_reach_snapshot", pty)["exec"] is lending
        )
        before = set(win.store.agent_ptys())
        answer = yield from start_session(agent, {"prompt": "true"})
        check(f"a session that is {word} starts one", answer[0] is True, answer)
        born = set(win.store.agent_ptys()) - before
        check("…with no tab for it", len(born) == 1 and tabs_of(win) == [other], (born, tabs_of(win)))
        child = born.pop()
        yield from wait(lambda child=child: "[agent0]" in shown(child))
        now = app.reach_client.lent()
        check(f"…which is {word}", (pty in now, child in now) == (lending, lending), now)
        text = yield from in_agent_of(client, child, "collins-client sh -c 'echo from-a-child; exit 5'")
        said = "from-a-child[agent5]" if lending else packed(DISABLED) + "[agent255]"
        check("…and gets what that means", text.endswith(said), text)
        if lending:
            yield from wait(lambda child=child: win.store.agent_ptys().get(child, {}).get("session") in win.sidebar._rows)
            mark = win.sidebar._rows[win.store.agent_ptys()[child]["session"]]._lent_mark
            check("…its row marked", mark.get_visible())
            nap_line, seconds = nap()
            client.send_input(child, nap_line.encode() + b"\r")
            yield from wait(lambda seconds=seconds: sleeping(seconds))
            row = win.store.agent_ptys()[child]["session"]
            toasts: list[str] = []
            win.show_toast = toasts.append
            win.activate_action("win.stop-client-access", GLib.Variant("s", sid))
            yield from wait(lambda: not win.sidebar._rows[sid]._lent_mark.get_visible())
            yield int(reachclient.REACH_KILL_S * 1000) + 500
            check("Stop Client Access on the first one's row leaves its command", len(sleeping(seconds)) == 1, sleeping(seconds))
            now = app.reach_client.lent()
            check("…what it was lent", (pty in now, child in now) == (False, True), now)
            marks = [win.sidebar._rows[one]._lent_mark.get_visible() for one in (sid, row)]
            check("…and its mark, the first one's gone", marks == [False, True], marks)
            said = ["Other sessions that still have access to this computer: 1"]
            check("…which a toast says", toasts == said, toasts)
            win.activate_action("win.stop-client-access", GLib.Variant("s", row))
            yield from wait(lambda seconds=seconds: not sleeping(seconds), reachclient.REACH_KILL_S + 1)
            check("Stop Client Access on its own row ends it", sleeping(seconds) == [], sleeping(seconds))
            now = app.reach_client.lent()
            check("…neither being lent anything", not {pty, child} & now.keys(), now)
            yield from wait(lambda row=row: not win.sidebar._rows[row]._lent_mark.get_visible())
            check("…nor its row marked", not win.sidebar._rows[row]._lent_mark.get_visible())
            check("…and nobody left to tell of", toasts == said, toasts)
            del win.show_toast
        client.request({"t": "close", "pty": child, "mode": "kill"})
        yield from wait(lambda child=child: child not in win.store.agent_ptys())
        yield from wait(lambda child=child: not app.reach_client.has(child))
        check("…its end taking the record with it", not app.reach_client.has(child), app.reach_client._records)
    yield from rowless(win, client, other)
    client.close()

    # The archive of their project ended the first one too: it is started
    # again, and its tab put away.
    win.open_session(win.store.get_session(sid))
    yield from wait(lambda: win._page_for(sid) is not None and ready(win._page_for(sid).get_child()))
    pty = win._page_for(sid).get_child().pty_id
    win.detach_page(win._page_for(sid))
    yield from wait(lambda: win._page_for(sid) is None)
    app.reach_client.set_session(pty, sid, exec_=True)
    win.open_session(win.store.get_session(sid))
    yield from wait(lambda: win._page_for(sid) is not None and win._page_for(sid).get_child().pty_id == pty)
    tab = win._page_for(sid).get_child()
    check("opened again its box is ticked", tab._reach_chip._box.get_active(), tab.pty_id)
    yield from wait(lambda: tabs_of(win) == [tab])
    return tab


def rowless(win, client, tab):
    """Sessions that *tab*'s starts, lent what it is, with no row to say so."""
    lent = app.reach_client.lent
    agent = client.request({"t": "pty.info", "pty": tab.pty_id})["child_pid"]
    offer(tab, True)
    yield from wait(lambda: e2e_service.core_call("debug_reach_snapshot", tab.pty_id)["exec"])

    def child_of():
        before = set(win.store.agent_ptys())
        answer = yield from start_session(agent, {"prompt": "true"})
        assert answer[0] is True, answer
        child = (set(win.store.agent_ptys()) - before).pop()
        yield from wait(lambda: win.store.agent_ptys().get(child, {}).get("session"))
        return child

    def ended(child: int):
        client.request({"t": "close", "pty": child, "mode": "kill"})
        yield from wait(lambda: child not in win.store.agent_ptys() and not app.reach_client.has(child))

    # -- its project archived ------------------------------------------------------------
    # Which stops what ran in it, a session one of them started included. One
    # opened from the shown archive runs on in there.
    sid = tab.session_id
    project = win.store.get_session(sid).project_name
    child = yield from child_of()
    yield from wait(lambda: child in lent())
    was = {tab.pty_id, child}
    check("a session and the one it started are lent", was <= lent().keys(), lent())
    win.store.set_project_archived(project, True)
    yield from wait(lambda: not was & win.store.agent_ptys().keys() and not was & lent().keys())
    check("their project archived, both are stopped and lent nothing",
          not was & win.store.agent_ptys().keys() and not was & lent().keys(), (lent(), win.store.agent_ptys()))
    win.store.set_show_archived(True)
    yield from wait(lambda: sid in win.store.row_ids() and win._page_for(sid) is None)
    win.open_session(win.store.get_session(sid))
    yield from wait(lambda: win._page_for(sid) is not None and ready(win._page_for(sid).get_child()))
    tab = win._page_for(sid).get_child()
    agent = client.request({"t": "pty.info", "pty": tab.pty_id})["child_pid"]
    offer(tab, True)
    yield from wait(lambda: e2e_service.core_call("debug_reach_snapshot", tab.pty_id)["exec"])
    win.store.set_show_archived(False)
    yield from wait(lambda: sid not in win.store.row_ids())
    yield 500
    check("opened from the archive and in a tab, it is lent with the archive hidden", tab.pty_id in lent(), lent())
    child = yield from child_of()
    yield from wait(lambda: child not in lent())
    ended_up = (child in lent(), tab.pty_id in lent())
    check("one it starts, with no row to come, ends up lent nothing", ended_up == (False, True), lent())
    check("…though it was lent the same", app.reach_client.has(child))
    yield from ended(child)
    win.store.set_show_archived(True)
    yield from wait(lambda: tab.session_id in win.store.row_ids())
    child = yield from child_of()
    yield from wait(lambda: win.store.lent_word(win.store.agent_ptys()[child]["session"]))
    yield 500
    check("with the archive shown it keeps it", child in lent(), lent())
    check("…and has a row", win.store.agent_ptys()[child]["session"] in win.store.row_ids())
    yield from ended(child)
    win.store.set_show_archived(False)
    win.store.set_project_archived(project, False)
    yield from wait(lambda: tab.session_id in win.store.row_ids())

    # -- its CLI gone, the shell another client's ------------------------------------------
    reachstatus.REACH_LEFT_S, held_for = 3.0, reachstatus.REACH_LEFT_S
    child = yield from child_of()
    yield from wait(lambda: child in lent())
    second = SocketLink(api_server.socket_path(os.environ["COLLINS_APP_ID"]), device="second")
    second.connect()
    theirs = second.pty_client(lambda *_a: None, lambda *_a: None)
    theirs.request({"t": "attach", "pty": child, "cols": 80, "rows": 24})
    client.send_input(child, b"kill $PPID\r")
    yield from wait(lambda: child not in win.store.agent_ptys())
    yield 1000
    check("its CLI gone from a shell another client keeps, it is lent on", child in lent(), lent())
    yield from wait(lambda: child not in lent())
    check("…for so long and no longer, with no row and no tab", child not in lent(), lent())
    lives = client.request({"t": "pty.info", "pty": child})
    check("…the shell living on", bool(lives["child_pid"]) and child not in win.store.agent_ptys(), lives)
    theirs.request({"t": "close", "pty": child, "mode": "kill"})
    yield from wait(lambda: not app.reach_client.has(child))
    check("…and its end takes the record", not app.reach_client.has(child) and not app._lent_left, app._lent_left)
    second.shutdown()
    reachstatus.REACH_LEFT_S = held_for
    offer(tab, False)


def start_session(pid: int, args: dict):
    """The tool, called by the session whose agent shell is *pid*."""
    got = e2e_service.core_call("debug_tools_dispatch", pid, "start_session", args)
    if not isinstance(got, dict):
        return got
    box = []

    def settled() -> bool:
        box[:] = [e2e_service.core_call("debug_tools_result", got["deferred"])]
        return box[0] is not None

    yield from wait(settled, 20)
    return box[0]


def restarted(boxed):
    """The service stopped and started under the running box: the socket is a
    new one, in the directory the box was given."""
    global service
    if e2e_service.keeper_pid() is None:
        print("SKIP  the kept box: no keeper runs here", flush=True)
        return
    pid = boxed._client.request({"t": "pty.info", "pty": boxed.pty_id})["child_pid"]
    handles = {tab: tab.session.handle for tab in tabs_of(app.get_active_window())}
    e2e_service.stop_service(service)
    check("the box outlives its service", os.path.exists(f"/proc/{pid}"), pid)
    service = e2e_service.start_service(stubs=STUBS)
    fresh = yield from wait(
        lambda: app._connection.state == CONNECTED
        and all(tab.session.handle not in ("", None, was) for tab, was in handles.items()),
        30,
    )
    check("the window is back, its sessions with it", fresh, handles)
    check("…lent nothing, though two were", app.reach_client.lent() == {}, app.reach_client.lent())
    e2e_service.drop_local(app._service_link)
    now = boxed._client.request({"t": "pty.info", "pty": boxed.pty_id})["child_pid"]
    check("…the box the one it was", now == pid, (pid, now))
    offer(boxed, True)
    yield from wait(lambda: commands_on(boxed))
    text = yield from in_agent(boxed, "collins-client true")
    check("the kept box reaches the new service's socket", text.endswith("[agent0]"), text)


generator = steps()


def tick() -> bool:
    try:
        delay = next(generator)
    except StopIteration:
        return GLib.SOURCE_REMOVE
    except Exception as exc:  # noqa: BLE001 - reported, and the app ended, never left running
        traceback.print_exc()
        check("the check ran to its end", False, exc)
        app.quit()
        return GLib.SOURCE_REMOVE
    GLib.timeout_add(delay, tick)
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, tick)
app.run([])
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED else 0)
