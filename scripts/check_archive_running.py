#!/usr/bin/env python3
"""End-to-end check that an archived session's row leaves only once the
session has stopped.

Archiving a running session exits its CLI first, which can take seconds. A
`claude` stub that leaves after its Ctrl+C only once the check lets it holds that
moment open: the row must stay in the list, greyed out and not sliding (a rebuild of
the list included), a second archive must ask nothing, and only with the CLI
gone does the row slide away and the archive land. So with a tab, whose archive
asks first while the session works and which a Cancel leaves as it was, and so
with none, with *Never Ask* too. One that will not stop is archived when the
wait is over, and one whose window closes at once; the service ends both.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_archive_running.py
"""

import json
import os
import sys
import tempfile
import threading
import time

E2E = tempfile.mkdtemp(prefix="collins-archiverun-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_PTY_STATE_DIR"] = f"{E2E}/pty"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"

TRUSTED = f"{E2E}/dev/alpha"
SHIM = f"{E2E}/bin/claude"
LEAVE = f"{E2E}/leave"  # what the stub waits for, asked to go
EXITED = f"{E2E}/cli-exited"  # the stub's last act
BUSY = f"{E2E}/busy"  # while it is there, the stub works
STUBBORN = f"{E2E}/stubborn"  # and while this is, its exit keys do nothing

for path in (f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins", TRUSTED):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"settings": {
        "welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none",
        "archive_on_claude_ai": False, "archive_worktree": "never",
        "archive_running_session": "ask",
    }}))

_SHIM = r"""#!/usr/bin/env python3
import json, os, select, sys, time, tty, uuid
argv = sys.argv[1:]
if "--help" in argv:
    print("  --session-id <uuid>")
    sys.exit(0)
if argv[:1] == ["agents"]:
    print("[]")
    sys.exit(0)
projects = os.environ["COLLINS_PROJECTS_DIR"]
cwd = os.getcwd()
encoded = "".join(c if c.isalnum() else "-" for c in cwd)
os.makedirs(os.path.join(projects, encoded), exist_ok=True)
named = [argv[argv.index(flag) + 1] for flag in ("--resume", "--session-id") if flag in argv]
sid = named[0] if named else str(uuid.uuid4())
now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
with open(os.path.join(projects, encoded, sid + ".jsonl"), "a") as fh:
    fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                         "message": {"role": "user", "content": "take your time"}}) + "\n")
tty.setraw(0)
sys.stdout.write("\r\x1b[K\u276f\u00a0")
sys.stdout.flush()
working = False
while True:
    if working != os.path.exists("@BUSY@"):  # its progress hint is what says so
        working = not working
        sys.stdout.write("\x1b]9;4;3;\x07" if working else "\x1b]9;4;0;\x07")
        sys.stdout.flush()
    if not select.select([0], [], [], 0.1)[0]:
        continue
    chunk = os.read(0, 4096)
    if not chunk or (b"\x03" in chunk and not os.path.exists("@STUBBORN@")):
        break
while not os.path.exists("@LEAVE@"):
    time.sleep(0.02)
open("@EXITED@", "w").close()
"""
for name, path in (("@LEAVE@", LEAVE), ("@BUSY@", BUSY), ("@STUBBORN@", STUBBORN), ("@EXITED@", EXITED)):
    _SHIM = _SHIM.replace(name, path)
with open(SHIM, "w", encoding="utf-8") as fh:
    fh.write(_SHIM)
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
from gi.repository import GLib  # noqa: E402

from collins import apilink, i18n, trust  # noqa: E402
from collins import window as window_mod  # noqa: E402
from collins.app import App  # noqa: E402
from collins.state import AppState  # noqa: E402

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}")
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail!r}")


def watchdog() -> None:
    time.sleep(300)  # a desktop with no portal answering costs 25 s a lookup
    print("timed out", file=sys.stderr)
    os._exit(3)


threading.Thread(target=watchdog, daemon=True).start()
i18n.init(AppState().get_setting("language"))
trust.trust_dir(TRUSTED)
e2e_service.start_service()
app = App()


def steps():
    win = app.get_active_window()
    while win is None:
        yield 100
        win = app.get_active_window()
    tab = win.start_background_session(TRUSTED)
    tab.feed_child_text("\x7f")  # used, or it is given no transcript
    for _ in range(150):
        if tab.session_id and win.sidebar._rows.get(tab.session_id) and tab.has_running_command():
            break
        yield 200
    sid = tab.session_id
    row = win.sidebar._rows.get(sid)
    check("the session runs and has a row", row is not None and tab.has_running_command())
    if row is None:
        return

    def dialog():
        return win.get_visible_dialog()

    def until(predicate, seconds=10):
        for _ in range(int(seconds * 20)):
            if predicate():
                return True
            yield 50
        return bool(predicate())

    def budgets(ticks, seconds):
        """How long a CLI asked to leave has before it is made to: the
        service's looks (300 ms each) and the window's own seconds. The
        former pair."""
        was = window_mod.CLOSE_BUDGET_S
        window_mod.CLOSE_BUDGET_S = seconds
        return e2e_service.core_call(
            "debug_patch", "collins.service.session", "EXIT_FORCE_TICKS", ticks
        ), was

    # The stub goes when it is let, never by force: the product gives one 3 s,
    # and what is looked at meanwhile takes as long as this machine makes it.
    product = budgets(400, 120)

    def leave():
        open(LEAVE, "w").close()

    def working(pty):
        """The session put to work: a first Return, since a fresh session's
        progress hint is no turn before one, then the hint."""
        apilink.current().send_input(pty, b"\r")
        yield 300
        open(BUSY, "w").close()
        yield from until(lambda: win.store.is_busy(sid))
        yield 300

    # Cancelled: the row is as it was.
    yield from working(tab.pty_id)
    win.archive_session(sid)
    for _ in range(50):
        if dialog() is not None:
            break
        yield 100
    check("archiving asks first", dialog() is not None,
          win.store.is_busy(sid))
    if dialog() is None:
        return
    check("under the question the row is untouched",
          row.get_sensitive() and not row.has_css_class("archiving"))
    dialog().close()
    yield 600
    check("cancelled: the row stays, and answers clicks",
          win.sidebar._rows[sid].get_sensitive() and not win.state.is_archived(sid))

    # Confirmed: the CLI takes its time.
    win.archive_session(sid)
    for _ in range(50):
        if dialog() is not None:
            break
        yield 100
    if dialog() is None:
        check("archiving asks again", False)
        return
    dialog().set_close_response("confirm")
    dialog().close()
    yield 800
    row = win.sidebar._rows[sid]
    check("the CLI is still stopping", not os.path.exists(EXITED))
    check("stopping: the row is in place, greyed out",
          not row.has_css_class("archiving") and not row.get_sensitive() and row.get_height() > 10,
          (row.get_css_classes(), row.get_sensitive(), row.get_height()))
    check("stopping: not archived yet", not win.state.is_archived(sid))
    win.archive_session(sid)
    yield 300
    check("a second archive meanwhile asks nothing", dialog() is None)
    win.sidebar._rebuild_rows()
    row = win.sidebar._rows[sid]
    check("a rebuild meanwhile keeps the row greyed out",
          not row.has_css_class("archiving") and not row.get_sensitive())

    leave()
    slid = None  # (the CLI had exited, the tab was gone) as the slide began
    for _ in range(1000):
        row = win.sidebar._rows.get(sid)
        if row is None or row.has_css_class("archiving"):
            slid = (row is not None, os.path.exists(EXITED), win._page_for(sid) is None)
            break
        yield 20
    check("the row slides out once the CLI has exited and the tab closed",
          slid == (True, True, True), slid)
    for _ in range(50):
        if win.state.is_archived(sid) and sid not in win.sidebar._rows:
            break
        yield 100
    check("then the archive lands and the row is gone",
          win.state.is_archived(sid) and sid not in win.sidebar._rows)
    check("and Undo is armed", win._undo_archive == [sid], win._undo_archive)
    check("the toast says it was stopped",
          win._undo_toast.get_title() == "Stopped and archived “take your time”", win._undo_toast.get_title())
    win._undo_archive_now()
    for _ in range(50):
        if sid in win.sidebar._rows:
            break
        yield 100
    row = win.sidebar._rows.get(sid)
    check("undone: the row is back, whole and clickable",
          row is not None and row.get_sensitive() and not row.has_css_class("archiving"))

    check("...and nothing runs it", win.store.pty_for(sid) is None and win._page_for(sid) is None)

    def in_list():
        row = win.sidebar._rows.get(sid)
        return row is not None and row.get_sensitive() and not row.has_css_class("archiving")

    # A window that closes under the slide still archives.
    yield from until(in_list)
    win.archive_session(sid)
    check("not running: the row slides at once", win.sidebar._rows[sid].has_css_class("archiving"))
    win._flush_landing_archives()
    check("a closing window lands what waits", win.state.is_archived(sid) and not win._landing_archives)
    check("nothing was stopped, says the toast",
          win._undo_toast.get_title() == "Archived “take your time”", win._undo_toast.get_title())
    win._undo_archive_now()
    yield from until(in_list)

    def run_with_no_tab():
        """The session resumed, and its tab put away; its pty."""
        for left in (LEAVE, EXITED, BUSY):
            if os.path.exists(left):
                os.unlink(left)
        win.open_session(win.store.get_session(sid))
        yield from until(lambda: win.store.pty_for(sid) is not None and win._page_for(sid) is not None)
        yield from until(lambda: win._page_for(sid).get_child().takes_prompt())
        pty = win.store.pty_for(sid)
        win.detach_page(win._page_for(sid))
        yield from until(lambda: win._page_for(sid) is None and in_list())
        return pty

    def stopping_row():
        row = win.sidebar._rows.get(sid)
        return row is not None and not row.has_css_class("archiving") and not row.get_sensitive()

    def slid_after_exit():
        """Waits for the slide; whether the session had gone by then."""
        for _ in range(600):
            row = win.sidebar._rows.get(sid)
            if row is None or row.has_css_class("archiving"):
                return row is not None and os.path.exists(EXITED) and win.store.pty_for(sid) is None
            yield 20
        return False

    def restored():
        yield from until(lambda: win.state.is_archived(sid) and sid not in win.sidebar._rows)
        win._undo_archive_now()
        yield from until(in_list)

    # With no tab: idle, nothing is asked, and the row waits all the same.
    pty = yield from run_with_no_tab()
    check("it runs with no tab", pty is not None and in_list())
    win.archive_session(sid)
    yield 800
    check("tabless and idle: nothing is asked", dialog() is None)
    check("tabless: the row is greyed out while the session stops",
          stopping_row() and not os.path.exists(EXITED) and not win.state.is_archived(sid))
    win.archive_session(sid)
    yield 100
    check("a second archive meanwhile starts nothing",
          dialog() is None and list(win._stopping_archives) == [sid], win._stopping_archives)
    leave()
    gone = yield from slid_after_exit()
    check("tabless: the row slides once the session has gone", gone)
    yield from restored()

    # Working, it asks; Cancel leaves it running.
    pty = yield from run_with_no_tab()
    yield from working(pty)
    win.archive_session(sid)
    yield from until(lambda: dialog() is not None)
    asked = dialog()
    check("tabless and working: it asks",
          asked is not None and asked.get_heading() == "Stop and archive this session?"
          and "“take your time” is working right now" in asked.get_body(), asked)
    asked.close()
    yield 600
    check("cancelled: it runs on, its row whole",
          in_list() and win.store.pty_running(pty) and not win.state.is_archived(sid))
    win.state.set_setting("archive_running_session", "exit")
    win.archive_session(sid)
    yield 500
    check("with Never Ask nothing is asked, and it stops", dialog() is None and stopping_row())
    leave()
    gone = yield from slid_after_exit()
    check("...and the row slides once it has gone", gone)
    yield from restored()

    # One that will not stop: archived when the wait is over, and ended.
    budgets(*product)
    open(STUBBORN, "w").close()
    held_for, window_mod.ARCHIVE_STOP_WAIT_S = window_mod.ARCHIVE_STOP_WAIT_S, 1
    pty = yield from run_with_no_tab()
    win.archive_session(sid)
    yield from until(lambda: win.state.is_archived(sid), 5)
    check("past the wait it is archived, still running",
          win.state.is_archived(sid) and win.store.pty_running(pty))
    yield from until(lambda: not win.store.pty_running(pty), 20)
    check("...and the service ends it", not win.store.pty_running(pty))
    window_mod.ARCHIVE_STOP_WAIT_S = held_for
    os.unlink(STUBBORN)
    budgets(400, 120)
    yield from restored()

    # A window that closes under a stop.
    pty = yield from run_with_no_tab()
    win.archive_session(sid)
    yield 200
    waited = list(win._stopping_archives) == [sid]
    win._flush_landing_archives()
    check("a closing window lands a stop that waits",
          waited and win.state.is_archived(sid) and not win._stopping_archives and not win._landing_archives)
    leave()
    yield from until(lambda: not win.store.pty_running(pty), 20)
    check("...and the session ends all the same", not win.store.pty_running(pty))
    yield from restored()
    pty = yield from run_with_no_tab()

    # So does a switch of connections, before it leaves the old service.
    win.archive_session(sid)
    waiting = sid in win._stopping_archives
    win.detach_all_tabs()
    check("a connection switch lands what waits, before it moves on",
          waiting and win.state.is_archived(sid)
          and not win._stopping_archives and not win._landing_archives)


gen = steps()


def tick() -> bool:
    try:
        delay = next(gen)
    except StopIteration:
        app.quit()
        return GLib.SOURCE_REMOVE
    except Exception as exc:  # a step that raised must fail the check, not hang it
        check("no step raised", False, exc)
        app.quit()
        return GLib.SOURCE_REMOVE
    GLib.timeout_add(delay, tick)
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, tick)
app.run([])
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
