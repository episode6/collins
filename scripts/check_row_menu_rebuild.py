#!/usr/bin/env python3
"""End-to-end check that a sidebar right-click menu survives a rebuild.

An archive landing rebuilds every row, so a menu parented on a row closed
under the pointer whenever one was opened right after archiving a session.
The menu is the sidebar's own now (SessionSidebar._popup_menu): it stays up,
where it was and with the keyboard in it, unless what it is about left the
list or a toggle in it was worded for a state that has changed. A project
dragged over the list meanwhile finds the new rows too.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \
        python3 scripts/check_row_menu_rebuild.py
"""

import json
import os
import sys
import tempfile
import threading
import traceback

E2E = tempfile.mkdtemp(prefix="collins-rowmenu-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["SHELL"] = "/bin/false"  # no session is started: capture no login shell

REPO = f"{E2E}/repo"
SESSIONS = [f"{c * 8}-1111-4222-8333-444444444444" for c in "abc"]
_PROJECT = f"{E2E}/projects/" + "".join(c if c.isalnum() else "-" for c in REPO)
for path in (f"{E2E}/chats", f"{E2E}/config/collins", f"{E2E}/bin", _PROJECT, REPO):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/bin/claude", "w", encoding="utf-8") as fh:
    fh.write("#!/bin/sh\nexit 0\n")
os.chmod(f"{E2E}/bin/claude", 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    fh.write(
        '{"settings": {"title_model": "none", "welcome_seen": true, '
        '"gh_welcome_dismissed": true, "archive_on_claude_ai": false, '
        '"archive_worktree": "never"}}'
    )
for n, sid in enumerate(SESSIONS):
    with open(f"{_PROJECT}/{sid}.jsonl", "w", encoding="utf-8") as fh:
        line = {
            "type": "user",
            "uuid": "u1",
            "timestamp": f"2026-09-05T09:0{n}:00Z",
            "cwd": REPO,
            "sessionId": sid,
            "message": {"role": "user", "content": f"Do thing {n}"},
        }
        fh.write(json.dumps(line) + "\n")

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from collins import checkouts, contextmenu, i18n  # noqa: E402
from collins.app import App  # noqa: E402
from collins.state import AppState  # noqa: E402

DEADLINE_S = 60
FAILED = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global FAILED
    FAILED += not ok
    print(f"  ok  {label}" if ok else f"FAIL  {label}  {detail}", flush=True)


def finish(code: int) -> None:
    sys.stdout.flush()
    try:
        e2e_service._stop_all()
        e2e_service.clear_scratch(E2E)
    finally:
        os._exit(code)


def out_of_time() -> None:
    print("FAIL  out of time", flush=True)
    finish(1)


def wait(ms: int) -> None:
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, lambda: loop.quit())
    loop.run()


def wait_until(predicate, timeout_ms: int = 8000) -> bool:
    for _ in range(timeout_ms // 50):
        if predicate():
            return True
        wait(50)
    return bool(predicate())


popped: list = []
_popup_at = contextmenu.popup_at


def _recorded(popover, *args, **kwargs):
    popped.append(popover)
    return _popup_at(popover, *args, **kwargs)


contextmenu.popup_at = _recorded


def opened(show):
    """The menu *show* brings up, once it is on screen."""
    before = len(popped)
    show()
    if not wait_until(lambda: len(popped) > before and popped[-1].get_mapped(), 4000):
        raise AssertionError("the menu never opened")
    wait(200)
    return popped[-1]


def put_down(menu) -> None:
    menu.popdown()
    wait_until(lambda: menu.get_parent() is None)


def checks(win) -> None:
    sidebar, key = win.sidebar, ("proj", "repo")
    win.state.set_group_expanded("proj:repo", True)
    sidebar._rebuild_rows()
    wait(500)

    def header_menu():
        sidebar.show_group_menu(sidebar._header_rows[key], 40, 10)

    def stays(name, act) -> None:
        menu = opened(header_menu)
        row, held = sidebar._header_rows[key], win.get_focus()
        where = menu.get_pointing_to()[1]
        check(f"{name}: the keyboard is in the menu", held.is_ancestor(menu), held)
        act()
        rebuilt = wait_until(lambda: sidebar._header_rows.get(key) is not row)
        wait(500)
        check(f"{name}: the rows were rebuilt", rebuilt)
        check(f"{name}: the menu is still up", menu.get_mapped())
        check(f"{name}: the keyboard is still in it", win.get_focus() is held, win.get_focus())
        now = menu.get_pointing_to()[1]
        check(f"{name}: it has not moved", (now.x, now.y) == (where.x, where.y))
        # Its items still find the window's and the sidebar's own actions.
        check(f"{name}: win. actions resolve", menu.activate_action("win.refresh"))
        put_down(menu)
        check(f"{name}: nothing is held after it closed", sidebar._row_menu is None)

    stays("rebuild", sidebar._rebuild_rows)
    stays("archive", lambda: win.archive_session(SESSIONS[0]))
    check("archive: the session was archived", win.state.is_archived(SESSIONS[0]))

    # A session's own menu goes when the session does.
    menu = opened(lambda: sidebar.show_row_menu(sidebar._rows[SESSIONS[1]], 40, 10))
    win.archive_session(SESSIONS[1])
    check("own archive: its menu closed", wait_until(lambda: not menu.get_mapped()))
    wait_until(lambda: SESSIONS[1] not in sidebar._rows)

    # A project archived elsewhere: its menu's "Archive project" is a toggle.
    menu = opened(header_menu)
    win.state.is_project_archived = lambda _name: True
    try:
        sidebar._rebuild_rows()
        check("project archived: its menu closed", wait_until(lambda: not menu.get_mapped()))
    finally:
        del win.state.is_project_archived

    # A session with no id yet: its menu stands for as long as it is lent something.
    lent = ["exec"]
    win.store.lent_word = lambda _row_id: lent[0]
    sidebar.add_placeholder("pty:7", REPO, "")
    try:
        menu = opened(lambda: sidebar.show_running_pty_menu(sidebar._placeholder_rows["pty:7"], 40, 10))
        row = sidebar._placeholder_rows["pty:7"]
        sidebar._rebuild_rows()
        wait(300)
        check("no id yet: the rows were rebuilt", sidebar._placeholder_rows["pty:7"] is not row)
        check("no id yet: its menu is still up", menu.get_mapped())
        lent[0] = ""
        sidebar._rebuild_rows()
        check("no id yet, lent nothing more: its menu closed", wait_until(lambda: not menu.get_mapped()))
    finally:
        del win.store.lent_word
        sidebar.remove_placeholder("pty:7")

    # Gone in the very turn its menu was built, before the menu popped.
    before = len(popped)
    sidebar.show_row_menu(sidebar._rows[SESSIONS[2]], 40, 10)
    menu, row = popped[-1], sidebar._rows.pop(SESSIONS[2])
    sidebar._drop_stale_menu()
    sidebar._rows[SESSIONS[2]] = row
    wait(400)
    check("gone before it popped: a menu was built", len(popped) == before + 1)
    check("gone before it popped: it never shows", not menu.get_mapped() and menu.get_parent() is None)
    check("gone before it popped: nothing is held", sidebar._row_menu is None)

    # The rows are rebuilt while the service is asked whether it's a checkout.
    asked: list = []
    real, checkouts.ask = checkouts.ask, lambda _cwd, then: asked.append(then)
    try:
        header_menu()
        sidebar._rebuild_rows()
    finally:
        checkouts.ask = real
    menu = opened(lambda: asked[0](True))
    check("late answer: the menu opened on the new rows", menu.get_mapped())
    put_down(menu)

    # A project dragged over the list, which is rebuilt under it.
    found = sidebar.list.observe_controllers()
    drop = next(c for c in (found.get_item(i) for i in range(found.get_n_items())) if isinstance(c, Gtk.DropTarget))
    marked = lambda: [r for r in sidebar._header_rows.values() if r.has_css_class("drop-above")]  # noqa: E731
    header = sidebar._header_rows[key]
    y = header.compute_bounds(sidebar.list)[1].get_y() + 2.0
    check("drag: the list takes it", drop.emit("motion", 5.0, y) == Gdk.DragAction.MOVE)
    check("drag: the row under it is marked", marked() == [header], marked())
    sidebar._rebuild_rows()
    wait(200)
    check("drag: a rebuild leaves no mark", sidebar._header_rows[key] is not header and not marked(), marked())
    drop.emit("motion", 5.0, y)
    check("drag: the new row is marked next", marked() == [sidebar._header_rows[key]], marked())
    drop.emit("leave")
    check("drag: leaving takes the mark away", not marked(), marked())
    moved: list = []
    win.store.move_project = lambda *args: moved.append(args)
    try:
        check("drag: a text that is no project is refused", drop.emit("drop", "nothing", 5.0, y) is False and not moved)
        end = float(sidebar.list.get_height())
        check("drag: a project is dropped", drop.emit("drop", "repo", 5.0, end) is True and moved == [("repo", None)], moved)
    finally:
        del win.store.move_project


def run() -> bool:
    win = app.get_active_window()
    if win is None or any(app.store.get_session(sid) is None for sid in SESSIONS):
        return GLib.SOURCE_CONTINUE
    try:
        checks(win)
    except Exception:
        traceback.print_exc()
        finish(1)
    print("failed" if FAILED else "passed", flush=True)
    finish(1 if FAILED else 0)
    return GLib.SOURCE_REMOVE


watchdog = threading.Timer(DEADLINE_S, out_of_time)
watchdog.daemon = True
watchdog.start()
i18n.init(AppState().get_setting("language"))
e2e_service.start_service()
app = App()
GLib.timeout_add(250, run)
app.run([])
