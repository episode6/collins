# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The variables of a session, read and expanded (collins.sessionenv)."""

import socket

import pytest

from collins import sessionenv as env
from collins.api import protocol
from collins.service import core


def test_lines_are_read_in_order_and_a_later_one_replaces():
    lines = ["A=1", "", "   ", "# a note", "  B=two words ", "A=3", "C=", "D=x=y;z"]
    assert env.parse_lines(lines) == [("B", "two words "), ("A", "3"), ("C", ""), ("D", "x=y;z")]
    assert env.problems(lines) == []


@pytest.mark.parametrize(
    "line",
    [
        "NOEQUALS", "=x", "1A=x", "A-B=x", "A B=x", "A =x", "É=x", "export A=x",
        "A=line\nbreak", "A=nul\0", "A=esc\x1b[2J", "A=cr\r", "A=\udc80", "# note\nB=1",
        "A=" + "x" * (env.VALUE_MAX + 1), "N" * (env.NAME_MAX + 1) + "=1",
    ],
)  # fmt: skip
def test_a_line_that_is_no_variable_is_handed_back(line):
    assert env.parse_lines(["B=1", line]) == [("B", "1")]
    assert env.problems(["B=1", line]) == [line]
    assert env.clean(["B=1", line]) == (["B=1"], [line])


def test_what_a_value_may_hold():
    for value in ("x" * env.VALUE_MAX, "tab\there", "ünï ☃", "$HOME ~ {other} %s", "'\""):
        assert env.parse_lines([f"A={value}"]) == [("A", value)]


@pytest.mark.parametrize(
    "name",
    [
        "COLLINS_REACH_SOCKET", "COLLINS_", "COLLINS_ANYTHING", "NOTIFY_SOCKET", "INVOCATION_ID",
        "JOURNAL_STREAM", "XDG_RUNTIME_DIR", "HOME", "USER", "LOGNAME", "SHELL",
    ],
)  # fmt: skip
def test_no_line_sets_a_protected_name(name):
    assert env.is_protected(name)
    assert env.parse_lines([f"{name}=/x", f"  {name}=/x"]) == []
    assert env.problems([f"{name}=/x"]) == [f"{name}=/x"]


def test_what_the_service_strips_is_protected_and_path_is_not():
    assert all(env.is_protected(name) for name in core.SPAWN_ENV_STRIPPED)
    assert env.parse_lines(["PATH=/a:/b", "SSH_AUTH_SOCK=/s", "HOMEDIR=/h"]) == [
        ("PATH", "/a:/b"), ("SSH_AUTH_SOCK", "/s"), ("HOMEDIR", "/h"),
    ]  # fmt: skip


def test_a_list_is_bounded_and_what_is_replaced_makes_room():
    many = [f"V{n}=x" for n in range(env.ENTRIES_MAX + 2)]
    assert len(env.parse_lines(many)) == env.ENTRIES_MAX
    assert env.problems(many) == many[-2:]
    full = many[: env.ENTRIES_MAX]
    assert env.parse_lines([*full, "V0=again"])[-1] == ("V0", "again")
    # Comments count toward the lines, not toward the variables.
    notes = [f"# {n}" for n in range(env.LINES_MAX)]
    assert env.clean([*notes, "A=1"]) == (notes, ["A=1"])
    big = [f"B{n}=" + "x" * 4000 for n in range(20)]
    kept, dropped = env.clean(big)
    assert sum(len(line) for line in kept) <= env.LIST_BYTES_MAX and dropped == big[len(kept):]
    assert env.LINES_MAX <= protocol.ENV_LINES_MAX
    assert env.NAME_MAX + 1 + env.VALUE_MAX <= protocol.ENV_LINE_MAX


def test_a_line_longer_than_the_wire_takes_is_dropped():
    note, padded = "#" * env.LINE_MAX, " " * (env.LINE_MAX - 3) + "A=1"
    assert env.clean([note, padded]) == ([note, padded], [])
    assert env.clean(["B=1", note + "#", " " + padded]) == (["B=1"], [note + "#", " " + padded])


def test_the_line_bound_is_the_wires():
    assert env.LINE_MAX == protocol.ENV_LINE_MAX


def test_the_dialogs_text_splits_at_newlines_alone():
    lines = ["A=one\x85two\u2028three\u2029four", "# why", "B= x "]
    assert env.clean(lines) == (lines, [])
    assert env.text_lines("\n".join(lines)) == lines
    assert env.text_lines("A=1\r\n\r\n  \nB=2\r\n") == ["A=1", "B=2"]
    assert env.text_lines("") == []


@pytest.mark.parametrize("junk", [None, True, 3, "A=1", {"A": "1"}, [1, None, ["A=1"], {"A": 1}]])
def test_what_is_no_list_of_lines_is_no_variables(junk):
    assert env.clean(junk) == ([], [])
    assert env.build(junk, junk, junk, ready=True, port=1, session="s") == {}


def test_only_the_two_tokens_are_replaced_and_once():
    assert env.expand("{port}/{session}/{port}", port=4000, session="sid") == "4000/sid/4000"
    assert env.expand("{ports} { port } ${port} {} {PORT} %s $HOME", port=7, session="s") == (
        "{ports} { port } $7 {} {PORT} %s $HOME"
    )
    # What a token brings in is not read again.
    assert env.expand("{session}", port=7, session="{port}") == "{port}"


def test_the_three_lists_go_over_one_another():
    default, reach, own = ["A=d", "B=d", "C=d"], ["B=r", "C=r", "D=r"], ["C=o"]
    built = {"A": "d", "B": "d", "C": "o"}
    assert env.build(default, reach, own, ready=False, port=0, session="s") == built
    assert env.build(default, reach, own, ready=True, port=0, session="s") == {
        "A": "d", "B": "r", "C": "o", "D": "r",
    }  # fmt: skip


def test_a_variable_whose_session_is_unknown_is_left_out():
    lines = ["DATA_DIR=/srv/{session}", "BOTH={session}:{port}", "PLAIN=1"]
    assert env.build(lines, [], [], ready=False, port=7, session="") == {"PLAIN": "1"}
    assert env.build(lines, [], [], ready=False, port=7, session="abc") == {
        "DATA_DIR": "/srv/abc", "BOTH": "abc:7", "PLAIN": "1",
    }  # fmt: skip
    # A line of the session's own that is left out does not uncover the one under it.
    assert env.build(["A=1"], [], ["A={session}"], ready=False, port=0, session="") == {}


def test_a_port_is_asked_for_only_by_what_applies():
    assert env.needs_port([], ["P={port}"], [], ready=True)
    assert not env.needs_port([], ["P={port}"], [], ready=False)
    assert not env.needs_port(["P={port}"], [], ["P=5037"], ready=False)
    assert not env.needs_port(["# {port}"], [], [], ready=False)
    # None to be had: the variable is left out, not told a port of 0.
    assert env.build(["P={port}", "A=1"], [], [], ready=False, port=0, session="s") == {"A": "1"}


def test_a_picked_port_is_free_and_nobody_elses(monkeypatch):
    port = env.pick_port()
    assert env.valid_port(port)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))

    class Fake:
        given = iter([5001, 5002, 5003])

        def bind(self, address):
            assert address == ("127.0.0.1", 0)
            self.port = next(Fake.given)

        def getsockname(self):
            return ("127.0.0.1", self.port)

        def close(self):
            pass

    monkeypatch.setattr(env.socket, "socket", lambda *_a: Fake())
    assert env.pick_port({5001, 5002}) == 5003

    def refuse(*_args):
        raise OSError("no sockets")

    monkeypatch.setattr(env.socket, "socket", refuse)
    assert env.pick_port() == 0


@pytest.mark.parametrize("port", [0, -1, 65536, True, "80", 80.0, None])
def test_what_is_no_port(port):
    assert not env.valid_port(port)


def test_a_list_on_one_line():
    assert env.split_text("A=1; B=two words; D ; ") is None
    assert env.split_text("A=1; B=x;y; C=") == ["A=1", "B=x;y", "C="]
    assert env.split_text("  ") == [] and env.split_text(";") == [] and env.split_text("A=1;") == ["A=1"]
    assert env.split_text("HOME=/x") is None
    assert env.join_text(["A=1", "B=x;y"]) == "A=1; B=x;y"
    assert env.split_text(env.join_text(["A=1", "B=x;y"])) == ["A=1", "B=x;y"]


@pytest.mark.parametrize("value", ["a; b", "a;\tb", "a;", "; "])
def test_a_value_with_a_separator_in_it_does_not_round_trip(value):
    assert not env.fits_text([f"A={value}"])
    assert not env.fits_text(["B=1", f"A={value}"])


def test_what_the_one_line_shows_as_it_is():
    for lines in ([], ["A=a;b", "B={port}"], ["# why", "A="], ["A=1", "nope"]):
        assert env.fits_text(lines), lines
    # White space at a value's end is lost on the line.
    assert not env.fits_text(["A=1 "])
