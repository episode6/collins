# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The finish push's hold (collins.service.finishpush): a counted finish
with no client subscribed is owed a push, which goes out once the session
has stood not working for a whole delay, once, and never to a client that
is there."""

import pytest

from collins.service.finishpush import RECHECK_S, TASK_HOLD_CAP_S, FinishPush

SID = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
OTHER = "1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"


class World:
    """The hold with its four questions as attributes, and timers on a
    clock that `run` moves, firing each as it falls due."""

    def __init__(self, delay=10.0):
        self.now = 0.0
        self.timers = {}
        self.next = 1
        self.reason = ""
        self.clients = False
        self.delay = delay
        self.sent = []
        self.push = FinishPush(
            working=lambda sid: self.judge(sid),
            send=self.send,
            has_clients=lambda: self.clients,
            delay_s=lambda: self.delay,
            timeout_add=self.add,
            source_remove=self.remove,
            clock=lambda: self.now,
        )

    def judge(self, _sid):
        return self.reason

    def send(self, sid):
        self.sent.append((sid, self.now))

    def add(self, ms, fn, *args):
        source, self.next = self.next, self.next + 1
        self.timers[source] = (self.now + ms / 1000, fn, args)
        return source

    def remove(self, source):
        del self.timers[source]  # KeyError: a source removed twice, or one that fired

    def due(self):
        """When each armed timer fires, soonest first."""
        return sorted(at - self.now for at, _fn, _args in self.timers.values())

    def run(self, seconds):
        end = self.now + seconds
        while True:
            soonest = min(self.timers.items(), key=lambda kv: kv[1][0], default=None)
            if soonest is None or soonest[1][0] > end:
                break
            source, (at, fn, args) = soonest
            self.now = at
            del self.timers[source]
            assert fn(*args) is False  # one-shot, whatever it found
        self.now = end


def test_a_quiet_session_is_sent_after_one_delay():
    w = World()
    w.push.owe(SID)
    assert w.push.owed() == {SID} and w.due() == [10.0]
    w.run(9.9)
    assert w.sent == []
    w.run(0.1)
    assert w.sent == [(SID, 10.0)]
    assert w.push.owed() == set() and w.timers == {}


def test_a_client_at_the_finish_owes_nothing():
    w = World()
    w.clients = True
    w.push.owe(SID)
    assert w.push.owed() == set() and w.timers == {}


def test_a_client_at_the_check_drops_it():
    w = World()
    w.push.owe(SID)
    w.clients = True
    w.run(10)
    w.clients = False  # it left again: nothing is sent late
    w.run(100)
    assert w.sent == [] and w.push.owed() == set() and w.timers == {}


@pytest.mark.parametrize(("delay", "again"), [(10.0, 10.0), (2.0, RECHECK_S), (0.0, RECHECK_S)])
def test_a_working_session_is_looked_at_again_and_sent_after_a_whole_quiet_delay(delay, again):
    w = World(delay)
    w.reason = "busy"
    w.push.owe(SID)
    w.run(delay)
    assert w.sent == [] and w.due() == [again]
    w.run(again)
    assert w.sent == [] and w.due() == [again]  # for as long as it works
    w.reason = ""
    w.run(again)  # the first quiet look, or with no delay the one right behind it
    if delay:
        assert w.sent == [] and w.due() == [delay]
        w.run(delay)
    assert w.sent == [(SID, w.now)] and w.timers == {}


def test_work_seen_during_the_last_quiet_delay_starts_the_wait_over():
    w = World()
    w.reason = "busy"
    w.push.owe(SID)
    w.run(10)
    w.reason = ""
    w.run(10)
    w.reason = "busy"
    w.run(10)
    w.reason = ""
    w.run(10)
    assert w.sent == []
    w.run(10)
    assert w.sent == [(SID, 50.0)]


def test_a_burst_of_work_between_two_looks_costs_a_whole_quiet_delay():
    """A look only samples: work that began and ended since the last one
    (the tracker's rising edge, `touched`) was still work."""
    w = World()
    w.push.owe(SID)
    w.run(3)
    w.push.touched(SID)  # busy from 3 s to 8 s, say: quiet again at the look
    assert w.due() == [7.0]  # no timer moved
    w.run(7)
    assert w.sent == [] and w.due() == [10.0]
    w.run(10)
    assert w.sent == [(SID, 20.0)]


def test_a_burst_in_every_delay_holds_the_push_and_the_first_quiet_one_sends_it():
    w = World()
    w.push.owe(SID)
    for _ in range(5):
        w.run(4)
        w.push.touched(SID)
        w.run(6)
    assert w.sent == [] and w.due() == [10.0]  # a look is always armed
    w.run(10)
    assert w.sent == [(SID, 60.0)]


def test_a_finish_after_a_burst_starts_clean_and_a_burst_with_nothing_owed_is_nothing():
    w = World()
    w.push.touched(SID)
    assert w.push.owed() == set() and w.timers == {}
    w.push.owe(SID)
    w.push.touched(OTHER)
    w.push.touched(SID)
    w.push.owe(SID)  # the turn that burst ended in a counted finish
    w.run(10)
    assert w.sent == [(SID, 10.0)]


def test_a_second_finish_restarts_the_wait_and_sends_once():
    w = World()
    w.push.owe(SID)
    w.run(6)
    w.push.owe(SID)
    assert w.due() == [10.0]
    w.run(9)
    assert w.sent == []
    w.run(100)
    assert w.sent == [(SID, 16.0)]


def test_two_sessions_wait_apart():
    w = World()
    w.push.owe(SID)
    w.run(5)
    w.push.owe(OTHER)
    w.run(100)
    assert w.sent == [(SID, 10.0), (OTHER, 15.0)]


@pytest.mark.parametrize("how", ["drop_all", "stop"])
def test_dropping_everything_removes_the_timers_and_sends_nothing(how):
    w = World()
    w.push.owe(SID)
    w.push.owe(OTHER)
    getattr(w.push, how)()
    assert w.push.owed() == set() and w.timers == {}
    w.run(100)
    assert w.sent == []


def test_dropping_one_leaves_the_other_and_one_not_owed_is_nothing():
    w = World()
    w.push.owe(SID)
    w.push.owe(OTHER)
    w.push.drop(SID)
    w.push.drop(SID)
    w.run(100)
    assert w.sent == [(OTHER, 10.0)]


def test_no_delay_sends_on_the_next_turn_of_the_loop():
    w = World(0.0)
    w.push.owe(SID)
    assert w.sent == [] and w.due() == [0.0]  # never inside the finish itself
    w.run(0)
    assert w.sent == [(SID, 0.0)]


def test_a_judge_that_raises_reads_as_quiet():
    w = World()

    def judge(_sid):
        raise RuntimeError("no /proc")

    w.judge = judge
    w.push.owe(SID)
    w.run(10)
    assert w.sent == [(SID, 10.0)]


def test_a_send_that_raises_is_contained_and_not_tried_again():
    w = World()
    tried = []

    def send(sid):
        tried.append(sid)
        raise RuntimeError("no command")

    w.push._send = send
    w.push.owe(SID)
    w.run(100)
    assert tried == [SID] and w.push.owed() == set() and w.timers == {}


def test_the_delay_is_read_again_at_every_arm():
    w = World()
    w.reason = "busy"
    w.push.owe(SID)
    w.delay = 30.0
    w.run(10)
    assert w.due() == [30.0]
    w.reason = ""
    w.delay = 60.0
    w.run(30)
    assert w.due() == [60.0]


# -- open background tasks alone ------------------------------------------------------------------


def test_open_tasks_hold_the_push_until_they_report():
    w = World()
    w.reason = "tasks"
    w.push.owe(SID)
    w.run(600)
    assert w.sent == [] and w.push.owed() == {SID}
    w.reason = ""
    w.run(20)  # the first quiet look, then one whole quiet delay
    assert w.sent == [(SID, 620.0)]


def test_open_tasks_alone_hold_it_for_an_hour_at_most():
    w = World()
    w.reason = "tasks"
    w.push.owe(SID)
    w.run(10 + TASK_HOLD_CAP_S - 1)  # the hour is counted from the first look
    assert w.sent == []
    w.run(11)  # the look at the cap reads as quiet, and the quiet stands a delay
    assert w.sent == [(SID, 10 + TASK_HOLD_CAP_S + 10)]
    assert w.timers == {}


def test_work_between_starts_the_tasks_hour_over():
    w = World()
    w.reason = "tasks"
    w.push.owe(SID)
    w.run(TASK_HOLD_CAP_S - 100)
    w.reason = "busy"
    w.run(10)
    w.reason = "tasks"
    w.run(TASK_HOLD_CAP_S - 100)
    assert w.sent == [] and w.push.owed() == {SID}
    w.run(200)
    assert len(w.sent) == 1


def test_work_itself_has_no_cap():
    w = World()
    w.reason = "busy"
    w.push.owe(SID)
    w.run(3 * TASK_HOLD_CAP_S)
    assert w.sent == [] and w.push.owed() == {SID}


def test_a_second_finish_or_a_burst_keeps_the_tasks_hour():
    w = World()
    w.reason = "tasks"
    w.push.owe(SID)
    w.run(TASK_HOLD_CAP_S - 100)
    w.push.owe(SID)
    w.push.touched(SID)
    w.run(200)
    assert len(w.sent) == 1
