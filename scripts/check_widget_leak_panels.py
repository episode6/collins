#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that a panel's page is freed when it is closed, with its
strip: a pull request, a shell, the composer and the attachments.

`widgetleak.py` has how a scenario is run and judged.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_widget_leak_panels.py [--strict] [SCENARIO ...]
"""

import gc

# First: it makes the isolation that everything of `collins` is imported in.
from widgetleak import (
    A,
    DROPPED,
    PR_URL,
    run,
    runs_in_shell,
    tab_of,
    until,
)

# The classes that are gone by reference count alone, per scenario.
TOPS = {
    "pr_close": {"PrViewPage"},
    "shell_close": {"PanelTerminal"},
    "composer_close": {"ComposerPage"},
    "attachments_close": {"AttachmentsPage"},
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
    tab = tab_of(win, A)
    shell = tab.open_panel_shell()
    yield from until(lambda: shell.pty_id is not None)
    pty = shell.pty_id
    yield 400
    strip = tab._dock._strip_of(shell)
    tracked.track_tree(strip)
    strip._close_ok.add(strip._find_page(shell))  # no question about what it runs
    gc.disable()
    tab._dock.close_page(shell)
    shell = strip = None
    yield DROPPED
    yield from until(lambda: not runs_in_shell(pty))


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


SCENARIOS = {fn.__name__: fn for fn in (pr_close, shell_close, composer_close, attachments_close)}

run(SCENARIOS, TOPS)
