# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The counts and sentences of `collins.archiverules`."""

from __future__ import annotations

from types import SimpleNamespace

from collins import archiverules


def _row(running=False, busy=False):
    return SimpleNamespace(running=running, busy=busy)


def test_the_counts_come_off_the_rows():
    assert archiverules.running_counts([]) == (0, 0)
    rows = [_row(True, True), _row(True), _row(), _row(False, True)]
    # The last is a background agent's: busy, and nothing an archive ends.
    assert archiverules.running_counts(rows) == (2, 1)


def test_nothing_running_has_nothing_to_say():
    assert archiverules.stop_sentence(0, 0) == ""
    assert archiverules.trash_sentence(1, 0, 0) == ""
    assert archiverules.trash_sentence(4, 0, 0) == ""


def test_what_will_be_stopped():
    said = "Running sessions that will be stopped: 3. Working right now: 1."
    assert archiverules.stop_sentence(3, 1) == said
    assert archiverules.trash_sentence(7, 3, 1) == said
    assert (
        archiverules.trash_sentence(1, 1, 1) == "The session is running and will be stopped first."
    )


def test_the_toast_says_what_was_stopped():
    assert archiverules.archived_title(1, 0, "Fix it") == "Archived “Fix it”"
    assert archiverules.archived_title(1, 1, "Fix it") == "Stopped and archived “Fix it”"
    assert archiverules.archived_title(5, 0) == "Archived 5 sessions"
    assert archiverules.archived_title(5, 2) == "Archived 5 sessions, stopped 2"


def test_the_names_and_how_many_more():
    names = [f"s{n}" for n in range(12)]
    assert archiverules.names_list(names[:2]) == "s0\ns1"
    assert archiverules.names_list(names[:10]).splitlines() == names[:10]
    assert archiverules.names_list(names).splitlines() == [*names[:10], "and 2 more"]
