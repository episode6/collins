# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The counts and sentences of `collins.archiverules`."""

from __future__ import annotations

from types import SimpleNamespace

from collins import apilink, archiverules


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
    # One with no name to say.
    assert archiverules.archived_title(1, 1) == "Stopped and archived 1 session"
    assert archiverules.archived_title(1, 0) == "Archived 1 session"


def test_what_stop_them_says():
    assert archiverules.stopped_title(3) == "Stopped 3 archived sessions"
    assert archiverules.stopped_title(1) == "Stopped 1 archived session"
    assert archiverules.stopped_title(2, 1) == "Archived sessions stopped: 2. Still running: 1"


def test_an_answer_that_was_lost_is_no_refusal():
    lost = archiverules.lost_answer(dict.fromkeys(("a", "b"), apilink.ANSWER_LOST_MSGID))
    assert lost[0] == "The service did not answer"
    assert "it is not known whether anything was removed" in lost[1]
    # Never sent, or refused: those files stand, and the reason is the reason.
    assert archiverules.lost_answer({"a": "Not connected to the service"}) is None
    assert archiverules.lost_answer({"a": "The session is still running"}) is None
    assert archiverules.lost_answer({}) is None


def test_the_names_and_how_many_more():
    names = [f"s{n}" for n in range(12)]
    assert archiverules.names_list(names[:2]) == "s0\ns1"
    assert archiverules.names_list(names[:10]).splitlines() == names[:10]
    assert archiverules.names_list(names).splitlines() == [*names[:10], "and 2 more"]


# -- background agents ----------------------------------------------------------------

TREE = "/src/app/.claude/worktrees/fix"
ASK = (
    "“Fix it” runs as a Claude background agent (/bg). Collins does not fully support "
    "/bg agents: the CLI stops it, and may delete its worktree."
)
CLEAN = {
    "job": "ab12", "cwd": TREE, "worktree": TREE, "dirty": False, "shared": False, "finished": False,
    "can_stop": True,
}


def test_the_agent_off_the_services_check():
    assert archiverules.agent_of(True, CLEAN) == archiverules.Agent(worktree=TREE)
    assert archiverules.agent_of(True, {**CLEAN, "worktree": None}) == archiverules.Agent()
    assert archiverules.agent_of(True, {**CLEAN, "job": None}) is None  # none runs any more
    over = archiverules.agent_of(True, {**CLEAN, "shared": True, "finished": True})
    assert over == archiverules.Agent(worktree=TREE, shared=True, finished=True)


def test_an_agent_nobody_can_tell_about_cannot_be_stopped():
    unread = {**CLEAN, "job": None, "can_stop": False, "error": "The list could not be read"}
    agent = archiverules.agent_of(True, unread)
    assert not agent.can_stop and archiverules.agent_stands(agent) == "The list could not be read"
    failed = archiverules.agent_of(False, {}, "The connection to the service was lost")
    assert archiverules.agent_stands(failed) == "The connection to the service was lost"
    # An answer that leaves something out says yes to nothing.
    for missing in ("dirty", "shared", "can_stop"):
        short = {key: value for key, value in CLEAN.items() if key != missing}
        agent = archiverules.agent_of(True, short)
        assert agent.dirty if missing == "dirty" else archiverules.agent_stands(agent)
    assert archiverules.agent_of(True, {}) is not None


def test_what_is_asked_before_an_agent_is_stopped():
    said = archiverules.agent_sentence
    assert said("Fix it", archiverules.Agent()) == ASK
    assert said("Fix it", archiverules.Agent(TREE)) == (
        f"{ASK}\n\n{TREE} may be deleted. Its branch stays."
    )
    assert said("Fix it", archiverules.Agent(TREE, dirty=True)) == (
        f"{ASK}\n\n{TREE} has uncommitted changes. They are lost if the CLI deletes the worktree."
    )


def test_what_is_asked_before_several_are():
    said = archiverules.agents_sentence
    clean, dirty = archiverules.Agent(TREE), archiverules.Agent(TREE, dirty=True)
    two = (
        "Background agents (/bg) among them: 2. Collins does not fully support /bg agents: "
        "the CLI stops each, and may delete its worktree."
    )
    assert said([]) == ""
    assert said([clean, archiverules.Agent()]) == two
    assert said([clean, dirty]) == f"{two}\n\nWorktrees with uncommitted changes: 1."


def test_why_an_agent_stays():
    stands = archiverules.agent_stands
    shared = f"Not stopped: another session is working in {TREE}."
    assert stands(archiverules.Agent(TREE, dirty=True)) == ""
    assert stands(archiverules.Agent(TREE, shared=True)) == shared
    assert stands(archiverules.Agent(TREE, shared=True, can_stop=False, why="no")) == shared
    finished = (
        f"Not stopped: a finished background agent is still listed in {TREE}. Remove it in the "
        "CLI's agent view, or archive the session and leave the agent running."
    )
    assert stands(archiverules.Agent(TREE, shared=True, finished=True)) == finished
    assert stands(archiverules.Agent(TREE, shared=True, finished=True, can_stop=False)) == finished
    assert stands(archiverules.Agent(can_stop=False)) == "Collins cannot stop this background agent."


def test_only_an_archive_can_go_on_without_the_stop():
    said_no = archiverules.Agent(can_stop=False, why="The CLI said no")
    archiving = archiverules.cannot_stop_sentence(said_no, True)
    assert archiving == (
        "Collins cannot stop this background agent. Stop it with the CLI first, or archive "
        "the session and leave the agent running.\n\nThe CLI said no"
    )
    assert archiverules.cannot_stop_sentence(archiverules.Agent(can_stop=False), False) == (
        "Collins cannot stop this background agent. Stop it with the CLI first."
    )


def test_a_stop_nobody_knows_the_end_of_is_not_said_to_have_failed():
    agent = archiverules.not_stopped(archiverules.Agent(TREE), False, {"unsure": True}, "No telling")
    assert agent.unsure and archiverules.agent_stands(agent) == "No telling"
    assert archiverules.cannot_stop_sentence(agent, True) == (
        "No telling\n\nLook for it in the CLI's agent view, or archive the session anyway."
    )
    assert archiverules.cannot_stop_sentence(agent, False) == (
        "No telling\n\nLook for it in the CLI's agent view."
    )
    known = archiverules.not_stopped(archiverules.Agent(TREE), False, {}, "It said no")
    assert not (known.entering or known.unsure)
    assert archiverules.not_stopped_heading([known]) == "Background agent not stopped"
    assert archiverules.not_stopped_heading([]) == "Background agent not stopped"
    assert archiverules.not_stopped_heading([known, agent]) == "Background agent may still be running"


def test_an_agent_a_session_on_its_way_in_may_follow_is_not_stopped_yet():
    """The refusal's own words, over a heading that says nothing was tried."""
    agent = archiverules.not_stopped(archiverules.Agent(TREE), True, {"entering": True}, "In a moment")
    assert agent.entering and not (agent.shared or agent.unsure or agent.can_stop)
    assert archiverules.agent_stands(agent) == "In a moment"
    assert archiverules.not_stopped_heading([agent]) == "Background agent not stopped"
    assert not archiverules.not_stopped(archiverules.Agent(TREE), False, {"entering": True}, "x").entering


def test_only_the_look_at_the_worktree_says_that_another_session_works_there():
    agent, path = archiverules.Agent(TREE), {"path": TREE}
    shared = archiverules.agent_stands(archiverules.not_stopped(agent, True, path, "x"))
    assert shared == f"Not stopped: another session is working in {TREE}."
    over = archiverules.not_stopped(agent, True, {**path, "finished": True}, "x")
    assert over.shared and over.finished and "finished background agent" in archiverules.agent_stands(over)
    for refused, args in ((True, {}), (False, {}), (False, path), (True, {"unsure": True})):
        other = archiverules.not_stopped(agent, refused, args, "Not connected to the service")
        assert not other.shared and not other.can_stop
        assert archiverules.agent_stands(other) == "Not connected to the service"


def test_a_project_that_stays_says_what_was_stopped_and_what_was_not():
    assert archiverules.project_stays("Bad: no", []) == "Bad: no\n\nThe project was not archived."
    assert archiverules.project_stays("Bad: no\nWorse: no", ["One", "Two"]) == (
        "Background agents that were stopped: 2.\nOne\nTwo\n\n"
        "Bad: no\nWorse: no\n\nThe project was not archived."
    )


def test_a_worktree_the_cli_took():
    assert archiverules.removed_title([TREE]) == "The CLI removed worktree fix; its branch stays"
    assert archiverules.removed_title([TREE, "/b"]) == (
        "The CLI removed 2 worktrees; their branches stay"
    )


def test_the_reasons_go_by_name():
    assert archiverules.reasons({"a" * 36: "Fix it"}, {"a" * 36: "no", "b" * 36: "nor"}) == (
        "Fix it: no\nbbbbbbbb: nor"
    )
