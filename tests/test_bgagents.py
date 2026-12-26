# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The background agents on the service (collins.service.bgagents, spec
§3.22, PR-1.12d), over the real store and state and a fake `claude agents`
runner: a /bg handoff whose fork turns up within the watch's 30 tries is
recorded and its rows go from disabled-and-pending to running; one whose
agent never turns up is recorded on disk and then cleared; the replay at
start pairs a pending detach left by a previous service; the agent list's
word on working agents feeds the tracker while a session is attached to
one; and the gate (`can_background`) is the service's."""

from __future__ import annotations

import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from collins.providers import BackgroundAgent, ClaudeProvider
from collins.service import bgagents
from collins.service.bgagents import NUDGE_DELAY_MS, PENDING, RUNNING, WATCH_ATTEMPTS, BackgroundAgents
from collins.sessions import discover_sessions
from collins.store import SessionStore


class FakeProvider:
    """The agent CLI: `background_agents` answers the next of *answers*
    (the last one again once they run out)."""

    id = "claude"
    supports_fork = True

    def __init__(self, *answers):
        self.answers = list(answers) or [[]]
        self.asked = 0

    def background_agents(self, include_finished=False):
        self.asked += 1
        index = min(self.asked - 1, len(self.answers) - 1)
        return list(self.answers[index])

    def transcripts_for_cwd(self, cwd):
        return []

    def background_exit(self):
        return "/bg\r"


class FakePoller:
    def __init__(self):
        self.background_ids: set[str] = set()
        self._on_change = lambda changed: None
        self.started = None
        self.polling = None
        self.refreshes = 0

    def set_on_change(self, on_change):
        self._on_change = on_change

    def start(self, dirs):
        self.started = list(dirs)

    def stop(self):
        pass

    def set_polling(self, enabled):
        self.polling = enabled

    def refresh(self):
        self.refreshes += 1

    def forget(self, ids):
        self.report(self.background_ids - ids)

    def report(self, ids):
        """What BackgroundStatusPoller._apply does with a fetch."""
        changed = set(ids) ^ self.background_ids
        self.background_ids = set(ids)
        if changed:
            self._on_change(changed)


class Timers:
    def __init__(self):
        self.pending: dict[int, tuple] = {}
        self._next = 1

    def add(self, ms, fn, *args):
        source = self._next
        self._next += 1
        self.pending[source] = (ms, fn, args)
        return source

    def remove(self, source):
        self.pending.pop(source, None)

    def fire(self, ms):
        for source, (when, fn, args) in list(self.pending.items()):
            if when == ms:
                del self.pending[source]
                fn(*args)


class FakeSession:
    def __init__(self, session_id, provider, cwd="/home/user/alpha", attached_background=False):
        self.session_id = session_id
        self.provider = provider
        self.fork = False
        self.sandboxed = False
        self.attached_background = attached_background
        self.cwd = cwd
        self.nudged = 0

    def current_agent_cwd(self):
        return self.cwd

    def nudge_exit(self):
        self.nudged += 1


class FakeRecord:
    def __init__(self, session):
        self.session = session
        self.exited = False
        self.handle = "s-1"


class Activity:
    def __init__(self):
        self.readings = []

    def background_busy(self, ids):
        self.readings.append(ids)


@pytest.fixture
def world(app_state, projects_dir):
    _root, ids = projects_dir
    state = app_state.AppState(migrate=True, device=False)
    store = SessionStore(state)
    store._last_sessions = discover_sessions()
    store._apply()
    return store, state, ids


def make(world, provider, *records, deferred=None, activity=None, busy=None, settings=None):
    store, state, _ids = world
    timers = Timers()
    poller = FakePoller()
    sleeps = []

    def spawn(work):
        if deferred is not None:
            deferred.append(work)
        else:
            work()

    bg = BackgroundAgents(
        store=store,
        state=state,
        records=lambda: list(records),
        activity=activity,
        get_setting=(settings or {}).get,
        fetch_ids=lambda: set(),
        fetch_busy=busy or (lambda: set()),
        watch_dirs=lambda: ["/nowhere/jobs"],
        get_provider=lambda _name: provider,
        timeout_add=timers.add,
        source_remove=timers.remove,
        land=lambda fn, *args: fn(*args),
        spawn=spawn,
        sleep=sleeps.append,
        poller=poller,
    )
    return bg, poller, timers, sleeps


def item(store, session_id):
    return store.get_item(session_id)


# -- the handoff -------------------------------------------------------------------------


def test_a_fork_matched_within_the_watch_is_recorded_and_its_row_runs(world):
    store, state, ids = world
    old = ids["alpha1"]
    fork = "fork-0001"
    # Listed before the /bg: nothing. Then three tries see nothing new, the
    # fourth sees the fork in the session's directory.
    nothing = []
    found = [BackgroundAgent(session_id=fork, job_id="j1", cwd="/home/user/alpha")]
    provider = FakeProvider(nothing, nothing, nothing, nothing, found)
    session = FakeSession(old, provider)
    record = FakeRecord(session)
    deferred = []
    bg, poller, timers, sleeps = make(world, provider, record, deferred=deferred)
    bg.start()
    assert poller.started == ["/nowhere/jobs"]

    bg.handoff(record)
    # Before the watch says anything: on disk, the rows disabled and shown running.
    assert old in state.get_pending_detaches()
    assert item(store, old).backgrounding is True
    assert item(store, old).background == PENDING
    assert bg.detaching_now(old) and bg.is_detached(old)
    assert item(store, ids["alpha2"]).can_background is False  # the gate is shut app-wide

    deferred.pop()()  # the watch's thread
    assert len(sleeps) == 3 < WATCH_ATTEMPTS
    assert state.resolve_forward(old) == fork
    assert old not in state.get_pending_detaches()
    assert item(store, old).backgrounding is False  # confirmed: openable again
    assert item(store, old).background == PENDING  # until the agent list says so
    assert poller.refreshes == 1
    timers.fire(700)
    assert session.nudged == 1

    poller.report({fork})  # the agent list lists the fork
    assert item(store, old).background == RUNNING
    assert old not in bg.pending
    assert bg.is_detached(old)


def test_a_detach_whose_agent_never_appears_is_recorded_then_cleared(world):
    store, state, ids = world
    old = ids["alpha1"]
    provider = FakeProvider([])
    record = FakeRecord(FakeSession(old, provider))
    deferred = []
    bg, _poller, _timers, sleeps = make(world, provider, record, deferred=deferred)
    bg.start()
    bg.handoff(record)
    recorded = state.get_pending_detaches()[old]
    assert recorded == {"provider": "claude", "cwd": "/home/user/alpha", "uuid": recorded["uuid"]}
    deferred.pop()()  # the watch's thread: thirty tries, then it gives up
    assert len(sleeps) == WATCH_ATTEMPTS
    assert old not in state.get_pending_detaches()
    assert item(store, old).backgrounding is False
    assert item(store, old).background == ""
    assert not bg.is_detached(old)
    assert state.resolve_forward(old) == old


def test_a_detach_in_place_keeps_the_id_and_the_safety_timer_lets_go(world):
    store, state, ids = world
    old = ids["alpha1"]
    provider = FakeProvider([], [BackgroundAgent(session_id=old, job_id="j1", cwd="/home/user/alpha")])
    record = FakeRecord(FakeSession(old, provider))
    bg, _poller, timers, _sleeps = make(world, provider, record)
    bg.start()
    bg.handoff(record)
    assert state.resolve_forward(old) == old  # detached in place: nothing to record
    assert item(store, old).backgrounding is False
    assert item(store, old).background == PENDING
    timers.fire(45_000)  # never listed: the assumption goes
    assert item(store, old).background == ""


# -- across restarts -----------------------------------------------------------------------


def test_the_replay_at_start_pairs_a_pending_detach(world):
    store, state, ids = world
    old, gone = ids["alpha1"], ids["beta1"]
    state.set_pending_detach(old, provider="claude", cwd="/home/user/alpha", uuid="")
    state.set_pending_detach(gone, provider="claude", cwd="/home/user/beta", uuid="")
    provider = FakeProvider([BackgroundAgent(session_id="fork-0002", job_id="j2", cwd="/home/user/alpha")])
    bg, _poller, _timers, _sleeps = make(world, provider)
    bg.start()
    assert state.resolve_forward(old) == "fork-0002"
    assert state.resolve_forward(gone) == gone  # nothing matched: dropped
    assert state.get_pending_detaches() == {}


# -- the busy feed -------------------------------------------------------------------------


def test_the_busy_ids_feed_the_tracker_while_a_session_is_attached(world):
    _store, _state, ids = world
    provider = FakeProvider([])
    attached = FakeRecord(FakeSession(ids["alpha1"], provider, attached_background=True))
    activity = Activity()
    records = []
    bg, _poller, timers, _sleeps = make(
        world, provider, attached, activity=activity, busy=lambda: {ids["alpha1"]}
    )
    bg._records = lambda: list(records)
    bg.sync_busy_poll()
    assert activity.readings == [] and not timers.pending  # nobody attached: no poll
    records.append(attached)
    bg.sync_busy_poll()
    assert activity.readings == [{ids["alpha1"]}]  # the first answer at once
    timers.fire(next(iter(timers.pending.values()))[0])
    assert len(activity.readings) == 2
    records.clear()
    bg.sync_busy_poll()
    assert not timers.pending


def test_a_session_adopted_attached_is_polled_for_from_the_start(world):
    """The last service's sessions are there before the agents are."""
    _store, _state, ids = world
    provider = FakeProvider([])
    for attached in (True, False):
        record = FakeRecord(FakeSession(ids["alpha1"], provider, attached_background=attached))
        activity = Activity()
        bg, _poller, timers, _sleeps = make(
            world, provider, record, activity=activity, busy=lambda: {ids["alpha1"]}
        )
        bg.start()
        assert activity.readings == ([{ids["alpha1"]}] if attached else [])
        assert (bg._busy_poll is not None) is attached
        bg.stop()
        assert not timers.pending


# -- the gate and the setting -----------------------------------------------------------


def test_the_gate_is_the_services_and_one_handoff_shuts_it(world):
    store, _state, ids = world
    provider = FakeProvider([])
    one = FakeRecord(FakeSession(ids["alpha1"], provider))
    two = FakeRecord(FakeSession(ids["alpha2"], provider))
    deferred = []
    bg, _poller, _timers, _sleeps = make(world, provider, one, two, deferred=deferred)
    bg.start()
    assert item(store, ids["alpha1"]).can_background and item(store, ids["alpha2"]).can_background
    assert not item(store, ids["beta1"]).can_background  # no live session
    bg.handoff(one)
    assert not item(store, ids["alpha2"]).can_background
    bg.confirm_backgrounding(ids["alpha1"])
    assert item(store, ids["alpha2"]).can_background


def test_the_poll_setting_is_read_on_the_service(world):
    provider = FakeProvider([])
    settings = {"background_status_poll": True}
    bg, poller, _timers, _sleeps = make(world, provider, settings=settings)
    bg.start()
    assert poller.polling is True
    settings["background_status_poll"] = False
    bg.settings_changed()
    assert poller.polling is False


def test_a_worktree_a_background_agent_works_in_is_shared(world):
    store, _state, ids = world
    provider = FakeProvider([])
    bg, poller, _timers, _sleeps = make(world, provider)
    bg.start()
    assert not bg.worktree_shared(ids["alpha2"], "/home/user/alpha")
    poller.report({ids["alpha1"]})
    assert bg.worktree_shared(ids["alpha2"], "/home/user/alpha")
    assert bg.worktree_shared(ids["alpha1"], "/elsewhere")  # runs on as an agent itself
    assert bg.session_is_running(ids["alpha1"]) and not bg.session_is_running(ids["beta1"])


def test_a_second_handoff_of_one_session_is_refused_while_the_first_is_pending(world):
    store, state, ids = world
    old = ids["alpha1"]
    provider = FakeProvider([])
    record = FakeRecord(FakeSession(old, provider))
    deferred = []
    bg, _poller, _timers, _sleeps = make(world, provider, record, deferred=deferred)
    bg.start()
    assert bg.handoff(record) == ""
    bg.confirm_backgrounding(old)  # confirmed, still pending until listed
    assert bg.handoff(record) == "in-flight"
    assert len(deferred) == 1  # one watch, never two
    assert bg.blocker(record.session) == "in-flight"
    assert not item(store, old).can_background


def test_a_restart_mid_handoff_is_paired_by_the_next_services_replay(world):
    store, state, ids = world
    old = ids["alpha1"]
    fork = "fork-0004"
    provider = FakeProvider([])
    record = FakeRecord(FakeSession(old, provider))
    deferred = []
    first, _poller, _timers, _sleeps = make(world, provider, record, deferred=deferred)
    first.start()
    first.handoff(record)
    first.stop()  # the service stops before the watch lands
    assert old in state.get_pending_detaches()
    provider.answers = [[BackgroundAgent(session_id=fork, job_id="j4", cwd="/home/user/alpha")]]
    provider.asked = 0
    deferred.pop()()  # the dead service's watch lands into a stopped instance: nothing
    assert state.resolve_forward(old) == old
    second, _poller2, _timers2, _sleeps2 = make(world, provider)
    second.start()  # the replay
    assert state.resolve_forward(old) == fork
    assert state.get_pending_detaches() == {}


def test_the_agent_list_confirms_an_in_place_detach_before_the_watch(world):
    store, state, ids = world
    old = ids["alpha1"]
    provider = FakeProvider([])
    record = FakeRecord(FakeSession(old, provider))
    deferred = []
    bg, poller, timers, _sleeps = make(world, provider, record, deferred=deferred)
    bg.start()
    bg.handoff(record)
    poller.report({old})  # the jobs dir woke the poller first
    assert old not in bg.pending and not bg.detaching
    assert item(store, old).background == RUNNING and not item(store, old).backgrounding
    assert old not in state.get_pending_detaches()
    assert not timers.pending  # the safety timer went with it


def test_a_refresh_hands_a_pending_detach_to_the_forks_discovered_row(world):
    store, state, ids = world
    old, fork = ids["alpha1"], ids["alpha2"]
    provider = FakeProvider([])
    record = FakeRecord(FakeSession(old, provider))
    bg, _poller, _timers, _sleeps = make(world, provider, record, deferred=[])
    bg.start()
    bg.handoff(record)
    state.forward_session(old, fork)  # the watch's record, its row already scanned
    store._apply()
    assert old not in bg.pending and item(store, fork).background == ""


def test_an_exit_repolls_only_when_the_cache_lists_the_chain(world):
    _store, state, ids = world
    provider = FakeProvider([])
    bg, poller, _timers, _sleeps = make(world, provider)
    bg.start()
    bg.session_ended(ids["alpha1"])
    assert poller.refreshes == 0
    state.forward_session(ids["alpha1"], "fork-0005")
    poller.background_ids = {"fork-0005"}
    bg.session_ended(ids["alpha1"])
    assert poller.refreshes == 1
    bg.session_ended(None)
    assert poller.refreshes == 1


def test_stop_leaves_no_timer_and_no_listener_and_lands_nothing(world):
    store, state, ids = world
    old = ids["alpha1"]
    provider = FakeProvider([])
    attached = FakeRecord(FakeSession(ids["alpha2"], provider, attached_background=True))
    deferred = []
    bg, _poller, timers, _sleeps = make(world, provider, attached, deferred=deferred, activity=Activity())
    bg.start()
    bg.sync_busy_poll()
    bg.mark_backgrounding(old)
    assert timers.pending  # the safety timer and the busy poll
    handler = bg._refreshed_handler
    assert store.handler_is_connected(handler)
    bg.stop()
    assert not timers.pending and not bg.pending
    assert not store.handler_is_connected(handler)  # the store's refreshes reach it no more
    # A repair or a watch landing after the stop changes nothing.
    bg.repair_landed({"session": old, "old": old}, "fork-0009")
    bg._on_backgrounded(attached, old, "fork-0009")
    assert state.resolve_forward(old) == old


def test_stop_cancels_a_pending_exit_nudge(world):
    """A confirmed handoff schedules the exit nudge `NUDGE_DELAY_MS` later;
    a stop in between removes it (the review's nit 4: the nudge was the one
    timer `stop()` left, firing on a record the pty server had closed)."""
    store, state, ids = world
    old = ids["alpha1"]
    provider = FakeProvider([])
    record = FakeRecord(FakeSession(old, provider))
    bg, _poller, timers, _sleeps = make(world, provider, record)
    bg.start()
    bg.mark_backgrounding(old)
    bg._on_backgrounded(record, old, "")
    assert any(when == NUDGE_DELAY_MS for when, _fn, _args in timers.pending.values())
    bg.stop()
    assert not timers.pending and not bg._nudges
    # Fired instead: it lets go of its own entry.
    bg2, _poller, timers2, _sleeps = make(world, provider, record)
    bg2.start()
    bg2.mark_backgrounding(old)
    bg2._on_backgrounded(record, old, "")
    timers2.fire(NUDGE_DELAY_MS)
    assert not bg2._nudges and record.session.nudged
    bg2.stop()


# -- the stop: what is asked about, and the CLI's own command ------------------------------


class StagedCLI(ClaudeProvider):
    """The real provider over a `claude` staged on the disk: it lists what the
    test wrote down and runs the test's own few lines of sh for a stop."""

    def __init__(self, directory):
        self.dir = directory
        directory.mkdir()
        cli = directory / "claude"
        cli.write_text(
            """#!/bin/sh
cd "$(dirname "$0")" || exit 9
echo "$*" >> argv
case "$1" in
  agents) [ -e unreadable ] && exit 1; cat agents.json;;
  stop) . ./stop.sh;;
esac
"""
        )
        cli.chmod(0o755)
        self.list([])
        self.on_stop("echo '[]' > agents.json")

    def cli_path(self):
        return str(self.dir / "claude")

    def list(self, entries):
        (self.dir / "agents.json").write_text(json.dumps(entries))

    def on_stop(self, body):
        (self.dir / "stop.sh").write_text(body + "\n")

    @property
    def stops(self):
        path = self.dir / "argv"
        lines = path.read_text().splitlines() if path.exists() else []
        return [line for line in lines if line != "agents --json"]


def job(session_id, job_id, cwd, **more):
    return {"sessionId": session_id, "id": job_id, "kind": "background", "cwd": str(cwd), **more}


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


@pytest.fixture
def stopping(world, tmp_path, monkeypatch):
    """A row whose agent, `job1`, works in a clean worktree of a real
    repository; another session of the store in the repository itself."""
    store, state, ids = world
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    who = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    git(repo, *who, "commit", "-q", "--allow-empty", "-m", "x")
    tree = repo / ".claude" / "worktrees" / "oasis"
    git(repo, "worktree", "add", "-q", "-b", "worktree-oasis", str(tree))
    cli = StagedCLI(tmp_path / "cli")
    sid = ids["alpha1"]
    cli.list([job(sid, "job1", tree)])
    bg, poller, timers, sleeps = make(world, cli)
    asked = SimpleNamespace(shares=False, mine=set(), entering=[])
    bg._entering = lambda: asked.entering
    bg._shares = lambda session_id, path: asked.shares
    bg._owns_pids = lambda pids: bool(pids & asked.mine)
    poller.background_ids = {sid}
    worker = SimpleNamespace(check=lambda: None)

    def check(session_id=sid):
        return bg.agent_check(worker, {"inputs": bg.stop_inputs(session_id)})

    def stop(session_id=sid):
        return bg.agent_stop(worker, {"inputs": bg.stop_inputs(session_id)})

    return SimpleNamespace(
        bg=bg, poller=poller, sleeps=sleeps, store=store, state=state, ids=ids, sid=sid, cli=cli,
        repo=repo, tree=tree, asked=asked, check=check, stop=stop, worker=worker, timers=timers,
    )


def refused(stopping, msgid, error=bgagents.jobs.JobFailed):
    """The stop says *msgid*, and no command was ever run for it."""
    with pytest.raises(error) as told:
        stopping.stop()
    assert told.value.msgid == msgid
    assert stopping.cli.stops == []
    assert stopping.poller.background_ids == {stopping.sid}
    return told.value


def test_the_check_of_a_clean_worktree(stopping):
    said = stopping.check()
    assert said == {
        "job": "job1", "cwd": str(stopping.tree), "worktree": str(stopping.tree),
        "dirty": False, "shared": False, "finished": False, "can_stop": True,
    }
    # From a directory below it, the worktree is still the whole of it.
    (stopping.tree / "src").mkdir()
    stopping.cli.list([job(stopping.sid, "job1", stopping.tree / "src")])
    assert stopping.check()["worktree"] == str(stopping.tree)
    assert stopping.cli.stops == []


def test_the_check_of_an_agent_in_no_worktree(stopping):
    stopping.asked.shares = True  # beside others in the repository: nothing is lost
    stopping.cli.list([job(stopping.sid, "job1", stopping.repo)])
    (stopping.repo / "new.txt").write_text("x")
    said = stopping.check()
    assert said["worktree"] is None and said["can_stop"] is True
    assert said["dirty"] is False and said["shared"] is False
    # One whose worktree is gone already has none to lose either.
    stopping.cli.list([job(stopping.sid, "job1", stopping.repo / ".claude" / "worktrees" / "gone")])
    assert stopping.check()["worktree"] is None
    assert stopping.stop() == {"worktree_removed": False}


def test_uncommitted_changes_are_said(stopping):
    (stopping.tree / "new.txt").write_text("x")
    said = stopping.check()
    assert said["dirty"] is True and said["can_stop"] is True


@pytest.mark.parametrize("how", ["no .git", "git fails"])
def test_a_worktree_nobody_can_read_is_dirty_and_never_stopped(stopping, monkeypatch, how):
    if how == "no .git":
        (stopping.tree / ".git").unlink()
    else:
        monkeypatch.setattr(bgagents.gitfiles, "status_porcelain", lambda *_a: None)
    said = stopping.check()
    assert said["dirty"] is True and said["can_stop"] is False
    assert said["error"] == bgagents.WORKTREE_UNREAD_MSGID
    refused(stopping, bgagents.WORKTREE_UNREAD_MSGID)


def _another_agent(stopping, **more):
    below = stopping.tree / "src"
    stopping.cli.list([job(stopping.sid, "job1", stopping.tree), job("other", "job2", below, **more)])


def _a_terminal(stopping, pid=0):
    entry = {"sessionId": "elsewhere", "kind": "interactive", "cwd": str(stopping.tree), "pid": pid}
    stopping.cli.list([job(stopping.sid, "job1", stopping.tree), entry])


def _on_a_pty(stopping):
    stopping.asked.shares = True


def _on_its_way(stopping):
    other = stopping.ids["beta1"]
    stopping.state.set_pending_detach(other, provider="claude", cwd=str(stopping.tree), uuid="")
    stopping.bg.mark_backgrounding(other)


@pytest.mark.parametrize(
    "share",
    [_another_agent, _a_terminal, _on_a_pty, _on_its_way],
    ids=["another agent", "a terminal of nobody's", "an agent pty", "a /bg on its way"],
)
def test_a_worktree_another_session_works_in_is_never_risked(stopping, share):
    share(stopping)
    said = stopping.check()
    assert said["shared"] is True and said["finished"] is False and said["job"] == "job1"
    told = refused(stopping, bgagents.SHARED_MSGID, bgagents.jobs.JobRefused)
    assert told.details == {"path": str(stopping.tree)}
    assert not stopping.bg.holding


def test_a_finished_agent_still_listed_there_is_a_reason_of_its_own(stopping):
    _another_agent(stopping, state="done")
    said = stopping.check()
    assert said["shared"] is True and said["finished"] is True
    told = refused(stopping, bgagents.SHARED_FINISHED_MSGID, bgagents.jobs.JobRefused)
    assert told.details == {"path": str(stopping.tree), "finished": True}
    assert not stopping.bg.holding


@pytest.mark.parametrize("live", ["an agent", "a terminal", "a pty", "a /bg on its way"])
def test_beside_one_at_work_a_finished_agent_is_not_the_reason(stopping, live):
    jobs = [job(stopping.sid, "job1", stopping.tree), job("over", "job2", stopping.tree, state="done")]
    if live == "an agent":
        jobs.append(job("third", "job3", stopping.tree))
    elif live == "a terminal":
        jobs.append({"sessionId": "elsewhere", "kind": "interactive", "cwd": str(stopping.tree), "pid": 0})
    elif live == "a pty":
        _on_a_pty(stopping)
    else:
        _on_its_way(stopping)
    stopping.cli.list(jobs)
    said = stopping.check()
    assert said["shared"] is True and said["finished"] is False
    told = refused(stopping, bgagents.SHARED_MSGID, bgagents.jobs.JobRefused)
    assert "finished" not in told.details


# The hold: nothing is started in the worktree while its agent is being stopped.


@pytest.mark.parametrize("how", ["succeeds", "fails", "cannot tell", "times out", "raises"])
def test_the_worktree_is_held_from_the_last_look_to_the_end_of_the_stop(stopping, monkeypatch, how):
    bg, seen = stopping.bg, []
    run, land = bgagents.providers.run_cli, bg._land

    def landing(fn, *args):
        land(fn, *args)
        seen.append(bg.held(str(stopping.tree)))

    def cli(argv, timeout):
        if argv[1] == "stop":
            seen.append(bg.held(str(stopping.tree)))
        if how == "raises":
            raise RuntimeError("no such luck")
        return run(argv, timeout=timeout)

    if how == "fails":
        stopping.cli.on_stop("true")
    elif how == "cannot tell":
        stopping.cli.on_stop("touch unreadable")
    elif how == "times out":
        monkeypatch.setattr(bgagents, "STOP_TIMEOUT_S", 0.2)
        stopping.cli.on_stop("exec sleep 5")
    bg._sleep = lambda _s: seen.append(bg.held(str(stopping.tree)))
    bg._land = landing
    inputs = {"inputs": bg.stop_inputs(stopping.sid)}
    found = bg._read_agent(inputs["inputs"])
    monkeypatch.setattr(bg, "_read_agent", lambda _inputs: found)
    monkeypatch.setattr(bgagents.providers, "run_cli", cli)
    if how == "succeeds":
        bg.agent_stop(stopping.worker, inputs)
    else:
        with pytest.raises(RuntimeError if how == "raises" else bgagents.jobs.JobFailed):
            bg.agent_stop(stopping.worker, inputs)
    # The look's own landing, the stop, whatever came between, the release.
    on = how in ("cannot tell", "times out")  # held on: the agent may go yet
    assert len(seen) >= 3 and all(seen[:-1]) and seen[-1] is on
    assert bg.holding is on and bg._held == {}


@pytest.fixture
def unknown(stopping):
    """The agent was asked to stop, and the list could not be read after it."""
    stopping.cli.on_stop("touch unreadable")
    with pytest.raises(bgagents.jobs.JobFailed) as told:
        stopping.stop()
    assert told.value.details["unsure"] is True
    (stopping.cli.dir / "unreadable").unlink()
    assert stopping.bg.held(str(stopping.tree)) and stopping.bg.held_repository(str(stopping.repo))
    return stopping


HOLD_MS = int(bgagents.HOLD_UNSURE_S * 1000)


def _late_timers(stopping):
    return [ms for ms, *_rest in stopping.timers.pending.values() if ms == HOLD_MS]


def test_a_late_hold_is_let_go_once_the_agent_is_read_to_be_over(unknown):
    def look(**fields):
        entry = job(unknown.sid, "job1", unknown.tree, **fields)
        unknown.cli.list([job("other", "job2", unknown.repo), entry])
        unknown.check()
        return unknown.bg.holding

    assert look() and look()  # still up, and still up
    assert not look(state="stopped")
    assert _late_timers(unknown) == []


def test_a_late_hold_stands_through_the_pollers_readings(unknown):
    """They list sessions alone, and the job may be up under another id."""
    for ids in ({unknown.sid}, {"other"}, set()):
        unknown.poller.report(ids)
        assert unknown.bg.holding and _late_timers(unknown) == [HOLD_MS]
    unknown.timers.fire(HOLD_MS)
    assert not unknown.bg.holding


def test_a_late_hold_knows_its_agent_by_its_job_too(unknown):
    """A `/clear` in the agent, say: the same job, under another id."""
    unknown.cli.list([job("another", "job1", unknown.tree)])
    unknown.poller.report({"another"})
    unknown.check()
    assert unknown.bg.holding


def test_a_late_hold_knows_its_agent_by_its_session_too(unknown):
    unknown.cli.list([job(unknown.sid, "job9", unknown.tree)])
    unknown.check()
    assert unknown.bg.holding


def test_a_late_hold_is_let_go_once_the_agent_has_left_the_list(unknown):
    unknown.cli.list([])
    unknown.check()
    assert not unknown.bg.holding and _late_timers(unknown) == []


def test_a_late_hold_outlasts_a_list_that_cannot_be_read_and_not_its_time(unknown):
    (unknown.cli.dir / "unreadable").touch()
    assert unknown.check()["can_stop"] is False
    assert unknown.bg.holding and _late_timers(unknown) == [HOLD_MS]
    unknown.timers.fire(HOLD_MS)
    assert not unknown.bg.holding and not unknown.bg.held_repository(str(unknown.repo))


def test_no_second_stop_while_the_first_may_still_happen(unknown):
    ran = list(unknown.cli.stops)
    with pytest.raises(bgagents.jobs.JobRefused) as told:
        unknown.stop()
    assert (told.value.msgid, told.value.details) == (bgagents.SETTLING_MSGID, {"unsure": True})
    assert unknown.cli.stops == ran and _late_timers(unknown) == [HOLD_MS]  # and no longer for it
    unknown.timers.fire(HOLD_MS)
    unknown.cli.on_stop("echo '[]' > agents.json")
    assert unknown.stop() == {"worktree_removed": False}
    assert not unknown.bg.holding


def test_another_rows_agent_can_be_stopped_meanwhile(unknown):
    other = unknown.ids["beta1"]
    unknown.cli.list([job(unknown.sid, "job1", unknown.tree), job(other, "job2", unknown.repo)])
    unknown.cli.on_stop("true")
    with pytest.raises(bgagents.jobs.JobFailed) as told:
        unknown.stop(other)
    assert told.value.msgid == bgagents.NOT_STOPPED_MSGID
    assert unknown.cli.stops[-1] == "stop job2" and unknown.bg.held(str(unknown.tree))


@pytest.mark.parametrize("how", ["succeeds", "fails", "refused", "in no worktree"])
def test_a_stop_whose_end_is_known_or_harmless_holds_nothing_on(stopping, how):
    if how == "succeeds":
        stopping.stop()
    elif how == "refused":
        stopping.asked.shares = True
        refused(stopping, bgagents.SHARED_MSGID, bgagents.jobs.JobRefused)
    else:
        if how == "in no worktree":
            stopping.cli.list([job(stopping.sid, "job1", stopping.repo)])
        stopping.cli.on_stop("true" if how == "fails" else "touch unreadable")
        with pytest.raises(bgagents.jobs.JobFailed):
            stopping.stop()
    assert not stopping.bg.holding and _late_timers(stopping) == []


def test_a_service_stop_lets_go_of_a_late_hold_and_takes_none(unknown):
    unknown.bg.stop()
    assert not unknown.bg.holding and _late_timers(unknown) == []
    unknown.bg._hold_late(str(unknown.tree), "job1", {unknown.sid})
    assert not unknown.bg.holding


def test_a_session_on_its_way_into_a_worktree_of_the_repository_holds_the_stop(stopping, tmp_path):
    """The CLI may hand it the very one the agent leaves."""
    elsewhere = tmp_path / "another"
    elsewhere.mkdir()
    git(elsewhere, "init", "-q")
    stopping.asked.entering = [str(elsewhere), str(stopping.repo)]
    told = refused(stopping, bgagents.ENTERING_MSGID, bgagents.jobs.JobRefused)
    assert told.details == {"entering": True} and not stopping.bg.holding
    said = stopping.check()  # it is over in a moment, so the question is asked
    assert said["can_stop"] is True and said["shared"] is False
    stopping.asked.entering = [str(elsewhere)]
    assert stopping.stop() == {"worktree_removed": False}


def test_what_is_held_is_the_worktree_and_what_is_in_it(stopping, tmp_path):
    bg, tree = stopping.bg, str(stopping.tree)
    assert not bg.held(tree)
    bg._held[tree] = 1
    (tmp_path / "link").symlink_to(stopping.tree)
    assert bg.held(tree) and bg.held(f"{tree}/src") and bg.held(str(tmp_path / "link"))
    assert not any(map(bg.held, (f"{tree}-two", str(stopping.repo), "/")))


def test_a_repository_is_held_wherever_in_it_one_asks(stopping, tmp_path):
    bg, repo = stopping.bg, stopping.repo

    def git(where, *args):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=where, check=True,
            capture_output=True,
        )

    for place in (repo, tmp_path / "another"):
        place.mkdir(exist_ok=True)
        git(place, "init", "-q")
        git(place, "commit", "-q", "--allow-empty", "-m", "one")
    git(repo, "worktree", "add", "-q", str(tmp_path / "linked"))
    inside = repo / "vendor" / "own"
    inside.mkdir(parents=True)
    git(inside, "init", "-q")
    beside = repo / ".claude" / "worktrees" / "beside"
    beside.mkdir(parents=True)
    (repo / "src").mkdir()
    (tmp_path / "link").symlink_to(repo / "src")
    of_it = [repo, repo / "src", beside, tmp_path / "linked", tmp_path / "link", stopping.tree]
    others = [tmp_path / "another", inside, tmp_path, tmp_path / "gone"]
    assert not any(bg.held_repository(str(place)) for place in of_it)
    bg._held[str(stopping.tree)] = 1
    assert [bg.held_repository(str(place)) for place in of_it] == [True] * len(of_it)
    assert [bg.held_repository(str(place)) for place in others] == [False] * len(others)


def test_a_transcript_is_held_by_its_end_or_by_where_it_is_filed(stopping, tmp_path, monkeypatch):
    from collins import sessions

    bg, tree = stopping.bg, str(stopping.tree)
    bg._held[tree] = 1

    def transcript(*records, where=stopping.repo):
        path = tmp_path / "projects" / "".join(c if c.isalnum() else "-" for c in str(where)) / "s.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        return path

    def state(where):
        return {"type": "worktree-state", "worktreeSession": where and {"worktreePath": where}}

    def at(cwd):
        return {"type": "user", "cwd": cwd}

    monkeypatch.setattr(sessions, "last_worktree_state", None)  # the whole file is never read
    padding = [{"type": "x", "text": "y" * 1000}] * 70
    assert bg.held_transcript(transcript(at(str(stopping.repo)), state(tree)))
    assert bg.held_transcript(transcript(state(None), at(f"{tree}/src"))) is False
    assert bg.held_transcript(transcript(state(tree), *padding, at(f"{tree}/src")))
    assert bg.held_transcript(transcript(state(tree), *padding, at("/elsewhere"), where=tree))
    # It left, or works in another one, or never saw one.
    assert not bg.held_transcript(transcript(state(tree), state(None), where=tree))
    assert not bg.held_transcript(transcript(state(f"{tree}-two"), where=tree))
    assert not bg.held_transcript(transcript(at(str(stopping.repo))))
    assert not bg.held_transcript(tmp_path / "gone.jsonl")


def test_a_check_holds_nothing_and_neither_does_a_refusal(stopping):
    held = []
    land = stopping.bg._land
    stopping.bg._land = lambda fn, *args: (land(fn, *args), held.append(stopping.bg.holding))
    assert stopping.check()["can_stop"] is True
    for shares in (True, None):
        stopping.asked.shares = shares
        with pytest.raises((bgagents.jobs.JobFailed, bgagents.jobs.JobRefused)):
            stopping.stop()
    assert held and not any(held)


def test_an_agent_in_no_worktree_holds_nothing(stopping):
    stopping.cli.list([job(stopping.sid, "job1", stopping.repo)])
    stopping.cli.on_stop("true")
    held = []
    stopping.bg._sleep = lambda _s: held.append(stopping.bg.holding)
    with pytest.raises(bgagents.jobs.JobFailed):
        stopping.stop()
    assert held == [False, False]


def test_a_look_that_lands_too_late_holds_nothing(stopping, monkeypatch):
    """The stop has gone on without it, and nobody would let go."""
    monkeypatch.setattr(bgagents, "JUDGE_WAIT_S", 0.01)
    late = []
    stopping.bg._land = lambda fn, *args: late.append((fn, args))
    refused(stopping, bgagents.OTHERS_UNKNOWN_MSGID)
    for fn, args in late:
        fn(*args)
    assert late and not stopping.bg.holding


def test_two_stops_in_one_worktree_are_two_holds(stopping):
    bg, path = stopping.bg, str(stopping.tree)
    bg._held[path] = 2
    bg._release(path)
    assert bg.held(path)
    bg._release(path)
    assert not bg.holding


def test_a_service_stop_lets_go(stopping):
    bg, path = stopping.bg, str(stopping.tree)
    bg._held[path] = 1
    bg.stop()
    assert not bg.holding
    bg._release(path)  # the stop that held it ends later
    assert not bg.holding
    refused(stopping, bgagents.OTHERS_UNKNOWN_MSGID)  # and none begins any more


def test_a_worktree_shared_by_another_name_is_shared(stopping, tmp_path):
    (tmp_path / "link").symlink_to(stopping.repo)
    by_link = tmp_path / "link" / ".claude" / "worktrees" / "oasis"
    stopping.cli.list([job(stopping.sid, "job1", by_link), job("other", "job2", stopping.tree)])
    assert stopping.check()["shared"] is True


def test_what_works_beside_the_worktree_does_not_share_it(stopping):
    stopping.cli.list(
        [
            job(stopping.sid, "job1", stopping.tree),
            job("other", "job2", stopping.repo),
            job("third", "job3", str(stopping.tree) + "-two"),
            {"sessionId": stopping.sid, "kind": "interactive", "cwd": str(stopping.tree), "pid": 7},
        ]
    )
    assert stopping.check()["shared"] is False


def test_a_terminal_of_ours_is_the_pty_tables_to_place(stopping):
    """The list says where it started; the table knows which session it is, the
    agent's own attached tab among them."""
    _a_terminal(stopping, pid=os.getpid())
    assert stopping.check()["shared"] is True
    stopping.asked.mine = {os.getpid()}
    assert stopping.check()["shared"] is False


@pytest.mark.parametrize("why", ["unread keeper", "an agent with no directory", "a judge that fails"])
def test_when_nobody_can_say_who_works_there_nothing_is_stopped(stopping, why):
    if why == "unread keeper":
        stopping.asked.shares = None
    elif why == "an agent with no directory":
        stopping.cli.list([job(stopping.sid, "job1", stopping.tree), job("other", "job2", "")])
    else:
        stopping.bg._shares = lambda *_a: 1 / 0
    said = stopping.check()
    assert said["shared"] is False and said["can_stop"] is False
    assert said["error"] == bgagents.OTHERS_UNKNOWN_MSGID
    refused(stopping, bgagents.OTHERS_UNKNOWN_MSGID)


def test_a_main_loop_that_does_not_answer_is_nobody_to_say(stopping, monkeypatch):
    monkeypatch.setattr(bgagents, "JUDGE_WAIT_S", 0.01)
    stopping.bg._land = lambda fn, *args: None
    assert stopping.check()["can_stop"] is False
    refused(stopping, bgagents.OTHERS_UNKNOWN_MSGID)


def test_who_works_there_is_asked_again_right_before_the_stop(stopping):
    assert stopping.check()["can_stop"] is True
    stopping.asked.shares = True  # somebody came while the dialog was up
    refused(stopping, bgagents.SHARED_MSGID, bgagents.jobs.JobRefused)


@pytest.mark.parametrize(
    "stage, msgid",
    [
        (lambda s: (s.cli.dir / "unreadable").touch(), bgagents.LIST_UNREAD_MSGID),
        (lambda s: s.cli.list([job(s.sid, "-rf", s.tree)]), bgagents.NO_STOP_MSGID),
        (lambda s: s.cli.list([job(s.sid, None, s.tree)]), bgagents.NO_STOP_MSGID),
        (lambda s: setattr(s.cli, "stop_background_argv", lambda _id: None), bgagents.NO_STOP_MSGID),
        (lambda s: s.cli.list([job(s.sid, "job1", "")]), bgagents.NO_CWD_MSGID),
        (lambda s: s.cli.list([job(s.sid, "job1", s.tree), job(s.sid, "job2", s.tree)]),
         bgagents.SEVERAL_AGENTS_MSGID),
    ],
    ids=["unreadable list", "an id like a flag", "no id", "no stop", "no directory", "two agents"],
)
def test_an_agent_collins_cannot_be_sure_of_is_not_stopped(stopping, stage, msgid):
    stage(stopping)
    said = stopping.check()
    assert said["can_stop"] is False and said["error"] == msgid
    refused(stopping, msgid)


def test_a_bg_still_on_its_way_is_not_stopped(stopping):
    stopping.cli.list([])
    stopping.bg.mark_backgrounding(stopping.sid)
    assert stopping.check()["error"] == bgagents.STILL_PENDING_MSGID
    refused(stopping, bgagents.STILL_PENDING_MSGID)


@pytest.mark.parametrize("listed", [[], ["done"]], ids=["left the list", "finished"])
def test_a_conversation_with_no_agent_any_more_has_nothing_to_stop(stopping, listed):
    stopping.cli.list([job(stopping.sid, "job1", stopping.tree, state=state) for state in listed])
    said = stopping.check()
    assert said["job"] is None and said["can_stop"] is True and "error" not in said
    assert stopping.stop() == {"worktree_removed": False}
    assert stopping.cli.stops == []
    assert stopping.poller.background_ids == set()  # the row does not wait for the next reading


def test_only_the_rows_own_agent_is_stopped(stopping):
    """A later id with a row of its own is that row's to stop; one with none is
    this row's."""
    later, forked = stopping.ids["alpha2"], "fork-0001"
    stopping.state.forward_session(stopping.sid, later)
    stopping.cli.list([job(later, "job9", stopping.tree)])
    assert stopping.check()["job"] is None
    assert stopping.stop() == {"worktree_removed": False} and stopping.cli.stops == []
    first = stopping.ids["beta1"]
    stopping.state.forward_session(first, forked)
    stopping.cli.list([job(forked, "job3", stopping.repo)])
    assert stopping.check(first)["job"] == "job3"
    stopping.stop(first)
    assert stopping.cli.stops == ["stop job3"]


@pytest.mark.parametrize(
    "body",
    ["echo '[]' > agents.json", "sed -i 's/\"cwd\"/\"state\": \"stopped\", \"cwd\"/' agents.json; exit 3"],
    ids=["left the list", "listed as stopped"],
)
def test_the_stop_is_read_off_the_list(stopping, body):
    stopping.cli.on_stop(body)
    assert stopping.stop() == {"worktree_removed": False}
    assert stopping.cli.stops == ["stop job1"]
    assert stopping.poller.background_ids == set() and stopping.poller.refreshes == 1
    assert item(stopping.store, stopping.sid).background == ""
    assert stopping.sleeps == [] and stopping.tree.is_dir()


def test_a_worktree_the_cli_took_is_said(stopping):
    stopping.cli.on_stop(f"rm -r '{stopping.tree}'; echo '[]' > agents.json")
    assert stopping.stop() == {"worktree_removed": True}


def test_a_job_that_takes_a_moment_is_waited_for(stopping):
    stopping.cli.on_stop("true")
    stopping.bg._sleep = lambda s: (stopping.sleeps.append(s), stopping.cli.list([]))
    assert stopping.stop() == {"worktree_removed": False}
    assert stopping.sleeps == [bgagents.STOP_READ_INTERVAL_S]


@pytest.mark.parametrize(
    "body, msgid, details",
    [
        ("echo busy; echo \"error: unknown command 'stop'\" >&2; exit 1",
         bgagents.NOT_STOPPED_WHY_MSGID, {"error": "error: unknown command 'stop'"}),
        ("true", bgagents.NOT_STOPPED_MSGID, {}),
        ("echo Stopped; touch unreadable", bgagents.UNSURE_STOPPED_WHY_MSGID,
         {"error": "Stopped", "unsure": True}),
        ("touch unreadable", bgagents.UNSURE_STOPPED_MSGID, {"unsure": True}),
    ],
    ids=["no such command", "still up", "an unreadable list, with a word", "an unreadable list"],
)
def test_an_agent_not_known_to_be_over_is_not_stopped(stopping, body, msgid, details):
    stopping.cli.on_stop(body)
    with pytest.raises(bgagents.jobs.JobFailed) as told:
        stopping.stop()
    assert (told.value.msgid, told.value.details) == (msgid, details)
    assert stopping.cli.stops == ["stop job1"] and len(stopping.sleeps) == bgagents.STOP_READS - 1
    assert stopping.poller.background_ids == {stopping.sid}


@pytest.mark.parametrize("left", ["still listed", "unreadable"])
def test_a_stop_that_hangs_is_not_known_to_have_failed(stopping, monkeypatch, left):
    """Its command was ended; what it had asked of the daemon may come yet."""
    monkeypatch.setattr(bgagents, "STOP_TIMEOUT_S", 0.3)
    stopping.cli.on_stop(f"{'touch unreadable; ' if left == 'unreadable' else ''}exec sleep 5")
    held = []
    stopping.bg._sleep = lambda s: (stopping.sleeps.append(s), held.append(stopping.bg.holding))
    with pytest.raises(bgagents.jobs.JobFailed) as told:
        stopping.stop()
    assert (told.value.msgid, told.value.details) == (bgagents.UNSURE_STOPPED_MSGID, {"unsure": True})
    assert len(stopping.sleeps) == bgagents.STOP_READS - 1 and all(held)
    assert stopping.poller.background_ids == {stopping.sid} and stopping.bg.held(str(stopping.tree))


def test_a_stop_that_hangs_after_it_worked_is_one(stopping, monkeypatch):
    monkeypatch.setattr(bgagents, "STOP_TIMEOUT_S", 0.3)
    real = bgagents.providers.run_cli

    def hangs(argv, timeout):
        if argv[1] != "stop":
            return real(argv, timeout=timeout)
        stopping.cli.list([])
        git(stopping.repo, "worktree", "remove", str(stopping.tree))
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(bgagents.providers, "run_cli", hangs)
    assert stopping.stop() == {"worktree_removed": True}
    assert stopping.poller.background_ids == set() and not stopping.bg.holding


def test_a_command_that_never_ran_stopped_nothing(stopping, monkeypatch):
    real = bgagents.providers.run_cli

    def broken(argv, timeout):
        if argv[1] == "stop":
            raise OSError("no such file")
        return real(argv, timeout=timeout)

    monkeypatch.setattr(bgagents.providers, "run_cli", broken)
    with pytest.raises(bgagents.jobs.JobFailed) as told:
        stopping.stop()
    assert (told.value.msgid, told.value.details) == (bgagents.NOT_STOPPED_MSGID, {})


def test_a_session_nobody_knows_has_no_agent_to_ask_about(stopping):
    for ask in (stopping.check, stopping.stop):
        with pytest.raises(bgagents.jobs.JobRefused):
            ask("not-a-session")
    assert stopping.cli.stops == []
