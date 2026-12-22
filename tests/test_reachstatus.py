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
        (UNSERVED, False, 60.0, (NOBODY, "")),
        # Another window on a device of this name; not this one's own offer,
        # just taken back.
        ({"exec": True, "device": "desk"}, False, 60.0, (OTHER, "desk")),
        ({"exec": True, "device": "desk"}, False, None, (OTHER, "desk")),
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


def test_only_the_boxs_own_handler_turns_commands_on() -> None:
    """The window grants a session this device in one place, the handler of
    the box the person ticks; every other call says off (D3, I-client)."""
    calls = []
    for path in sorted(Path(reachstatus.__file__).parent.rglob("*.py")):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "set_session":
                    given = {word.arg: ast.unparse(word.value) for word in node.keywords}
                    calls.append((path.stem, function.name, given.get("exec_")))
    assert sorted(calls) == [
        ("reachchip", "_on_toggled", "box.get_active()"),
        ("terminal", "_reach_start", "False"),
    ]
