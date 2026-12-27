#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that a session's tab is freed when another takes its place,
with its editor and its panels, and that the session is there when it is shown
again.

`widgetleak.py` has how a scenario is run and judged.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_widget_leak_tab.py [--strict] [SCENARIO ...]
"""

import gc

# First: it makes the isolation that everything of `collins` is imported in.
from widgetleak import (
    A,
    B,
    DROPPED,
    SOURCE,
    check,
    check_quietly,
    go,
    run,
    runs_in_shell,
    tab_of,
    until,
)

# The classes that are gone by reference count alone, per scenario.
TOPS = {
    "editor_switch": {"EditorPane"},
    "session_switch": {"TerminalTab", "PanelDock", "EditorPane"},
}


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


def session_switch(win, tracked, n):
    """A tab put away by the one that takes its place, and the session shown
    again: the same agent, and the same shell in the panel."""
    yield from open_editor(win)
    tab = tab_of(win, A)
    if not tab.panel_shells():
        shell = tab.open_panel_shell()
        yield from until(lambda: shell.pty_id is not None)
        shell.run_command("sleep 86473")
        shell = None
    agent, shell_pty = tab.pty_id, tab.panel_shells()[0].pty_id
    yield from until(lambda: runs_in_shell(shell_pty))
    tracked.track_tree(tab)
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


SCENARIOS = {fn.__name__: fn for fn in (editor_switch, session_switch)}

run(SCENARIOS, TOPS)
