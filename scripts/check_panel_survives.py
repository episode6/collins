#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that a session's panel shells outlive its tab.

A real App on a real `collins-service`, with sessions of a stand-in `claude`
and real shells in their terminal panels:

- a switch puts a tab away with a command running in its panel, with no
  toast; the command runs on, and coming back shows the same pty in the same
  page of the same strip, its scrollback there once, the keyboard with the
  agent; a sandboxed shell the same, where a box can be built (printed as
  skipped where none can);
- a shell another client opened for the session appears as a page, behind what
  is in front, and takes no keyboard (`check_tabless_tools.py` has the one
  `run_in_terminal` opened with no tab here, which comes to the front); one
  opened under an open tab has its page once the link has come back;
- a page takes the history ordinal the service filed its shell under, on a
  new page and on a restored one, and the history file and the layout saved
  later name that one;
- an agent that dies with no tab leaves its shells, which a resume finds;
- the shells of a session that has exited with its tab on screen end with that
  tab, and a command running in one keeps the tab, with its toast;
- a tab closed for good before a shell it found has its page ends that shell,
  which leaves no history file;
- a session that is stopped from its row, or archived, takes its shells along;
- a fork with an id of its own keeps the shells opened on it;
- the panel asked for before the shells found have their pages opens those;
- a quit with a command in a panel, sessions left running, asks nothing;
- on a service that lists no `shells-kept` the tab stays with its toast, and a
  detach ends the shells.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_panel_survives.py
"""

import atexit
import json
import os
import shutil
import signal
import sys
import tempfile
import threading
import time

# A box needs a tree outside /tmp, which every box has one of its own of.
CACHE = os.path.join(os.path.expanduser("~"), ".cache")
os.makedirs(CACHE, exist_ok=True)
E2E = tempfile.mkdtemp(prefix="collins-shells-", dir=CACHE)
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())
HOME = f"{E2E}/home"


def clear_tree() -> None:
    """Remove the scratch tree, unless something is still mounted in it."""
    with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as fh:
        left = [line for line in fh if E2E in line]
    if left:
        print(f"not removing {E2E}: still mounted: {left}", file=sys.stderr)
        return
    shutil.rmtree(E2E, ignore_errors=True)


# Registered before e2e_service is imported, so that its services stop first.
atexit.register(clear_tree)

# Isolation first: every one of these is read at import time somewhere below.
os.environ["HOME"] = HOME
os.environ["SHELL"] = "/bin/bash"
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{HOME}/.claude/projects"  # where a box has it too
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["COLLINS_PTY_STATE_DIR"] = f"{E2E}/pty"
os.environ["COLLINS_SANDBOX_ROOT"] = f"{E2E}/sbx"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ["XDG_DATA_HOME"] = f"{HOME}/.local/share"
for var in ("COLLINS_KEEPER", "COLLINS_BWRAP", "TMPDIR"):
    os.environ.pop(var, None)

REPO = f"{E2E}/dev/repo"
BOXED = f"{E2E}/dev/boxed"
A = "11111111-aaaa-4aaa-8aaa-111111111111"
B = "22222222-bbbb-4bbb-8bbb-222222222222"
C = "33333333-cccc-4ccc-8ccc-333333333333"
PIDS = f"{E2E}/pids"  # a file per session, holding its CLI's pid


def folder(cwd: str) -> str:
    return f"{HOME}/.claude/projects/" + "".join(c if c.isalnum() else "-" for c in cwd)


for path in (folder(REPO), folder(BOXED), f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins", REPO, BOXED, PIDS):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{HOME}/.bashrc", "w", encoding="utf-8") as fh:
    fh.write("PS1='$ '\n")
SETTINGS = {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none",
            "archive_on_claude_ai": False, "archive_worktree": "never", "archive_running_session": "exit"}
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    json.dump({"settings": SETTINGS, "project_sandbox": {"boxed": True},
               "names": {A: "Session A", B: "Session B", C: "Session C"}}, fh)
for minute, sid in enumerate((A, B, C)):
    with open(f"{folder(REPO)}/{sid}.jsonl", "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "cwd": REPO, "sessionId": sid,
                             "timestamp": f"2026-12-01T10:0{minute}:00.000Z",
                             "message": {"role": "user", "content": f"session {minute}"}}) + "\n")

# The stand-in: the CLI's box and what is typed into it, a transcript once a
# session that has none is sent a prompt, Ctrl+C to leave by, and its pid.
_SHIM = r"""#!/usr/bin/env python3
import json, os, sys, time, tty, uuid
if "--help" in sys.argv:
    print("  --session-id <uuid>")
    sys.exit(0)
if sys.argv[1:2] == ["agents"]:
    print("[]")
    sys.exit(0)
if "-p" in sys.argv or "--version" in sys.argv:
    sys.exit(0)
cwd = os.getcwd()
folder = os.path.join(os.environ["COLLINS_PROJECTS_DIR"], "".join(c if c.isalnum() else "-" for c in cwd))
unsaved = "--resume" not in sys.argv or "--fork-session" in sys.argv
sid = str(uuid.uuid4())
for flag in ("--resume", "--session-id"):
    if flag in sys.argv:
        sid = sys.argv[sys.argv.index(flag) + 1]
try:
    with open(os.path.join("@PIDS@", sid), "w") as fh:
        fh.write(str(os.getpid()))
except OSError:
    pass  # in a box
text = ""
tty.setraw(0)
while True:
    sys.stdout.write("\r\x1b[K\u276f\u00a0" + text)
    sys.stdout.flush()
    chunk = os.read(0, 4096)
    if not chunk or b"\x03" in chunk:
        break
    for char in chunk.decode("utf-8", "replace").replace("\x1b[200~", "").replace("\x1b[201~", ""):
        if char == "\x7f":
            text = text[:-1]
        elif char != "\r":
            text += char
        elif unsaved:
            unsaved, text = False, ""
            os.makedirs(folder, exist_ok=True)
            now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
            with open(os.path.join(folder, sid + ".jsonl"), "w") as fh:
                fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                                     "message": {"role": "user", "content": "a new session"}}) + "\n")
        else:
            text = ""
""".replace("@PIDS@", PIDS)
with open(f"{E2E}/bin/claude", "w", encoding="utf-8") as fh:
    fh.write(_SHIM)
os.chmod(f"{E2E}/bin/claude", 0o755)

# What a shell is left running: a line a tick in the file named. One process,
# and no shell's loop: between two commands of a bare one the shell itself is in
# front, which reads as nothing running, and even in a subshell a Ctrl+C that
# finds the next `sleep` forked and not yet exec'd ends nothing (that child
# keeps bash's handler until its exec, runs its time and exits 0, which has bash
# go on with the loop: about 3 in 100).
TICKS = f"{E2E}/bin/ticks"
with open(TICKS, "w", encoding="utf-8") as fh:
    fh.write("""#!/usr/bin/env python3
import signal, sys, time
signal.signal(signal.SIGINT, signal.SIG_DFL)
while True:
    with open(sys.argv[1], "a") as fh:
        fh.write("x\\n")
    time.sleep(0.05)
""")
os.chmod(TICKS, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import e2e_service  # noqa: E402
from e2e_focus import broken_links  # noqa: E402

PASSED = 0
FAILED = 0


def check(label: str, ok: object, detail: object = "") -> None:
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
from gi.repository import GLib, Vte  # noqa: E402

from collins import apilink, i18n, sandboxstatus, trust  # noqa: E402
from collins.api import protocol  # noqa: E402
from collins.api import server as api_server  # noqa: E402
from collins.api.client import SocketLink  # noqa: E402
from collins.app import App  # noqa: E402
from collins.connection import CONNECTED  # noqa: E402
from collins.state import AppState  # noqa: E402
from collins.window import MainWindow  # noqa: E402

TOASTS: list[str] = []
_show_toast = MainWindow.show_toast


def show_toast(win, text: str) -> None:
    TOASTS.append(text)
    _show_toast(win, text)


MainWindow.show_toast = show_toast

i18n.init(AppState().get_setting("language"))
trust.trust_dir(REPO)
trust.trust_dir(BOXED)
service = e2e_service.start_service()
app = App()


def until(predicate, seconds: float = 10):
    """Step the script's generator until *predicate* holds; whether it did."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        yield 20
    return bool(predicate())


def tabs(win) -> list:
    return [win.tab_view.get_nth_page(i).get_child() for i in range(win.tab_view.get_n_pages())]


def shown(win) -> list:
    """The session ids of the window's tabs."""
    return [tab.session_id for tab in tabs(win)]


def tab_of(win, sid: str):
    page = win._page_for(sid)
    return page.get_child() if page is not None else None


def call(message: dict) -> dict:
    return apilink.current().call(message)


def alive(pty: int | None) -> bool:
    """Whether the service has *pty*, asked of the service."""
    try:
        call({"t": "pty.info", "pty": pty})
    except apilink.RequestRefused:
        return False
    return True


def runs(pty: int | None) -> bool:
    try:
        return pty is not None and bool(call({"t": "pty.info", "pty": pty}).get("running_command"))
    except apilink.RequestRefused:
        return False


def listed(sid: str) -> list[tuple[int, int]]:
    """The session's shells as the service has them: each pty and ordinal."""
    return [(row["pty"], row["ordinal"]) for row in call({"t": "panel.list", "session": sid})["shells"]]


def on_screen(shell) -> str:
    """What the page's own terminal holds, scrollback included."""
    terminal = shell.terminal
    rows = int(terminal.get_vadjustment().get_upper())
    return terminal.get_text_range_format(Vte.Format.TEXT, 0, 0, rows, terminal.get_column_count())[0] or ""


def place(tab, shell) -> tuple:
    """Where a shell's page is: its strip and its position there, by number,
    and whether it is the one in front."""
    strips = tab._dock.strips()
    strip = tab._dock._strip_of(shell)
    return strips.index(strip), strip.pages().index(shell), strip.selected_page_widget() is shell


def history(sid: str, ordinal: int) -> str:
    suffix = f".{ordinal}" if ordinal else ""
    try:
        with open(f"{E2E}/state/collins/panel_history/{sid}{suffix}.txt", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def saved_ordinals(win, sid: str) -> list[int]:
    """The ordinals the saved layout's shell pages carry."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("kind") == "shell":
                found.append(node["hist"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(win.state.get_panel_layout(sid))
    return sorted(found)


def lines(path: str) -> int:
    try:
        with open(path, "rb") as fh:
            return fh.read().count(b"\n")
    except OSError:
        return 0


def steps():
    global service
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    win.present()
    store = app.store
    yield from until(lambda: all(store.get_session(sid) is not None for sid in (A, B, C)))
    yield from until(lambda: sandboxstatus.probe_reason() is not None)

    def go(sid: str, alone: bool = True):
        win.open_session(store.get_session(sid))
        yield from until(lambda: tab_of(win, sid) is not None and tab_of(win, sid).pty_id is not None)
        if alone:
            yield from until(lambda: shown(win) == [sid])
        yield from until(lambda: runs(tab_of(win, sid).pty_id))
        yield 400  # past the beat after which a page opens unbidden
        return tab_of(win, sid)

    def new_shell(tab, sandboxed: bool = False):
        shell = tab.open_panel_shell(sandboxed=sandboxed)
        yield from until(lambda: shell.pty_id is not None and "$" in on_screen(shell))
        return shell

    # -- a switch with a command running, and back --
    counter = f"{E2E}/count"
    tab = yield from go(A)
    first = yield from new_shell(tab)
    first.run_command(f"echo MA''RK; {TICKS} {counter}")
    second = yield from new_shell(tab)
    second.run_command(f"echo SEC''OND; sleep 86471.{os.getpid()}")
    yield from until(lambda: lines(counter) > 2 and runs(second.pty_id) and "SECOND" in on_screen(second))
    ptys = first.pty_id, second.pty_id
    was = place(tab, first), place(tab, second)
    check("two shells run a command in A's panel", all(map(runs, ptys)) and (first.hist, second.hist) == (0, 1),
          (ptys, first.hist, second.hist))
    yield from go(B)
    check("the tab goes all the same, with nothing said", shown(win) == [B] and TOASTS == [], (shown(win), TOASTS))
    check("its shells are still the session's", listed(A) == [(ptys[0], 0), (ptys[1], 1)], listed(A))
    counted = lines(counter)
    yield from until(lambda: lines(counter) > counted + 5)
    check("...and their commands run on", lines(counter) > counted + 5 and all(map(runs, ptys)),
          (counted, lines(counter)))
    tab = yield from go(A)
    shells = tab.panel_shells()
    check("back, the same shells are in the panel", tuple(s.pty_id for s in shells) == ptys,
          ([s.pty_id for s in shells], ptys))
    check("...each in its page, in its strip", (place(tab, shells[0]), place(tab, shells[1])) == was,
          ([place(tab, s) for s in shells], was))
    yield from until(lambda: "SECOND" in on_screen(shells[1]))
    texts = [on_screen(s) for s in shells]
    check("...their scrollback there, once", (texts[0].count("MARK"), texts[1].count("SECOND")) == (1, 1), texts)
    check("...and nothing painted from a saved history", not any("restored panel history" in t for t in texts), texts)
    check("...with no shell spawned beside them", listed(A) == [(ptys[0], 0), (ptys[1], 1)], listed(A))
    check("the keyboard is with the agent", win.get_focus() is tab.terminal, win.get_focus())
    check("the panel knows a command runs in it", tab.panel_has_running_command())
    shells[1]._write(b"\x03")
    yield from until(lambda: not runs(ptys[1]))
    shells[1].run_command("echo TY''PED")
    yield from until(lambda: "TYPED" in on_screen(shells[1]))
    check("...and one takes what is typed into it", "TYPED" in on_screen(shells[1]), on_screen(shells[1]))

    # -- a shell this window did not open --
    yield from go(B)
    other = SocketLink(api_server.socket_path(os.environ["COLLINS_APP_ID"]),
                       app_id=os.environ["COLLINS_APP_ID"], device="another")
    other.connect()
    theirs = other.pty_client(lambda *_a: None, lambda *_a: None)
    size = {"cols": 90, "rows": 20}
    spawned = theirs.request({"t": "spawn", "kind": "shell", "cwd": REPO, "history": A, **size})
    check("another client opens a shell in A", spawned["ordinal"] == 2, spawned)
    tab = yield from go(A)
    yield from until(lambda: len(tab.panel_shells()) == 3)
    shells = tab.panel_shells()
    check("it is a page here too", [s.pty_id for s in shells] == [*ptys, spawned["pty"]], [s.pty_id for s in shells])
    check("...behind what was in front, beside the others",
          place(tab, shells[2])[0] == place(tab, shells[1])[0] and [place(tab, s) for s in shells[:2]] == [*was],
          [place(tab, s) for s in shells])
    check("...without the keyboard", win.get_focus() is tab.terminal, win.get_focus())

    # -- the ordinal is the service's --
    clash = theirs.request({"t": "spawn", "kind": "shell", "cwd": REPO, "history": A, **size})
    ours = yield from new_shell(tab)  # this tab knows nothing of the other's yet, and proposes 3 too
    check("a page takes the ordinal the service filed its shell under", (clash["ordinal"], ours.hist) == (3, 4),
          (clash, ours.hist))
    ours.run_command("echo OU''RS")
    yield from until(lambda: "OURS" in on_screen(ours))
    yield from go(B)
    check("...which is the one the layout is saved with", saved_ordinals(win, A) == [0, 1, 2, 4],
          saved_ordinals(win, A))
    check("...and the history", "OURS" in history(A, 4) and "OURS" not in history(A, 3),
          [history(A, n)[-60:] for n in range(5)])
    tab = yield from go(A)
    yield from until(lambda: len(tab.panel_shells()) == 5)
    pairs = [(s.pty_id, s.hist) for s in tab.panel_shells()]
    check("all five are back, each under its own", sorted(pairs) == sorted(listed(A)) and len(pairs) == 5,
          (pairs, listed(A)))
    for shell in tab.panel_shells()[1:]:
        tab._dock.close_page(shell)
    yield from until(lambda: listed(A) == [(ptys[0], 0)])
    check("closing a page ends its shell, and no other", listed(A) == [(ptys[0], 0)] and runs(ptys[0]), listed(A))

    # -- the link comes back to an open tab --
    def pages():
        return [s.pty_id for s in tab.panel_shells()]

    tab.grab_terminal_focus()
    late = theirs.request({"t": "spawn", "kind": "shell", "cwd": REPO, "history": A, **size})["pty"]
    yield 600
    check("a shell opened elsewhere under an open tab has no page yet", pages() == [ptys[0]], pages())
    win.reattach_tabs()  # what the app does as the link is back
    yield from until(lambda: len(pages()) > 1, 3)
    shells = tab.panel_shells()
    check("...and has one once the link has come back", pages() == [ptys[0], late], pages())
    check("...behind what was in front", place(tab, shells[0]) == (0, 0, True) and place(tab, shells[-1])[0] == 0,
          [place(tab, s) for s in shells])
    check("...the keyboard where it was", win.get_focus() is tab.terminal and broken_links(win.get_focus()) == [],
          win.get_focus())
    # Twice at once, the second list refused: the wait of the first goes on.
    last = theirs.request({"t": "spawn", "kind": "shell", "cwd": REPO, "history": A, **size})["pty"]
    win.reattach_tabs()
    client = type(tab._client)
    ask = client.request

    def refused(self, message, *args, **kwargs):
        if message["t"] == "panel.list":
            raise apilink.RequestRefused("internal", "no list today")
        return ask(self, message, *args, **kwargs)

    client.request = refused
    win.reattach_tabs()
    client.request = ask
    yield from until(lambda: len(pages()) > 2, 3)
    check("a list that could not be read loses no page on its way", pages() == [ptys[0], late, last], pages())
    win.reattach_tabs()
    win.reattach_tabs()
    yield 800
    check("one more look opens no page twice and drops none",
          pages() == [ptys[0], late, last] and [place(tab, s)[2] for s in tab.panel_shells()] == [True, False, False],
          [(s.pty_id, place(tab, s)) for s in tab.panel_shells()])
    for shell in tab.panel_shells()[1:]:
        tab._dock.close_page(shell)
    yield from until(lambda: listed(A) == [(ptys[0], 0)])

    # A window that found no shells (its ask failed) restores a page whose
    # ordinal a running shell has: the two must never share a history file.
    yield from go(B)
    find = type(tab).find_live_shells
    type(tab).find_live_shells = lambda _tab: None
    tab = yield from go(A)
    type(tab).find_live_shells = find
    page = tab.panel_shells()[0]
    yield from until(lambda: page.pty_id is not None and "$" in on_screen(page))
    check("a restored page takes the ordinal it was given, not the one it was saved with",
          (page.hist, listed(A)) == (1, [(ptys[0], 0), (page.pty_id, 1)]), (page.hist, listed(A)))
    page.run_command("echo RESTO''RED")
    yield from until(lambda: "RESTORED" in on_screen(page))
    yield from go(B)
    check("...and its layout and history name that one",
          saved_ordinals(win, A) == [1] and "RESTORED" in history(A, 1), (saved_ordinals(win, A), history(A, 1)[-60:]))
    tab = yield from go(A)
    yield from until(lambda: len(tab.panel_shells()) == 2)
    pairs = [(s.pty_id, s.hist) for s in tab.panel_shells()]
    check("...so that both are found again", sorted(pairs) == sorted(listed(A)) and len(pairs) == 2, (pairs, listed(A)))

    # Ctrl+J before the beat is over: the shells it would open are those found.
    yield from go(B)
    win.state.set_panel_layout(A, {"mode": "bottom"})
    win.open_session(store.get_session(A))
    tab = tab_of(win, A)
    tab.show_panel("bottom")
    yield 600
    pairs = [(s.pty_id, s.hist) for s in tab.panel_shells()]
    check("the panel asked for at once shows the shells found, and opens none beside them",
          sorted(pairs) == sorted(listed(A)) and len(pairs) == 2, (pairs, listed(A)))
    tab._dock.close_page(next(s for s in tab.panel_shells() if s.pty_id != ptys[0]))
    yield from until(lambda: len(listed(A)) == 1)

    # -- the agent dies while nobody looks --
    yield from go(B)
    agent = store.pty_for(A)
    with open(f"{PIDS}/{A}", encoding="utf-8") as fh:
        os.kill(int(fh.read()), signal.SIGKILL)
    yield from until(lambda: not alive(agent))
    check("A's agent died, with no tab here", not alive(agent) and store.pty_for(A) is None, store.pty_for(A))
    check("...and left its shell running", listed(A) == [(ptys[0], 0)] and runs(ptys[0]), listed(A))
    tab = yield from go(A)
    check("resumed, A has another agent and the same shell",
          tab.pty_id != agent and [s.pty_id for s in tab.panel_shells()] == [ptys[0]],
          (agent, tab.pty_id, [s.pty_id for s in tab.panel_shells()]))

    # -- the agent exits with its tab on screen --
    TOASTS.clear()
    tab.feed_child_text("\x03")
    yield from until(tab.cli_exited)
    yield from go(B, alone=False)
    yield from until(lambda: TOASTS)
    said = "“Session A” stays open: a command is running in its terminal panel"
    check("a session that is over stays for the command in its panel, and says so",
          sorted(shown(win)) == [A, B] and TOASTS == [said] and runs(ptys[0]), (shown(win), TOASTS))
    win.open_session(store.get_session(A))
    yield 300
    tab.panel_shells()[0]._write(b"\x03")
    yield from until(lambda: not tab.panel_has_running_command())
    if tab.cli_exited():  # selecting it does not resume it
        yield from go(B)
        yield from until(lambda: not alive(ptys[0]))
        check("...and once that is over goes with its shell", shown(win) == [B] and not alive(ptys[0]),
              (shown(win), alive(ptys[0]), runs(ptys[0])))
    else:
        check("selecting an exited tab does not resume it", False)

    # -- closed for good before a shell found has its page --
    tab = yield from go(A)
    if not tab.panel_shells():
        yield from new_shell(tab)
    kept = tab.panel_shells()[0]
    yield from go(B)
    left = theirs.request({"t": "spawn", "kind": "shell", "cwd": REPO, "history": A, **size})
    theirs.send_input(left["pty"], b"echo FOR''GOTTEN\r")
    yield from until(lambda: "FORGOTTEN" in call({"t": "pty.capture", "pty": left["pty"]})["text"])
    win.open_session(store.get_session(A))
    tab = tab_of(win, A)
    found, pages = [row["pty"] for row in tab._live_shells], [s.hist for s in tab.panel_shells()]
    page = win._page_for(A)
    win._confirmed_closes.add(page)
    win.tab_view.close_page(page)
    # Of the pty itself: `panel.list` leaves out a shell that is closing.
    yield from until(lambda: tab_of(win, A) is None and not alive(left["pty"]))
    yield 500
    check("a tab closed for good at once ends a shell it had found and not shown",
          found == [left["pty"]] and pages == [kept.hist] and not alive(left["pty"]), (found, pages, kept.hist, left, alive(left["pty"])))
    check("...which leaves no history file, as no saved page names one", history(A, left["ordinal"]) == "",
          history(A, left["ordinal"])[-60:])

    # -- stopped, archived --
    tab = yield from go(A)
    shell = yield from new_shell(tab)
    shell.run_command(f"sleep 86472.{os.getpid()}")
    yield from until(tab.panel_has_running_command)
    left = shell.pty_id
    yield from go(C)
    check("A's shell runs with no tab", runs(left))
    win._stop_session(A)
    yield from until(lambda: store.pty_for(A) is None and not alive(left))
    check("stopping A from its row ends its shell too", store.pty_for(A) is None and not alive(left), listed(A))
    tab = tab_of(win, C)
    shell = yield from new_shell(tab)
    shell.run_command(f"sleep 86473.{os.getpid()}")
    yield from until(tab.panel_has_running_command)
    left = shell.pty_id
    yield from go(B)
    win.archive_session(C)
    yield from until(lambda: win.state.is_archived(C) and not alive(left))
    check("archiving C ends its shell too", win.state.is_archived(C) and not alive(left), listed(C))

    # -- a fork with an id of its own --
    win.open_session(store.get_session(B), fork=True)
    fork = win.tab_view.get_selected_page().get_child()
    yield from until(lambda: fork.pty_id is not None and fork.takes_prompt())
    shell = yield from new_shell(fork)
    left = shell.pty_id
    check("a fork's shell is none of its origin's", left not in [pty for pty, _n in listed(B)], listed(B))
    fork.feed_child_text("go on\r")
    yield from until(lambda: fork.session_id not in (None, B) and store.get_session(fork.session_id) is not None)
    sid = fork.session_id
    check("once the fork has its own id, the shell is filed under it",
          sid not in (None, B) and listed(sid) == [(left, 0)], (sid, sid and listed(sid)))
    yield from go(B)
    check("...runs on when the fork is put away", alive(left) and shown(win) == [B], shown(win))
    fork = yield from go(sid)
    check("...and is there when it is opened again", [s.pty_id for s in fork.panel_shells()] == [left],
          [s.pty_id for s in fork.panel_shells()])
    yield from go(B)
    win._stop_session(sid)
    yield from until(lambda: not alive(left))
    check("...and ends with it", not alive(left))

    # -- a sandboxed shell --
    reason = sandboxstatus.probe_reason()
    if reason:
        print(f"SKIP  the sandboxed shell: no box can be built here: {reason}", flush=True)
    else:
        boxed = win.start_background_session(BOXED)
        yield from until(lambda: boxed.pty_id is not None and boxed.takes_prompt())
        boxed.feed_child_text("go\r")
        yield from until(lambda: boxed.session_id and store.get_session(boxed.session_id) is not None, 15)
        win.tab_view.set_selected_page(win.tab_view.get_page(boxed))
        sid = boxed.session_id
        shell = yield from new_shell(boxed, sandboxed=True)
        shell.run_command("echo BO''XED; sleep 86474")
        yield from until(lambda: runs(shell.pty_id) and "BOXED" in on_screen(shell))
        left = shell.pty_id
        check("a sandboxed shell runs a command in its session's box",
              boxed.sandboxed and shell.sandboxed and runs(left), (boxed.sandboxed, on_screen(shell)))
        yield from go(B)
        check("...and runs on when the tab goes", runs(left), shown(win))
        boxed = yield from go(sid)
        shells = boxed.panel_shells()
        check("back, it is there, and still a sandboxed one",
              [(s.pty_id, s.sandboxed) for s in shells] == [(left, True)], [(s.pty_id, s.sandboxed) for s in shells])
        yield from until(lambda: "BOXED" in on_screen(shells[0]))
        check("...with its scrollback", on_screen(shells[0]).count("BOXED") == 1, on_screen(shells[0]))
        # The layout says a plain shell had this ordinal: the service knows better.
        yield from go(B)
        saved = json.loads(json.dumps(win.state.get_panel_layout(sid)).replace('"sandboxed": true', '"sandboxed": false'))
        win.state.set_panel_layout(sid, saved)
        boxed = yield from go(sid)
        check("...whatever the saved layout called it",
              [(s.pty_id, s.sandboxed) for s in boxed.panel_shells()] == [(left, True)],
              [(s.pty_id, s.sandboxed) for s in boxed.panel_shells()])
        yield from go(B)
        win._stop_session(sid)
        yield from until(lambda: not alive(left))
        check("...and it ends with its session", not alive(left))

    # -- a service that keeps no shells --
    def restarted(stubs):
        global service
        e2e_service.stop_service(service)
        yield from until(lambda: app._connection.state != CONNECTED)
        service = e2e_service.start_service(stubs=stubs)
        dropped = protocol.CAP_SHELLS_KEPT in (stubs or {}).get("caps_drop", ())
        up = yield from until(lambda: app._connection.state == CONNECTED
                              and apilink.has(protocol.CAP_SHELLS_KEPT) is not dropped, 30)
        check("the service is back" + (", and keeps no shells" if dropped else ""), up)
        yield 300

    theirs.close()
    other.close()
    yield from restarted({"caps_drop": [protocol.CAP_SHELLS_KEPT]})
    tab = yield from go(A)
    shell = tab.panel_shells()[0] if tab.panel_shells() else (yield from new_shell(tab))
    yield from until(lambda: shell.pty_id is not None and "$" in on_screen(shell))
    shell.run_command(f"sleep 86475.{os.getpid()}")
    yield from until(tab.panel_has_running_command)
    left = shell.pty_id
    TOASTS.clear()
    yield from go(B, alone=False)
    yield from until(lambda: TOASTS)
    check("there, a command in the panel keeps the tab, as it did", sorted(shown(win)) == [A, B] and TOASTS == [said],
          (shown(win), TOASTS))
    agent = tab.pty_id
    win.detach_page(win._page_for(A))
    yield from until(lambda: shown(win) == [B] and not alive(left))
    check("...and a detach ends the shell and not the agent", not alive(left) and runs(agent), (alive(left), runs(agent)))
    yield from restarted(None)

    # -- a quit --
    yield from until(lambda: runs(tab_of(win, B).pty_id))
    tab = yield from go(A)
    shell = tab.panel_shells()[0] if tab.panel_shells() else (yield from new_shell(tab))
    yield from until(lambda: shell.pty_id is not None and "$" in on_screen(shell))
    shell.run_command(f"sleep 86476.{os.getpid()}")
    yield from until(tab.panel_has_running_command)
    win.state.set_setting("quit_with_running_sessions", "ask")
    win.request_quit()
    yield from until(lambda: win.get_visible_dialog() is not None)
    dialog = win.get_visible_dialog()
    body = dialog.get_body() if dialog is not None else ""
    check("asked, the quit says that the command runs on",
          "A command running in a terminal panel keeps running with its session." in body and "either way" not in body, body)
    if dialog is not None:
        dialog.close()
        yield from until(lambda: win.get_visible_dialog() is None)
    win.state.set_setting("quit_with_running_sessions", "detach")
    e2e_service.settle()
    LEFT.append(shell.pty_id)
    asked = []
    confirm = MainWindow._confirm_quit

    def confirming(window, *args, **kwargs):
        confirm(window, *args, **kwargs)
        asked.append(window.get_visible_dialog())

    MainWindow._confirm_quit = confirming
    win.request_quit()  # the app ends with it: judged below, after `run`
    QUIT.append(asked)
    yield from until(lambda: win.closed_for_good)
    check("a plain quit asks nothing about it", win.closed_for_good and not any(asked), asked)


LEFT: list[int] = []
QUIT: list[list] = []
gen = steps()


def step() -> bool:
    try:
        delay = next(gen)
    except StopIteration:
        app.quit()
        return GLib.SOURCE_REMOVE
    except Exception as exc:
        import traceback

        traceback.print_exc()
        check("the script ran to its end", False, exc)
        app.quit()
        return GLib.SOURCE_REMOVE
    GLib.timeout_add(delay, step)
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, step)
app.run([])

# The window has gone; what it left is asked of the service by another client.
link = SocketLink(api_server.socket_path(os.environ["COLLINS_APP_ID"]),
                  app_id=os.environ["COLLINS_APP_ID"], device="after")
link.connect()
apilink.set_current(link)
check("the quit left the command running", bool(LEFT) and runs(LEFT[0]), LEFT)
check("...as its session's shell", bool(LEFT) and LEFT[0] in [pty for pty, _n in listed(A)], LEFT and listed(A))
link.close()
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
