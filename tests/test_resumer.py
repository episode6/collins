# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The resumer (`collins.service.resumer`, spec ~/specs/collins/
resume-after-crash.md §3.7) on a fake core, clock and timers, over a real
state: what is started of a plan, when, in which order, what each entry ends as,
and what the person is told of it. How the plan comes about is `tests/test_interruption.py`'s, and the
whole road `scripts/check_crash_resume.py`'s.
"""

import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from test_startsession import Clock

from collins import crashresume
from collins.api.protocol import ALREADY_RUNNING_MSGID
from collins.i18n import english
from collins.service import resumer
from collins.service.core import ServiceCore
from collins.service.resumer import FACTS_WAIT_S, LAUNCH_WAIT_S, RESUME_MAX, SETTLE_S, STAGGER_S, Resumer
from collins.service.startsession import SessionStarter

APP = "com.example.App"
NOW = 1_800_000_000.0
SETTLE, STAGGER = int(SETTLE_S * 1000), int(STAGGER_S * 1000)
BOX = "ab" * 16


def sid(n: int) -> str:
    return f"{n:08x}-4b5a-4978-8796-a5b4c3d2e1f0"


class Store:
    """The store as far as a resume asks."""

    def __init__(self) -> None:
        self.scanned = True
        self.known: dict[str, SimpleNamespace] = {}
        self.handlers: dict[int, object] = {}
        self._ids = 0

    def get_session(self, session_id):
        return self.known.get(session_id)

    def connect(self, signal, handler):
        assert signal == "refreshed"
        self._ids += 1
        self.handlers[self._ids] = handler
        return self._ids

    def disconnect(self, handler):
        del self.handlers[handler]  # KeyError: twice

    def display_name(self, session):
        return session.name

    def refreshed(self):
        for handler in list(self.handlers.values()):
            handler(self, True)


class Core:
    app_id = APP

    def __init__(self, app_state) -> None:
        self.state = app_state.AppState(migrate=True, device=False)
        self.store = Store()
        self.sessions: dict[int, SimpleNamespace] = {}
        self.ptys = SimpleNamespace(ptys={})
        self.clock = Clock()
        self.cli = "/bin/claude"
        self.up_after: float | None = 0.5  # seconds from a spawn to its CLI; None: it never comes
        self.boxes = True  # one can be made
        self.pending = False  # a launch waits for its worktree
        self.answers: dict[str, object] = {}  # session -> a refusal's msgid, or what `ask` raises
        self.asked: list[tuple[float, str]] = []  # seconds since the start, and who
        self.requests: list[dict] = []
        self.closed: list[int] = []
        self.stamps_at_ask: list[dict] = []
        self.told: list[tuple[str, bool]] = []  # each row as it reads, and its `always`
        self.on_tell = None
        self.starter = SessionStarter(self, self.clock.timeout_add, self.clock.source_remove)

    resume_request = ServiceCore.resume_request

    def _interrupted_notify(self, msgid, args, *, always=False):
        if self.on_tell is not None:
            self.on_tell()
        self.told.append((english(msgid, args), always))

    def _get_setting(self, key):
        return self.state.get_setting(key)

    def cli_found(self):
        return self.cli

    def _session_starter(self):
        return self.starter

    def ask(self, message):
        if message["t"] == "close":
            assert message["mode"] == "kill"
            self.closed.append(message["pty"])
            self.gone(message["pty"])
            return {"ok": True}
        session_id = message["session"]
        self.asked.append((self.clock.now / 1000, session_id))
        self.requests.append(message)
        self.stamps_at_ask.append(on_disk(self)["auto_resumed"])
        answer = self.answers.get(session_id)
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return {"ok": False, "error": "refused", "msgid": answer, "args": {}}
        return {"ok": True, "pty": self.spawn(session_id, bool(message.get("sandbox")) and self.boxes)}

    def spawn(self, session_id, sandboxed=False) -> int:
        pty = 100 + len(self.sessions) + len(self.closed) * 50
        session = SimpleNamespace(
            session_id=session_id, sandboxed=sandboxed, launch_pending=self.pending, fork=False
        )
        record = SimpleNamespace(pty_id=pty, session=session, cli_ever_ran=False)
        self.sessions[pty] = record
        self.ptys.ptys[pty] = object()
        if self.up_after is not None:
            self.clock.timeout_add(int(self.up_after * 1000), lambda: setattr(record, "cli_ever_ran", True))
        return pty

    def gone(self, pty):
        self.sessions.pop(pty, None)
        self.ptys.ptys.pop(pty, None)

    def order(self) -> list[str]:
        return [session_id for _at, session_id in self.asked]


def on_disk(core) -> dict:
    path = core.state_file
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def rig(app_state, tmp_path, caplog):
    """A core whose store knows sessions 1 to 40, each with a transcript that
    says nothing, and no plan yet."""
    caplog.set_level(logging.INFO, logger="collins.service.resumer")
    core = Core(app_state)
    core.state_file = app_state._STATE_FILE
    core.state.save()

    def know(n, **more):
        path = tmp_path / f"{sid(n)}.jsonl"
        path.write_text("{}\n")
        here = {
            "resume_at": str(tmp_path), "jsonl_path": path, "provider": "claude", "has_transcript": True,
            "project_name": "alpha", "name": f"task {n}",
        }
        core.store.known[sid(n)] = SimpleNamespace(**{**here, **more})
        return path

    for n in range(1, 41):
        know(n)
    later: list = []  # readings the test lands itself, once `rig.hold` is set

    def wrote(n, minutes_ago=0.0, working=False):
        """Session *n*'s transcript; how long before `NOW` it was last written."""
        path = tmp_path / f"{sid(n)}.jsonl"
        kind = {"type": "assistant"} if working else {"type": "attachment"}
        at = datetime.fromtimestamp(NOW - minutes_ago * 60, timezone.utc)
        path.write_text(json.dumps({**kind, "timestamp": at.isoformat()}) + "\n")
        return path.stat().st_size

    def plan(*entries, found=NOW - 30, **more):
        listed = [e if isinstance(e, dict) else {"session": sid(e), "state": "pending"} for e in entries]
        run = {"boot": "b", "started": NOW - 9000, "stopped": 0, "keeper": None}
        core.state.set_interruption(APP, {**crashresume.new_plan("crash", listed, run, found), **more})

    def on_thread(work, landed):
        if rig.hold:
            later.append(lambda: landed(work()))
        else:
            landed(work())

    def start(found_now=False):
        one = Resumer(
            core, core.clock.timeout_add, core.clock.source_remove,
            lambda: NOW + core.clock.now / 1000, on_thread=on_thread, found_now=found_now,
        )
        one.start()
        rig.resumer = one
        return one

    def outcomes():
        """What each entry came to, off the summary's own lines."""
        out = {}
        for record in caplog.records:
            if record.msg == "session %s: %s":
                out[int(record.args[0][:8], 16)] = record.args[1]
        return out

    rig = SimpleNamespace(
        core=core, clock=core.clock, state=core.state, store=core.store, know=know, wrote=wrote, plan=plan,
        start=start, hold=False, later=later, outcomes=outcomes, resumer=None,
        run=lambda *entries, **more: (plan(*entries, **more), start(), core.clock.advance(600_000)),
        left=lambda: core.state.get_interruption(APP),
    )
    return rig


def test_a_session_is_resumed_and_the_plan_goes(rig, tmp_path):
    rig.run(1)
    assert rig.outcomes() == {1: "resumed"} and rig.resumer.over
    [request] = rig.core.requests
    assert request["session"] == sid(1) and request["cwd"] == str(tmp_path)
    assert "permission_mode" not in request and "sandbox" not in request
    assert rig.left() is None and on_disk(rig.core)["interruptions"] == {}
    assert not rig.clock.sources


def test_with_no_plan_nothing_is_done(rig):
    assert rig.start().over
    assert not rig.clock.sources and not rig.store.handlers


# -- the store ----------------------------------------------------------------------------


def test_nothing_is_looked_at_before_the_store_has_scanned(rig):
    rig.store.scanned = False
    rig.plan(1)
    rig.start()
    rig.clock.advance(60_000)
    rig.store.refreshed()  # rows drawn from no scan: a generated title landed
    rig.clock.advance(60_000)
    assert rig.core.asked == [] and rig.left()["entries"][0]["state"] == "pending"
    rig.store.scanned = True
    rig.store.refreshed()
    assert rig.store.handlers == {}
    rig.clock.advance(SETTLE - 1)
    assert rig.core.asked == []
    rig.clock.advance(1)
    assert rig.core.order() == [sid(1)]


def test_a_store_that_has_scanned_is_not_waited_for(rig):
    rig.plan(1)
    rig.start()
    assert rig.store.handlers == {}
    rig.clock.advance(SETTLE)
    assert rig.core.order() == [sid(1)]


# -- what needs no launch -----------------------------------------------------------------


def test_what_is_settled_with_nothing_started(rig):
    rig.state.set_auto_resumed({sid(1): NOW - 600, sid(2): NOW - crashresume.LOOP_WINDOW_S - 60})
    rig.state.set_archived(sid(3), True)
    del rig.store.known[sid(4)]
    rig.know(5, has_transcript=False)
    del rig.store.known[sid(6)]
    unbound = {"state": "pending", "unbound": True}
    agent = {"session": sid(8), "state": "skipped", "why": "agent"}
    rig.run(1, 2, 3, 4, 5, {"session": sid(6), **unbound}, {"session": sid(7), **unbound}, agent)
    assert rig.outcomes() == {
        1: "held", 2: "resumed", 3: "skipped (archived)", 4: "skipped (gone)", 5: "skipped (gone)",
        7: "resumed", 8: "skipped (agent)",
    }  # and nothing of 6: launched, and never spoken to
    assert sorted(rig.core.order()) == [sid(2), sid(7)]
    # A held session's stamp stands, so it is held until the window is over.
    assert rig.state.get_auto_resumed()[sid(1)] == NOW - 600


def test_a_session_put_away_with_its_project(rig):
    """Before the launches, and while they go on."""
    for n, name in ((1, "beta"), (3, "gamma")):
        rig.know(n, project_name=name)
    rig.state.set_project_archived("beta", True)
    rig.plan(1, 2, 3)
    rig.start()
    rig.clock.advance(SETTLE + 1000)
    rig.state.set_project_archived("gamma", True)
    rig.clock.advance(60_000)
    assert rig.outcomes() == {1: "skipped (archived)", 2: "resumed", 3: "skipped (archived)"}


def test_a_plan_of_nothing_but_a_session_never_spoken_to_goes(rig):
    rig.store.known.clear()
    rig.run({"session": sid(1), "state": "pending", "unbound": True})
    assert rig.core.asked == [] and rig.left() is None and rig.outcomes() == {}


def test_off_starts_nothing(rig):
    """And holds nothing: 1 would be, were there anything to start."""
    rig.state.set_setting(crashresume.SETTING, "off")
    rig.state.set_auto_resumed({sid(1): NOW - 600})
    rig.core.cli = ""
    rig.run(1, 2, 3)
    assert rig.outcomes() == {n: "skipped (off)" for n in (1, 2, 3)}
    assert rig.core.asked == [] and rig.left() is None


@pytest.mark.parametrize("nothing_starts", ["off", "stale"])
def test_what_is_none_to_resume_is_that_whatever_else_is_so(rig, nothing_starts):
    """Told of to nobody, neither as stopped nor as left out."""
    if nothing_starts == "off":
        rig.state.set_setting(crashresume.SETTING, "off")
    rig.state.set_archived(sid(1), True)
    del rig.store.known[sid(2)]
    del rig.store.known[sid(3)]
    unbound = {"state": "pending", "unbound": True}
    age = 30 if nothing_starts == "off" else 2 * crashresume.PLAN_STALE_S
    rig.run(1, 2, {"session": sid(3), **unbound}, {"session": sid(4), **unbound}, 5, found=NOW - age)
    assert rig.outcomes() == {
        1: "skipped (archived)", 2: "skipped (gone)",
        4: f"skipped ({nothing_starts})", 5: f"skipped ({nothing_starts})",
    }
    assert rig.core.asked == [] and rig.left() is None


def test_continue_resumes_as_reopen_does(rig):
    rig.state.set_setting(crashresume.SETTING, "continue")
    rig.run(1)
    assert rig.outcomes() == {1: "resumed"}


def test_no_cli_starts_nothing(rig):
    rig.core.cli = ""
    rig.run(1, 2)
    assert rig.outcomes() == {1: "failed (no-cli)", 2: "failed (no-cli)"}
    assert rig.state.get_auto_resumed() == {}


def test_no_more_than_so_many(rig):
    rig.state.set_archived(sid(1), True)
    rig.run(*range(1, RESUME_MAX + 5))
    said = rig.outcomes()
    assert list(said.values()).count("resumed") == RESUME_MAX == len(rig.core.asked)
    assert [n for n, word in said.items() if word == "skipped (cap)"] == [22, 23, 24]


def test_the_most_is_the_plans_and_not_each_starts(rig):
    """What an earlier start got to counts: started, whatever came of it, or
    with somebody else. What it could not start does not."""
    did = [
        {"session": sid(30), "state": "resumed"},
        {"session": sid(31), "state": "running"},
        {"session": sid(32), "state": "failed", "why": "exited"},
        {"session": sid(33), "state": "failed", "why": "no-box"},
        {"session": sid(34), "state": "failed", "why": "refused"},
        {"session": sid(35), "state": "skipped", "why": "gone"},
        {"session": sid(36), "state": "held"},
    ]
    rig.run(*did, *range(1, RESUME_MAX + 1))
    assert len(rig.core.asked) == RESUME_MAX - 4
    assert [n for n, word in rig.outcomes().items() if word == "skipped (cap)"] == [17, 18, 19, 20]


def test_a_plan_that_had_its_most_starts_no_more(rig):
    rig.run(*({"session": sid(n), "state": "resumed"} for n in range(1, RESUME_MAX + 3)), 30)
    assert rig.core.asked == [] and rig.outcomes()[30] == "skipped (cap)"


# -- the order ------------------------------------------------------------------------------


def test_who_was_at_work_first_then_the_newest_then_those_nothing_is_known_of(rig):
    sizes = {
        1: rig.wrote(1, 5), 2: rig.wrote(2, 50, working=True), 3: rig.wrote(3, 1),
        4: rig.wrote(4, 40, working=True), 6: rig.wrote(6, 0, working=True) + 1,  # shorter than it was
    }
    entries = [{"session": sid(n), "state": "pending", "size": size} for n, size in sizes.items()]
    rig.run(5, *entries)
    assert rig.core.order() == [sid(n) for n in (4, 2, 3, 1, 5, 6)]


def test_transcripts_that_take_too_long_are_not_waited_for(rig):
    size = rig.wrote(2, working=True)
    rig.hold = True
    rig.plan(1, {"session": sid(2), "state": "pending", "size": size})
    rig.start()
    rig.clock.advance(SETTLE + int(FACTS_WAIT_S * 1000) - 1)
    assert rig.core.asked == []
    rig.clock.advance(1)
    assert rig.core.order() == [sid(1)]
    [land] = rig.later
    land()  # after all: too late to matter
    assert rig.core.order() == [sid(1)]
    rig.clock.advance(60_000)
    assert rig.core.order() == [sid(1), sid(2)] and rig.resumer.over


def test_a_reading_that_fails_leaves_the_plans_order(rig, monkeypatch):
    def broken(*_args):
        raise RuntimeError("no")

    monkeypatch.setattr(crashresume, "transcript_facts", broken)
    rig.run(3, 1, 2)
    assert rig.core.order() == [sid(3), sid(1), sid(2)]


# -- the launches -----------------------------------------------------------------------------


def test_one_at_a_time_and_never_closer_than_the_stagger(rig):
    rig.core.up_after = 0.5
    rig.run(1, 2, 3)
    first = SETTLE_S
    assert [at for at, _ in rig.core.asked] == [first, first + STAGGER_S, first + 2 * STAGGER_S]


def test_the_next_waits_for_a_slow_cli_and_no_longer_than_its_time(rig, caplog):
    rig.core.up_after = 8.0
    rig.run(1, 2)
    (one, _), (two, _) = rig.core.asked
    assert 8.0 <= two - one <= 8.2
    rig.core.asked.clear()
    rig.core.up_after = None
    begun = rig.clock.now / 1000
    rig.run(3, 4)
    assert [round(at - begun, 1) for at, _ in rig.core.asked] == [SETTLE_S, SETTLE_S + LAUNCH_WAIT_S]
    assert rig.outcomes() == {1: "resumed", 2: "resumed", 3: "resumed", 4: "resumed"}
    assert caplog.text.count("its CLI is not up after") == 2


def test_the_stamp_is_on_the_disk_before_the_session_is_started(rig):
    rig.run(1, 2)
    one, two = rig.core.stamps_at_ask
    assert one == {sid(1): NOW + SETTLE_S}
    assert two == {sid(1): NOW + SETTLE_S, sid(2): NOW + SETTLE_S + STAGGER_S}


def test_the_plan_keeps_up(rig):
    """What a service that dies now leaves to the next one."""
    rig.plan(1, 2)
    rig.start()
    rig.clock.advance(SETTLE + 200)
    states = [e["state"] for e in on_disk(rig.core)["interruptions"][APP]["entries"]]
    assert states == ["resumed", "pending"]


def test_refusals(rig, caplog):
    rig.core.answers = {sid(1): ALREADY_RUNNING_MSGID, sid(2): "Not a transcript Collins reads"}
    rig.run(1, 2, 3)
    assert rig.outcomes() == {1: "running", 2: "failed (refused)", 3: "resumed"}
    assert "Not a transcript Collins reads" in caplog.text


@pytest.mark.parametrize("answer", [ALREADY_RUNNING_MSGID, "no", RuntimeError("no"), "gone"])
def test_a_session_that_was_not_started_has_no_stamp(rig, monkeypatch, answer):
    """It was on the disk for the `ask`, and one from before stands again."""
    old = NOW - crashresume.LOOP_WINDOW_S - 60
    rig.state.set_auto_resumed({sid(1): old})
    if answer == "gone":  # between the look at it and the request
        monkeypatch.setattr(rig.core, "resume_request", lambda _session_id: None)
    else:
        rig.core.answers = {sid(1): answer}
    rig.run(1)
    assert "resumed" not in rig.outcomes()[1].split()
    assert rig.core.stamps_at_ask == ([] if answer == "gone" else [{sid(1): NOW + SETTLE_S}])
    assert on_disk(rig.core)["auto_resumed"] == {sid(1): old}


def test_a_stamp_that_cannot_be_taken_back_costs_nothing_else(rig, monkeypatch, caplog):
    real = rig.state.set_auto_resumed

    def full(stamps):
        if sid(1) not in stamps:
            raise OSError("disk full")
        real(stamps)

    monkeypatch.setattr(rig.state, "set_auto_resumed", full)
    rig.core.answers = {sid(1): "no"}
    rig.run(1, 2)
    assert rig.outcomes() == {1: "failed (refused)", 2: "resumed"}
    assert "stamp was not taken back" in caplog.text
    assert set(on_disk(rig.core)["auto_resumed"]) == {sid(1), sid(2)}


@pytest.mark.parametrize("up", [False, True])
def test_a_session_somebody_has_is_not_asked_for(rig, up):
    """A window's launch on its way, whose pty the service would close for ours,
    as much as a CLI that runs."""
    rig.core.up_after = None
    rig.plan(1, 2)
    rig.start()
    rig.clock.advance(SETTLE - 1)
    theirs = rig.core.spawn(sid(1))
    rig.core.sessions[theirs].cli_ever_ran = up
    rig.clock.advance(1)  # and the next is not kept waiting for it
    assert rig.core.order() == [sid(2)]
    assert rig.left()["entries"][0] == {"session": sid(1), "state": "running"}
    assert rig.core.closed == [] and set(rig.state.get_auto_resumed()) == {sid(2)}


@pytest.mark.parametrize("setting, stamped, age", [
    ("off", False, 30), ("reopen", True, 30), ("reopen", False, 2 * crashresume.PLAN_STALE_S),
], ids=["off", "held", "stale"])
def test_a_session_somebody_has_is_not_said_to_be_stopped(rig, setting, stamped, age):
    """Whatever would have kept it from being started."""
    rig.state.set_setting(crashresume.SETTING, setting)
    if stamped:
        rig.state.set_auto_resumed({sid(1): NOW - 600})
    rig.core.spawn(sid(1))
    rig.run(1, found=NOW - age)
    assert rig.outcomes() == {1: "running"}
    assert rig.core.asked == [] and rig.core.told == [] and rig.left() is None


def test_one_that_somebody_resumed_and_ended_is_not_brought_back(rig, tmp_path):
    """Its transcript has grown, and it does not run. Without the size it had
    nothing says so."""
    sizes = {n: rig.wrote(n) for n in (1, 2, 3)}
    rig.plan(*({"session": sid(n), "state": "pending", "size": sizes[n]} for n in (1, 2)), 3)
    rig.start()
    rig.clock.advance(SETTLE - 1)
    for n in (2, 3):
        with open(tmp_path / f"{sid(n)}.jsonl", "a", encoding="utf-8") as fh:
            fh.write("{}\n")
    rig.clock.advance(60_000)
    assert rig.outcomes() == {1: "resumed", 2: "skipped (opened)", 3: "resumed"}
    assert rig.core.order() == [sid(1), sid(3)] == sorted(rig.state.get_auto_resumed())
    [(text, _always)] = rig.core.told
    assert text.endswith("(2): task 1, task 3")


def test_a_shell_that_is_gone_before_its_cli_came(rig):
    rig.core.up_after = None
    rig.plan(1, 2)
    rig.start()
    rig.clock.advance(SETTLE + 5000)
    rig.core.gone(100)
    rig.clock.advance(1000)
    assert rig.left()["entries"][0] == {"session": sid(1), "state": "failed", "why": "exited"}
    assert rig.core.order() == [sid(1), sid(2)]  # and the next is not kept waiting


def test_a_client_that_replaced_the_pty_is_the_session_from_then_on(rig):
    """The person's window opened it before our CLI was up: the service closed
    ours for theirs, whose CLI is the one there is to wait for."""
    rig.core.up_after = None
    rig.plan(1, 2)
    rig.start()
    rig.clock.advance(SETTLE + 1000)
    theirs = rig.core.spawn(sid(1))
    rig.clock.advance(1000)  # both there, ours on its way out
    rig.core.gone(100)
    rig.clock.advance(4000)
    assert rig.core.order() == [sid(1)]
    rig.core.sessions[theirs].cli_ever_ran = True
    rig.clock.advance(200)
    assert rig.core.order() == [sid(1), sid(2)]
    assert rig.left()["entries"][0]["state"] == "resumed"


def test_a_fork_with_its_origins_id_is_not_the_session(rig):
    rig.core.up_after = None
    rig.plan(1)
    rig.start()
    rig.clock.advance(SETTLE)
    fork = rig.core.spawn(sid(1))
    rig.core.sessions[fork].session.fork = rig.core.sessions[fork].cli_ever_ran = True
    rig.core.gone(100)
    rig.clock.advance(STAGGER)
    assert rig.outcomes() == {1: "failed (exited)"}


# -- the sandbox --------------------------------------------------------------------------------


@pytest.mark.parametrize("bypass", [True, False])
def test_a_sandboxed_session_comes_back_into_its_box(rig, bypass):
    rig.state.set_setting("sandbox_bypass_permissions", bypass)
    rig.state.set_sandboxed(sid(1), True, BOX)
    rig.run(1)
    [request] = rig.core.requests
    assert request["sandbox"] is True and request["sandbox_box"] == BOX
    assert request["permission_mode"] == ("bypassPermissions" if bypass else "")
    assert rig.outcomes() == {1: "resumed"} and rig.core.closed == []


@pytest.mark.parametrize("pending", [False, True])
def test_one_that_gets_no_box_is_ended(rig, pending):
    """At once, or once a gone worktree is there again, the box coming after
    it; also when its CLI is seen before that is known."""
    rig.state.set_sandboxed(sid(1), True, BOX)
    rig.core.boxes, rig.core.pending = False, pending
    rig.plan(1, 2)
    rig.start()
    rig.clock.advance(SETTLE + 6000)
    if pending:
        assert rig.core.closed == [] and rig.core.order() == [sid(1)]
        rig.core.sessions[100].session.launch_pending = False
        rig.clock.advance(400)
    assert rig.core.closed == [100] and rig.core.order() == [sid(1), sid(2)]
    rig.core.sessions[max(rig.core.sessions)].session.launch_pending = False
    rig.clock.advance(60_000)
    assert rig.outcomes() == {1: "failed (no-box)", 2: "resumed"}
    assert rig.state.is_sandboxed(sid(1)) and not rig.clock.sources


def test_no_box_for_a_pty_that_a_client_has_replaced_says_nothing(rig):
    rig.state.set_sandboxed(sid(1), True, BOX)
    rig.core.boxes, rig.core.pending = False, True
    rig.plan(1)
    rig.start()
    rig.clock.advance(SETTLE + 1000)
    ours = rig.core.sessions[100]
    rig.core.pending = False
    theirs = rig.core.spawn(sid(1), sandboxed=True)
    ours.session.launch_pending = False
    rig.clock.advance(60_000)
    assert rig.core.closed == [100] and theirs in rig.core.sessions
    assert rig.outcomes() == {1: "resumed"}


# -- what the person is told --------------------------------------------------------------------------


KILLED_AGAIN = "Sessions stopped again soon after an automatic resume, and left stopped"


@pytest.mark.parametrize("kind, resumed, stopped", [
    ("reboot", "Sessions resumed after the machine restarted",
     "Sessions stopped when the machine restarted"),
    ("crash", "Sessions resumed after the machine went down unexpectedly",
     "Sessions stopped when the machine went down unexpectedly"),
    ("killed", "Sessions resumed after their processes were killed",
     "Sessions stopped when their processes were killed"),
])
def test_a_row_for_what_became_of_them_by_kind(rig, kind, resumed, stopped):
    rig.run(1, 2, kind=kind)
    assert rig.core.told == [(f"{resumed} (2): task 1, task 2", False)]
    rig.core.told.clear()
    rig.state.set_setting(crashresume.SETTING, "off")
    rig.run(3, kind=kind)
    assert rig.core.told == [(f"{stopped} (1): task 3", False)]


def test_each_outcome_has_its_one_row(rig):
    """And only the held ones go to the command whoever is there."""
    rig.state.set_auto_resumed({sid(2): NOW - 600})
    rig.state.set_archived(sid(3), True)
    del rig.store.known[sid(4)]
    rig.core.answers = {sid(5): "no", sid(6): ALREADY_RUNNING_MSGID}
    agent = {"session": sid(7), "state": "skipped", "why": "agent"}
    cap = {"session": sid(8), "state": "skipped", "why": "cap"}
    unsaved = {"session": sid(9), "state": "failed", "why": "unsaved"}
    rig.run(1, 2, 3, 4, 5, 6, agent, cap, unsaved)
    assert rig.core.told == [
        ("Sessions resumed after the machine went down unexpectedly (1): task 1", False),
        (f"{KILLED_AGAIN} (1): task 2", True),
        ("Not resumed automatically (4): task 5, task 7, task 8, …", False),
    ]


def test_a_plan_too_old_says_who_was_left_out(rig):
    rig.state.set_archived(sid(2), True)
    rig.run(1, 2, found=NOW - 2 * crashresume.PLAN_STALE_S)
    assert rig.core.told == [("Not resumed automatically (1): task 1", False)]


@pytest.mark.parametrize("setting", ["reopen", "off"])
def test_nobody_is_told_of_what_was_put_away_or_is_gone(rig, setting):
    rig.state.set_setting(crashresume.SETTING, setting)
    rig.state.set_archived(sid(1), True)
    del rig.store.known[sid(2)]
    rig.run(1, 2)
    assert rig.core.told == [] and rig.left() is None


def test_nobody_is_told_of_a_session_they_opened_themselves(rig):
    rig.run({"session": sid(1), "state": "running"})
    assert rig.core.told == [] and rig.left() is None


@pytest.mark.parametrize("settled", [
    {"state": "resumed"}, {"state": "held"}, {"state": "failed", "why": "refused"},
    {"state": "skipped", "why": "cap"}, {"state": "skipped", "why": "off"},
])
def test_one_put_away_since_it_was_settled_is_in_no_row(rig, settled):
    """By an earlier start, say: only `pending` entries are looked at again."""
    rig.state.set_archived(sid(1), True)
    rig.know(2, project_name="shelved")
    rig.state.set_project_archived("shelved", True)
    del rig.store.known[sid(3)]
    away = [{"session": sid(n), **settled} for n in (1, 2, 3)]
    rig.run(*away)
    assert rig.core.told == [] and rig.left() is None
    rig.run(*away, {"session": sid(4), **settled})
    [(text, _always)] = rig.core.told
    assert text.endswith("(1): task 4")


def test_switched_off_meanwhile_both_are_told_of(rig):
    rig.plan(1, 2)
    rig.start()
    rig.clock.advance(SETTLE + 1000)
    assert rig.core.told == []  # not before it is all over
    rig.state.set_setting(crashresume.SETTING, "off")
    rig.clock.advance(60_000)
    assert [text.partition(":")[2] for text, _always in rig.core.told] == [" task 1", " task 2"]


def test_names_are_one_line_cut_short_and_three_at_most(rig):
    long = "x" * 39 + " and then some"
    rig.know(1, name="a\n  title\tof {n} lines")
    rig.know(2, name=long)
    rig.know(3, name="  ")
    done = [{"session": sid(n), "state": "resumed"} for n in (1, 2, 3)]
    head = "Sessions resumed after the machine went down unexpectedly"
    rig.run(*done)
    three = f"a title of {{n}} lines, {'x' * 39}, {sid(3)[:8]}"
    assert rig.core.told == [(f"{head} (3): {three}", False)]
    rig.core.told.clear()
    rig.run(*done, {"session": sid(4), "state": "resumed"})
    assert rig.core.told == [(f"{head} (4): {three}, …", False)]


def test_a_plan_is_told_once(rig):
    """Its last start had told, and did not get to remove it."""
    rig.run({"session": sid(1), "state": "resumed"}, 2, told=True)
    assert rig.outcomes() == {1: "resumed", 2: "resumed"} and rig.core.told == []


def test_the_plan_says_that_it_was_told(rig, monkeypatch):
    kept = []
    real = rig.state.set_interruption
    monkeypatch.setattr(
        rig.state, "set_interruption",
        lambda app_id, plan: (kept.append((plan and plan["told"], len(rig.core.told))), real(app_id, plan)),
    )
    rig.run(1)
    assert kept[-2:] == [(True, 1), (None, 1)]


def test_a_row_that_cannot_be_posted_costs_that_row(rig, caplog):
    rig.state.set_auto_resumed({sid(2): NOW - 600})
    broken = [RuntimeError("no")]

    def fails_once():
        if broken:
            raise broken.pop()

    rig.core.on_tell = fails_once
    rig.run(1, 2)
    assert rig.core.told == [(f"{KILLED_AGAIN} (1): task 2", True)]
    assert "could not be told" in caplog.text and rig.left() is None


def test_telling_that_fails_altogether_ends_the_plan_all_the_same(rig, monkeypatch, caplog):
    kept = []
    real = rig.state.set_interruption
    monkeypatch.setattr(
        rig.state, "set_interruption",
        lambda app_id, plan: (kept.append(plan and plan["told"]), real(app_id, plan)),
    )
    monkeypatch.setattr(resumer.Resumer, "_tell", lambda self: 1 / 0)
    rig.run(1)
    assert kept[-2:] == [True, None] and rig.left() is None
    assert rig.outcomes() == {1: "resumed"} and "could not be told" in caplog.text


def no_box_yet(rig):
    """A sandboxed session's launch that waits for its worktree, and gets no
    box in the end."""
    rig.state.set_sandboxed(sid(1), True, BOX)
    rig.core.boxes, rig.core.pending = False, True
    rig.plan(1)
    rig.start()


def test_no_box_after_it_was_told_of_as_resumed_is_told_once_more(rig):
    no_box_yet(rig)
    rig.clock.advance(SETTLE + 60_000)
    resumed = ("Sessions resumed after the machine went down unexpectedly (1): task 1", False)
    assert rig.core.told == [resumed] and rig.left() is None
    rig.core.sessions[100].session.launch_pending = False
    rig.clock.advance(60_000)
    assert rig.core.told == [resumed, ("Not resumed automatically (1): task 1", False)]
    assert rig.core.closed == [100] and rig.left() is None and not rig.clock.sources


def test_no_box_before_anything_was_told_is_one_row(rig):
    no_box_yet(rig)
    rig.clock.advance(SETTLE + 1000)
    rig.core.sessions[100].session.launch_pending = False
    rig.clock.advance(60_000)
    assert rig.core.told == [("Not resumed automatically (1): task 1", False)]


def test_no_box_once_the_service_stops_is_told_to_nobody(rig):
    no_box_yet(rig)
    rig.clock.advance(SETTLE + 60_000)
    rig.core.told.clear()
    rig.resumer.stop()
    rig.core.sessions[100].session.launch_pending = False
    rig.clock.advance(60_000)
    assert rig.core.told == [] and rig.core.closed == [100]


# -- the setting, changed meanwhile ----------------------------------------------------------------


def test_switched_off_meanwhile_the_rest_stays(rig):
    rig.plan(1, 2, 3)
    rig.start()
    rig.clock.advance(SETTLE + 1000)
    rig.state.set_setting(crashresume.SETTING, "off")
    rig.clock.advance(60_000)
    assert rig.outcomes() == {1: "resumed", 2: "skipped (off)", 3: "skipped (off)"}
    assert rig.core.closed == [] and rig.left() is None


def test_put_away_meanwhile_it_is_not_started(rig):
    rig.plan(1, 2, 3)
    rig.start()
    rig.clock.advance(SETTLE + 1000)
    rig.state.set_archived(sid(2), True)
    del rig.store.known[sid(3)]
    rig.clock.advance(60_000)
    assert rig.outcomes() == {1: "resumed", 2: "skipped (archived)", 3: "skipped (gone)"}
    assert set(rig.state.get_auto_resumed()) == {sid(1)}


# -- a plan the last start left -----------------------------------------------------------------------


@pytest.mark.parametrize("age", [60, crashresume.PLAN_STALE_S - SETTLE_S])
def test_a_plan_left_unfinished_goes_on_where_it_was(rig, age):
    """A message it owes keeps no plan."""
    done = {"session": sid(1), "state": "resumed", "message": "due"}
    rig.run(done, 2, {"session": sid(3), "state": "failed", "why": "refused"}, found=NOW - age)
    assert rig.core.order() == [sid(2)] and rig.left() is None
    assert rig.outcomes() == {1: "resumed", 2: "resumed", 3: "failed (refused)"}


@pytest.mark.parametrize("age", [crashresume.PLAN_STALE_S, 5 * 86_400, -60], ids=["hour", "days", "future"])
def test_an_old_plan_starts_nothing(rig, age):
    """Nor holds anything, whatever the stamps and the setting say. One from
    later than now is of no known age: the clock was set back."""
    rig.state.set_auto_resumed({sid(2): NOW - 600})
    rig.state.set_setting(crashresume.SETTING, "off")
    rig.run({"session": sid(1), "state": "resumed"}, 2, 3, found=NOW - age)
    assert rig.core.asked == [] and rig.left() is None
    assert rig.outcomes() == {1: "resumed", 2: "skipped (stale)", 3: "skipped (stale)"}


@pytest.mark.parametrize("found", [NOW - 2 * 3600, NOW + 2 * 3600], ids=["on", "back"])
def test_a_plan_of_this_start_is_never_too_old(rig, found):
    """The clock was set two hours on, or back, as the network came up."""
    rig.plan(1, found=found)
    rig.start(found_now=True)
    rig.clock.advance(60_000)
    assert rig.outcomes() == {1: "resumed"}


def test_one_that_was_being_started_as_the_service_died_is_held(rig):
    """Its stamp was written and nothing else: it may be what took it down."""
    rig.state.set_auto_resumed({sid(1): NOW - 20})
    rig.run(1, 2)
    assert rig.outcomes() == {1: "held", 2: "resumed"}


# -- what goes wrong -------------------------------------------------------------------------------------


def test_an_error_costs_one_entry(rig, monkeypatch):
    rig.core.answers = {sid(1): RuntimeError("no")}
    archived = rig.state.is_archived

    def broken(session_id):
        if session_id == sid(3):
            raise RuntimeError("no")
        return archived(session_id)

    monkeypatch.setattr(rig.state, "is_archived", broken)
    rig.run(1, 2, 3, 4)
    assert rig.outcomes() == {
        1: "failed (refused)", 2: "resumed", 3: "failed (refused)", 4: "resumed",
    }


def test_an_error_of_the_whole_ends_the_plan(rig, monkeypatch):
    monkeypatch.setattr(rig.core, "cli_found", lambda: 1 / 0)
    rig.run(1, 2)
    assert rig.outcomes() == {1: "failed (refused)", 2: "failed (refused)"}
    assert rig.core.asked == [] and rig.left() is None and not rig.clock.sources


def test_with_no_stamp_on_the_disk_nothing_is_started(rig, monkeypatch):
    """Each entry while it lasts, and no longer. The stamp is taken back: it was
    not resumed."""
    real, fails = rig.state.set_auto_resumed, [2]

    def full(stamps):
        real(stamps)  # in memory, as the state has it when its save raises
        if len(stamps) and fails[0]:
            fails[0] -= 1
            raise OSError("disk full")

    monkeypatch.setattr(rig.state, "set_auto_resumed", full)
    rig.run(1, 2, 3)
    assert rig.outcomes() == {1: "failed (unsaved)", 2: "failed (unsaved)", 3: "resumed"}
    assert rig.core.order() == [sid(3)] and set(rig.state.get_auto_resumed()) == {sid(3)}


def test_a_disk_that_takes_nothing_starts_nothing(rig, monkeypatch):
    rig.plan(1, 2)

    def full(**_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(rig.state, "save", full)
    rig.start()
    rig.clock.advance(600_000)
    assert rig.outcomes() == {1: "failed (unsaved)", 2: "failed (unsaved)"}
    assert rig.core.asked == [] and rig.state.get_auto_resumed() == {} and rig.resumer.over


def test_a_plan_whose_progress_cannot_be_saved_is_worked_through(rig, monkeypatch, caplog):
    real = rig.state.set_interruption
    rig.plan(1, 2)

    def full(app_id, plan):
        real(app_id, plan)
        raise OSError("disk full")

    monkeypatch.setattr(rig.state, "set_interruption", full)
    rig.start()
    rig.clock.advance(600_000)
    assert rig.outcomes() == {1: "resumed", 2: "resumed"} and rig.left() is None
    assert "plan was not saved" in caplog.text and "plan was not removed" in caplog.text


def test_a_plan_that_is_only_in_memory_is_taken_up(rig, monkeypatch):
    """Its own write failed as the start found it (`adopt_ptys`)."""
    save = rig.state.save

    def full(**_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(rig.state, "save", full)
    with pytest.raises(OSError):
        rig.plan(1)
    monkeypatch.setattr(rig.state, "save", save)
    assert on_disk(rig.core).get("interruptions", {}) == {}
    rig.start()
    rig.clock.advance(60_000)
    assert rig.outcomes() == {1: "resumed"}


# -- the stop ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("when", ["the store", "the settle", "the reading", "a launch"])
def test_a_stop_leaves_the_plan_and_starts_nothing_more(rig, when):
    rig.store.scanned = when != "the store"
    rig.hold = when == "the reading"
    rig.plan(1, 2)
    one = rig.start()
    rig.clock.advance({"the settle": SETTLE - 1}.get(when, SETTLE + 1000))
    asked = list(rig.core.asked)
    assert len(asked) == (1 if when == "a launch" else 0)
    one.stop()
    one.stop()
    assert not rig.store.handlers
    for land in rig.later:
        land()
    rig.clock.advance(600_000)
    assert rig.core.asked == asked and not rig.clock.sources and rig.core.told == []
    states = [e["state"] for e in on_disk(rig.core)["interruptions"][APP]["entries"]]
    assert states == (["resumed", "pending"] if asked else ["pending", "pending"])


def test_the_thread_lands_on_the_main_loop():
    from test_keeper import pump

    got = []
    resumer._on_thread(lambda: 5, got.append)
    pump(lambda: got == [5], what="the landing")
