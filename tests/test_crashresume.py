# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`collins.crashresume`: which interruption a start finds, the sessions it
took, the plan of them and the loop guard (~/specs/collins/
resume-after-crash.md §3.4 to §3.6), and what a transcript says its session was
doing (§3.8)."""

import itertools
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from collins import crashresume

BOOT, OTHER = "0d7c1f1e-0000-4000-8000-000000000001", "0d7c1f1e-0000-4000-8000-000000000002"
WORDS = ("same", "replaced", "started-stale", "started-clean", "none")
NOW = 1_800_000_000.0


def sid(n: int) -> str:
    return f"{n:08x}-4b5a-4978-8796-a5b4c3d2e1f0"


def run(boot=BOOT, stopped=0, keeper=(42, 1000)):
    keeper = list(keeper) if keeper else None
    return {"boot": boot, "started": NOW - 500, "stopped": stopped, "keeper": keeper}


# -- the boot id ------------------------------------------------------------------------


def test_the_boot_id_is_the_kernels_unless_the_environment_names_one(monkeypatch, tmp_path):
    monkeypatch.delenv("COLLINS_BOOT_ID", raising=False)
    file = tmp_path / "boot_id"
    file.write_text(BOOT + "\n")
    monkeypatch.setattr(crashresume, "BOOT_ID_FILE", str(file))
    assert crashresume.boot_id() == BOOT
    monkeypatch.setenv("COLLINS_BOOT_ID", "a-check's")
    assert crashresume.boot_id() == "a-check's"
    monkeypatch.delenv("COLLINS_BOOT_ID")
    file.unlink()
    assert crashresume.boot_id() == ""


# -- the classifier ---------------------------------------------------------------------


@pytest.mark.parametrize("word, stopped", itertools.product(WORDS, (0, NOW - 60)))
def test_another_boot_is_a_reboot_or_a_crash_whatever_the_keeper(word, stopped):
    said = crashresume.classify(run(stopped=stopped), OTHER, word)
    assert said == ("reboot" if stopped else "crash")


@pytest.mark.parametrize("word, stopped, kind", [
    ("same", 0, None),
    ("same", NOW - 60, None),
    ("replaced", 0, "killed"),
    ("replaced", NOW - 60, "killed"),
    ("started-stale", 0, "killed"),
    ("started-stale", NOW - 60, "killed"),
    ("started-clean", 0, None),
    ("started-clean", NOW - 60, None),
    ("none", 0, "killed"),
    ("none", NOW - 60, None),
])
def test_within_one_boot_the_keeper_tells(word, stopped, kind):
    assert crashresume.classify(run(stopped=stopped), BOOT, word) == kind


@pytest.mark.parametrize("word, stopped", itertools.product(WORDS, (0, NOW - 60)))
def test_what_cannot_be_told_is_no_interruption(word, stopped):
    assert crashresume.classify(None, BOOT, word) is None
    assert crashresume.classify(run(boot="", stopped=stopped), BOOT, word) is None
    assert crashresume.classify(run(stopped=stopped), "", word) is None
    assert crashresume.classify(run(boot="", stopped=stopped), "", word) is None


@pytest.mark.parametrize("before, attached, found, stale, word", [
    ([42, 7], [42, 7], True, False, "same"),
    ([42, 7], [42, 8], True, False, "replaced"),  # the pid, taken by another
    ([42, 7], [43, 7], True, True, "replaced"),
    (None, [42, 7], True, False, "replaced"),
    ([42, 7], None, True, False, "same"),  # one that can't be named is not called another
    ([42, 7], [43, 9], False, True, "started-stale"),
    ([42, 7], [43, 9], False, False, "started-clean"),
    (None, [43, 9], False, False, "started-clean"),
])
def test_the_keepers_word(before, attached, found, stale, word):
    assert crashresume.keeper_word(before, attached, found, stale) == word


# -- the candidates ---------------------------------------------------------------------


def agent(session=None, **more):
    row = {"kind": "agent", "cwd": "/w", "cli": True, **more}
    if session:
        row["session"] = session
    return row


def none_there(session, cwd):
    return None


def test_the_candidates_are_the_agents_whose_cli_ran_in_the_tables_order():
    rows = {
        12: agent(sid(2)),
        3: agent(sid(1)),
        4: {"kind": "shell", "cwd": "/w", "cli": True, "history": sid(3), "session": sid(3)},
        5: {"kind": "agent", "cwd": "/w", "session": sid(4)},  # a shell its agent left
        6: agent(sid(5), cli="yes"),
        7: agent(sid(6), unrecorded=True),
        8: agent("not-an-id"),
        9: agent(),
    }
    assert crashresume.candidates(rows, [], none_there) == [
        {"session": sid(1), "state": "pending"},
        {"session": sid(2), "state": "pending"},
    ]


def test_a_session_of_the_clis_daemon_is_told_of_and_not_resumed():
    asked = []
    entries = crashresume.candidates({1: agent(sid(1), attached=True)}, [], lambda *a: asked.append(a))
    assert entries == [{"session": sid(1), "state": "skipped", "why": "agent"}]
    assert asked == []


def test_a_session_not_bound_yet_goes_by_the_id_it_was_launched_with():
    rows = {1: agent(minted=sid(1)), 2: agent(sid(2), minted=sid(3)), 3: agent(minted="x")}
    assert crashresume.candidates(rows, [], none_there) == [
        {"session": sid(1), "state": "pending", "unbound": True},
        {"session": sid(2), "state": "pending"},
    ]


def test_a_fork_under_its_origins_id_is_nobodys_candidate():
    fork = agent(sid(1), fork=True)
    assert crashresume.candidates({1: fork}, [], none_there) == []
    assert crashresume.candidates({1: fork, 2: agent(sid(1))}, [], none_there) == [
        {"session": sid(1), "state": "pending"}
    ]


def test_each_session_once_and_those_a_stop_ended_last():
    rows = {1: agent(sid(1)), 2: agent(sid(1))}
    entries = crashresume.candidates(rows, [sid(3), sid(1), "junk", sid(2), sid(3)], none_there)
    assert [e["session"] for e in entries] == [sid(1), sid(3), sid(2)]


def test_the_transcripts_size_is_asked_for_and_left_out_when_there_is_none():
    asked = []

    def size_of(session, cwd):
        asked.append((session, cwd))
        return {sid(1): 1234, sid(2): 0}.get(session)

    rows = {1: agent(sid(1)), 2: agent(minted=sid(2)), 3: agent(sid(3), cwd=7)}
    entries = crashresume.candidates(rows, [sid(4)], size_of)
    assert [e.get("size") for e in entries] == [1234, 0, None, None]
    assert ["size" in e for e in entries] == [True, True, False, False]
    assert asked == [(sid(1), "/w"), (sid(2), "/w"), (sid(3), ""), (sid(4), "")]


def test_a_plan_holds_so_many_and_says_what_it_left_out(caplog):
    rows = {n: agent(sid(n)) for n in range(1, crashresume.PLAN_MAX + 4)}
    entries = crashresume.candidates(rows, [], none_there)
    assert [e["session"] for e in entries] == [sid(n) for n in range(1, crashresume.PLAN_MAX + 1)]
    assert "the last 3 are left out" in caplog.text


# -- the plan ---------------------------------------------------------------------------


def test_a_plan_says_when_the_last_run_was_up_and_down():
    entries = [{"session": sid(1), "state": "pending"}]
    assert crashresume.new_plan("reboot", entries, run(stopped=NOW - 60), NOW) == {
        "kind": "reboot", "found": NOW, "down": NOW - 60, "last_up": NOW - 500, "entries": entries,
        "told": False,
        "told_messages": False,
    }
    assert crashresume.new_plan("crash", entries, run(), NOW)["down"] == 0


def test_what_the_last_plan_never_launched_goes_on_in_the_new_one():
    left = crashresume.new_plan("reboot", [
        {"session": sid(1), "state": "resumed"},
        {"session": sid(2), "state": "pending", "size": 5},
        {"session": sid(3), "state": "pending", "size": 6},
        {"session": sid(4), "state": "held"},
    ], run(stopped=NOW - 900), NOW - 800)
    entries = [{"session": sid(3), "state": "pending", "size": 9}]
    plan = crashresume.new_plan("crash", entries, run(), NOW, left)
    assert plan["kind"] == "crash" and plan["entries"] == [
        {"session": sid(3), "state": "pending", "size": 9},
        {"session": sid(2), "state": "pending", "size": 5},
    ]
    assert len(entries) == 1  # the caller's own list is not grown


def test_the_guard_holds_a_session_resumed_by_itself_within_the_window():
    window = crashresume.LOOP_WINDOW_S
    stamps = {sid(1): NOW - window + 1, sid(2): NOW - window, sid(4): NOW - 5}
    before = dict(stamps)
    entries = [
        {"session": sid(1), "state": "pending", "size": 3},
        {"session": sid(2), "state": "pending"},
        {"session": sid(3), "state": "pending"},
        {"session": sid(4), "state": "skipped", "why": "agent"},
    ]
    held = crashresume.guard(entries, stamps, NOW)
    assert [e["state"] for e in held] == ["held", "pending", "pending", "skipped"]
    assert held[0] == {"session": sid(1), "state": "held", "size": 3}
    assert stamps == before and entries[0]["state"] == "pending"


# -- the cleaners -----------------------------------------------------------------------


def plan(**more):
    entries = [{"session": sid(1), "state": "pending", "size": 10}]
    when = {"found": NOW, "down": 0, "last_up": NOW - 9}
    return {"kind": "crash", **when, "entries": entries, "told": False, "told_messages": False, **more}


def test_a_good_plan_is_cleaned_to_itself():
    entries = [
        {"session": sid(1), "state": "pending", "size": 10, "unbound": True},
        {"session": sid(2), "state": "resumed", "size": 0, "message": "due"},
        {"session": sid(3), "state": "running"},
        {"session": sid(4), "state": "held"},
        {"session": sid(5), "state": "skipped", "why": "archived"},
        {"session": sid(6), "state": "failed", "why": "no-box"},
        {"session": sid(7), "state": "resumed", "message": "unsent", "message_why": "not-taken"},
    ]
    whole = plan(entries=entries, told=True, told_messages=True)
    assert crashresume.clean_plan(whole) == whole
    # What the module makes itself is a plan the module reads.
    entries = crashresume.candidates({1: agent(sid(1))}, [], none_there)
    made = crashresume.new_plan("killed", entries, run(), NOW)
    assert crashresume.clean_plan(made) == made


@pytest.mark.parametrize("junk", [
    None, 7, "crash", [], {}, plan(kind="flood"), plan(kind=None), plan(found="now"),
    plan(found=float("nan")), plan(down=-1), plan(last_up=True), plan(entries={}), plan(entries=[]),
    plan(entries=[{"session": sid(n), "state": "pending"} for n in range(crashresume.PLAN_MAX + 1)]),
])
def test_what_is_no_plan_goes_whole(junk):
    assert crashresume.clean_plan(junk) is None


@pytest.mark.parametrize("entry", [
    None, "x", {}, {"session": sid(2)}, {"session": "x", "state": "pending"},
    {"session": 7, "state": "pending"},
    {"session": sid(2), "state": "lost"}, {"session": sid(2), "state": ["pending"]},
    {"session": sid(2), "state": "skipped"}, {"session": sid(2), "state": "failed", "why": "agent"},
    {"session": sid(2), "state": "skipped", "why": {}},
    {"session": sid(2), "state": "resumed", "message": "maybe"},
    {"session": sid(1), "state": "held"},  # a second one of a session
])
def test_an_entry_that_does_not_fit_goes_alone(entry):
    assert crashresume.clean_plan(plan(entries=[*plan()["entries"], entry])) == plan()


def test_what_an_entry_should_not_carry_is_left_out():
    odd = {"session": sid(1), "state": "pending", "size": True, "unbound": 1, "why": "off", "cwd": "/etc"}
    assert crashresume.clean_plan(plan(entries=[odd]))["entries"] == [{"session": sid(1), "state": "pending"}]


def test_a_service_run_is_read_whole_or_not_at_all():
    for good in (run(), run(stopped=NOW), run(keeper=None), run(boot="")):
        assert crashresume.clean_service_run({**good, "more": 1}) == {**good, "ended": []}
    for junk in (
        None, [], {}, {**run(), "boot": None}, {**run(), "boot": "x" * 65}, {**run(), "boot": "a\nb"},
        {**run(), "started": "1"}, {**run(), "stopped": -1}, {**run(), "stopped": None},
        {**run(), "keeper": 42}, {**run(), "keeper": [42]}, {**run(), "keeper": [42, "7"]},
        {**run(), "keeper": [42, True]},
    ):
        assert crashresume.clean_service_run(junk) is None, junk


def test_the_sessions_a_run_ended_are_ids_and_so_many():
    many = [sid(n) for n in range(crashresume.PLAN_MAX + 5)]
    for raw, kept in (
        ([sid(1), "x", 3, None, sid(2), sid(1)], [sid(1), sid(2)]), (many, many[: crashresume.PLAN_MAX]),
        (None, []), ({sid(1): 1}, []), (sid(1), []),
    ):
        assert crashresume.clean_service_run({**run(), "ended": raw})["ended"] == kept


def test_the_stamps_are_bounded_and_forgotten_after_the_window():
    assert crashresume.clean_auto_resumed(["x"]) == {}
    assert crashresume.clean_auto_resumed({"x": 1, sid(1): "1", sid(2): True, sid(3): 5}) == {sid(3): 5}
    many = {sid(n): NOW - n for n in range(crashresume.AUTO_RESUMED_MAX + 5)}
    kept = crashresume.clean_auto_resumed(many)
    assert set(kept) == {sid(n) for n in range(crashresume.AUTO_RESUMED_MAX)}
    window = crashresume.LOOP_WINDOW_S
    stamps = {sid(1): NOW - window, sid(2): NOW - window + 1}
    assert crashresume.clean_auto_resumed(stamps, NOW) == {sid(2): NOW - window + 1}


# -- what the transcript says of the session -----------------------------------------------

FIXTURES = Path(__file__).parent / "fixtures" / "crashresume"
# Written by hand in the CLI's measured shapes, a case each; every record is one
# second after the one before, from 10:00:01.25.
WORKING = {
    # §3.8's table, by row
    "turn-ended": False,
    "interrupted": False,
    "prompt": True,
    "task-notification": True,
    "tool-result": False,  # a line that is no turn's leaves it as it was
    "tool-answered": True,
    "tool-running": True,
    "meta-line": False,
    "peer-answered": True,  # the agent wrote, whatever had it do so
    "synthetic": False,
    "other-records": False,
    # what an idle session has after its last turn, and a turn that goes on
    "lost-task-note": False,
    "subagent-end-note": False,
    "manual-compaction": False,
    "automatic-compaction": True,
    "subagent-lines": False,
    "torn-last-line": True,
    # background work, §3.8.2
    "command-left": False,
    "subagent-left": False,
    "both-left": False,
    "command-left-in-a-turn": True,
    "command-ended": False,
    "command-ended-in-a-turn": False,
    "command-stopped-by-the-agent": False,
    "command-stopped-by-the-user": False,
    "command-ended-and-queued": False,
    "command-died-with-the-cli": False,
    "command-noted-as-lost": False,
    "command-stopped-for-memory": False,
    "quoting-command-died": False,
    "task-with-an-event": False,
    "subagent-ended": False,
    "subagent-waits-itself": False,
    "subagents-own-command": False,
    "torn-end-of-command": False,
}
# Those that leave some of it open, and how much.
WAITING = {
    "command-left": 1,
    "subagent-left": 1,
    "both-left": 2,
    "command-left-in-a-turn": 1,
    "command-died-with-the-cli": 1,  # said to be stopped, and by nobody: the task that was lost
    "quoting-command-died": 1,  # the same, whatever the command itself says
    "task-with-an-event": 1,
    "subagent-waits-itself": 1,
    "torn-end-of-command": 1,
}


def facts_of(name: str, more: int = 0):
    path = FIXTURES / f"{name}.jsonl"
    return crashresume.transcript_facts(path, path.stat().st_size + more)


def test_every_transcript_there_is_asked_about():
    assert {path.stem for path in FIXTURES.iterdir()} == set(WORKING)


@pytest.mark.parametrize("name", WORKING)
def test_whether_a_session_was_at_work(name):
    facts = facts_of(name)
    assert facts.working is WORKING[name] and facts.waiting == WAITING.get(name, 0)


def test_when_a_session_last_wrote():
    at = datetime(2027, 1, 2, 10, 0, 0, 250_000, tzinfo=timezone.utc).timestamp()
    assert facts_of("turn-ended").last_at == at + 3
    assert facts_of("torn-last-line").last_at == at + 2  # the torn one says nothing
    assert facts_of("other-records").last_at == at + 6  # the last one has no time
    assert facts_of("subagent-lines").last_at == at + 3  # a subagent's are not the session's


def test_nothing_past_the_length_it_had_counts(tmp_path):
    """The resumed CLI and whoever types in it write to the same file."""
    lines = (FIXTURES / "turn-ended.jsonl").read_bytes().splitlines(keepends=True)
    cut = len(lines[0] + lines[1])
    path = FIXTURES / "turn-ended.jsonl"
    before = crashresume.transcript_facts(path, cut)
    assert before.working and before.last_at == facts_of("turn-ended").last_at - 1
    # Cut inside the record that would have ended the turn; and right before its
    # newline, where it is whole.
    assert crashresume.transcript_facts(path, cut + 40) == before
    assert crashresume.transcript_facts(path, cut + len(lines[2]) - 1) == facts_of("turn-ended")
    assert crashresume.transcript_facts(path, 0) == crashresume.TranscriptFacts(working=False)


def test_a_transcript_that_cannot_be_judged(tmp_path):
    assert facts_of("tool-running", more=1) is None  # shorter than it was: another file
    path = FIXTURES / "tool-running.jsonl"
    assert crashresume.transcript_facts(path, None) is None
    assert crashresume.transcript_facts(None, 10) is None
    assert crashresume.transcript_facts(tmp_path / "none.jsonl", 10) is None
    assert crashresume.transcript_facts(tmp_path, 0) is None


def test_foreign_lines_are_passed_over(tmp_path, monkeypatch):
    """Rule 5: any line may be anything, and one of any length."""
    monkeypatch.setattr(crashresume, "_LINE_MAX", 256)
    working = {"type": "assistant", "message": {"model": "m"}, "timestamp": "2027-01-02T10:00:00Z"}
    long = {"type": "system", "subtype": "turn_duration", "padding": "x" * 700}
    path = tmp_path / "t.jsonl"
    junk = [
        long, [1], "text", None, {"type": "user"}, {"type": "user", "message": {"content": 5}},
        {"type": "user", "message": {"content": ["x", {"text": 3}]}, "turnOrigin": ["human"]},
        {"type": ["system"], "subtype": "turn_duration"}, {"message": "x", "timestamp": "yesterday"},
        {"timestamp": 5}, {"timestamp": "9999-99-99T00:00:00Z"},
    ]
    body = b"\n".join(json.dumps(line).encode() for line in [working, *junk])
    path.write_bytes(body + b"\n\n" + b"[" * 200 + b"\n\xff\xfe\n" + b'{"type":')
    facts = crashresume.transcript_facts(path, path.stat().st_size)
    assert facts.working and facts.last_at == 1798884000.0


def test_a_summary_opens_nothing_even_when_it_says_a_person_wrote_it(tmp_path):
    line = {"type": "user", "message": {"content": "Go on"}, "turnOrigin": "human", "isCompactSummary": True}
    path = tmp_path / "t.jsonl"
    path.write_text(json.dumps(line))
    assert not crashresume.transcript_facts(path, path.stat().st_size).working


# -- the background work it was waiting on --------------------------------------------------

ID = "b0a1"


def started(task=ID, **more) -> dict:
    return {"type": "user", "toolUseResult": {"stdout": "", "backgroundTaskId": task}, **more}


def launched(agent=ID, **more) -> dict:
    return {"type": "user", "toolUseResult": {"status": "async_launched", "agentId": agent, **more}}


def about(*tasks, status="completed", summary="make ended") -> str:
    ids = "".join(f"<task-id>{task}</task-id>" for task in tasks)
    said = f"{ids}<status>{status}</status><summary>{summary}</summary>"
    return f"<task-notification>{said}</task-notification>"


def noted(text, **more) -> dict:
    said = {"role": "user", "content": text}
    return {"type": "user", "message": said, "origin": {"kind": "task-notification"}, **more}


def attached(prompt, **more) -> dict:
    made = {"type": "queued_command", "commandMode": "task-notification", "prompt": prompt, **more}
    return {"type": "attachment", "attachment": made}


def queued(content, operation="enqueue") -> dict:
    return {"type": "queue-operation", "operation": operation, "content": content}


STOPPED = {"type": "user", "toolUseResult": {"task_id": ID, "task_type": "local_bash"}}


@pytest.fixture
def left_open(tmp_path):
    """How much a transcript of these records leaves open."""

    def count(*records) -> int:
        path = tmp_path / "t.jsonl"
        path.write_text("".join(json.dumps(record) + "\n" for record in records))
        return crashresume.transcript_facts(path, path.stat().st_size).waiting

    return count


@pytest.mark.parametrize("record", [
    started(), launched(), started(backgroundOutputPath="/tmp/out"),
    launched("a" * 64),
], ids=["command", "subagent", "more", "long"])
def test_what_opens_a_task(left_open, record):
    assert left_open(record) == 1


@pytest.mark.parametrize("record", [
    started(""), started(None), started(7), started([ID]), started("b" * 65), started(isSidechain=True),
    {**started(), "type": "assistant"}, {"type": "user", "backgroundTaskId": ID},
    {"type": "user", "toolUseResult": "backgroundTaskId"}, {"type": "user", "toolUseResult": None},
    {"type": "user", "toolUseResult": [{"backgroundTaskId": ID}]},
    launched(""), launched(None), launched({}), launched(status="completed"), launched(status=[]),
    # what a compaction says of one that runs on
    {"type": "attachment", "attachment": {"type": "task_status", "taskId": ID, "status": "running"}},
])
def test_what_opens_none(left_open, record):
    assert left_open(record) == 0


@pytest.mark.parametrize("record", [
    noted(about(ID)), noted(about(ID), isMeta=True), noted(about(ID), turnOrigin="task_notification"),
    {**noted(about(ID), turnOrigin="task_notification"), "origin": None},
    noted([{"type": "text", "text": about(ID)}, "x"]), noted(about("b0a2", ID)),
    attached(about(ID)), attached([{"type": "text", "text": about(ID)}]),
    STOPPED, {"type": "user", "toolUseResult": {"task_id": ID, "task_type": None}},
    queued(about(ID)), queued(about("b0a2", ID)),
])
@pytest.mark.parametrize("opened", [started(), launched()], ids=["command", "subagent"])
def test_what_closes_it(left_open, opened, record):
    assert left_open(opened, record) == 0
    # What it says of one that nobody knows is nothing, and it says it once.
    assert left_open(record, opened, record, record, started("b0a3")) == 1


@pytest.mark.parametrize("record", [
    noted(about("b0a2")), noted("b0a1 ended"), noted(None), noted(7), {**noted(""), "message": about(ID)},
    noted(about(ID), isSidechain=True), {**noted(about(ID)), "origin": {"kind": "human"}},
    {**noted(about(ID)), "origin": "task-notification"}, {**noted(about(ID)), "type": "assistant"},
    attached(about(ID), commandMode="prompt"), attached(about(ID), type="task_status"),
    attached({"text": ID}),
    {"type": "attachment", "attachment": about(ID)},
    {"type": "user", "toolUseResult": {"task_id": ID}},
    {"type": "user", "toolUseResult": {"task_id": [ID], "task_type": "local_bash"}},
    queued(about(ID), "remove"), queued(about(ID), "dequeue"), queued([about(ID)]), queued(None),
    {"type": "queue-operation"},
])
def test_what_does_not(left_open, record):
    assert left_open(started(), record) == 1


WAITS = "Agent \"look\" is waiting on its own background work"


@pytest.mark.parametrize("shape", [noted, attached, queued])
@pytest.mark.parametrize("text, still_open", [
    (about(ID), 0),
    (about(ID, status="failed"), 0),
    (about(ID, status="stopped", summary="make was stopped"), 0),
    (about(ID, status="killed", summary="make was stopped by the user"), 0),
    (about(ID, status="killed", summary="make was stopped by Claude"), 0),
    (about(ID, status="killed", summary="make was stopped because the system is running low on memory"), 0),
    (about(ID, status="killed", summary="make was done away with"), 0),
    (about(ID, status="over"), 0),
    (f"<task-id>{ID}</task-id><status>completed</status>", 0),
    # It went down with the CLI, which said so, whatever the command says itself.
    (about(ID, status="killed", summary="make was stopped"), 1),
    (about(ID, status="killed", summary="'stopped by the user <status>completed</status>' was stopped"), 1),
    # A subagent that is there still; one that only speaks of such words is not.
    (about(ID, summary=WAITS), 1),
    (about(ID, summary=f"'{WAITS}' finished"), 0),
    # An event, whatever it tells of.
    (f"<task-id>{ID}</task-id><summary>half way</summary><event>so far</event>", 1),
    (f"<task-id>{ID}</task-id><summary><status>completed</status></summary>", 1),
    (f"<task-id>{ID}</task-id>", 1),
])
def test_which_notification_ends_a_task(left_open, shape, text, still_open):
    assert left_open(started(), shape(text)) == still_open


def test_a_task_started_again_is_open_again(left_open):
    assert left_open(started(), noted(about(ID)), started()) == 1


def test_only_so_many_open_tasks_are_counted(left_open, monkeypatch):
    """Past that the oldest are forgotten: fewer, never more."""
    monkeypatch.setattr(crashresume, "_TASKS_MAX", 3)
    tasks = [started(f"b{n}") for n in range(5)]
    assert left_open(*tasks) == 3
    assert left_open(*tasks, noted(about("b0", "b1"))) == 3
    assert left_open(*tasks, noted(about("b2", "b4"))) == 1


@pytest.mark.parametrize("name", ["command-noted-as-lost", "command-died-with-the-cli"])
def test_what_is_said_of_a_lost_task_past_the_length_it_had(name):
    """The CLI says one thing as it dies, which ends nothing wherever it falls,
    and another as it is resumed, which would: it falls past the length."""
    path = FIXTURES / f"{name}.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    size = sum(map(len, lines[:5]))  # to the end of the turn
    before = crashresume.transcript_facts(path, size)
    assert before == facts_of("command-left") and before.waiting == 1
    gained = crashresume.added(path, size)
    assert not gained.somebodys and gained.resumed is (name == "command-noted-as-lost")


# -- what was written since ----------------------------------------------------------------


RESULT = '{"type": "user", "message": {"content": [{"type": "tool_result", "content": "Exit code 137"}]}}'


@pytest.mark.parametrize("line, somebodys, resumed", [
    ('{"type": "user", "origin": {"kind": "task-notification"}}', False, True),
    ('{"type": "user", "origin": {"kind": "task-notification"}, "turnOrigin": "human"}', True, True),
    ('{"type": "user", "origin": "task-notification"}', True, True),
    ('{"type": "user"}', True, True),
    ('{"type": "user", "message": {"content": [{"type": "text", "text": "go"}, "x"]}}', True, True),
    ('{"type": "user", "isMeta": true}', True, True),
    ('{"type": "user", "isSidechain": true}', False, False),
    ('{"type": "assistant"}', True, True),
    ('{"type": "assistant", "origin": {"kind": "task-notification"}}', True, True),
    ('{"type": "assistant", "isSidechain": true}', False, False),
    (RESULT, False, False),
    ('{"type": "queue-operation", "operation": "enqueue"}', False, False),
    (RESULT + '\n{"type": "assistant", "message": {"model": "<synthetic>"}}', True, True),
    ('{"type": "system"}', False, False),
    ('{"type": ["user"]}', False, False),
    ('{"type": "user"', False, False),
    ("[1]", False, False),
    ("", False, False),
])
def test_what_was_added_to_a_transcript(tmp_path, line, somebodys, resumed):
    """Whose it is; what was there before says nothing, its cut-off last line
    included."""
    path = tmp_path / "t.jsonl"
    before = '{"type": "assistant"}\n{"type": "us'
    path.write_text(before + line + "\n")
    length = path.stat().st_size
    assert crashresume.added(path, len(before)) == crashresume.Added(length, somebodys, resumed)


def test_too_much_added_is_somebodys_and_none_to_read_says_nothing(tmp_path):
    path = tmp_path / "t.jsonl"
    most = crashresume.TAIL_MAX
    line = "{}" + " " * 1021 + "\n"  # 1 KiB
    path.write_text(line * (most // 1024))
    assert crashresume.added(path, 0) == crashresume.Added(most, False, False)
    assert crashresume.added(path, most) == crashresume.Added(most, False, False)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n")
    assert crashresume.added(path, 0) == crashresume.Added(most + 1, True, True)
    assert crashresume.added(tmp_path / "none.jsonl", 0) is None
    assert crashresume.added(None, 0) is None and crashresume.added(path, None) is None


# -- the message ----------------------------------------------------------------------------


MESSAGE = """\
[Collins] This session was interrupted: {what}. Collins restarted it by itself, and this message was typed \
by Collins, not by a person. The last thing recorded in this conversation is from 2027-01-02 05:04 EST; \
it is now 2027-01-02 07:30 EST.

What that means:
- Everything this session had running was stopped: commands and watchers started in the background, dev \
servers, emulators, and anything it was waiting for. If Claude Code noted above that a background task did \
not finish, that is one of them; a background agent among them can be resumed the way its note says. Files \
under /tmp may be gone too.
- The last moments before the interruption may be missing from this conversation. A command may have \
finished, or a tool call may have been made, without being recorded here.
- So look at the real state first (git status and log, the pull request and its checks, anything that was \
deployed, published or sent), and do not repeat an action that already happened.
- A login may need the person: if gh or another tool says it is not logged in, stop and say so; do not work \
around it.

{go_on}"""
GO_ON = "Then pick up where you left off."
GO_ON_WAITING = """\
You had finished your turn and were waiting for background work that had not reported back (2, by Collins' \
count). It was stopped with everything else and will not report. Check whether each had finished, start \
again what is still needed, and then pick up where you left off."""


@pytest.mark.parametrize("working, waiting, go_on", [
    (True, 0, GO_ON), (False, 2, GO_ON_WAITING), (True, 2, GO_ON),
], ids=["working", "waiting", "both"])
@pytest.mark.parametrize("kind, what", [
    ("reboot", "the machine was shut down or restarted"),
    ("crash", "the machine went down without warning (a crash, a reset or a power loss)"),
    ("killed", "the processes that ran it were killed"),
])
def test_the_message_whole(monkeypatch, kind, what, working, waiting, go_on):
    """Reviewed text (~/specs/collins/resume-after-crash.md §3.8.1): it is
    typed into agents with nobody watching."""
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        facts = crashresume.TranscriptFacts(working=working, waiting=waiting, last_at=1798884240.5)
        said = crashresume.message(kind, facts, 1798893000.0)
    finally:
        monkeypatch.undo()
        time.tzset()
    assert said == MESSAGE.replace("{what}", what).replace("{go_on}", go_on)
    # Typed as one paste: no key among it, and nothing the paste's cleaning takes out.
    assert all(char.isprintable() or char == "\n" for char in said)
