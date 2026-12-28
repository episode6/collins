#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that a file closed in the editor is freed, and a session's
tab when another takes its place, with its editor and its panels, in a window it
was moved to as well, and that the session is there when it is shown again.

`put_away` is what a person had started in a tab that is then put away: a merge
that archives the session, a comment, a panel's divider let go of a moment
before. `menu_open` is the terminal's menu, open while its tab goes.

`widgetleak.py` has how a scenario is run and judged.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_widget_leak_tab.py [--strict] [SCENARIO ...]
"""

import gc
import time

# First: it makes the isolation that everything of `collins` is imported in.
from widgetleak import (
    A,
    B,
    DROPPED,
    IDS,
    PR_URL,
    SOURCE,
    Tracked,
    check,
    check_quietly,
    collect,
    go,
    in_a_process,
    pr_record,
    run,
    runs_in_shell,
    tab_of,
    until,
)

import widgetleak  # noqa: I001
from gi.repository import Gdk, Gtk

from collins import contextmenu, practions, remoteprs
from collins.prstatus import PullRequest

# The classes that are gone by reference count alone, per scenario.
TOPS = {
    "editor_file": {"View", "Buffer", "Gutter", "Stack", "TabPage", "_OpenFile"},
    "editor_switch": {"EditorPane"},
    "session_switch": {"TerminalTab", "PanelDock", "EditorPane", "ClientVte", "PanelTerminal", "TabPage"},
    "tab_move": {"TerminalTab", "PanelDock", "ClientVte", "PanelTerminal", "TabPage"},
}


def editor_file(win, tracked, _round):
    """A file closed in the editor, which stays: its page, the view with its
    gutter and the buffer."""
    yield from open_editor(win)
    pane = tab_of(win, A)._editor
    opened, page = pane._open[SOURCE], pane._pages[SOURCE]
    tracked.track_tree(page.get_child())
    tracked.track(page)
    tracked.track(opened.buffer)
    tracked.track_plain(opened)
    opened = None
    gc.disable()
    pane._tab_view.close_page(page)
    page = pane = None
    yield DROPPED
    check_quietly(tab_of(win, A)._editor.open_paths() == [], "the file is closed and the editor stays")


def editor_switch(win, tracked, _round):
    """The editor of a tab that goes, with a file open in it."""
    yield from open_editor(win)
    tracked.track_tree(tab_of(win, A)._editor)
    gc.disable()
    yield from go(win, B)
    yield DROPPED
    yield from go(win, A)


def open_editor(win):
    tab = tab_of(win, A)
    tab.open_in_editor(SOURCE)
    yield from until(lambda: tab._editor.open_paths() == [SOURCE])
    yield 300


def busy_shell(tab):
    """The tab's first panel shell, a command running in it."""
    if not tab.panel_shells():
        tab.open_panel_shell()
    shell = tab.panel_shells()[0]
    yield from until(lambda: shell.pty_id is not None)
    if not runs_in_shell(shell.pty_id):
        shell.run_command("sleep 86473")
        yield from until(lambda: runs_in_shell(shell.pty_id))
    return shell


def session_switch(win, tracked, n):
    """A tab put away by the one that takes its place, and the session shown
    again: the same agent, and the same shell in the panel."""
    yield from open_editor(win)
    tab = tab_of(win, A)
    agent, shell_pty = tab.pty_id, (yield from busy_shell(tab)).pty_id
    tracked.track_tree(tab)
    tracked.track(win.tab_view.get_page(tab))
    tab = None
    gc.disable()
    yield from go(win, B)
    yield DROPPED
    alive = runs_in_shell(shell_pty)
    yield from go(win, A)
    yield from until(lambda: tab_of(win, A).panel_shells())
    back = tab_of(win, A).pty_id, [shell.pty_id for shell in tab_of(win, A).panel_shells()]
    if n == 1:
        check("a session put away: its panel shell runs on", alive)
        check("...and is shown again with the same agent", back == (agent, [shell_pty]), (back, agent, shell_pty))
    else:
        check_quietly(alive and back == (agent, [shell_pty]), f"the session and its shell are back, round {n}")


def tab_move(win, tracked, n):
    """A tab handed to another window, a page maximized in it: nothing of it is
    freed, its agent and its shell run on in it, and there it is put away."""
    app = widgetleak.app
    yield from go(win, A)
    tab = tab_of(win, A)
    shell = yield from busy_shell(tab)
    agent, shell_pty = tab.pty_id, shell.pty_id
    tab._dock.maximize_page(tab._dock._strip_of(shell), shell)
    tracked.track_tree(tab)
    page = win.tab_view.get_page(tab)
    tracked.track(page)
    other = next((w for w in app.get_windows() if w is not win and hasattr(w, "tab_view")), None)
    if other is None:
        other = app.open_new_window()
        yield 500
    win.hand_over_page(page, other)
    page = None
    yield 600
    collect()
    check_quietly(tab_of(other, A) is tab and tab_of(win, A) is None, f"the tab is in the other window, round {n}")
    # (Its row of tabs is made anew, with what is in it.)
    gone = TOPS["tab_move"] & tracked.gone().keys()
    check_quietly(not gone, f"nothing of a tab that moves is freed, round {n}: {gone}")
    check_quietly((tab.pty_id, shell.pty_id) == (agent, shell_pty) and runs_in_shell(shell_pty)
                  and not tab._client.closed and tab._pr_store is not None,
                  f"its agent and its shell run on in it, round {n}")
    other.present()
    shell.grab_page_focus()
    yield 100
    tab.terminal.grab_focus()
    yield 100
    focus = other.get_focus()
    check_quietly(focus is not None and focus.is_ancestor(shell),
                  f"the page maximized in it keeps the keyboard in that window, round {n}")
    tab = shell = focus = None
    gc.disable()
    yield from go(other, IDS[-1])
    other = None
    yield DROPPED
    check_quietly(runs_in_shell(shell_pty) and agent in app.store.agent_ptys(),
                  f"put away there, both run on, round {n}")


def put_away():
    """What was started in a tab that is put away before it is done."""
    app = widgetleak.app
    win = app.get_active_window()
    pr = PullRequest(number=7, url=PR_URL, repository="octo/demo", title="A title", state="OPEN")
    write, wrote, due = {name: getattr(remoteprs, name) for name in ("perform", "comment", "resync")}, [], []

    def slowly(name):
        def run(*_args):
            time.sleep(1)
            wrote.append(name)
        return run

    remoteprs.perform, remoteprs.comment = slowly("perform"), slowly("comment")
    remoteprs.resync = lambda prs: (due.append([pr.url for pr in prs]), write["resync"](prs))[1]

    def meanwhile(start):
        """Start it on A's pull request page, and detach A: what was freed."""
        yield from go(win, A)
        app.store.pr_store.set_records(A, [pr_record(7)])
        tab, tracked = tab_of(win, A), Tracked()
        tab.open_pr_page_url(PR_URL)
        yield from until(lambda: tab._find_pr_page(PR_URL)._thread_cards)
        tab.grab_terminal_focus()
        tracked.track(tab)
        tracked.track(tab.terminal)
        page = tab._find_pr_page(PR_URL)
        tab = None
        wrote.clear(), due.clear()
        start(page)
        page = None
        yield 200
        win.detach_page(win._page_for(A))
        yield 2000
        collect()
        return tracked

    def comment(page):
        page._composer._text.get_buffer().set_text("hello")
        page._composer._post(page._composer._comment_btn, "Comment", remoteprs.comment)

    tracked = yield from meanwhile(comment)
    yield from until(lambda: due)
    check("a comment being posted as its tab goes: it is posted, and the session's list is read again",
          wrote == ["comment"] and [PR_URL] in due, (wrote, due))
    check("...and the tab is freed", len(tracked) == 2 and not tracked.left(), tracked.left())
    tracked = yield from meanwhile(
        lambda page: page._actions._start(pr, practions.merge_archive_action(pr), None))
    yield from until(lambda: app.state.is_archived(A))
    check("a merge and archive as its tab goes: merged, and the session is archived",
          wrote == ["perform"] and app.state.is_archived(A), wrote)
    check("...and the tab is freed", len(tracked) == 2 and not tracked.left(), tracked.left())
    for name, real in write.items():
        setattr(remoteprs, name, real)
    app.store.set_archived(A, False)
    app.store.pr_store.set_records(A, [])
    yield 500

    yield from go(win, A)
    tab = tab_of(win, A)
    if not tab.panel_shells():
        tab.open_panel_shell()
    yield from until(lambda: tab.panel_shells()[0].pty_id is not None)
    yield 800
    def sizes(tab):
        return {key: size for rec in tab._dock._panes.values() for key, size in rec.sizer.snapshot().items()}

    pane, before = tab._dock._home_rec(), sizes(tab)
    pane.paned.set_position(pane.paned.get_position() - 90)
    yield 60
    wanted = sizes(tab)
    pane = tab = None
    yield from go(win, B)
    yield from go(win, A)
    yield 800
    now = sizes(tab_of(win, A))
    check("a divider dragged as its tab goes is where it was let go", now.items() >= wanted.items() and wanted != before,
          (before, wanted, now))


def menu_open():
    """This script again, for `menu_inside` alone."""
    yield from in_a_process("menu_open", "terminal menu")


def menu_inside(win):
    """The terminal's menu: what is on it works, and its tab goes with it open."""
    yield from go(win, A)
    tab, tracked = tab_of(win, A), Tracked()
    tab._easy_copy_paste = True
    press = next(c for c in list(tab.terminal.observe_controllers())
                 if isinstance(c, Gtk.GestureClick) and c.get_button() == Gdk.BUTTON_SECONDARY)
    press.emit("pressed", 1, 20.0, 20.0)
    host, press = contextmenu._host_of(tab.terminal), None
    menu = host.get_first_child()
    while not isinstance(menu, Gtk.PopoverMenu):
        menu = menu.get_next_sibling()
    yield from until(menu.get_mapped)
    yield 100
    check("menu: the terminal's items do something",
          menu.activate_action("term.select-all", None) and tab.terminal.get_has_selection())
    for widget in (tab, tab.terminal, menu):
        tracked.track(widget)
    tab = host = menu = widget = None
    yield from go(win, B)
    collect()
    yield 100
    check("menu: its tab goes with it open, and so does the menu", len(tracked) == 3 and not tracked.left(),
          tracked.left())


SCENARIOS = {fn.__name__: fn for fn in (editor_file, editor_switch, session_switch, tab_move)}

run(SCENARIOS, TOPS, {"put_away": put_away, "menu_open": menu_open}, {"menu_open": menu_inside})
