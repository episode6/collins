#!/usr/bin/env python3
"""End-to-end check that an archived session's row leaves only once the
session has stopped.

Archiving a session that is up in a tab exits its CLI first, which can take
seconds. A `claude` stub that needs some three of them after its Ctrl+C holds
that moment open: the row must stay in the list, greyed out and not sliding
(a rebuild of the list included), a second archive must ask nothing, and only
with the CLI gone and the tab closed does the row slide away and the archive
land. A cancelled close leaves the row as it was.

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
EXITED = f"{E2E}/cli-exited"  # the stub's last act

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
import json, os, sys, time, tty, uuid
projects = os.environ["COLLINS_PROJECTS_DIR"]
cwd = os.getcwd()
encoded = "".join(c if c.isalnum() else "-" for c in cwd)
os.makedirs(os.path.join(projects, encoded), exist_ok=True)
sid = str(uuid.uuid4())
now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
with open(os.path.join(projects, encoded, sid + ".jsonl"), "w") as fh:
    fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                         "message": {"role": "user", "content": "take your time"}}) + "\n")
tty.setraw(0)
sys.stdout.write("\r\x1b[K\u276f\u00a0")
sys.stdout.flush()
while True:
    chunk = os.read(0, 4096)
    if not chunk or b"\x03" in chunk:
        break
time.sleep(3)
open(EXITED_PATH, "w").close()
""".replace("EXITED_PATH", repr(EXITED))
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

from collins import i18n, trust  # noqa: E402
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
    time.sleep(200)  # a desktop with no portal answering costs 25 s a lookup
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

    # Cancelled: the row is as it was.
    win.archive_session(sid)
    for _ in range(50):
        if dialog() is not None:
            break
        yield 100
    check("archiving asks first", dialog() is not None)
    if dialog() is None:
        return
    check("under the question the row is untouched",
          row.get_sensitive() and not row.has_css_class("archiving"))
    dialog().close()
    yield 600
    check("cancelled: the row stays, and answers clicks",
          win.sidebar._rows[sid].get_sensitive() and not win.state.is_archived(sid))

    # Confirmed: the CLI takes its three seconds.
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
    win._undo_archive_now()
    for _ in range(50):
        if sid in win.sidebar._rows:
            break
        yield 100
    row = win.sidebar._rows.get(sid)
    check("undone: the row is back, whole and clickable",
          row is not None and row.get_sensitive() and not row.has_css_class("archiving"))

    # A window that closes under the slide still archives.
    win.archive_session(sid)
    check("tabless: the row slides at once", win.sidebar._rows[sid].has_css_class("archiving"))
    win._flush_landing_archives()
    check("a closing window lands what waits", win.state.is_archived(sid) and not win._landing_archives)
    win._undo_archive_now()
    for _ in range(50):
        if sid in win.sidebar._rows:
            break
        yield 100

    # So does a switch of connections, before it leaves the old service.
    win.archive_session(sid)
    waiting = sid in win._landing_archives
    win.detach_all_tabs()
    check("a connection switch lands what waits, before it moves on",
          waiting and win.state.is_archived(sid) and not win._landing_archives)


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
