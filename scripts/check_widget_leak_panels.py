#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that a panel's page is freed when it is closed, with its
strip: a pull request, a shell, a Local terminal, the composer and the
attachments. `shell_move` and `local_close` move a terminal to another strip
first, with what runs in it. `menu_open` is a menu open while what it was opened
on goes, in a process of its own, as in `check_widget_leak.py`.

`widgetleak.py` has how a scenario is run and judged.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_widget_leak_panels.py [--strict] [SCENARIO ...]
"""

import dataclasses
import gc
import os

# First: it makes the isolation that everything of `collins` is imported in.
import widgetleak
from widgetleak import (
    A,
    DROPPED,
    PR_URL,
    REPO,
    SOURCE,
    Tracked,
    a_pull_request,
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

import e2e_service
from gi.repository import Gdk, Gtk

from collins import apilink, contextmenu, paneldnd, prdetail, prstack
from collins.attachrecords import Attachment
from collins.panelstrip import holds_focus

# The classes that are gone by reference count alone, per scenario.
TOPS = {
    "pr_close": {"PrViewPage", "PanelStrip"},
    "shell_close": {"PanelTerminal", "ClientVte", "PanelStrip"},
    "shell_move": {"PanelTerminal", "ClientVte", "PanelStrip"},
    "composer_close": {"ComposerPage", "PanelStrip"},
    "attachments_close": {"AttachmentsPage", "PanelStrip"},
    "local_close": {"LocalTerminal", "Terminal", "PanelStrip"},
}


def pr_close(win, tracked, _round):
    tab = tab_of(win, A)
    tab.open_pr_page_url(PR_URL)
    yield from until(lambda: tab._find_pr_page(PR_URL) is not None and tab._find_pr_page(PR_URL)._thread_cards)
    yield 300
    page = tab._find_pr_page(PR_URL)
    tracked.track_tree(page)
    tracked.track_tree(tab._dock._strip_of(page))
    gc.disable()
    tab._dock.close_page(page)
    page = None
    yield DROPPED


def shell_close(win, tracked, _round):
    """With the keyboard in it, as whoever closes one has: libadwaita keeps the
    child of a tab page that left with the window's focus in it, until the focus
    is put somewhere."""
    tab = tab_of(win, A)
    shell = tab.open_panel_shell()
    yield from until(lambda: shell.pty_id is not None)
    pty = shell.pty_id
    yield 400
    strip = tab._dock._strip_of(shell)
    tracked.track_tree(strip)
    strip._close_ok.add(strip._find_page(shell))  # no question about what it runs
    shell.grab_page_focus()
    yield 100
    check_quietly(holds_focus(shell), "shell_close: the keyboard is in the shell")
    gc.disable()
    tab._dock.close_page(shell)
    shell = strip = None
    yield DROPPED
    yield from until(lambda: not runs_in_shell(pty))


def said(kind: str, n: int):
    """What a round asserts as it goes: said once, or when it fails."""
    def works(label: str, ok: object, detail: object = "") -> None:
        if n == 1:
            check(f"{kind} moved to another strip: {label}", ok, detail)
        elif not ok:
            check(f"{kind} moved to another strip, round {n}: {label}", False, detail)
    return works


def move(tab, page, edge: str) -> None:
    dock = tab._dock
    dock._on_zone_drop(paneldnd.PageDrag(dock._strip_of(page), page), dock._terminal, edge, 0, 0)


def answer_yes(win):
    """The question about a running command, answered."""
    yield from until(lambda: win.get_visible_dialog() is not None)
    dialog = win.get_visible_dialog()
    check_quietly(dialog is not None and dialog.has_response("confirm"), "the close asks about the command")
    dialog.set_close_response("confirm")
    dialog.close()


def alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def shell_move(win, tracked, n):
    """A shell with a command in it, moved to another strip and back: the
    command runs on and what is typed arrives. Closed, it ends."""
    works = said("a shell", n)
    tab = tab_of(win, A)
    shell = tab.open_panel_shell()
    yield from until(lambda: shell.pty_id is not None)
    pty, pid = shell.pty_id, shell._child_pid
    shell.run_command("sleep 86474")
    yield from until(lambda: runs_in_shell(pty))
    tracked.track_tree(shell)
    home = tab._dock._strip_of(shell)
    left = []
    for edge in ("left", "right"):
        # As a press on it does, before the drag.
        paneldnd._find_tab(tab._dock._strip_of(shell).tab_bar, shell).grab_focus()
        left.append(tab._dock._strip_of(shell).weak_ref())
        move(tab, shell, edge)
        yield 400
    collect()
    works("it is in another", tab._dock._strip_of(shell) not in (None, home))
    home = None
    works("the strips it left are freed, the keyboard having been on its tab",
          [ref() for ref in left] == [None, None])
    works("nothing of it was freed", not tracked.gone(), tracked.gone())
    works("what runs in it runs on, in the same shell",
          runs_in_shell(pty) and (shell.pty_id, shell._child_pid) == (pty, pid))
    shell.terminal.emit("commit", "\x03", 1)
    yield from until(lambda: not runs_in_shell(pty))
    shell.terminal.emit("commit", "sleep 86475\r", 12)
    yield from until(lambda: runs_in_shell(pty))
    works("what is typed reaches it", runs_in_shell(pty))
    tracked.track_tree(tab._dock._strip_of(shell))
    gc.disable()
    tab._dock.close_page(shell)
    shell = None
    yield from answer_yes(win)
    yield DROPPED
    yield from until(lambda: not alive(pid))
    works("closed, and the question answered, its shell ends", not alive(pid))


def local_close(win, tracked, n):
    """A Local terminal, which has a child of its own: the same."""
    works = said("a Local terminal", n)
    link = apilink.current()
    e2e_service.drop_local(link)
    tab = tab_of(win, A)
    tab.open_local_terminal()
    page = next(page for page in tab._dock.terminal_pages() if page.page_kind == "local")
    yield from until(lambda: page._child_pid)
    yield 300
    pid = page._child_pid
    page.terminal.feed_child(b"sleep 86476\n")
    yield from until(page.has_running_command)
    group = page._foreground()
    tracked.track_tree(page)
    home = tab._dock._strip_of(page)
    for edge in ("left", "right"):
        move(tab, page, edge)
        yield 400
    collect()
    works("it is in another", tab._dock._strip_of(page) not in (None, home))
    works("nothing of it was freed", not tracked.gone(), tracked.gone())
    works("what runs in it runs on, in the same shell",
          alive(group) and alive(pid) and (page._child_pid, page._foreground()) == (pid, group))
    page.terminal.feed_child(b"\x03")
    yield from until(lambda: not alive(group))
    yield 100
    page.terminal.feed_child(b"sleep 86477\n")
    yield from until(page.has_running_command)
    works("what is typed reaches it", page.has_running_command())
    group, home = page._foreground(), None
    tracked.track_tree(tab._dock._strip_of(page))
    gc.disable()
    tab._dock.close_page(page)
    page = None
    yield from answer_yes(win)
    yield DROPPED
    works("closed, and the question answered, its shell and the command are over",
          not alive(pid) and not alive(group), (pid, group))
    link.call({"t": "debug.local", "local": True})
    link.local = True


def composer_close(win, tracked, _round):
    """The page and its strip: the composer itself goes back over the
    terminal."""
    tab = tab_of(win, A)
    tab.dock_composer()
    yield 400
    page = tab._composer_page
    tracked.track_tree(tab._dock._strip_of(page), without=tab._composer)
    gc.disable()
    tab._dock.close_page(page)
    page = None
    yield DROPPED


def attachments_close(win, tracked, _round):
    """The same of the attachments."""
    tab = tab_of(win, A)
    tab.dock_attachments()
    yield 400
    page = tab._attachments_page
    tracked.track_tree(tab._dock._strip_of(page), without=page.get_child())
    gc.disable()
    tab._dock.close_page(page)
    page = None
    yield DROPPED


def menu_open():
    """This script again, for `menus_inside` alone."""
    yield from in_a_process("menu_open", "panel menus")


def children(widget) -> list:
    found, child = [], widget.get_first_child()
    while child is not None:
        found.append(child)
        child = child.get_next_sibling()
    return found


def secondary(widget, y: float = 2.0) -> None:
    """A right-click on *widget*, as its own gesture hears it."""
    for controller in list(widget.observe_controllers()):
        if isinstance(controller, Gtk.GestureClick) and controller.get_button() == Gdk.BUTTON_SECONDARY:
            controller.emit("pressed", 1, 2.0, y)
            return
    raise LookupError(f"no right-click on a {type(widget).__name__}")


def in_a_stack(numbers: tuple[int, ...]) -> dict:
    """The pull request of these checks with *numbers* for its stack."""
    detail = prdetail.detail_from_record(a_pull_request())
    entries = tuple(prstack.StackEntry(number=n, url=pr_record(n)["url"], title=f"PR {n}", state="OPEN")
                    for n in numbers)
    stack = prstack.PrStack(number=650, base="main", entries=entries, size=len(entries),
                          extension=False)
    return prdetail.detail_record(dataclasses.replace(detail, stack=stack, stack_known=True))


def menus_inside(win):
    """What a menu was opened on goes while it is open: a footer chip as the
    list changes, a node of the stack rail as the stack does, the header's button
    with its page, an attachment as it leaves the list, a file of the editor's tree
    as it is removed, a row of its Agent files as the list changes."""
    yield from go(win, A)
    tab = tab_of(win, A)

    def shown(popover, on):
        tracked = Tracked()
        tracked.track(on)
        tracked.track(popover)
        yield from until(popover.get_mapped)
        yield 100
        return tracked

    def gone(what: str, tracked):
        yield 500
        collect()
        yield 100
        check(f"menu: {what}, and so does the menu", len(tracked) == 2 and not tracked.left(), tracked.left())

    def menu_of(widget):
        return next(w for w in children(contextmenu._host_of(widget)) if isinstance(w, Gtk.Popover))

    prs = widgetleak.app.store.pr_store
    prs.set_records(A, [pr_record(21)])
    yield from until(lambda: len(tab._footer_prs) == 1)
    yield 600  # the page it opens by itself
    chip = tab._pr_chips._chips()[0]
    secondary(chip)
    tracked = yield from shown(menu_of(chip), chip)
    chip = None
    prs.set_records(A, [pr_record(21), pr_record(22)])
    yield from until(lambda: len(tab._footer_prs) == 2)
    yield from gone("a footer chip goes with a change of the list", tracked)

    e2e_service.update_stubs(pr_detail=in_a_stack((6, 7, 8)))
    tab.open_pr_page_url(PR_URL)
    page = tab._find_pr_page(PR_URL)
    rail = page._rail
    yield from until(lambda: len(rail.nodes()) == 3)
    yield 300
    node = rail.nodes()[0]
    secondary(node)
    tracked = yield from shown(rail.popover_of(node), node)
    node = None
    e2e_service.update_stubs(pr_detail=in_a_stack((6, 7)))
    page.refresh()
    yield from until(lambda: len(rail.nodes()) == 2)
    yield from gone("a node of the stack rail goes with a re-read", tracked)

    bar = page._actions
    yield from until(lambda: bar._alternates)
    button = next(button for button in bar._buttons.values() if button.get_visible())
    secondary(button)
    tracked = yield from shown(menu_of(button), button)
    page = rail = bar = button = None
    tab._dock.close_page(tab._find_pr_page(PR_URL))
    yield from gone("the header's button goes with its page", tracked)

    tab.dock_attachments()
    view = tab._attachments_view
    pictures = [Attachment(key=f"/nowhere/{n}.md", kind="file", last=float(n)) for n in (2, 1)]
    view.set_records(pictures)
    yield 300
    row = view._rows["/nowhere/2.md"]
    secondary(row)
    tracked = yield from shown(view._menu_ref(), row)
    row = None
    view.set_records(pictures[1:])
    yield from gone("an attachment goes from the list", tracked)

    extra = f"{REPO}/a_file.txt"  # above big.py in the tree
    with open(extra, "w", encoding="utf-8") as fh:
        fh.write("x\n")
    tab.open_in_editor(SOURCE)
    pane = tab._editor
    pane._show_picker()  # narrow, it shows the file or the tree
    tree = pane._tree
    yield from until(tree._list_view.get_mapped)
    yield from until(lambda: any(node.path.name == "a_file.txt" for node in tree._root_store))
    yield 500
    secondary(tree._list_view, tree._list_view.get_first_child().get_height() / 2)
    check("menu: the file tree's is about its first row", tree._menu_path == extra, tree._menu_path)
    node = next(node for node in tree._root_store if str(node.path) == extra)
    tracked = yield from shown(tree._menu(), node)
    node = None
    os.rename(extra, f"{REPO}/.a_file.txt")  # hidden: out of the list
    yield from until(lambda: all(str(node.path) != extra for node in tree._root_store))
    yield from gone("a file goes from the editor's tree", tracked)

    tab.session.touched_files = [SOURCE, f"{REPO}/.a_file.txt"]  # which the tab sets by itself, too
    pane.set_agent_files(tab.session.touched_files)
    yield from until(lambda: pane._agent_list.get_row_at_index(1) is not None)
    yield 300
    row = pane._agent_list.get_row_at_index(1)
    secondary(row)
    tracked = yield from shown(pane._agent_menu(), row)
    row = None
    tab.session.touched_files = [SOURCE]
    pane.set_agent_files(tab.session.touched_files)
    yield from gone("a row of the editor's Agent files goes with a new list", tracked)


SCENARIOS = {fn.__name__: fn for fn in (
    pr_close, shell_close, shell_move, composer_close, attachments_close, local_close)}

run(SCENARIOS, TOPS, {"menu_open": menu_open}, {"menu_open": menus_inside})
