#!/usr/bin/env python3
"""End-to-end check for what archiving does with a session's worktree.

A single archive of a session that still occupies a worktree settles that
worktree as the archive_worktree setting says: MainWindow leaves it (never),
moves it to the trash once the archive has landed (always), or asks first —
before the archive begins, so Cancel keeps the session — and trashes at the
end only if the answer was Trash (ask; see MainWindow._ask_worktree_then_archive
and _settle_archived_worktree). The archive's Undo brings a trashed worktree
back with the session (_undo_archive_now). None of that is reachable from pytest —
tests/conftest.py blocks the GTK stack, and the ask is a real dialog on a
real window — so it is checked here against a real App and a real git
repository:

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \
        python3 scripts/check_archive_worktree.py

One session, for most of it not running (so the archive lands at once),
filed the way the CLI files a session that
lives in a worktree, and the worktree itself cut for real under the staged
repository. The setting is walked through never, always and ask, with the
worktree brought back by Undo (always, and the ask round's Trash answer) or
put back between rounds. Two rounds run it with no tab: its worktree goes
only once it has stopped, and one that outlasts the archive's wait keeps it.
A last round makes the session a background agent,
which must keep its worktree whatever the setting. The ask round is answered
every way it can be: Cancel (nothing archived), Keep (archived, worktree
stays), Trash (archived, worktree in the trash, Undo restores both).

The trash is the real one Gio picks for the staged tree's filesystem (a
.Trash-<uid> at its mount point, or the home trash under the XDG_DATA_HOME
set here); the restore reads it back the freedesktop way.

Run it behind the headless wrapper, or a window opens on the user's screen.
"""

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile


def _staging_dir() -> str:
    """Somewhere the worktree can be trashed from. GLib refuses to trash on
    a "system internal" mount — a tmpfs /tmp, the usual case on a desktop —
    unless the file shares a filesystem with the home directory, where the
    home trash takes it. So the staged tree goes under the home directory
    whenever the default temp directory lives on another filesystem."""
    tmp = tempfile.gettempdir()
    try:
        if os.stat(tmp).st_dev == os.stat(os.path.expanduser("~")).st_dev:
            return tempfile.mkdtemp(prefix="collins-archivewt-")
    except OSError:
        pass
    home_tmp = os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "collins-e2e"
    )
    os.makedirs(home_tmp, exist_ok=True)
    path = tempfile.mkdtemp(prefix="collins-archivewt-", dir=home_tmp)
    atexit.register(shutil.rmtree, path, True)
    return path


E2E = _staging_dir()
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"  # the e2e probe (debug.*): served only with this set
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_DATA_HOME"] = f"{E2E}/data"

REPO = f"{E2E}/repo"
WORKTREE = f"{REPO}/.claude/worktrees/oasis"
BRANCH = "worktree-oasis"
SESSION = "aaaaaaaa-1111-4222-8333-444444444444"
# The CLI moves a transcript under the worktree's own project key the moment
# a session enters one.
_PROJECT = f"{E2E}/projects/" + "".join(c if c.isalnum() else "-" for c in WORKTREE)

SHIM = f"{E2E}/bin/claude"

for path in (f"{E2E}/chats", f"{E2E}/config/collins", f"{E2E}/bin", _PROJECT, REPO):
    os.makedirs(path, exist_ok=True)
# Discovery only lists sessions of an agent whose CLI is on PATH, and CI has
# no claude: a shim stands in for it. Resumed (the session with no tab), it
# takes two seconds over its Ctrl+C and says whether its directory was still
# there at the end of them.
LAST_SEEN = f"{E2E}/last-seen"
with open(SHIM, "w", encoding="utf-8") as fh:
    fh.write(
        r"""#!/usr/bin/env python3
import os, sys, time, tty
if "--resume" not in sys.argv:
    sys.exit(0)
tty.setraw(0)
sys.stdout.write("\r\x1b[K\u276f\u00a0")
sys.stdout.flush()
while b"\x03" not in os.read(0, 4096):
    pass
time.sleep(2)
with open("@LAST_SEEN@", "w") as fh:
    fh.write(str(os.path.isdir("@WORKTREE@")))
""".replace("@LAST_SEEN@", LAST_SEEN).replace("@WORKTREE@", WORKTREE)
    )
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    # Titles on None so nothing runs a `-p`; the first-launch welcome
    # answered already; the gh notice waved off (CI has no gh, and its card
    # would be the visible dialog every "no dialog" check looks at); no
    # claude.ai mirroring to shrug at.
    fh.write(
        '{"settings": {"title_model": "none", "welcome_seen": true, '
        '"gh_welcome_dismissed": true, "archive_on_claude_ai": false}}'
    )


def git(cwd: str, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@t.t", "-c", "user.name=t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


git(REPO, "init", "-q", "-b", "main")
with open(f"{REPO}/readme.md", "w", encoding="utf-8") as fh:
    fh.write("hi\n")
git(REPO, "add", "-A")
git(REPO, "commit", "-qm", "init")
HEAD = git(REPO, "rev-parse", "HEAD")
STATE = {
    "worktreePath": WORKTREE,
    "worktreeName": "oasis",
    "worktreeBranch": BRANCH,
    "originalHeadCommit": HEAD,
}

_LINES = [
    {
        "type": "user",
        "uuid": "u1",
        "timestamp": "2026-09-05T09:00:00Z",
        "cwd": WORKTREE,
        "sessionId": SESSION,
        "message": {"role": "user", "content": "Do a thing in the worktree"},
    },
    {"type": "worktree-state", "worktreeSession": STATE},
]
with open(f"{_PROJECT}/{SESSION}.jsonl", "w", encoding="utf-8") as fh:
    for line in _LINES:
        fh.write(json.dumps(line) + "\n")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
from gi.repository import Adw, GLib  # noqa: E402

from collins import i18n, trust  # noqa: E402
from collins import window as window_mod  # noqa: E402
from collins.app import App  # noqa: E402
from collins.sessions import recreate_worktree  # noqa: E402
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
        print(f"FAIL  {label}  {detail}")


def worktree_exists() -> bool:
    return os.path.isdir(WORKTREE)


def branch_exists() -> bool:
    return bool(git(REPO, "branch", "--list", BRANCH))


def worktree_works() -> bool:
    """The directory is back and git knows it as a worktree on its branch."""
    try:
        return git(WORKTREE, "rev-parse", "--abbrev-ref", "HEAD") == BRANCH
    except subprocess.CalledProcessError:
        return False


def undo() -> None:
    """The archive snackbar's Undo button (and Ctrl+Shift+Z)."""
    state["win"]._undo_archive_now()


def put_back() -> None:
    if not worktree_exists():
        assert recreate_worktree(STATE), "could not recreate the staged worktree"


put_back()

i18n.init(AppState().get_setting("language"))
trust.trust_dir(REPO)
trust.trust_dir(WORKTREE)
# The service is its own process (PR-1.12b): started here, with this
# check's environment, before the app connects to it.
e2e_service.start_service()
app = App()
exit_code = 1
tries = 0
state: dict = {}


def later(fn, ms: int = 2500) -> bool:
    GLib.timeout_add(ms, fn)
    return GLib.SOURCE_REMOVE


def archive() -> None:
    """The sidebar's archive action, as the row button fires it."""
    state["win"].archive_session(SESSION)


def restore() -> None:
    state["win"].store.set_archived(SESSION, False)


# -- the steps ---------------------------------------------------------------


def stage() -> bool:
    global tries
    tries += 1
    win = app.get_active_window()
    session = app.store.get_session(SESSION)
    if win is None or session is None:
        if tries > 40:  # ~10s: the store scan should long since have landed
            print("timed out waiting for the window/session", file=sys.stderr)
            app.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE
    state["win"] = win
    check("the session is filed under its worktree", session.cwd == WORKTREE, session.cwd)
    win.state.set_setting("archive_worktree", "never")
    archive()
    return later(step_never)


def step_never() -> bool:
    win = state["win"]
    check("never: the session was archived", win.state.is_archived(SESSION))
    check("never: the worktree stays", worktree_exists())
    check("never: no dialog", win.get_visible_dialog() is None)
    restore()
    win.state.set_setting("archive_worktree", "always")
    archive()
    return later(step_always)


def step_always() -> bool:
    win = state["win"]
    check("always: the session was archived", win.state.is_archived(SESSION))
    check("always: the worktree is in the trash", not worktree_exists())
    check("always: the branch stays", branch_exists())
    check("always: no dialog", win.get_visible_dialog() is None)
    undo()
    return later(step_always_undone)


def step_always_undone() -> bool:
    win = state["win"]
    check("always, undone: the session is back", not win.state.is_archived(SESSION))
    check("always, undone: the worktree is back", worktree_works())
    check("always, undone: no dialog", win.get_visible_dialog() is None)
    put_back()
    win.state.set_setting("archive_worktree", "ask")
    archive()
    return later(step_ask)


def step_ask() -> bool:
    win = state["win"]
    dialog = win.get_visible_dialog()
    # The question comes before the archive: nothing has moved yet.
    check("ask: the session is not archived yet", not win.state.is_archived(SESSION))
    check("ask: the worktree waits on the answer", worktree_exists())
    check(
        "ask: the dialog is up",
        isinstance(dialog, Adw.AlertDialog) and WORKTREE in dialog.get_body(),
        type(dialog).__name__ if dialog else None,
    )
    if not isinstance(dialog, Adw.AlertDialog):
        return done()
    state["dialog"] = dialog
    check("ask: the dialog has Cancel", dialog.get_close_response() == "cancel")
    # A second archive click while the question is up is ignored: no second
    # dialog, and still nothing archived.
    archive()
    return later(step_ask_twice, 800)


def step_ask_twice() -> bool:
    win = state["win"]
    dialog = win.get_visible_dialog()
    check("ask twice: the same dialog is still up", dialog is state["dialog"])
    check("ask twice: still not archived", not win.state.is_archived(SESSION))
    if not isinstance(dialog, Adw.AlertDialog):
        return done()
    # Cancel: no archive at all.
    dialog.close()
    return later(step_cancelled, 800)


def step_cancelled() -> bool:
    win = state["win"]
    check("cancel: the session was not archived", not win.state.is_archived(SESSION))
    check("cancel: the worktree stays", worktree_exists())
    check("cancel: the dialog is gone", win.get_visible_dialog() is None)
    archive()
    return later(step_ask_keep)


def step_ask_keep() -> bool:
    win = state["win"]
    dialog = win.get_visible_dialog()
    check("ask again: the dialog is up", isinstance(dialog, Adw.AlertDialog))
    if not isinstance(dialog, Adw.AlertDialog):
        return done()
    # Keep: the dialog's suggested answer.
    check("ask again: Keep is the default", dialog.get_default_response() == "extra")
    dialog.set_close_response("extra")
    dialog.close()
    return later(step_kept)


def step_kept() -> bool:
    win = state["win"]
    check("keep: the session was archived", win.state.is_archived(SESSION))
    check("keep: the worktree stays", worktree_exists())
    check("keep: the dialog is gone", win.get_visible_dialog() is None)
    restore()
    archive()
    return later(step_ask_delete)


def step_ask_delete() -> bool:
    win = state["win"]
    dialog = win.get_visible_dialog()
    check("ask a third time: the dialog is up", isinstance(dialog, Adw.AlertDialog))
    check("ask a third time: still not archived", not win.state.is_archived(SESSION))
    if not isinstance(dialog, Adw.AlertDialog):
        return done()
    dialog.set_close_response("confirm")
    dialog.close()
    return later(step_deleted)


def step_deleted() -> bool:
    win = state["win"]
    check("trash: the session was archived", win.state.is_archived(SESSION))
    check("trash: the worktree is in the trash", not worktree_exists())
    check("trash: the dialog is gone", win.get_visible_dialog() is None)
    undo()
    return later(step_trash_undone)


def step_trash_undone() -> bool:
    win = state["win"]
    check("trash, undone: the session is back", not win.state.is_archived(SESSION))
    check("trash, undone: the worktree is back", worktree_works())
    check("trash, undone: no dialog", win.get_visible_dialog() is None)
    put_back()
    win.state.set_setting("archive_worktree", "always")
    return run_with_no_tab(step_running)


def run_with_no_tab(then) -> bool:
    """The session resumed in its worktree and its tab put away; then *then*."""
    win = state["win"]
    if os.path.exists(LAST_SEEN):
        os.unlink(LAST_SEEN)
    win.open_session(win.store.get_session(SESSION))
    looks = 0

    def look() -> bool:
        nonlocal looks
        looks += 1
        page = win._page_for(SESSION)
        if looks < 100 and not (page is not None and page.get_child().takes_prompt()):
            return GLib.SOURCE_CONTINUE
        win.detach_page(page)
        GLib.timeout_add(500, then)
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(100, look)
    return GLib.SOURCE_REMOVE


def step_running() -> bool:
    win = state["win"]
    check("running, no tab: it runs in the worktree",
          win.store.pty_for(SESSION) is not None and win._page_for(SESSION) is None)
    archive()
    return later(step_running_stops, 1000)


def step_running_stops() -> bool:
    check("running, no tab: the worktree is there while it stops",
          worktree_exists() and not os.path.exists(LAST_SEEN))
    return later(step_running_stopped, 4500)


def step_running_stopped() -> bool:
    win = state["win"]
    said = open(LAST_SEEN, encoding="utf-8").read() if os.path.exists(LAST_SEEN) else ""
    check("running, no tab: it was archived, and its worktree outlived it",
          win.state.is_archived(SESSION) and said == "True", said)
    check("running, no tab: the worktree is in the trash", not worktree_exists())
    undo()
    return later(step_running_undone)


def step_running_undone() -> bool:
    check("running, no tab, undone: the worktree is back", worktree_works())
    put_back()
    return run_with_no_tab(step_outlasting)


def step_outlasting() -> bool:
    """One that outlasts the archive's wait keeps its worktree."""
    win = state["win"]
    state["toasts"] = []
    win.show_toast = state["toasts"].append
    state["wait"], window_mod.ARCHIVE_STOP_WAIT_S = window_mod.ARCHIVE_STOP_WAIT_S, 0.5
    archive()
    return later(step_outlasted, 5000)


def step_outlasted() -> bool:
    win = state["win"]
    window_mod.ARCHIVE_STOP_WAIT_S = state["wait"]
    del win.show_toast
    check("outlasting the wait: archived, and stopped after it",
          win.state.is_archived(SESSION) and win.store.pty_for(SESSION) is None)
    check("outlasting the wait: the worktree stays, and a toast says so",
          worktree_exists() and state["toasts"] == ["The session was still stopping; its worktree was left"],
          state["toasts"])
    undo()
    return later(step_stage_background)


def step_stage_background() -> bool:
    win = state["win"]
    # A session running on as a background agent keeps its worktree whatever
    # the setting says: it is still working in there.
    put_back()
    win.state.set_setting("archive_worktree", "always")
    # The agent list's poller is the service's since PR-1.12d: the probe
    # adds the session to the ids it last read.
    app._service_link.call(
        {
            "t": "debug.sandbox",
            "target": "core",
            "name": "background_call",
            "args": ["poller.background_ids.add", SESSION],
        }
    )
    archive()
    return later(step_background)


def step_background() -> bool:
    win = state["win"]
    check("background: the session was archived", win.state.is_archived(SESSION))
    check("background: the worktree stays", worktree_exists())
    check("background: no dialog", win.get_visible_dialog() is None)
    return done()


def done() -> bool:
    global exit_code
    print(f"\n{PASSED} passed, {FAILED} failed")
    exit_code = 0 if FAILED == 0 else 1
    app.quit()
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, stage)
app.run([])
sys.exit(exit_code)
