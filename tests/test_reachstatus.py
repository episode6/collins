# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`collins/reachstatus.py`: the service's word on routing, and what the
footer's Client access chip says of a session's commands."""

from __future__ import annotations

import ast
import re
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
        # One name for both kinds, and it is who serves the network.
        ({"exec": True, "net": True, "device": "laptop"}, False, 60.0, (OTHER, "")),
        ({"exec": True, "net": True, "device": "laptop"}, True, 60.0, (NOBODY, "")),
        ({"exec": True, "net": True, "device": "desk"}, False, SETTLE_S / 2, (NOBODY, "")),
    ],
)
def test_who_serves(event, lends, since, said) -> None:
    assert serving(event, lends, "desk", since) == said


@pytest.mark.parametrize(
    ("event", "lends", "since", "said"),
    [
        (None, True, 60.0, (NOBODY, "")),
        ({"net": True, "device": "desk"}, True, 60.0, (NOBODY, "")),
        ({"net": True, "exec": True, "device": "laptop"}, True, 60.0, (OTHER, "laptop")),
        ({"net": True, "device": "laptop"}, False, None, (OTHER, "laptop")),
        # The commands' server says nothing of the network.
        ({"net": False, "exec": True, "device": "laptop"}, True, 60.0, (WAITING, "")),
        ({"net": False, "exec": True, "device": "laptop"}, False, 60.0, (NOBODY, "")),
        ({"net": False}, True, SETTLE_S / 2, (NOBODY, "")),
    ],
)
def test_who_serves_the_network(event, lends, since, said) -> None:
    assert serving(event, lends, "desk", since, "net") == said


YES, NO = {"ready": True}, {"ready": False, "reason": "off"}
FOUND = ["192.168.1.0/24", "10.0.0.0/8"]
ROUTED = "Route this session's connections to 192.168.1.0/24, 10.0.0.0/8 through this device"
NONE_FOUND = "No networks found. Set them in Preferences."
CANNOT = "no {pasta}"
CANNOT_SAID = "The service's machine cannot do this: no {pasta}"


@pytest.mark.parametrize(
    ("word", "networks", "event", "box"),
    [
        (reachstatus.AVAILABLE, FOUND, YES, (True, ROUTED, False)),
        # Nothing to lend, or nobody has looked yet.
        (reachstatus.AVAILABLE, [], YES, (False, NONE_FOUND, False)),
        (reachstatus.AVAILABLE, None, YES, (False, "", False)),
        # The session was not launched able to route, for whatever reason: a
        # restart does it.
        (reachstatus.AVAILABLE, FOUND, NO, (False, ROUTED, True)),
        (reachstatus.AVAILABLE, FOUND, {"ready": False, "reason": "unavailable"}, (False, ROUTED, True)),
        (reachstatus.AVAILABLE, [], NO, (False, NONE_FOUND, True)),
        # Nor does a reason this window does not know hold one back.
        (reachstatus.AVAILABLE, FOUND, {"ready": False, "reason": "tired"}, (False, ROUTED, True)),
        # The service has not said yet.
        (reachstatus.AVAILABLE, FOUND, None, (False, ROUTED, False)),
        (reachstatus.AVAILABLE, FOUND, {}, (False, ROUTED, False)),
        (None, FOUND, None, (False, "", False)),
        (None, FOUND, NO, (False, "", False)),
        # Its machine cannot: no restart would help.
        (CANNOT, FOUND, NO, (False, CANNOT_SAID, False)),
        (CANNOT, FOUND, None, (False, CANNOT_SAID, False)),
        # Which is about a session to come, and none that routes already.
        (CANNOT, FOUND, YES, (True, ROUTED, False)),
        (CANNOT, [], YES, (False, NONE_FOUND, False)),
        (None, FOUND, YES, (True, ROUTED, False)),
    ],
)
def test_the_network_box(word, networks, event, box) -> None:
    assert reachstatus.network_box(word, networks, event) == box


STARTING = {"ready": False, "reason": "starting"}


@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("networks", [None, [], FOUND])
@pytest.mark.parametrize("word", [None, CANNOT, reachstatus.AVAILABLE])
def test_the_network_box_of_a_session_that_is_coming_up(word, networks, on) -> None:
    """The service launched it so, whatever it says of others or has not said
    yet: no restart, and a tick that can be taken back."""
    look = reachstatus.network_box(word, networks, STARTING, on=on)
    assert look == (on, "This session is still starting", False)
    # The screen before there is one says what a tick would do.
    upcoming = reachstatus.network_box(word, networks, None, upcoming=True, on=on)
    assert reachstatus.network_box(word, networks, STARTING, upcoming=True, on=on) == upcoming


@pytest.mark.parametrize(
    ("event", "starting"),
    [
        (STARTING, True),
        ({"reason": "starting"}, True),
        (None, False),
        ({}, False),
        (NO, False),
        ({"ready": False}, False),
        (YES, False),
        ({"ready": True, "reason": "starting"}, False),
        ({"ready": False, "reason": "failed"}, False),
        ({"ready": False, "reason": "unavailable"}, False),
    ],
)
def test_only_the_service_says_that_a_session_is_starting(event, starting) -> None:
    assert reachstatus.starting(event) is starting


def test_what_ends_the_wait_after_a_restart_is_no_word_on_the_old_agent() -> None:
    failed = {"ready": False, "reason": "failed"}
    for before in (failed, NO):
        stood = reachstatus.standing(before)
        for event in (YES, STARTING, {"ready": False, "reason": "unavailable"}):
            assert reachstatus.restart_told(event, stood), event
        for event in (NO, {}, {"ready": False}, {"commands": 1}):
            assert not reachstatus.restart_told(event, stood), event
    # The same again, some other field of it moved, is still the old launch.
    assert not reachstatus.restart_told({**failed, "commands": 1}, reachstatus.standing(failed))
    assert reachstatus.restart_told(failed, reachstatus.standing(NO))
    assert reachstatus.restart_told(failed, reachstatus.standing(None))


def test_the_wait_after_a_restart_outlasts_the_service_s() -> None:
    from collins.service import session

    assert reachstatus.RESTART_WAIT_S * 1000 > session.RESTART_POLL_MS * session.RESTART_GIVE_UP_TICKS


@pytest.mark.parametrize("event", [YES, NO, None, {}, STARTING])
@pytest.mark.parametrize("networks", [None, [], FOUND])
@pytest.mark.parametrize("word", [None, CANNOT, reachstatus.AVAILABLE])
def test_a_ticked_box_can_always_be_unticked(word, networks, event) -> None:
    """What stands under it is the case's own, but for a session a restart
    would help, where what was ticked is not in effect."""
    ticked = reachstatus.network_box(word, networks, event, on=True)
    unticked = reachstatus.network_box(word, networks, event)
    assert ticked.sensitive
    assert ticked.restart is unticked.restart is (event == NO and word == reachstatus.AVAILABLE)
    if ticked.restart:
        assert ticked.caption == "Not in effect until this session is restarted"
    else:
        assert ticked.caption == unticked.caption


@pytest.mark.parametrize(
    ("word", "networks", "movable"),
    [(reachstatus.AVAILABLE, FOUND, True), (reachstatus.AVAILABLE, [], False), (CANNOT, FOUND, False)],
)
@pytest.mark.parametrize("on", [False, True])
def test_the_network_box_of_a_session_to_come(word, networks, movable, on) -> None:
    """A tick there grants nothing yet, so there is none to take back."""
    for event in (None, YES):  # the machine's word stands whatever else was heard
        look = reachstatus.network_box(word, networks, event, upcoming=True, on=on)
        assert (look.sensitive, look.restart) == (movable, False)


@pytest.mark.parametrize(
    ("event", "said"),
    [
        (None, ""),
        ({}, ""),
        ({"streams": 2, "commands": 2}, ""),
        ({"streams": 3, "commands": 2}, "1 connection open"),
        ({"streams": 7}, "7 connections open"),
        ({"streams": "many", "commands": 1}, ""),
    ],
)
def test_the_connections_open(event, said) -> None:
    assert reachstatus.connections_open(event) == said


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
        # The two that are about the network, and say nothing of commands.
        ("reachchip", "_on_net_toggled", "client.set_session(pty, self._session(), net=box.get_active())"),
        ("reachchip", "_on_toggled", "box.get_active()"),
        ("reachnet", "follow", "self._client.set_session(pty, session, net=True)"),
        ("terminal", "_reach_start", "exec_"),
    ]


def test_only_the_boxs_own_handler_and_what_it_left_on_turn_the_network_on() -> None:
    """As above for the network, which is remembered: what `NetMemory` holds is
    the one other word there is, and only the box's handler and a grant that
    stands put anything in it (tests/test_reachnet.py)."""
    nets = []
    for path in sorted(Path(reachstatus.__file__).parent.rglob("*.py")):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(function, ast.FunctionDef):
                for call in ast.walk(function):
                    if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "set_session":
                        given = {word.arg: ast.unparse(word.value) for word in call.keywords}
                        nets.append((path.stem, function.name, given.get("net", "")))
    assert sorted(nets) == [
        ("app", "take_back_access", "False"),
        ("reachchip", "_on_net_toggled", "box.get_active()"),
        ("reachchip", "_on_toggled", ""),
        ("reachnet", "follow", "True"),
        ("terminal", "_reach_start", "net or memory.stored(session, pty)"),
    ]


def test_what_a_rows_mark_says() -> None:
    off = {"net": False, "exec": False, "routes": []}
    assert reachstatus.lent_sentences(off) == ""
    assert reachstatus.lent_sentences({**off, "exec": True}) == "This session can run commands on this device"
    net = {**off, "net": True, "routes": ["192.168.1.0/24", "10.0.0.0/8"]}
    reach = "This session can reach 192.168.1.0/24, 10.0.0.0/8 through this device"
    # Its first offer is still to go out, or this device is on no network now.
    unnamed = "This session can reach this device's networks"
    assert reachstatus.lent_sentences({**net, "routes": []}) == unnamed
    plain = "Network is on for this session, which was not launched able to use it"
    assert reachstatus.lent_sentences(net, usable=False) == plain
    assert reachstatus.lent_sentences({**off, "exec": True}, usable=False).endswith("commands on this device")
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
    is lent, a pty's row in the table moving, and one out of it for too long
    (D33). A transcript that goes takes nothing back: its session has ended."""
    package = Path(reachstatus.__file__).parent
    callers = {"withdraw_put_away": []}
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
    assert [ast.unparse(default) for default in start.args.defaults] == ["False", "False"]
    handed = [
        (function.name, [ast.unparse(arg) for arg in (*call.args, *(k.value for k in call.keywords))])
        for function in ast.walk(terminal)
        if isinstance(function, ast.FunctionDef)
        for call in ast.walk(function)
        if isinstance(call, ast.Call) and ast.unparse(call.func) == "self._reach_start"
    ]
    assert sorted(handed) == [
        ("_service_attach", []),
        ("_service_spawn", ["ahead.net", "ahead.exec"]),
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
                if stored and node.attr in ("_ahead", "_ahead_net"):
                    sets.append((path.stem, function.name, node.attr))
    assert sorted(sets) == [
        ("reachchip", "__init__", "_ahead"),
        ("reachchip", "__init__", "_ahead_net"),
        ("reachchip", "_on_net_toggled", "_ahead_net"),
        ("reachchip", "_on_toggled", "_ahead"),
        ("reachchip", "forget", "_ahead"),
        ("reachchip", "forget", "_ahead_net"),
        ("reachchip", "take_ahead", "_ahead"),
        ("reachchip", "take_ahead", "_ahead_net"),
    ]


ALL_CAPS = {"shells", "reach", "reach-shell"}


@pytest.mark.parametrize(
    "local, caps, event, net, offered",
    [
        (False, ALL_CAPS, {"ready": True}, True, True),
        (True, ALL_CAPS, {"ready": True}, True, False),  # nothing to lend a machine by itself
        (False, ALL_CAPS - {"reach-shell"}, {"ready": True}, True, False),  # it would start a plain shell
        (False, ALL_CAPS - {"reach"}, {"ready": True}, True, False),
        (False, ALL_CAPS - {"shells"}, {"ready": True}, True, False),
        (False, ALL_CAPS, {"ready": False, "reason": "starting"}, True, False),
        (False, ALL_CAPS, {}, True, False),
        (False, ALL_CAPS, {"ready": 1}, True, False),
        (False, ALL_CAPS, None, True, False),  # nothing heard of the session yet
        (False, ALL_CAPS, {"ready": True, "net": True}, False, False),  # another client's network
    ],
)
def test_when_a_network_terminal_can_be_opened(local, caps, event, net, offered) -> None:
    assert reachstatus.shell_offer(local, caps, event, net) is offered


@pytest.mark.parametrize(
    "local, listed, dropped",
    [
        (True, True, True),
        (True, False, False),  # the list failed: one that runs would go with those that are gone
        (False, True, False),  # it waits: this window can start another
        (False, False, False),
    ],
)
def test_when_a_gone_network_terminal_s_page_is_dropped(local, listed, dropped) -> None:
    assert reachstatus.drops_gone_page(local, listed) is dropped


def test_the_refusals_of_a_network_terminal_are_the_service_s() -> None:
    """Kept here for the catalogue alone: the page shows what the service says."""
    from collins.service import reach

    said = {getattr(reach, name) for name in dir(reach) if re.fullmatch(r"REACH_SHELL_\w+_MSGID", name)}
    assert len(said) == 4
    assert set(reachstatus.SHELL_REFUSALS) == said
