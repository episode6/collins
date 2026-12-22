# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The activity tracker on the service (collins.service.tracking, D29,
PR-1.12a), through fakes: a verdict reaches a session with no row as a
`session` field by handle and a session with rows as the store's flags; a
counted finish flags the rows, tells the session's clients and announces,
with the window's three exemptions; a bound session's finish is the
judge's alone, its handle edge silent (§5 ruling 35); the background-busy
poll's answer marks and finishes the attached session; and a finish is owed
a push (finishpush) exactly when it is announced, which a key of the
session going busy holds for another delay."""

from collins.activity import FALL_HOLD_S, PROGRESS_FINISH_GRACE_S, EchoGate, FinishLedger, ProgressWatch
from collins.service import termstream
from collins.service.tracking import ServiceActivity

SID = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
FORK = "1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Timers:
    def __init__(self):
        self.due = {}
        self.next = 1

    def add(self, ms, fn, *args):
        source = self.next
        self.next += 1
        self.due[source] = (ms, fn, args)
        return source

    def remove(self, source):
        self.due.pop(source, None)


class FakeProgress:
    def __init__(self):
        self.ended = 0
        self.busy = False  # what the hint reads right now (ProgressWatch.busy)

    def turn_ended(self):
        self.ended += 1


class FakeSession:
    def __init__(self, handle, session_id=None, attached_background=False):
        self.handle = handle
        self.session_id = session_id
        self.attached_background = attached_background
        self.echo_gate = EchoGate()
        self.progress = FakeProgress()
        self.finish_ledger = FinishLedger()
        self.stamp, self.size = (1, 1), 100
        self.updates = 0
        self.redraws = False  # what `redraw_counts` answers
        self.descendants = False  # what `has_background_descendant` answers
        self.resolver_arms = 0

    def arm_resolver(self):
        self.resolver_arms += 1

    def redraw_counts(self, startup_held):
        return self.redraws and not startup_held

    def finish_witness(self):
        return self.stamp, self.size

    def request_update(self):
        self.updates += 1

    def background_descendant_cmdlines(self):
        return set(getattr(self, "cmdlines", ()))

    def has_background_descendant(self, ignore):
        return self.descendants


class FakeRecord:
    def __init__(self, session):
        self.session = session
        self.handle = session.handle
        self.sent = []
        self.on_settled = None
        self.process_reads = 0

    def send(self, fields, active_only=False):
        self.sent.append(dict(fields))

    def busy_changed(self, busy):
        self.send({"busy": busy})

    def refresh_process_facts(self):
        self.process_reads += 1


class Item:
    def __init__(self):
        self.busy = False
        self.unread = False
        self.backgrounding = False
        self.status = "open"


class FakeStore:
    def __init__(self, *ids):
        self.items = {sid: Item() for sid in ids}
        self.represented = {}  # session id -> the rows standing for it

    def connect(self, name, fn):
        pass

    def rows_representing(self, session_id):
        return list(self.represented.get(session_id, [session_id] if session_id in self.items else []))

    def get_item(self, session_id):
        return self.items.get(session_id)

    def set_busy(self, session_id, flag):
        self.items[session_id].busy = flag

    def set_unread(self, session_id, flag):
        self.items[session_id].unread = flag


class FakeState:
    def __init__(self):
        self.chains = {}
        self.baselines = {}

    def forward_chain(self, session_id):
        return list(self.chains.get(session_id, [session_id]))

    def get_process_baseline(self, session_id):
        return set(self.baselines.get(session_id, ()))

    def set_process_baseline(self, session_id, cmdlines):
        self.baselines[session_id] = set(cmdlines)


def make(*records, store=None, state=None, settings=None, clock=None, **kwargs):
    timers = Timers()
    announced = []
    activity = ServiceActivity(
        records=lambda: list(records),
        store=store,
        state=state,
        get_setting=(settings or {}).get if settings is not None else (lambda key: True),
        timeout_add=timers.add,
        source_remove=timers.remove,
        land=lambda fn, *args: fn(*args),
        announce=announced.append,
        **({"clock": clock} if clock is not None else {}),
        **kwargs,
    )
    return activity, timers, announced


def sweep(activity, timers):
    """Run the tracker's sweep once, as GLib would on its tick."""
    _ms, fn, args = timers.due[activity.tracker._sweep]
    fn(*args)


# -- the verdicts' two roads ---------------------------------------------------------


def test_a_session_with_no_row_hears_busy_and_finished_by_handle():
    record = FakeRecord(FakeSession("s-1"))
    activity, _timers, announced = make(record)
    activity.tracker.mark("s-1")
    assert record.sent == [{"busy": True}]
    activity.tracker.finish("s-1")
    assert record.sent == [{"busy": True}, {"busy": False}, {"finished": True}]
    assert announced == []  # the placeholder's flag is the tab's; nothing to announce yet


def test_a_session_with_rows_is_the_stores_busy_flag():
    store, state = FakeStore(SID), FakeState()
    record = FakeRecord(FakeSession("s-1", SID))
    activity, _timers, _announced = make(record, store=store, state=state)
    activity.tracker.mark(SID)
    assert store.items[SID].busy is True and record.sent == []
    activity.tracker.clear(SID)
    assert store.items[SID].busy is False


def test_a_bound_sessions_finish_is_the_judges_alone():
    """Both keys are marked on every verdict (`_keys`). Once the id is
    bound the handle's edge sends nothing (it sent a second `finished` per
    turn and one per idle repaint: §5 ruling 35); the id's goes through the
    judge, where an armed ledger that saw no movement holds it, and a
    counted finish reaches the placeholder's record once, by id."""
    store, state = FakeStore(SID), FakeState()
    session = FakeSession("s-1", SID)
    session.finish_ledger.arm((1, 1), 100)
    record = FakeRecord(session)
    activity, timers, announced = make(record, store=store, state=state)
    activity.tracker.mark("s-1")
    activity.tracker.mark(SID)
    activity.tracker.finish("s-1")
    assert {"finished": True} not in record.sent
    activity.tracker.finish(SID)
    assert SID in activity.judge.held and session.updates == 1
    assert store.items[SID].unread is False and announced == []
    session.stamp = (2, 1)
    activity.transcript_landed(record)
    assert store.items[SID].unread is True and announced == [SID]
    assert record.sent.count({"finished": True}) == 1
    # An idle repaint after the bind: both keys rise and fall again with
    # the transcript unmoved, the id's edge is held and runs out, and
    # nothing more is sent or flagged.
    store.items[SID].unread = False
    activity.tracker.mark("s-1")
    activity.tracker.mark(SID)
    activity.tracker.finish("s-1")
    activity.tracker.finish(SID)
    assert SID in activity.judge.held
    _ms, expire, args = timers.due[activity.judge.held[SID]]
    expire(*args)
    assert record.sent.count({"finished": True}) == 1
    assert store.items[SID].unread is False and announced == [SID]


def test_the_cli_leaving_closes_the_hint_and_finishes_with_the_clears_grace():
    """§5 ruling 39: a CLI killed mid-turn under a standing progress hint
    held busy for the hint's minute. The leaving edge closes the hint's
    window and arms the clear's grace on both keys; the sweep finishes
    them once the grace and the fall hold have passed, the id's through
    the judge, so the killed turn counts and the row is flagged."""
    store, state, clock = FakeStore(SID), FakeState(), Clock()
    session = FakeSession("s-1", SID)
    record = FakeRecord(session)
    activity, timers, announced = make(record, store=store, state=state, clock=clock)
    activity.tracker.mark("s-1", idle_s=60.0)
    activity.tracker.mark(SID, idle_s=60.0)
    activity.cli_left(record)
    assert session.progress.ended == 1
    assert activity.tracker.finish_pending(SID) and activity.tracker.finish_pending("s-1")
    assert activity.tracker.is_busy(SID) and store.items[SID].busy is True
    clock.advance(PROGRESS_FINISH_GRACE_S + FALL_HOLD_S + 0.1)
    sweep(activity, timers)
    assert not activity.tracker.busy()
    assert store.items[SID].busy is False and store.items[SID].unread is True
    assert announced == [SID] and record.sent.count({"finished": True}) == 1
    # A pole already down is a no-op: a clean exit after an idle turn
    # closes the window and flags nothing.
    store.items[SID].unread = False
    activity.cli_left(record)
    assert session.progress.ended == 2 and not activity.tracker.busy()
    assert store.items[SID].unread is False and announced == [SID]


# -- the session's own writes --------------------------------------------------------


def test_the_sessions_own_submit_takes_the_baselines_last_snapshot():
    """An injected prompt, a switch or a close flow's keys never arrive as
    an input frame: the session's host announces them (`input_sent`) and
    the tracker snapshots the plumbing baseline on the "\\r", as it does
    for a typed Enter (PR 602's `_on_input_sent`, moved with the tracker).
    The gate itself the session pokes; no pre-emptive mark is taken."""
    state = FakeState()
    session = FakeSession("s-1", SID)
    record = FakeRecord(session)
    activity, _timers, _announced = make(record, state=state)
    activity.started(record, fresh=True)
    assert activity.startup_held(session)
    session.cmdlines = {"mcp-server --stdio"}
    activity.input_sent(record, "hello")
    assert "mcp-server --stdio" not in activity._captures.get("s-1", set())
    assert session.resolver_arms == 0
    activity.input_sent(record, "\r")
    assert "mcp-server --stdio" in activity._captures["s-1"]
    assert session.resolver_arms == 1  # a paused resolver resumes before the submit lands
    assert state.baselines[SID] == {"mcp-server --stdio"}
    assert not activity.tracker.busy()  # the pole waits for the agent's own hint
    # The gate armed by the session's own poke releases the hold; from then
    # on the baseline is frozen.
    session.echo_gate.poked("\r")
    assert not activity.startup_held(session)
    session.cmdlines = {"mcp-server --stdio", "bash -c work"}
    activity.input_sent(record, "\r")
    assert state.baselines[SID] == {"mcp-server --stdio"}


# -- a counted finish and its exemptions ---------------------------------------------


def test_a_counted_finish_flags_the_rows_tells_the_clients_and_announces():
    store, state = FakeStore(SID), FakeState()
    record = FakeRecord(FakeSession("s-1", SID))
    activity, _timers, announced = make(record, store=store, state=state)
    activity.tracker.mark(SID)
    activity.tracker.finish(SID)
    assert store.items[SID].unread is True
    assert record.sent[-1] == {"finished": True} and announced == [SID]


def test_a_row_still_running_under_another_of_its_ids_is_not_finished():
    """A /bg fork mid-turn: the origin's row stands for the fork too, and
    the fork is busy — neither a flag nor an announcement until the
    fork's own edge."""
    store, state = FakeStore(SID), FakeState()
    state.chains[SID] = [SID, FORK]
    origin, fork = FakeRecord(FakeSession("s-1", SID)), FakeRecord(FakeSession("s-2", FORK))
    activity, _timers, announced = make(origin, fork, store=store, state=state)
    activity.tracker.mark(SID)
    activity.tracker.mark(FORK)
    activity.tracker.finish(SID)
    assert store.items[SID].unread is False and announced == []
    assert {"finished": True} not in origin.sent


def test_a_detaching_sessions_parting_clear_is_a_handoff_not_a_turn():
    store, state = FakeStore(SID), FakeState()
    store.items[SID].backgrounding = True  # the window's flag, a client's
    record = FakeRecord(FakeSession("s-1", SID))
    activity, _timers, announced = make(record, store=store, state=state)
    activity.tracker.mark(SID)
    activity.tracker.finish(SID)
    assert store.items[SID].unread is False and announced == []
    assert {"finished": True} not in record.sent


def test_a_detached_row_with_no_tab_keeps_its_status_line():
    """A row running as a background agent with no tab: its line is the
    yellow of its status, never a flag — but the finish is real (the
    agent list said so) and the clients still hear it, as the window's
    `_refresh_prs_after_run` ran for it too."""
    store, state = FakeStore(SID), FakeState()
    store.items[SID].status = "background"
    record = FakeRecord(FakeSession("s-1", SID))
    activity, _timers, announced = make(record, store=store, state=state)
    activity.tracker.mark(SID)
    activity.tracker.finish(SID)
    assert store.items[SID].unread is False
    assert record.sent[-1] == {"finished": True} and announced == [SID]


def test_a_new_turn_drops_a_held_finish():
    store, state = FakeStore(SID), FakeState()
    session = FakeSession("s-1", SID)
    session.finish_ledger.arm((1, 1), 100)
    record = FakeRecord(session)
    activity, _timers, _announced = make(record, store=store, state=state)
    activity.tracker.mark(SID)
    activity.tracker.finish(SID)
    assert SID in activity.judge.held
    activity.tracker.mark(SID)
    assert activity.judge.held == {}


# -- the agent list's word on background agents (bgagents' poll, PR-1.12d) -----------


def test_the_agent_lists_word_marks_and_finishes_the_attached_session():
    store, state = FakeStore(SID), FakeState()
    session = FakeSession("s-1", SID, attached_background=True)
    record = FakeRecord(session)
    activity, timers, _announced = make(record, store=store, state=state)
    told = []
    activity.on_sessions_changed = lambda: told.append(True)
    activity.started(record, fresh=False)
    assert told  # the background agents' poll follows the live sessions
    activity.background_busy({SID})  # the first answer
    assert store.items[SID].busy is True
    activity.background_busy(set())  # the next tick: the agent went idle
    assert session.progress.ended == 1
    assert activity.tracker.finish_pending(SID)  # finished with the progress grace, not outright
    assert activity.tracker.is_busy(SID)
    activity.stop()


def test_only_an_attached_sessions_agent_counts_and_no_answer_changes_nothing():
    store, state = FakeStore(SID, FORK), FakeState()
    record = FakeRecord(FakeSession("s-1", SID, attached_background=True))
    activity, _timers, _announced = make(record, store=store, state=state)
    activity.background_busy({FORK})  # busy, but no live session is attached to it
    assert store.items[FORK].busy is False and not activity.tracker.busy()
    activity.background_busy({SID})
    assert store.items[SID].busy is True
    activity.background_busy(None)  # a failed read: no answer, nothing finished
    assert store.items[SID].busy is True and not activity.tracker.finish_pending(SID)


def test_the_attached_session_is_found_through_the_forward_chain():
    """The agent list names the conversation's newest id; the live session
    attached to it may be under an earlier one of the chain."""
    store, state = FakeStore(SID), FakeState()
    state.chains[FORK] = [SID, FORK]
    record = FakeRecord(FakeSession("s-1", SID, attached_background=True))
    activity, _timers, _announced = make(record, store=store, state=state)
    activity.background_busy({FORK})
    assert activity.tracker.is_busy(FORK)
    activity.background_busy(set())
    assert activity.tracker.finish_pending(FORK) and record.session.progress.ended == 1
    assert PROGRESS_FINISH_GRACE_S > 0


# -- the feeds -------------------------------------------------------------------------


def test_a_bare_return_arms_the_gate_marks_the_pole_and_snapshots_the_baseline():
    """What the window did on the Enter key and the VTE's commit: a "\r"
    frame arms the gate (`poked`), takes the baseline's last snapshot and
    starts the pole pre-emptively."""
    state = FakeState()
    session = FakeSession("s-1", SID)
    record = FakeRecord(session)
    activity, _timers, _announced = make(record, state=state)
    activity.started(record, fresh=True)
    session.cmdlines = {"mcp --stdio"}
    activity.on_input(record, b"hel")
    assert not session.echo_gate.armed and not activity.tracker.busy()
    activity.on_input(record, b"\r")
    assert session.echo_gate.armed
    assert state.baselines[SID] == {"mcp --stdio"}
    assert activity.tracker.busy() == {SID, "s-1"}
    assert session.resolver_arms == 1


def test_a_return_inside_another_key_or_a_paste_arms_but_does_not_mark():
    """Alt+Enter (ESC CR) and a bracketed paste with a newline arm the gate
    (the CLI gets a submit or a newline either way, and redraws) but start
    no pole: only a bare Return did, on the window's Enter key."""
    for frame in (b"\x1b\r", b"\x1b[200~a\rb\x1b[201~"):
        session = FakeSession("s-1", SID)
        record = FakeRecord(session)
        activity, _timers, _announced = make(record, state=FakeState())
        activity.started(record, fresh=True)
        activity.on_input(record, frame)
        assert session.echo_gate.armed, frame
        assert not activity.tracker.busy(), frame


def test_a_progress_hint_marks_and_its_clear_arms_a_grace_finish():
    session = FakeSession("s-1", SID)
    session.progress = ProgressWatch()
    session.echo_gate.arm()  # past the startup hold
    record = FakeRecord(session)
    activity, _timers, _announced = make(record, state=FakeState())
    activity.started(record, fresh=True)
    activity.on_progress(record, termstream.Progress(state=3, percent=None))
    assert activity.tracker.is_busy(SID)
    activity.on_progress(record, termstream.Progress(state=0, percent=None))
    assert activity.tracker.is_busy(SID) and activity.tracker.finish_pending(SID)
    activity.on_progress(record, termstream.Progress(state=3, percent=None))
    assert not activity.tracker.finish_pending(SID)  # the agent took its word back


def test_a_progress_hint_is_dropped_under_the_startup_hold_and_with_the_setting_off():
    session = FakeSession("s-1", SID)
    session.progress = ProgressWatch()
    record = FakeRecord(session)
    activity, _timers, _announced = make(record, state=FakeState())
    activity.started(record, fresh=True)  # fresh and unarmed: held
    activity.on_progress(record, termstream.Progress(state=3, percent=None))
    assert not activity.tracker.busy()
    session.echo_gate.arm()
    off = FakeSession("s-2", FORK)
    off.progress = ProgressWatch()
    off.echo_gate.arm()
    off_record = FakeRecord(off)
    quiet, _t, _a = make(off_record, state=FakeState(), settings={"progress_termprop": False})
    quiet.on_progress(off_record, termstream.Progress(state=3, percent=None))
    assert not quiet.tracker.busy()


def test_a_settled_redraw_marks_when_it_reads_as_the_agents():
    session = FakeSession("s-1", SID)
    record = FakeRecord(session)
    activity, _timers, _announced = make(record, state=FakeState())
    activity.started(record, fresh=False)
    assert record.on_settled == activity.on_settled
    activity.on_settled(record)
    assert not activity.tracker.busy()  # nothing the gate called the agent's
    session.redraws = True
    activity.on_settled(record)
    assert activity.tracker.is_busy(SID)
    # A busy session is re-marked on any settle: the window kept it alive
    # on every redraw once up.
    session.redraws = False
    activity.on_settled(record)
    assert activity.tracker.is_busy(SID)
    activity.ended(record)
    assert record.on_settled is None and not activity.tracker.busy()


def test_the_process_poll_reads_the_facts_of_a_fresh_session_too():
    """A fresh spawn with nothing submitted absorbs its children into the
    baseline instead of marking — but its process facts are still read
    (a sandboxed launch's `agent_running` turns true under one); a session
    past its first submit with work under its agent is marked."""
    fresh, working = FakeSession("s-1", SID), FakeSession("s-2", FORK)
    working.echo_gate.arm()
    working.descendants = True
    fresh_record, working_record = FakeRecord(fresh), FakeRecord(working)
    activity, _timers, _announced = make(fresh_record, working_record, state=FakeState())
    activity.started(fresh_record, fresh=True)
    activity.started(working_record, fresh=False)
    assert activity._poll_processes() is True
    assert fresh_record.process_reads == 1 and working_record.process_reads == 1
    assert not activity.tracker.is_busy(SID) and activity.tracker.is_busy(FORK)


def test_a_detach_under_any_row_standing_for_the_session_is_a_handoff():
    """The window's `_detaching_now` read the chain: a /bg fork's row is
    the origin's, and the flag sits on that row."""
    store, state = FakeStore(SID), FakeState()
    store.represented[FORK] = [SID]  # the fork's finishes are the origin's row's
    store.items[SID].backgrounding = True
    record = FakeRecord(FakeSession("s-2", FORK))
    activity, _timers, announced = make(record, store=store, state=state)
    activity.tracker.mark(FORK)
    activity.tracker.finish(FORK)
    assert announced == [] and {"finished": True} not in record.sent
    assert store.items[SID].unread is False


def test_the_busy_count_counts_sessions_not_keys():
    store, state = FakeStore(SID), FakeState()
    record = FakeRecord(FakeSession("s-1", SID))
    activity, _timers, _announced = make(record, store=store, state=state)
    activity.tracker.mark(SID)
    activity.tracker.mark("s-1")
    assert len(activity.tracker.busy()) == 2 and activity.busy_count() == 1
    activity.tracker.mark(FORK)  # a background agent's id, no live session
    assert activity.busy_count() == 2
    assert activity.startup_held_for("s-1") is False  # not fresh
    assert activity.startup_held_for("s-9") is False  # no such session


# -- the finish push (finishpush) ------------------------------------------------------------------


def test_a_counted_finish_is_owed_a_push_exactly_when_it_is_announced():
    store, state = FakeStore(SID), FakeState()
    state.chains[SID] = [SID, FORK]
    pushed = []
    activity, timers, announced = make(
        FakeRecord(FakeSession("s-1", SID)), store=store, state=state,
        push_finished=pushed.append, push_delay=lambda: 10.0,
    )
    activity.tracker.mark(FORK)  # the conversation still runs under another id
    activity._land_finish(SID)
    assert announced == [] and activity.push.owed() == set()
    activity.tracker.clear(FORK)
    activity._land_finish(SID)
    assert announced == [SID] and activity.push.owed() == {SID}
    ((ms, check, args),) = [due for due in timers.due.values() if due[1] == activity.push._check]
    assert ms == 10_000 and pushed == []
    check(*args)
    assert pushed == [SID]


def test_a_finish_with_a_client_there_or_no_push_wired_owes_nothing():
    activity, _timers, announced = make(store=FakeStore(SID))
    activity._land_finish(SID)
    assert announced == [SID] and activity.push is None
    activity.stop()
    activity, _timers, announced = make(
        store=FakeStore(SID), push_finished=lambda sid: None, has_clients=lambda: True
    )
    activity._land_finish(SID)
    assert announced == [SID] and activity.push.owed() == set()


def test_stopping_the_tracker_forgets_what_is_owed():
    pushed = []
    activity, timers, _announced = make(store=FakeStore(SID), push_finished=pushed.append)
    activity._land_finish(SID)
    assert activity.push.owed() == {SID}
    activity.stop()
    assert activity.push.owed() == set() and pushed == []
    assert not [due for due in timers.due.values() if due[1] == activity.push._check]


def test_a_session_works_while_a_key_of_it_is_busy():
    store, state = FakeStore(SID), FakeState()
    state.chains[SID] = [SID, FORK]
    activity, _timers, _announced = make(FakeRecord(FakeSession("s-1", SID)), store=store, state=state)
    assert activity._working(SID) == ""
    for key in (SID, FORK, "s-1"):
        activity.tracker.mark(key)
        assert activity._working(SID) == "busy", key
        activity.tracker.clear(key)
        assert activity._working(SID) == "", key


def test_a_session_works_while_a_background_shell_runs_under_its_agent():
    session = FakeSession("s-1", SID)
    activity, _timers, _announced = make(FakeRecord(session), store=FakeStore(SID))
    session.descendants = True
    assert not activity.tracker.busy()  # read now, not off the poll's mark
    assert activity._working(SID) == "busy"
    session.descendants = False
    assert activity._working(SID) == ""

    def unreadable(ignore):
        raise OSError("gone")

    session.has_background_descendant = unreadable
    assert activity._working(SID) == ""


def test_a_session_with_no_live_record_is_not_working():
    activity, _timers, _announced = make(store=FakeStore(SID))
    assert activity._working(SID) == ""


def test_the_hold_finds_the_live_session_through_the_forward_chain():
    """A finish counted under an earlier id of a conversation that runs on
    under a later one: the live session's handle and its processes are
    still what the hold reads."""
    store, state = FakeStore(SID), FakeState()
    state.chains[SID] = [SID, FORK]
    session = FakeSession("s-1", FORK)
    activity, _timers, _announced = make(FakeRecord(session), store=store, state=state)
    assert activity._working(SID) == ""
    session.descendants = True
    assert activity._working(SID) == "busy"
    session.descendants = False
    activity.tracker.mark("s-1")
    assert activity._working(SID) == "busy"
    activity.tracker.clear("s-1")
    assert activity._working(SID) == ""


def test_a_key_going_busy_between_two_looks_costs_the_owed_push_its_quiet():
    """The hold samples on a timer; a turn that starts and ends between
    two looks with no counted finish (an interim wake-up) is told to it by
    the tracker's rising edge, under any key the session is tracked as."""
    for key in (SID, FORK, "s-1"):
        store, state = FakeStore(SID), FakeState()
        state.chains[SID] = [SID, FORK]
        pushed = []
        activity, timers, _announced = make(
            FakeRecord(FakeSession("s-1", SID)), store=store, state=state,
            push_finished=pushed.append, push_delay=lambda: 10.0,
        )

        def look(activity=activity, timers=timers):
            ((source, (_ms, check, args)),) = [
                (source, due) for source, due in timers.due.items() if due[1] == activity.push._check
            ]
            del timers.due[source]
            check(*args)

        activity._land_finish(SID)
        activity.tracker.mark(key)
        activity.tracker.clear(key)  # over before the look
        look()
        assert pushed == [] and activity.push.owed() == {SID}, key
        look()
        assert pushed == [SID], key


def test_a_key_of_another_session_going_busy_leaves_the_owed_push_alone():
    OTHER = "2f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    store = FakeStore(SID, OTHER)
    pushed = []
    activity, timers, _announced = make(
        FakeRecord(FakeSession("s-1", SID)), FakeRecord(FakeSession("s-2", OTHER)),
        store=store, push_finished=pushed.append, push_delay=lambda: 10.0,
    )
    activity._land_finish(SID)
    for key in (OTHER, "s-2"):
        activity.tracker.mark(key)
        activity.tracker.clear(key)
    ((_ms, check, args),) = [due for due in timers.due.values() if due[1] == activity.push._check]
    check(*args)
    assert pushed == [SID]


def test_a_rise_that_cannot_be_placed_is_contained():
    state = FakeState()
    activity, _timers, _announced = make(
        FakeRecord(FakeSession("s-1", SID)), store=FakeStore(SID), state=state,
        push_finished=lambda sid: None,
    )
    activity._land_finish(SID)

    def broken(session_id):
        raise RuntimeError("no chain")

    state.forward_chain = broken
    activity.tracker.mark("s-1")  # the verdict still lands
    assert activity.tracker.is_busy("s-1")


def test_a_session_waits_on_its_open_background_tasks():
    store, state = FakeStore(SID), FakeState()
    state.chains[SID] = [SID, FORK]
    session = FakeSession("s-1", FORK)  # found through the chain, as its processes are
    activity, _timers, _announced = make(FakeRecord(session), store=store, state=state)
    assert activity._working(SID) == ""  # a session with no transcript reads 0
    session.transcript = object()
    assert activity._working(SID) == ""  # one that doesn't count them too
    session.transcript = type("Transcript", (), {"open_background_tasks": 2})()
    assert activity._working(SID) == "tasks"
    session.descendants = True
    assert activity._working(SID) == "busy"
    session.descendants = False
    activity.tracker.mark("s-1")
    assert activity._working(SID) == "busy"
    activity.tracker.clear("s-1")
    session.transcript.open_background_tasks = 0
    assert activity._working(SID) == ""
