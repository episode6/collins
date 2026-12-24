# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`collins/reachstatus.py`: the service's word on routing, and what the
footer's Client access chip says of a session's commands."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from collins import reachstatus
from collins.reachstatus import NOBODY, OTHER, SETTLE_S, WAITING, serving


@pytest.fixture(autouse=True)
def clean():
    reachstatus.reset()
    yield
    reachstatus.reset()


def test_the_word_is_told_when_it_moves() -> None:
    heard = []
    stop = reachstatus.listen(heard.append)
    assert reachstatus.service_reach() is None
    reachstatus.set_service_reach("not here")
    reachstatus.set_service_reach("not here")
    reachstatus.set_service_reach(reachstatus.AVAILABLE)
    stop()
    reachstatus.set_service_reach(None)
    assert heard == ["not here", reachstatus.AVAILABLE]


@pytest.mark.parametrize("word", ["", 3, True, None, ["available"]])
def test_anything_but_a_word_is_none(word) -> None:
    reachstatus.set_service_reach("not here")
    reachstatus.set_service_reach(word)
    assert reachstatus.service_reach() is None


def test_a_listener_that_fails_costs_the_others_nothing() -> None:
    heard = []
    reachstatus.listen(lambda _word: 1 / 0)
    reachstatus.listen(heard.append)
    reachstatus.set_service_reach("not here")
    assert heard == ["not here"]


SERVED = {"exec": True, "device": "laptop"}
UNSERVED = {"exec": False, "device": ""}


@pytest.mark.parametrize(
    ("event", "lends", "since", "said"),
    [
        # Before the first event nobody is known, whatever this device does.
        (None, False, None, (NOBODY, "")),
        (None, True, 60.0, (NOBODY, "")),
        # This device lends itself and serves.
        ({"exec": True, "device": "desk"}, True, 60.0, (NOBODY, "")),
        # Another does, whether or not this one lends too.
        (SERVED, False, None, (OTHER, "laptop")),
        (SERVED, True, None, (OTHER, "laptop")),
        (SERVED, True, 60.0, (OTHER, "laptop")),
        # A client with no name still serves.
        ({"exec": True, "device": ""}, False, None, (OTHER, "")),
        ({"exec": True}, False, None, (OTHER, "")),
        # A network served by another device is not its commands.
        ({"exec": False, "net": True, "device": "laptop"}, False, None, (NOBODY, "")),
        # This device lends itself and the service uses nobody...
        (UNSERVED, True, SETTLE_S, (WAITING, "")),
        # ...which is not said while the answer to the tick is on its way.
        (UNSERVED, True, SETTLE_S / 2, (NOBODY, "")),
        # ...nor, for however long, while the offer waits for its channel.
        (UNSERVED, True, None, (NOBODY, "")),
        (UNSERVED, False, 60.0, (NOBODY, "")),
        # Another window on a device of this name; not this one's own offer,
        # just taken back.
        ({"exec": True, "device": "desk"}, False, 60.0, (OTHER, "desk")),
        ({"exec": True, "device": "desk"}, False, None, (NOBODY, "")),
        ({"exec": True, "device": "desk"}, False, SETTLE_S / 2, (NOBODY, "")),
        # A word that is no yes is a no.
        ({"exec": 1, "device": "laptop"}, False, None, (NOBODY, "")),
    ],
)
def test_who_serves(event, lends, since, said) -> None:
    assert serving(event, lends, "desk", since) == said


def test_a_devices_name_is_shown_as_one_line_of_text() -> None:
    who, name = serving({"exec": True, "device": "lap\u202etop\n<b>"}, False, "desk")
    assert (who, name) == (OTHER, "laptop <b>")


def test_an_argv_is_one_printable_line() -> None:
    line = reachstatus.shown_argv(["sh", "-c", "a\nb\x1b[31m\u202e", "\udcff", "é"])
    assert line == "sh -c a\ufffdb\ufffd[31m\ufffd \ufffd é"
    assert reachstatus.shown_argv([]) == ""


def test_the_rows_are_the_last_ten_cut() -> None:
    log = [{"at": n, "argv": ["echo", str(n)], "code": 0} for n in range(12)]
    log.append({"at": 12, "argv": ["x" * 80], "code": None})
    rows = reachstatus.command_rows(log)
    assert len(rows) == reachstatus.ROWS_MAX
    assert rows[0] == ("echo 3", "echo 3", 0)
    line, whole, code = rows[-1]
    assert (len(line), line[-1], whole, code) == (reachstatus.ARGV_CHARS, "…", "x" * 80, None)
    exact = "y" * reachstatus.ARGV_CHARS
    assert reachstatus.command_rows([{"at": 0, "argv": [exact], "code": 1}]) == [(exact, exact, 1)]
    assert reachstatus.command_rows([]) == []


def _set_session_calls(node: ast.AST, module: str, inside: str = "") -> list[tuple]:
    """Every place under *node* that names `set_session`, by the innermost
    function, class or module it stands in: a call with its `exec_` (its whole
    text when that is not spelled out), and one handed on without being
    called."""
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        inside = node.name
    found, below = [], list(ast.iter_child_nodes(node))
    if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "set_session":
        given = {word.arg: ast.unparse(word.value) for word in node.keywords}
        found.append((module, inside, given.get("exec_", ast.unparse(node))))
        below.remove(node.func)
    elif isinstance(node, ast.Attribute) and node.attr == "set_session":
        found.append((module, inside, ast.unparse(node)))
    for child in below:
        found += _set_session_calls(child, module, inside)
    return found


def test_the_walk_misses_no_place_a_grant_can_stand() -> None:
    source = """
c.set_session(1, None, exec_=A)
class K:
    c.set_session(1, None, exec_=B)
    async def f(self):
        c.set_session(1, None, **C)
        later(c.set_session, 1)
"""
    assert _set_session_calls(ast.parse(source), "m") == [
        ("m", "", "A"),
        ("m", "K", "B"),
        ("m", "f", "c.set_session(1, None, **C)"),
        ("m", "f", "c.set_session"),
    ]


def test_only_the_boxs_own_handler_turns_commands_on() -> None:
    """The window grants a session this device in one place, the handler of
    the box the person ticks; every other call says off (D3, I-client), but for
    the first attach of a session started from the new-chat screen, which says
    what the person ticked there (`ReachChip.take_ahead`)."""
    calls = []
    for path in sorted(Path(reachstatus.__file__).parent.rglob("*.py")):
        calls += _set_session_calls(ast.parse(path.read_text(encoding="utf-8")), path.stem)
    assert sorted(calls) == [
        ("app", "take_back_access", "False"),
        ("reachchip", "_on_toggled", "box.get_active()"),
        ("terminal", "_reach_start", "exec_"),
    ]


def test_what_a_rows_mark_says() -> None:
    off = {"net": False, "exec": False, "routes": []}
    assert reachstatus.lent_sentences(off) == ""
    assert reachstatus.lent_sentences({**off, "exec": True}) == "This session can run commands on this device"
    net = {**off, "net": True, "routes": ["192.168.1.0/24", "10.0.0.0/8"]}
    reach = "This session can reach 192.168.1.0/24, 10.0.0.0/8 through this device"
    assert reachstatus.lent_sentences(net) == reach
    both = reachstatus.lent_sentences({**net, "exec": True})
    assert both.split("\n") == [reach, "This session can run commands on this device"]


@pytest.mark.parametrize(
    "archived, projects, rows, tabs, taken",
    [
        ({"a"}, (), (), (), [1]),  # no row and no tab
        ({"a"}, (), {"a"}, (), []),  # the archive is shown
        ({"a"}, (), (), {1}, []),  # a tab shows it
        ((), (), (), (), []),  # not archived: a row still to arrive
        ((), {"alpha"}, {"b"}, (), [1]),  # its project was; b's row is listed
        ((), {"alpha"}, (), (), [1, 2]),
        ({"a", "b", "new"}, {"alpha"}, (), (), [1, 2]),  # never a pty with no id
    ],
)
def test_what_is_put_away_with_no_place_left_is_taken_back(archived, projects, rows, tabs, taken) -> None:
    lent = {1: "a", 2: "b", 3: "unknown", 4: None}
    project = {"a": "alpha", "b": "alpha"}  # what the mirror knows
    assert taken == reachstatus.put_away_ptys(
        lent,
        put_away=lambda session: session in archived or project.get(session) in projects,
        listed=lambda session: session in rows,
        shown=lambda pty: pty in tabs,
    )


@pytest.mark.parametrize(
    "left, tabs, taken",
    [
        ({1: 71.0}, (), []),  # out of the table for 29 s
        ({1: 70.0}, (), [1]),
        ({1: 70.0, 2: 10.0}, {1}, [2]),  # a tab shows the first
        ({}, (), []),  # back in the table
        ({3: 0.0}, (), []),  # lent nothing
    ],
)
def test_a_pty_out_of_the_table_that_nothing_shows_is_taken_back(left, tabs, taken) -> None:
    assert reachstatus.REACH_LEFT_S == 30.0
    assert taken == reachstatus.left_ptys([1, 2], left, now=100.0, shown=lambda pty: pty in tabs)


def test_what_is_lent_is_looked_at_wherever_its_last_place_can_go() -> None:
    """An archive, a refresh of the list, a tab that detaches, a change of what
    is lent, a pty's row in the table moving, and one out of it for too long;
    a transcript that went takes it back outright (D33)."""
    package = Path(reachstatus.__file__).parent
    callers = {"withdraw_put_away": [], "withdraw_forgotten": []}
    for module in ("app", "window"):
        for function in ast.walk(ast.parse((package / f"{module}.py").read_text(encoding="utf-8"))):
            if isinstance(function, ast.FunctionDef):
                for call in ast.walk(function):
                    if isinstance(call, ast.Call) and getattr(call.func, "attr", "") in callers:
                        callers[call.func.attr].append((module, function.name))
    assert callers == {
        "withdraw_put_away": [
            ("app", "_on_running_changed"),
            ("app", "_on_store_refreshed"),
            ("app", "_on_session_archived"),
            ("app", "_sync_lent"),
            ("app", "_on_left_due"),
            ("window", "_on_close_page"),
        ],
        "withdraw_forgotten": [("window", "_forget_on_device")],
    }


def test_only_the_end_of_a_pty_ends_what_it_is_lent() -> None:
    """A tab forgets what it lent at its pty's exit and at the close that ends
    it, never at a detach (D29); and a child's inheritance, the one record
    nobody ticked, is asked for by the app's `reach` listener alone."""
    package = Path(reachstatus.__file__).parent
    terminal = ast.parse((package / "terminal.py").read_text(encoding="utf-8"))
    forgets = [
        function.name
        for function in ast.walk(terminal)
        if isinstance(function, ast.FunctionDef)
        for call in ast.walk(function)
        if isinstance(call, ast.Call) and ast.unparse(call.func) == "self._reach_forget"
    ]
    assert sorted(forgets) == ["_on_pty_exited", "release_pty"]
    named = {
        path.stem: count
        for path in sorted(package.rglob("*.py"))
        if (count := path.read_text(encoding="utf-8").count(".child_started"))
    }
    assert named == {"app": 1}
    assert 'link.on("reach", self.reach_client.child_started)' in (package / "app.py").read_text("utf-8")


def test_a_tick_ahead_is_the_persons_and_only_a_spawn_spends_it() -> None:
    """`_reach_start` says off unless it is handed `take_ahead`, once, by the
    spawn; and what that answers is set by the box's own handler alone."""
    package = Path(reachstatus.__file__).parent
    terminal = ast.parse((package / "terminal.py").read_text(encoding="utf-8"))
    start = next(n for n in ast.walk(terminal) if isinstance(n, ast.FunctionDef) and n.name == "_reach_start")
    assert [ast.unparse(default) for default in start.args.defaults] == ["False"]
    handed = [
        (function.name, [ast.unparse(arg) for arg in (*call.args, *(k.value for k in call.keywords))])
        for function in ast.walk(terminal)
        if isinstance(function, ast.FunctionDef)
        for call in ast.walk(function)
        if isinstance(call, ast.Call) and ast.unparse(call.func) == "self._reach_start"
    ]
    assert sorted(handed) == [
        ("_service_attach", []),
        ("_service_spawn", ["ahead"]),
        ("reattach", []),
    ]
    assert [
        ast.unparse(node.value)
        for node in ast.walk(terminal)
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "ahead"
    ] == ["self._reach_chip.take_ahead()"]
    sets = []
    for path in sorted(package.rglob("*.py")):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef):
                continue
            for node in ast.walk(function):
                stored = isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
                if stored and node.attr == "_ahead":
                    sets.append((path.stem, function.name))
    assert sorted(sets) == [
        ("reachchip", "__init__"),
        ("reachchip", "_on_toggled"),
        ("reachchip", "forget"),
        ("reachchip", "take_ahead"),
    ]
