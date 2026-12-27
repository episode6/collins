# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`reachclient.ReachClient` on a fake link, real processes and real sockets
(client-reach spec §3.4.3): what may start a command and what may be dialled,
what comes and goes on a stream, and every way one ends ("A command's life and
its ends").

A `sleep` a test starts lasts a number of seconds no other test uses
(`world.nap()`), so a test finds its own in `/proc` and the fixture ends
whatever one left behind, by pid. No test waits out `REACH_KILL_S` or the
channel's retry as shipped: both are patched short.

Every command here has the real guard beside it (`reachguard`; what that does
when a window dies is tests/test_reach_guard.py's), or a `FakeGuard`, which
records what it is told; the fixture's `shutdown` ends either."""

import errno
import itertools
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import types

import pytest
from gi.repository import GLib
from liveservice import LiveService
from openfds import open_fds, opened_since

from collins import reachclient, reachguard
from collins.api import protocol
from collins.api.client import SocketLink
from collins.reachclient import ReachClient

PTY = 7
WAIT_S = 10.0  # what a condition is given: a bound, not a pace
ERR = protocol.FLAG_REACH_ERR
EOF = protocol.FLAG_REACH_EOF
WINDOW = protocol.REACH_WINDOW
FRAME = protocol.REACH_FRAME_MAX
_naps = itertools.count(70_000_000 + os.getpid() * 100)


def wait_for(condition, seconds=WAIT_S):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.005)
    return bool(condition())


def running(needle):
    """The pids of the live processes with *needle* as an argument."""
    found = []
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                with open(f"/proc/{entry}/cmdline", "rb") as f:
                    if needle.encode() in f.read().split(b"\0"):
                        found.append(int(entry))
            except OSError:
                pass  # it is gone
    return found


def process_state(pid):
    """`R`, `S`, `Z`, ...; None once there is no such process."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rpartition(")")[2].split()[0]
    except OSError:
        return None


def shell_scripts(needle):
    """The pids of the `sh -c` whose script contains *needle*."""
    found = []
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                with open(f"/proc/{entry}/cmdline", "rb") as f:
                    args = f.read().split(b"\0")
                if args[0] == b"sh" and any(needle.encode() in a for a in args[1:]):
                    found.append(int(entry))
            except OSError:
                pass
    return found


class FakeLink:
    """The parts of `SocketLink` a `ReachClient` uses."""

    def __init__(self):
        self.connected = True
        self.reach_open = False
        self.opens = []  # when each open_reach that was no no-op began
        self.fail_opens = 0  # how many more of them fail
        self.close_young = None  # "answering": closed before open_reach returns; "after": right behind it
        self.gate = threading.Event()  # open_reach waits for it
        self.gate.set()
        self.primary = []  # the events sent on the primary
        self.sent = []  # what went on the reach channel: ("event", {...}) or ("frame", ...)
        self.on_reach_event = self.on_reach_frame = self.on_reach_closed = self.on_down = None

    def open_reach(self):
        if not self.connected:
            return False
        if self.reach_open:
            return True
        self.opens.append(time.monotonic())
        self.gate.wait(WAIT_S)
        if self.fail_opens:
            self.fail_opens -= 1
            return False
        self.reach_open = self.connected
        if self.close_young == "answering":
            self.close_reach()
            return True  # the answer was on its way
        if self.close_young == "after":
            threading.Timer(0.01, self.close_reach).start()
        return self.reach_open

    def send_event(self, message):
        assert isinstance(protocol.validate(dict(message), protocol.CLIENT), protocol.Message), message
        self.primary.append(message)

    def send_reach_event(self, message):
        assert isinstance(protocol.validate(dict(message), protocol.CLIENT), protocol.Message), message
        if self.reach_open:
            self.sent.append(("event", message))
        return self.reach_open

    def send_reach_frame(self, stream, flags, offset, data):
        assert len(data) <= FRAME and (data or flags == EOF)
        if self.reach_open:
            self.sent.append(("frame", stream, flags, offset, data))
        return self.reach_open

    def close_reach(self):
        """The service closes the reach channel, alone."""
        self.reach_open = False
        self.on_reach_closed()

    # what a test asks of it
    def events(self, kind, stream=None):
        return [
            m for tag, m, *_ in self.sent
            if tag == "event" and m["t"] == kind and stream in (None, m["stream"])
        ]  # fmt: skip

    def frames(self, stream=1):
        return [f for f in list(self.sent) if f[0] == "frame" and f[1] == stream]

    def output(self, stream=1, flags=0):
        return b"".join(f[4] for f in self.frames(stream) if f[2] == flags)

    def result(self, stream=1):
        assert wait_for(lambda: self.events("reach.result", stream)), f"stream {stream} was not answered"
        (event,) = self.events("reach.result", stream)
        return event["ok"], event["reason"]


class World:
    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch
        self.link = FakeLink()
        self.pids = []  # every command started, in order
        self.naps = []
        self.client = self.build()

    def build(self, local=False, family=True, **kwargs):
        client = ReachClient(self.link, is_local=lambda: local, has_family=lambda _cap: family, **kwargs)
        spawn = client._spawn

        def recorded(argv):
            popen = spawn(argv)
            self.pids.append(popen.pid)
            return popen

        client._spawn = recorded
        self.client = client
        return client

    def nap(self):
        nap = str(next(_naps))
        self.naps.append(nap)
        return nap

    def allow(self, pty=PTY):
        self.client.set_session(pty, f"session-{pty}", exec_=True)
        self.settle()

    def settle(self):
        """The reactor has done everything queued before this."""
        done = threading.Event()
        self.client._queue(done.set)
        assert done.wait(WAIT_S)

    def open(self, *argv, stream=1, pty=PTY):
        self.link.on_reach_event(
            {"t": "reach.open", "stream": stream, "pty": pty, "kind": "exec", "argv": list(argv)}
        )

    def start(self, *argv, stream=1, pty=PTY):
        """Run *argv*, allowed; the pid of its leader."""
        if not self.client.state(pty)["exec"]:
            self.allow(pty)
        self.open(*argv, stream=stream, pty=pty)
        assert self.link.result(stream) == (True, "")
        return self.pids[-1]

    def feed(self, data, stream=1, flags=0):
        self.link.on_reach_frame(stream, flags, data)

    def credit(self, n, stream=1):
        self.link.on_reach_event({"t": "reach.credit", "stream": stream, "bytes": n})

    def close(self, stream=1, reason="closed"):
        self.link.on_reach_event({"t": "reach.close", "stream": stream, "reason": reason})

    def closed(self, stream=1):
        assert wait_for(lambda: self.link.events("reach.close", stream)), f"stream {stream} was not closed"
        (event,) = self.link.events("reach.close", stream)
        return event["reason"], event.get("code")

    def ignores_hangup(self):
        """A command whose leader ignores SIGHUP, running and past its trap:
        (its pid, the nap it is in)."""
        nap = self.nap()
        pid = self.start("sh", "-c", f"trap '' HUP; echo ready; while :; do sleep {nap}; done")
        assert wait_for(lambda: self.link.output() == b"ready\n")
        assert wait_for(lambda: running(nap))
        return pid, nap

    def record_signals(self):
        """Every killpg from now on, still sent: (pid, signal, thread)."""
        sent = []
        real = os.killpg

        def killpg(pid, number):
            sent.append((pid, number, threading.current_thread()))
            real(pid, number)

        self.monkeypatch.setattr(reachclient.os, "killpg", killpg)
        return sent

    def stop(self):
        self.link.gate.set()
        self.client.shutdown()
        for nap in self.naps:
            for pid in running(nap) + shell_scripts(nap):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(reachclient, "REACH_KILL_S", 0.3)
    monkeypatch.setattr(reachclient, "REACH_RETRY_S", (0.05, 0.1))
    # A guard starts in milliseconds; not so on a machine that is loaded. And
    # none is tried for again unless a test says so.
    monkeypatch.setattr(reachclient, "GUARD_START_S", WAIT_S)
    monkeypatch.setattr(reachclient, "GUARD_EXIT_S", WAIT_S)
    monkeypatch.setattr(reachclient, "GUARD_RETRY_S", (600.0,))
    # Every offer of the network reads the networks, unless a test says so.
    monkeypatch.setattr(reachclient, "ROUTES_FRESH_S", 0.0)
    made = World(monkeypatch)
    yield made
    made.stop()


def gone(*pids):
    """Reaped, every one: for the leaders, which are this process's own
    children and must not be left as zombies."""
    return wait_for(lambda: all(process_state(pid) is None for pid in pids))


def dead(pid):
    """Ended, reaped or not: for what a leader left behind. An orphan is the
    init's to reap, and a container's first process (CI's) reaps none.
    (`running` finds no zombie either: its command line reads empty.)"""
    return wait_for(lambda: process_state(pid) in (None, "Z"))


# ---- offers ------------------------------------------------------------------


def test_an_offer_opens_the_channel_first_and_says_both_switches(world):
    order = []
    real_open, real_send = world.link.open_reach, world.link.send_event
    world.link.open_reach = lambda: (order.append("open"), real_open())[1]
    world.link.send_event = lambda m: (order.append("offer"), real_send(m))[1]
    world.allow()
    assert order == ["open", "offer"]
    assert world.link.primary == [
        {"t": "reach.offer", "pty": PTY, "net": False, "routes": [], "exec": True}
    ]
    assert world.client.state(PTY) == {"net": False, "exec": True, "routes": []}
    world.client.set_session(PTY, "s", net=True)
    world.settle()
    assert world.link.primary[-1] == {"t": "reach.offer", "pty": PTY, "net": True, "routes": [], "exec": True}
    assert world.client.state(99) == {"net": False, "exec": False, "routes": []}


def test_an_offer_is_dated_when_it_goes_out_not_when_it_is_asked(world):
    assert world.client.offered_at(PTY) is None
    world.link.gate.clear()
    world.link.fail_opens = 1
    world.client.set_session(PTY, "s", exec_=True)
    assert wait_for(lambda: world.link.opens)
    assert world.client.offered_at(PTY) is None  # still behind the open
    world.link.gate.set()
    world.settle()
    first = world.client.offered_at(PTY)
    assert world.link.primary and first is not None  # the open failed; it went all the same
    world.client.set_session(PTY, "s", exec_=False)
    world.settle()
    assert world.client.offered_at(PTY) > first
    world.client.forget(PTY)
    assert world.client.offered_at(PTY) is None


def test_an_offer_of_nothing_opens_nothing(world):
    world.client.set_session(PTY, "s", net=False, exec_=False)
    world.settle()
    assert world.link.opens == []
    assert world.link.primary == [
        {"t": "reach.offer", "pty": PTY, "net": False, "routes": [], "exec": False}
    ]


@pytest.mark.parametrize("facts", [{"local": True}, {"family": False}])
def test_nothing_is_offered_when_local_or_without_the_family(world, facts):
    world.build(**facts)
    world.client.set_session(PTY, "s", net=True, exec_=True)
    world.settle()
    assert world.client.state(PTY) == {"net": False, "exec": False, "routes": []}
    assert world.link.opens == [] and world.link.primary == [] and world.link.sent == []


def test_set_session_never_waits_and_offers_keep_their_order(world):
    world.link.gate.clear()
    began = time.monotonic()
    world.client.set_session(1, "a", exec_=True)
    world.client.set_session(2, "b", exec_=True)
    world.client.set_session(1, "a", exec_=False)
    world.client.set_session(3, "c", net=True)
    assert time.monotonic() - began < 1
    assert wait_for(lambda: world.link.opens)
    assert world.link.primary == []  # the first is still behind the open
    world.link.gate.set()
    world.settle()
    assert [(m["pty"], m["net"], m["exec"]) for m in world.link.primary] == [
        (1, False, True), (2, False, True), (1, False, False), (3, True, False),
    ]  # fmt: skip


def test_an_offer_whose_open_failed_is_sent_and_the_open_tried_again(world):
    world.link.fail_opens = 3
    world.allow()
    assert [m["exec"] for m in world.link.primary] == [True]
    assert wait_for(lambda: world.link.reach_open)
    assert len(world.link.opens) == 4
    first, *rest = [b - a for a, b in itertools.pairwise(world.link.opens)]
    assert first >= 0.05 and all(gap >= 0.1 for gap in rest)
    time.sleep(0.25)
    assert len(world.link.opens) == 4  # it opened: no more tries
    assert len(world.link.primary) == 1  # and no offer again


@pytest.mark.parametrize("stop", ["off", "forget", "link_lost"])
def test_the_retry_stops_when_nothing_needs_it(world, stop):
    world.link.fail_opens = 10_000
    world.allow()
    assert wait_for(lambda: len(world.link.opens) >= 2)
    if stop == "off":
        world.client.set_session(PTY, "s", exec_=False)
    elif stop == "forget":
        world.client.forget(PTY)
    else:
        world.client.link_lost()
    world.settle()
    tries = len(world.link.opens)
    time.sleep(0.35)
    assert len(world.link.opens) == tries


def test_an_open_that_raises_costs_neither_the_offer_nor_the_retry(world):
    """Whatever the link throws, in the open or in what is asked right after
    it, the offer goes out, the retry is owed and no other command ends."""
    pid = world.start("sleep", world.nap())
    real = world.link.open_reach

    def fails():
        raise RuntimeError("no")

    world.link.open_reach = fails
    world.client.set_session(8, "other", exec_=True)
    world.settle()
    assert [m["pty"] for m in world.link.primary] == [PTY, 8]
    time.sleep(0.2)  # the retry comes due, and raises too
    world.settle()
    assert process_state(pid) not in (None, "Z")
    world.link.open_reach = real
    world.link.reach_open = False
    opens = len(world.link.opens)
    assert wait_for(lambda: len(world.link.opens) > opens and world.link.reach_open)


def test_a_state_read_that_raises_costs_nothing_but_the_stamp(world):
    class Raises(FakeLink):
        broken = False

        @property
        def reach_open(self):
            if self.broken and threading.current_thread().name == "collins-reach":
                raise AttributeError("closed meanwhile")
            return self._open

        @reach_open.setter
        def reach_open(self, value):
            self._open = value

    world.link = Raises()
    world.build()
    world.link.open_reach = lambda: True
    world.link.broken = True
    world.client.set_session(PTY, "s", exec_=True)
    world.settle()
    assert [m["exec"] for m in world.link.primary] == [True]
    assert world.client._opened_at is None


def gaps(link):
    return [b - a for a, b in itertools.pairwise(link.opens)]


def schedule(world, first, last, steady):
    world.monkeypatch.setattr(reachclient, "REACH_RETRY_S", (first, last))
    world.monkeypatch.setattr(reachclient, "REACH_STEADY_S", steady)


@pytest.mark.parametrize("when", ["answering", "after"])
def test_a_channel_that_closes_young_is_not_opened_again_at_once(world, when):
    """`answering` is the close that lands before `open_reach` has returned:
    a stamp left by it would make a later channel read as steady."""
    schedule(world, 0.15, 0.4, steady=0.3)
    world.link.close_young = when
    world.allow()
    began = world.link.opens[0]
    offers = len(world.link.primary)
    assert wait_for(lambda: len(world.link.opens) >= 4)
    assert world.client.state(PTY)["exec"] is True
    first, *rest = gaps(world.link)
    assert first >= 0.15 and all(gap >= 0.4 for gap in rest)
    assert len(world.link.opens) <= 2 + (time.monotonic() - began - 0.15) / 0.4
    assert len(world.link.primary) == offers == 1
    world.link.close_young = None
    assert wait_for(lambda: world.link.reach_open)


def test_a_steady_channel_that_closes_is_opened_again_at_once(world):
    schedule(world, 1.0, 30.0, steady=0.2)
    world.allow()
    # Two young closes' worth of schedule behind it: the step is at the last.
    world.client._retry_step = 2
    time.sleep(0.25)
    world.link.close_reach()
    assert wait_for(lambda: len(world.link.opens) == 2, 0.8)
    world.settle()
    assert world.link.reach_open
    closed = time.monotonic()
    world.link.close_reach()  # young: the first delay, so the schedule started over
    assert wait_for(lambda: len(world.link.opens) == 3)
    assert world.link.opens[2] - closed >= 1.0


def test_a_new_offer_opens_at_once_and_leaves_the_schedule(world):
    schedule(world, 1.0, 30.0, steady=20.0)
    world.allow()
    closed = time.monotonic()
    world.link.close_reach()
    world.settle()
    due = world.client._retry_at
    assert due >= closed + 1.0
    world.link.close_young = "after"
    world.client.set_session(8, "other", exec_=True)
    world.settle()
    assert len(world.link.opens) == 2 and world.link.opens[1] < due
    assert [m["pty"] for m in world.link.primary] == [PTY, 8]
    assert wait_for(lambda: not world.link.reach_open)
    world.settle()
    assert world.client._retry_at == due
    world.link.close_young = None
    assert wait_for(lambda: len(world.link.opens) == 3)
    assert world.link.opens[2] >= due


def test_link_lost_starts_the_schedule_over(world):
    schedule(world, 0.1, 1.0, steady=20.0)
    world.link.close_young = "answering"
    world.allow()
    assert wait_for(lambda: len(world.link.opens) == 2)
    world.settle()  # the step is past the first delay now
    world.client.link_lost()
    world.link.reach_open = False
    world.link.opens.clear()
    world.link.close_young = None
    world.link.fail_opens = 10_000
    world.allow()
    assert wait_for(lambda: len(world.link.opens) == 3)
    first, second = gaps(world.link)
    assert 0.1 <= first < 1.0 <= second


def test_a_close_from_before_the_link_went_leaves_the_next_schedule_alone(world):
    schedule(world, 0.1, 30.0, steady=20.0)
    world.allow()
    held = threading.Event()
    world.client._queue(lambda: held.wait(WAIT_S))
    world.link.close_reach()
    world.client.link_lost()
    held.set()
    world.settle()
    assert (world.client._retry_at, world.client._retry_step) == (None, 0)
    assert len(world.link.opens) == 1


@pytest.mark.parametrize("stop", ["off", "forget", "link_lost", "shutdown"])
def test_the_wait_after_a_young_close_stops_when_nothing_needs_it(world, stop):
    schedule(world, 0.2, 0.2, steady=20.0)
    world.allow()
    world.link.close_reach()
    world.settle()
    if stop == "off":
        world.client.set_session(PTY, "s", exec_=False)
    elif stop == "forget":
        world.client.forget(PTY)
    elif stop == "link_lost":
        world.client.link_lost()
    else:
        world.client.shutdown()
    time.sleep(0.5)
    assert len(world.link.opens) == 1


def test_nothing_is_switched_on_while_the_link_is_down(world):
    world.link.connected = False
    world.client.set_session(PTY, "s", net=True, exec_=True)
    world.settle()
    assert world.client.state(PTY) == {"net": False, "exec": False, "routes": []}
    assert not world.client.has(PTY)
    world.link.connected = True
    world.settle()
    assert world.link.primary == [] and world.link.opens == []


# ---- what is told of a change, and what a child is lent ----------------------


def changes(world):
    """Every pty `on_change` names from now on, with what is lent then."""
    heard = []
    world.client.on_change(lambda pty: heard.append((pty, world.client.lent().get(pty, ""))))
    return heard


def test_each_change_of_what_is_lent_is_told_once(world):
    heard = changes(world)
    world.client.set_session(PTY, "s", exec_=False)  # a record, with nothing in it: nothing moved
    assert heard == [] and world.client.has(PTY) and world.client.lent() == {}
    world.client.set_session(PTY, "s", net=True)
    world.client.set_session(PTY, "s", exec_=True)
    world.client.set_session(PTY, "s", exec_=True)  # the same again
    world.client.set_session(PTY, "s", net=False)  # one of the two, the word for both the same
    world.client.set_session(PTY, "s", exec_=False)
    assert heard == [(PTY, "net"), (PTY, "exec"), (PTY, "exec"), (PTY, "")]
    assert world.client.has(PTY)  # taken back is not forgotten


@pytest.mark.parametrize("how", ["forget", "link_lost", "shutdown", "down"])
def test_a_record_that_goes_is_told_of(world, how):
    world.client.set_session(PTY, "s", net=True, exec_=True)
    world.client.set_session(8, "t", exec_=False)
    heard = changes(world)
    if how == "forget":
        world.client.forget(PTY)
        world.client.forget(PTY)
    elif how == "down":  # asked for once the link had gone
        world.link.connected = False
        world.client.set_session(PTY, "s", exec_=True)
    else:
        getattr(world.client, how)()
    assert heard == [(PTY, "")] + ([(8, "")] if how in ("link_lost", "shutdown") else [])
    assert not world.client.has(PTY) and world.client.lent() == {}


def test_a_listener_that_raises_costs_nothing(world):
    def broken(_pty):
        raise RuntimeError("the window broke")

    world.client.on_change(broken)
    pid = world.start("sleep", world.nap())
    world.client.link_lost()
    assert gone(pid) and world.client.lent() == {}


def child_event(pty=8, parent=PTY, **fields):
    event = {
        "t": "reach", "pty": pty, "ready": False, "reason": "starting", "net": False, "exec": False,
        "device": "", "routes": [], "streams": 0, "commands": 0, "parent": parent, **fields,
    }  # fmt: skip
    assert isinstance(protocol.validate(dict(event), protocol.SERVICE), protocol.Message)
    return event


@pytest.mark.parametrize("net,exec_", [(False, True), (True, False), (True, True)])
def test_a_child_is_lent_what_its_parent_is(world, net, exec_):
    world.build(routes=lambda: ["10.0.0.0/8"])
    world.client.set_session(PTY, "s", net=net, exec_=exec_)
    world.settle()
    heard = changes(world)
    world.client.child_started(child_event())
    world.settle()
    assert world.link.primary[-1] == {
        "t": "reach.offer", "pty": 8, "net": net, "routes": ["10.0.0.0/8"] if net else [], "exec": exec_,
    }  # fmt: skip
    assert world.client.state(8) == world.client.state(PTY)
    lent = (8, "exec" if exec_ else "net")
    assert heard == ([lent, lent] if net else [lent])  # and once more with the routes of its offer


@pytest.mark.parametrize("exec_", [False, True])
def test_a_child_launched_plainly_is_not_lent_the_network(world, exec_):
    world.client.set_session(PTY, "s", net=True, exec_=exec_)
    world.client.child_started(child_event(reason="off"))
    assert world.client.has(8) is exec_
    now = world.client.state(8)
    assert (now["net"], now["exec"]) == (False, exec_)
    assert world.client.state(PTY)["net"]


@pytest.mark.parametrize(
    "fields", [{"reason": "unavailable"}, {"reason": "failed"}, {"ready": True, "reason": ""}]
)
def test_a_child_asked_to_be_able_to_route_is_lent_the_network(world, fields):
    """Whatever became of it: only a plain launch is left out."""
    world.client.set_session(PTY, "s", net=True)
    world.client.child_started(child_event(**fields))
    assert world.client.state(8)["net"]


@pytest.mark.parametrize("kinds", [("net",), ("exec_",), ("net", "exec_")])
def test_stopping_a_parent_leaves_its_child_alone(net, lan, kinds):
    """Each session is stopped by itself: a child's record is its own."""
    net.allow()
    net.client.child_started(child_event())
    pid = net.start("sleep", net.nap(), pty=8)
    peer = connect(net, lan, stream=2, pty=8)
    heard, sent = changes(net), len(net.link.primary)
    net.client.set_session(PTY, "s", **dict.fromkeys(kinds, False))
    net.settle()
    assert net.client.state(8) == {"net": True, "exec": True, "routes": [LAN]}
    assert process_state(pid) not in (None, "Z")
    net.feed(b"still", stream=2, flags=EOF)
    assert everything(peer) == b"still"
    assert [pty for pty, _word in heard] == [PTY]
    assert [offer["pty"] for offer in net.link.primary[sent:]] == [PTY]


def test_a_parent_switched_on_again_changes_nothing_in_its_child(world):
    world.client.set_session(PTY, "s", net=True, exec_=True)
    world.client.child_started(child_event())
    world.client.set_session(8, "t", net=False, exec_=False)
    for on in (False, True):
        world.client.set_session(PTY, "s", net=on, exec_=on)
    assert world.client.lent() == {PTY: "exec"} and world.client.has(8)


def test_a_parent_that_ends_leaves_its_child_as_it_was(world):
    world.allow()
    world.client.child_started(child_event())
    pid = world.start("sleep", world.nap(), pty=8)
    heard, sent = changes(world), len(world.link.primary)
    world.client.forget(PTY)
    world.settle()
    assert world.client.lent() == {8: "exec"} and heard == [(PTY, "")]
    assert process_state(pid) not in (None, "Z") and len(world.link.primary) == sent


def test_a_child_is_never_made_from_a_parent_already_stopped(world):
    """It is lent all its parent had, or nothing: and once the stop has
    returned, no child that was not there by then."""
    for child in range(100, 200):
        world.client.set_session(PTY, "s", net=True, exec_=True)
        together = threading.Barrier(2)

        def start(child=child, together=together):
            together.wait()
            world.client.child_started(child_event(pty=child))

        thread = threading.Thread(target=start)
        thread.start()
        together.wait()
        world.client.set_session(PTY, "s", net=False, exec_=False)
        there = world.client.has(child)
        thread.join()
        assert world.client.has(child) is there
        lent = world.client.state(child)
        assert (lent["net"], lent["exec"]) == (there, there)


def test_a_parent_is_read_in_the_step_that_makes_its_child(world, monkeypatch):
    """The stop, run the moment the child's start first lets go of the lock:
    the child is there by then, or never."""
    world.client.set_session(PTY, "s", net=True, exec_=True)
    lock, starter, there = world.client._lock, threading.get_ident(), []

    class Lock:
        def __enter__(self):
            return lock.__enter__()

        def __exit__(self, *exc):
            lock.__exit__(*exc)
            if threading.get_ident() == starter and not there:
                there.append(None)
                world.client.set_session(PTY, "s", net=False, exec_=False)
                there[0] = world.client.has(8)

    monkeypatch.setattr(world.client, "_lock", Lock())
    world.client.child_started(child_event())
    assert there == [world.client.has(8)]


@pytest.mark.parametrize("how", ["link_lost", "shutdown"])
def test_what_a_child_has_goes_with_the_link_and_the_quit(world, how):
    world.allow()
    world.client.child_started(child_event())
    world.client.set_session(PTY, "s", exec_=False)
    pid = world.start("sleep", world.nap(), pty=8)
    getattr(world.client, how)()
    assert gone(pid) and not world.client.has(8) and world.client.lent() == {}


def test_a_child_runs_a_command_and_ends_by_itself(world):
    world.allow()
    world.client.child_started(child_event())
    pid = world.start("sleep", world.nap(), pty=8)
    world.client.set_session(8, None, net=False, exec_=False)
    assert gone(pid) and world.client.state(PTY)["exec"] is True


def test_a_child_is_lent_nothing_by_a_parent_that_is_lent_nothing(world):
    world.client.child_started(child_event())  # no record of the parent at all
    world.client.set_session(PTY, "s", exec_=True)
    world.client.set_session(PTY, "s", exec_=False)
    world.client.child_started(child_event())
    plain = child_event()
    del plain["parent"]  # any `reach` event but a child's first
    world.client.child_started(plain)
    # What the event says of the child, or of who serves, is not this device's word.
    world.client.child_started(child_event(net=True, exec=True, device="laptop"))
    world.settle()
    assert not world.client.has(8) and world.client.lent() == {}
    assert [m["pty"] for m in world.link.primary] == [PTY, PTY]


def test_a_child_with_a_record_keeps_it(world):
    world.allow()
    world.client.set_session(8, "t", exec_=False)  # its tab said so first
    world.client.child_started(child_event())
    assert world.client.lent() == {PTY: "exec"}
    # Nor is one that was stopped lent to again by an event said twice.
    world.client.child_started(child_event(pty=9))
    world.client.set_session(9, None, exec_=False)
    world.client.child_started(child_event(pty=9))
    assert world.client.lent() == {PTY: "exec"}


@pytest.mark.parametrize("how", ["link_lost", "forget", "shutdown", "down", "local", "family"])
def test_nothing_is_inherited_once_the_parents_access_has_ended(world, how):
    facts = {"local": False, "family": True}
    client = ReachClient(world.link, is_local=lambda: facts["local"], has_family=lambda _cap: facts["family"])
    world.client = client
    world.allow()
    if how == "forget":
        client.forget(PTY)
    elif how == "down":
        world.link.connected = False  # the link reads closed before `link_lost` runs
    elif how in facts:
        facts[how] = not facts[how]
    else:
        getattr(client, how)()
    sent = len(world.link.primary)
    client.child_started(child_event())
    if how != "shutdown":
        world.settle()
    assert not client.has(8) and len(world.link.primary) == sent
    if how == "link_lost":  # nor on the next connection, whose numbers are others'
        client.child_started(child_event(pty=PTY, parent=8))
        assert client.lent() == {}


# ---- what may start ----------------------------------------------------------


def test_a_command_nobody_allowed_is_refused(world):
    nap = world.nap()
    world.client.set_session(PTY, "s", exec_=False)
    world.client.set_session(8, "other", exec_=True)
    world.settle()
    world.open("sleep", nap)
    assert world.link.result() == (False, "disabled")
    world.open("sleep", nap, stream=2, pty=99)  # a pty this window never heard of
    assert world.link.result(2) == (False, "disabled")
    assert running(nap) == [] and world.client.commands(PTY) == []


def test_a_program_that_does_not_exist_is_an_error(world, caplog):
    world.allow()
    with caplog.at_level("WARNING", logger="collins.reachclient"):
        world.open("/nonexistent/program", "a-private-argument")
        assert world.link.result() == (False, "error")
    assert "/nonexistent/program" in caplog.text and "a-private-argument" not in caplog.text
    assert world.client.commands(PTY) == []


@pytest.mark.parametrize("argv", [[], [""], ["echo", "a\0b"], ["echo", "\ud800"], "echo", ["echo", 3]])
def test_an_argv_that_cannot_run_is_an_error_and_the_next_one_runs(world, argv):
    world.allow()
    world.link.on_reach_event({"t": "reach.open", "stream": 1, "pty": PTY, "kind": "exec", "argv": argv})
    assert world.link.result() == (False, "error")
    world.open("echo", "still here", stream=2)
    assert world.link.result(2) == (True, "")
    assert world.closed(2) == ("exit", 0)
    assert world.link.output(2) == b"still here\n"


def test_any_exception_of_the_spawn_is_an_error(world):
    def fails(_argv):
        raise RuntimeError("no")

    world.allow()
    real = world.client._spawn
    world.client._spawn = fails
    world.open("echo")
    assert world.link.result() == (False, "error")
    world.client._spawn = real
    world.open("echo", stream=2)
    assert world.closed(2) == ("exit", 0)


def test_a_command_runs_at_home_in_a_session_of_its_own(world, tmp_path):
    world.monkeypatch.setenv("HOME", str(tmp_path))
    pid = world.start("sh", "-c", "pwd; read line")
    assert wait_for(lambda: world.link.output() == f"{tmp_path}\n".encode())
    assert os.getpgid(pid) == os.getsid(pid) == pid != os.getpgid(0)


# ---- a stream's bytes --------------------------------------------------------


def test_stdin_both_outputs_and_the_exit_code(world):
    world.start("sh", "-c", "cat; echo err >&2; exit 3")
    world.feed(b"hello ")
    world.feed(b"there", flags=EOF)
    assert world.closed() == ("exit", 3)
    assert world.link.output() == b"hello there"
    assert world.link.output(flags=ERR) == b"err\n"
    sent = 0
    for _tag, _stream, _flags, offset, data in world.link.frames():
        assert offset == sent  # one count for both outputs
        sent += len(data)
    assert world.link.sent[-1][0] == "event"  # every byte went before the close


def test_a_command_a_signal_ended_exits_128_and_its_number(world):
    world.start("sh", "-c", "kill -TERM $$")
    assert world.closed() == ("exit", 128 + signal.SIGTERM)
    assert world.client.commands(PTY)[0]["code"] == 128 + signal.SIGTERM


def test_the_log_says_how_a_command_ended_before_the_service_hears_of_it(world):
    send, logged = world.client._send_close, []

    def closing(*close):
        logged.append(world.client.commands(PTY)[0]["code"])
        return send(*close)

    world.monkeypatch.setattr(world.client, "_send_close", closing)
    world.start("sh", "-c", "exit 6")
    assert world.closed() == ("exit", 6)
    assert logged == [6]


@pytest.mark.parametrize("fails", [OSError("no pidfd"), None])
def test_a_leaders_exit_is_seen_with_a_pidfd_or_without(world, fails):
    """Without one the reactor looks every tick; with one it sleeps for as
    long as the command says nothing."""
    if fails is not None:
        def refuse(_pid):
            raise fails

        world.monkeypatch.setattr(reachclient.os, "pidfd_open", refuse, raising=False)
    elif not hasattr(os, "pidfd_open"):
        pytest.skip("no pidfd here")
    turns = []
    patience = world.client._patience
    world.client._patience = lambda: turns.append(1) or patience()
    pid = world.start("sh", "-c", "read line; exit 6")
    world.settle()
    turns.clear()
    time.sleep(0.5)
    assert len(turns) == 0 if fails is None else len(turns) >= 3
    world.feed(b"\n")
    assert world.closed() == ("exit", 6)
    assert gone(pid)


def test_a_command_leaves_no_descriptor_behind(world):
    world.allow()
    world.open("true")
    assert world.closed() == ("exit", 0)
    world.settle()
    before = open_fds()
    for stream in range(2, 8):
        world.open("true", stream=stream)
        assert world.closed(stream) == ("exit", 0)
        world.start("sleep", world.nap(), stream=stream + 100)
        world.close(stream + 100)
    world.settle()
    assert wait_for(lambda: opened_since(before) == {}), opened_since(before)


def test_a_half_close_ends_the_commands_input(world):
    world.start("cat")
    world.feed(b"bytes")
    assert wait_for(lambda: world.link.output() == b"bytes")
    assert world.link.events("reach.close") == []
    world.feed(b"", flags=EOF)
    assert world.closed() == ("exit", 0)


def test_bytes_both_ways_under_the_window(world):
    """`cat` fed more than a window: its output stops at the window and goes
    on with credit; its input is credited as it is written, by the quarter."""
    data = os.urandom(WINDOW // 4) * 6
    world.start("cat")
    fed = credited = answered = 0
    deadline = time.monotonic() + WAIT_S
    while fed < len(data) and time.monotonic() < deadline:
        credited = sum(e["bytes"] for e in world.link.events("reach.credit"))
        chunk = data[fed : fed + min(FRAME, WINDOW - (fed - credited))]
        if chunk:
            world.feed(chunk)
            fed += len(chunk)
        else:
            time.sleep(0.005)
    assert fed == len(data)
    world.feed(b"", flags=EOF)
    assert wait_for(lambda: len(world.link.output()) == WINDOW)
    time.sleep(0.1)
    assert len(world.link.output()) == WINDOW and world.link.events("reach.close") == []
    # Part of a window is all that comes for part of a window.
    world.credit(1000)
    assert wait_for(lambda: len(world.link.output()) == WINDOW + 1000)
    answered = 1000
    while len(world.link.output()) < len(data) and time.monotonic() < deadline:
        got = len(world.link.output())
        assert got - answered <= WINDOW
        if got > answered:
            world.credit(got - answered)
            answered = got
        time.sleep(0.002)
    assert world.closed() == ("exit", 0)
    assert world.link.output() == data
    assert all(e["bytes"] >= WINDOW // 4 for e in world.link.events("reach.credit"))


def test_input_the_command_does_not_read_is_not_credited(world):
    world.start("sleep", world.nap())
    for _ in range(WINDOW // FRAME):
        world.feed(b"x" * FRAME)
    world.settle()
    # A pipe took its 64 KiB; the rest is held, and the window stands closed.
    assert sum(e["bytes"] for e in world.link.events("reach.credit")) <= WINDOW // 2
    assert world.link.events("reach.close") == []


def test_input_for_a_command_that_closed_it_is_dropped_and_credited(world):
    world.start("sh", "-c", f"exec <&-; echo ready; exec sleep {world.nap()}")
    assert wait_for(lambda: world.link.output() == b"ready\n")
    for _ in range(WINDOW // FRAME):
        world.feed(b"x" * FRAME)
    assert wait_for(lambda: sum(e["bytes"] for e in world.link.events("reach.credit")) == WINDOW)
    assert world.link.events("reach.close") == []


def test_a_frame_over_the_window_ends_the_stream_and_the_command(world):
    pid = world.start("sleep", world.nap())
    for _ in range(WINDOW // FRAME):
        world.feed(b"x" * FRAME)
    world.settle()
    assert world.link.events("reach.close") == []
    credited = sum(e["bytes"] for e in world.link.events("reach.credit"))
    for _ in range(credited // FRAME):
        world.feed(b"x" * FRAME)
    world.feed(b"x")
    assert world.closed() == ("window", None)
    assert gone(pid)


# ---- how a command ends --------------------------------------------------------


def end_by(world, how):
    if how == "close":
        world.close()
    elif how == "off":
        world.client.set_session(PTY, "s", exec_=False)
    elif how == "forget":
        world.client.forget(PTY)
    elif how == "channel":
        world.link.close_reach()
    elif how == "link_lost":
        world.client.link_lost()


ENDS = ["close", "off", "forget", "channel", "link_lost"]


@pytest.mark.parametrize("how", ENDS)
def test_every_end_hangs_up_a_running_command(world, how):
    nap = world.nap()
    pid = world.start("sleep", nap)
    signals = world.record_signals()
    if how == "close":
        end_by(world, how)
    else:
        # From outside the reactor, which is held up here: the hangup goes
        # on the asking thread, before the call returns.
        held = threading.Event()
        world.client._queue(lambda: held.wait(WAIT_S))
        end_by(world, how)
        assert signals == [(pid, signal.SIGHUP, threading.current_thread())]
        held.set()
    assert wait_for(lambda: running(nap) == [])
    assert gone(pid)
    assert [n for _p, n, _t in signals] == [signal.SIGHUP, signal.SIGKILL]
    world.settle()
    assert world.link.events("reach.close") == []  # nobody is told of an end it asked for or cannot hear


@pytest.mark.parametrize("how", ENDS)
def test_every_end_kills_a_command_that_ignores_the_hangup(world, how):
    pid, nap = world.ignores_hangup()
    end_by(world, how)
    began = time.monotonic()
    assert process_state(pid) not in (None, "Z")
    assert wait_for(lambda: running(nap) == [])
    assert gone(pid)
    assert time.monotonic() - began >= 0.2


def test_a_failed_send_ends_the_command(world):
    nap = world.nap()
    pid = world.start("sh", "-c", f"read line; echo out; sleep {nap}")
    world.link.reach_open = False  # closed, and the word of it not here yet
    world.feed(b"go\n")
    assert gone(pid)
    assert wait_for(lambda: running(nap) == [])


def test_a_child_that_ignores_the_hangup_goes_with_its_dead_leader(world):
    nap = world.nap()
    pid = world.start("sh", "-c", f"(trap '' HUP; echo ready; exec sleep {nap}) & wait")
    assert wait_for(lambda: running(nap))
    (child,) = running(nap)
    world.close()
    # The leader died of the hangup and is kept a zombie, so that the
    # group's number is nobody else's, until the kill.
    assert wait_for(lambda: process_state(pid) == "Z")
    assert process_state(child) not in (None, "Z")
    assert dead(child)
    assert gone(pid)


def test_the_kill_does_not_wait_for_a_reactor_inside_an_open(world):
    pid, nap = world.ignores_hangup()
    world.link.gate.clear()
    world.link.close_reach()
    assert wait_for(lambda: len(world.link.opens) == 2)  # the reactor is in it, and stays
    assert wait_for(lambda: running(nap) == [] and process_state(pid) in (None, "Z"), 2)
    assert not world.link.gate.is_set() and len(world.link.opens) == 2
    world.link.gate.set()
    assert gone(pid)


def test_a_second_end_does_nothing(world):
    pid, _nap = world.ignores_hangup()
    signals = world.record_signals()
    world.client.set_session(PTY, "s", exec_=False)
    world.client.forget(PTY)
    world.close()
    world.client.link_lost()
    assert gone(pid)
    assert [n for _p, n, _t in signals] == [signal.SIGHUP, signal.SIGKILL]


def test_switching_one_session_off_leaves_the_others(world):
    mine, other = world.nap(), world.nap()
    world.start("sleep", mine)
    pid = world.start("sleep", other, stream=2, pty=8)
    world.client.set_session(PTY, "s", exec_=False)
    assert wait_for(lambda: running(mine) == [])
    assert process_state(pid) not in (None, "Z") and world.client.state(8)["exec"]


def test_a_channel_that_closes_alone_keeps_the_offers_and_opens_again(world):
    pid = world.start("sleep", world.nap())
    sent, offers = len(world.link.sent), len(world.link.primary)
    world.link.close_reach()
    assert wait_for(lambda: world.link.reach_open)
    assert gone(pid)
    assert world.client.state(PTY)["exec"] is True
    assert len(world.link.sent) == sent and len(world.link.primary) == offers
    world.open("echo", "again", stream=2)
    assert world.closed(2) == ("exit", 0)


def test_link_lost_from_any_thread_empties_everything(world):
    pid = world.start("sleep", world.nap())
    world.client.set_session(8, "other", net=True)
    world.settle()
    signals = world.record_signals()
    seen = {}

    def lose():
        world.client.link_lost()
        seen["signals"] = list(signals)
        seen["states"] = [world.client.state(p) for p in (PTY, 8)]
        seen["logs"] = [world.client.commands(p) for p in (PTY, 8)]

    thread = threading.Thread(target=lose)
    thread.start()
    thread.join(WAIT_S)
    assert seen["signals"] == [(pid, signal.SIGHUP, thread)]
    assert seen["states"] == [{"net": False, "exec": False, "routes": []}] * 2
    assert seen["logs"] == [[], []]
    world.client.link_lost()
    assert gone(pid)
    assert [n for _p, n, _t in signals] == [signal.SIGHUP, signal.SIGKILL]


@pytest.mark.parametrize("how", ["link_lost", "channel"])
def test_an_open_from_before_a_close_starts_nothing_after_it(world, how):
    """The reactor is held up while the open is queued, its channel closes
    and commands are allowed for the same number again."""
    nap = world.nap()
    world.allow()
    held = threading.Event()
    world.client._queue(lambda: held.wait(WAIT_S))
    world.open("sleep", nap)
    if how == "channel":
        world.link.close_reach()
    else:
        world.client.link_lost()
    world.client.set_session(PTY, "s", exec_=True)
    held.set()
    world.settle()
    assert world.client.state(PTY)["exec"] is True
    assert running(nap) == [] and world.link.sent == []


def test_commands_switched_off_while_one_was_starting_ends_it(world):
    """Between the check and the process: the end finds no command yet, so
    the start has to look again (and an on again since is not that yes)."""
    nap = world.nap()
    world.allow()
    real = world.client._spawn

    def slow(argv):
        world.client.set_session(PTY, "s", exec_=False)
        world.client.set_session(PTY, "s", exec_=True)
        return real(argv)

    world.client._spawn = slow
    world.open("sleep", nap)
    world.settle()
    assert wait_for(lambda: running(nap) == [] and not world.client._commands)
    assert world.link.sent == [] and world.client.commands(PTY) == []


# ---- what a command leaves behind (D24) ------------------------------------------


def test_a_background_child_that_let_go_of_the_pipes_is_left(world):
    nap = world.nap()
    signals = world.record_signals()
    world.start("sh", "-c", f"sleep {nap} </dev/null >/dev/null 2>&1 &")
    assert world.closed() == ("exit", 0)
    assert wait_for(lambda: not world.client._commands)  # the leader reaped
    time.sleep(0.4)  # past where a kill would have come
    assert len(running(nap)) == 1 and signals == []


def test_a_background_child_that_holds_an_output_holds_the_stream(world):
    nap = world.nap()
    pid = world.start("sh", "-c", f"sleep {nap} </dev/null 2>/dev/null &")
    assert wait_for(lambda: process_state(pid) == "Z")
    time.sleep(0.2)
    assert world.link.events("reach.close") == [] and running(nap)
    world.close()
    assert wait_for(lambda: running(nap) == [])
    assert gone(pid)


# ---- the log ---------------------------------------------------------------------


def test_the_log_has_a_row_from_the_start_and_its_code_at_the_end(world):
    before = time.time()
    world.start("sh", "-c", "read line; exit 4")
    (row,) = world.client.commands(PTY)
    assert row["argv"] == ["sh", "-c", "read line; exit 4"] and row["code"] is None
    assert before <= row["at"] <= time.time()
    world.feed(b"\n")
    assert world.closed() == ("exit", 4)
    assert wait_for(lambda: world.client.commands(PTY)[0]["code"] == 4)
    world.start("sleep", world.nap(), stream=2)
    world.close(2)
    assert wait_for(lambda: world.client.commands(PTY)[1]["code"] == 128 + signal.SIGHUP)


def test_a_row_keeps_part_of_a_long_argv(world):
    world.allow()
    long = ["true", "x" * 5000, "y" * 5000]
    world.open(*long)
    assert world.closed() == ("exit", 0)
    world.open("true", *[""] * 5000, stream=2)
    assert world.closed(2) == ("exit", 0)
    first, second = (row["argv"] for row in world.client.commands(PTY))
    assert first[0] == "true" and first[1].startswith("xxx") and first[1].endswith("\u2026")
    assert first[2:] == ["\u2026"]
    for argv in (first, second):
        assert all(isinstance(arg, str) for arg in argv)
        assert sum(len(arg) + 1 for arg in argv) <= reachclient._ROW_ARGV_MAX + 10
    assert second[-1] == "\u2026"


def test_the_log_keeps_fifty(world):
    world.allow()
    for n in range(52):
        world.open("true", str(n), stream=n + 1)
        assert world.closed(n + 1) == ("exit", 0)
    assert [row["argv"][1] for row in world.client.commands(PTY)] == [str(n) for n in range(2, 52)]


# ---- the quit --------------------------------------------------------------------


def test_shutdown_ends_a_command_and_the_reactor(world):
    world.monkeypatch.setattr(reachclient, "REACH_KILL_S", 8.0)
    nap = world.nap()
    pid = world.start("sleep", nap)
    reactor = world.client._thread
    began = time.monotonic()
    world.client.shutdown()
    assert time.monotonic() - began < 4
    assert running(nap) == [] and process_state(pid) is None
    assert not reactor.is_alive()
    sent = len(world.link.primary), len(world.link.sent)
    world.client.shutdown()
    world.client.set_session(PTY, "s", exec_=True)
    world.open("sleep", nap)
    time.sleep(0.1)
    assert world.client.state(PTY)["exec"] is False
    assert (len(world.link.primary), len(world.link.sent)) == sent and running(nap) == []


def test_shutdown_waits_for_the_kill_of_one_that_ignores_the_hangup(world):
    pid, nap = world.ignores_hangup()
    began = time.monotonic()
    world.client.shutdown()
    took = time.monotonic() - began
    assert 0.2 <= took < 3
    assert wait_for(lambda: running(nap) == [], 1) and process_state(pid) is None


def test_shutdown_kills_a_group_whose_leader_is_gone_already(world):
    world.monkeypatch.setattr(reachclient, "REACH_KILL_S", 8.0)
    nap = world.nap()
    world.start("sh", "-c", f"(trap '' HUP; exec sleep {nap}) & wait")
    assert wait_for(lambda: running(nap))
    began = time.monotonic()
    world.client.shutdown()
    assert time.monotonic() - began < 4
    assert wait_for(lambda: running(nap) == [], 1)


def test_shutdown_with_nothing_run_is_at_once(world):
    began = time.monotonic()
    world.client.shutdown()
    assert time.monotonic() - began < 0.5


# ---- the guard ---------------------------------------------------------------------


class FakeGuard:
    """In the guard's place: what `ReachClient` uses of its `Popen`, on real
    pipes. `said` is one list for the test: the lines it was told, in order
    with whatever else a test puts there (`note` reads the pipe first)."""

    def __init__(self, said):
        self.said = said
        self.pid = 0
        self.returncode = None
        self._lines, write = os.pipe()
        os.set_blocking(self._lines, False)
        self.stdin = os.fdopen(write, "wb", buffering=0)
        read, self._out = os.pipe()
        self.stdout = os.fdopen(read, "rb", buffering=0)
        os.write(self._out, b"ok\n")

    def note(self, *what):
        """Read what it was told until now, then put *what* behind it."""
        try:
            while told := os.read(self._lines, 65536):
                self.said += [("told", *line.split()) for line in told.decode().splitlines()]
        except BlockingIOError:
            pass
        self.said.extend(what)

    def go(self):
        """It dies by itself."""
        self.returncode = -signal.SIGKILL
        self._close_out()

    def _close_out(self):
        if self._out is not None:
            os.close(self._out)
            self._out = None

    def deaf(self):
        """It takes no more lines, and has not died: a write fails."""
        os.close(self._lines)
        self._lines = os.open(os.devnull, os.O_RDONLY)

    def kill(self):
        self.note("killed with its pipe " + ("closed" if self.stdin.closed else "open"))
        self.returncode = self.returncode or -signal.SIGKILL

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        assert self.stdin.closed and self.stdout.closed
        if self.returncode is None:
            self.note("waited for")
        self.returncode = self.returncode or 0
        return self.returncode


@pytest.fixture
def guards(world, monkeypatch):
    """A `FakeGuard` for every guard the client starts, in order; the next
    `refuse` starts fail. What they are told is in `said`."""
    real = subprocess.Popen

    class Guards(list):
        def __init__(self):
            self.said = []
            self.refuse = 0
            self.tries = 0

    made = Guards()

    def popen(argv, **kwargs):
        if argv != [sys.executable, "-I", reachguard.__file__]:
            return real(argv, **kwargs)
        assert threading.current_thread() is world.client._thread
        made.tries += 1
        if made.refuse:
            made.refuse -= 1
            raise BlockingIOError("no process to be had")
        made.append(FakeGuard(made.said))
        return made[-1]

    monkeypatch.setattr(reachclient.subprocess, "Popen", popen)
    yield made
    world.client.shutdown()
    for guard in made:
        guard._close_out()
        os.close(guard._lines)


def held(world):
    """The guard there is, once what it is told as it starts was written:
    both are done in one hold of the lock."""
    with world.client._commands_lock:
        return world.client._guard_held


def listed(pid):
    return ("told", "+", str(pid), str(reachguard.start_time(pid)))


def unlisted(pid):
    return ("told", "-", str(pid))


def test_a_guard_starts_with_the_first_command_and_is_the_only_one(world):
    assert held(world) is None
    world.allow()
    assert held(world) is None
    world.open("true", stream=1, pty=99)
    world.open(stream=2)
    assert world.link.result(1) == (False, "disabled") and world.link.result(2) == (False, "error")
    world.settle()
    assert held(world) is None
    world.start("sleep", world.nap(), stream=3)
    guard = held(world)
    assert os.path.realpath(f"/proc/{guard.pid}/exe") == os.path.realpath(sys.executable)
    with open(f"/proc/{guard.pid}/cmdline", "rb") as f:
        assert f.read().split(b"\0")[1:-1] == [b"-I", reachguard.__file__.encode()]
    assert os.getsid(guard.pid) == guard.pid and os.readlink(f"/proc/{guard.pid}/cwd") == "/"
    world.start("sleep", world.nap(), stream=4)
    assert held(world) is guard
    world.link.close_reach()
    assert wait_for(lambda: world.link.reach_open)
    world.start("sleep", world.nap(), stream=5)
    assert held(world) is guard
    world.client.link_lost()
    world.settle()
    world.start("sleep", world.nap(), stream=6)
    assert held(world) is guard and guard.poll() is None


def test_a_local_client_never_starts_one(world, guards):
    world.build(local=True)
    world.link.reach_open = True  # (it opens none itself)
    world.client.set_session(PTY, "s", exec_=True)
    world.open("true")
    assert world.link.result() == (False, "disabled")
    world.settle()
    assert guards == [] and world.pids == []


def test_no_guard_no_command_and_the_next_one_tries_again(world):
    world.allow()
    real, tries = world.client._start_guard, []
    world.client._start_guard = lambda: bool(tries.append(1))
    world.open("true", stream=1)
    world.open("true", stream=2)
    assert world.link.result(1) == world.link.result(2) == (False, "error")
    assert len(tries) == 2 and world.pids == []
    world.client._start_guard = real
    world.open("true", stream=3)
    assert world.link.result(3) == (True, "") and world.closed(3) == ("exit", 0)


@pytest.mark.parametrize("fails", ["raises", "says nothing", "exits"])
def test_a_guard_that_does_not_start_is_none_and_nothing_is_left_of_it(world, tmp_path, fails):
    world.monkeypatch.setattr(reachclient, "GUARD_START_S", 0.2)
    script = tmp_path / "guard.py"
    script.write_text("import time; time.sleep(60)" if fails == "says nothing" else "")
    started = []
    if fails == "raises":
        world.monkeypatch.setattr(reachclient.sys, "executable", str(tmp_path / "none"))
    else:
        world.monkeypatch.setattr(reachguard, "__file__", str(script))
        real = subprocess.Popen
        world.monkeypatch.setattr(
            reachclient.subprocess, "Popen", lambda *a, **k: started.append(real(*a, **k)) or started[-1]
        )
    world.allow()
    world.open("true")
    assert world.link.result() == (False, "error") and world.pids == []
    assert len(started) == (fails != "raises")
    assert wait_for(lambda: all(guard.returncode is not None for guard in started))
    world.settle()
    assert held(world) is None and world.client._guards_to_reap == []


def test_a_command_switched_off_while_the_guard_was_starting_never_runs(world):
    world.allow()
    real = world.client._start_guard

    def slow():
        world.client.set_session(PTY, "s", exec_=False)
        return real()

    world.client._start_guard = slow
    world.open("true")
    world.settle()
    assert world.pids == [] and world.link.sent == []


def test_a_finished_command_is_off_the_list_before_the_service_hears(world, guards):
    world.allow()
    send = world.link.send_reach_event
    world.link.send_reach_event = lambda m: (guards[0].note(m["t"]) if guards else None, send(m))[1]
    pid = world.start("sh", "-c", "read line")
    entry = listed(pid)
    world.feed(b"\n")
    assert world.closed() == ("exit", 0) and gone(pid)
    assert guards.said == [entry, "reach.result", unlisted(pid), "reach.close"]


@pytest.mark.parametrize("how", ["close", "shutdown"])
def test_an_ended_command_is_off_the_list_after_its_kill_and_before_its_reap(world, guards, how):
    """The hangup kills its leader at once, and it stays listed all the same
    for the whole grace: a member may have ignored it."""
    real = os.killpg

    def killpg(pid, number):
        guards[0].note(signal.Signals(number).name)
        real(pid, number)

    world.monkeypatch.setattr(reachclient.os, "killpg", killpg)
    pid = world.start("sleep", world.nap())
    entry = listed(pid)
    popen = world.client._commands[pid].popen
    poll = popen.poll

    def reaping():
        guards[0].note("reaped")
        return poll()

    popen.poll = reaping
    if how == "close":
        world.close()
        assert wait_for(lambda: process_state(pid) == "Z")
        guards[0].note("a zombie")
        between = ["a zombie"]
    else:
        world.client.shutdown()
        between = []
    assert gone(pid)
    ends = ["waited for"] if how == "shutdown" else []
    assert guards.said == [entry, "SIGHUP", *between, "SIGKILL", unlisted(pid), "reaped", *ends]


def test_a_guard_that_dies_is_replaced_and_told_of_what_runs(world, caplog):
    caplog.set_level("INFO", logger=reachclient.log.name)
    pid = world.start("sleep", world.nap())
    guard = held(world)
    os.kill(guard.pid, signal.SIGKILL)
    assert wait_for(lambda: held(world) not in (None, guard))
    assert gone(guard.pid) and process_state(pid) not in (None, "Z")
    assert world.client._commands[pid].listed
    assert "the guard was lost: it ended" in caplog.text
    assert wait_for(lambda: "told of 1 running" in caplog.text)


def test_the_next_guard_is_told_of_each_command_that_runs_and_no_other(world, guards):
    """One inside its grace is; one that finished, or had its kill, is not,
    even before it could be reaped."""
    world.monkeypatch.setattr(reachclient, "REACH_KILL_S", 5.0)
    reap = world.client._reap_locked
    world.client._reap_locked = lambda command: False
    runs = world.start("sleep", world.nap(), stream=1)
    finished = world.start("true", stream=2)
    assert world.closed(2) == ("exit", 0)
    killed = world.start("sleep", world.nap(), stream=4)
    world.close(4)
    assert wait_for(lambda: world.client._commands[killed].hung_up_at is not None)
    world.client._kill(world.client._commands[killed])
    dying = world.start("sh", "-c", f"trap '' HUP; echo; sleep {world.nap()}; :", stream=3)
    assert wait_for(lambda: world.link.output(3))
    world.close(3)
    assert wait_for(lambda: world.client._commands[dying].hung_up_at is not None)
    guards[0].note()
    guards.said.clear()
    guards[0].go()
    assert wait_for(lambda: len(guards) == 2 and held(world) is guards[1])
    guards[1].note()
    assert guards.said == ["killed with its pipe open", listed(runs), listed(dying)]
    assert process_state(runs) not in (None, "Z")
    assert {finished, killed} < set(world.client._commands)
    world.client._reap_locked = reap
    world.client._wake()
    assert gone(finished, killed)


def test_a_guard_lost_with_nothing_running_waits_for_the_next_command(world, guards):
    world.start("true")
    assert world.closed() == ("exit", 0)
    assert wait_for(lambda: not world.client._commands)
    guards[0].go()
    assert wait_for(lambda: held(world) is None)
    world.settle()
    assert len(guards) == 1
    world.start("true", stream=2)
    assert len(guards) == 2


def test_a_guard_that_takes_no_line_is_killed_and_replaced_on_the_spot(world, guards):
    first = world.start("sleep", world.nap(), stream=1)
    guards[0].note()
    guards.said.clear()
    guards[0].deaf()
    second = world.start("sleep", world.nap(), stream=2)
    guards[1].note()
    assert guards.said == ["killed with its pipe open", listed(first), listed(second)]
    assert guards[0].stdin.closed and guards[0].stdout.closed
    world.settle()
    assert len(guards) == 2


def test_what_runs_while_no_guard_can_be_started_is_said_once(world, guards, caplog):
    """And no other command has to come for the next try: the pid is listed
    as soon as a guard can be had."""
    world.monkeypatch.setattr(reachclient, "GUARD_RETRY_S", (0.05, 0.1))
    pid = world.start("sleep", world.nap())
    guards[0].note()
    guards.said.clear()
    guards.refuse = 4
    guards[0].go()
    assert wait_for(lambda: len(guards) == 2 and held(world) is guards[1])
    world.settle()
    guards[1].note()
    assert guards.said == ["killed with its pipe open", listed(pid)]
    assert guards.tries == 6 and process_state(pid) not in (None, "Z")
    lines = [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]
    assert len(lines) == 3 and "lost: it ended" in lines[0] and "did not start" in lines[1]
    assert "1 running without a guard" in lines[2]
    time.sleep(0.25)
    assert guards.tries == 6  # one is held


def test_a_guard_is_tried_for_whatever_the_link_does(world, guards):
    """Its clock is its own: the channel's schedule starts over, and stops,
    with the link."""
    world.monkeypatch.setattr(reachclient, "GUARD_RETRY_S", (0.3,))
    world.monkeypatch.setattr(reachclient, "REACH_KILL_S", 600.0)
    pid = world.start("sleep", world.nap())
    guards.refuse = 1
    guards[0].go()
    assert wait_for(lambda: guards.tries == 2)
    world.client.link_lost()  # it is hung up, and not over: it has yet to be killed
    assert wait_for(lambda: len(guards) == 2)
    assert wait_for(lambda: world.client._commands[pid].listed)


@pytest.mark.parametrize("how", ["finished", "ended"])
def test_no_guard_is_tried_for_once_nothing_runs(world, guards, how):
    world.monkeypatch.setattr(reachclient, "GUARD_RETRY_S", (0.05, 0.1))
    pid = world.start("sh", "-c", "read line")
    guards.refuse = 10_000
    guards[0].go()
    assert wait_for(lambda: guards.tries >= 3)
    if how == "finished":
        world.feed(b"\n")
    else:
        world.close()
    assert gone(pid)
    world.settle()
    assert world.client._guard_retry_at is None
    tries = guards.tries
    time.sleep(0.35)
    assert guards.tries == tries
    guards.refuse = 0
    world.start("true", stream=2)
    assert len(guards) == 2


def test_no_guard_is_tried_for_after_the_quit_began(world, guards):
    world.monkeypatch.setattr(reachclient, "GUARD_RETRY_S", (0.05, 1.0))
    world.monkeypatch.setattr(reachclient, "REACH_KILL_S", 1.5)
    world.ignores_hangup()
    guards.refuse = 10_000
    guards[0].go()
    assert wait_for(lambda: guards.tries == 3)  # the next is due in a second
    world.client.shutdown()  # which waits out the grace
    assert guards.tries == 3


def test_a_command_the_guard_could_not_be_told_of_is_ended(world, guards, caplog):
    """No other guard to be had: the new command goes, the one that ran
    before runs on, and the next command tries again."""
    first = world.start("sleep", world.nap(), stream=1)
    guards[0].deaf()
    guards.refuse = 1
    nap = world.nap()
    world.open("sleep", nap, stream=2)
    assert world.link.result(2) == (False, "error")
    assert wait_for(lambda: running(nap) == []) and gone(world.pids[-1])
    assert "the guard was lost: BrokenPipeError" in caplog.text and "did not start" in caplog.text
    assert [row["argv"][0] for row in world.client.commands(PTY)] == ["sleep"]
    assert process_state(first) not in (None, "Z") and held(world) is None
    third = world.start("sleep", world.nap(), stream=3)
    guards.said.clear()
    guards[1].note()
    assert guards.said == [listed(first), listed(third)]


def test_the_quit_with_no_command_ever_run_starts_no_guard(world, guards):
    world.allow()
    world.client.shutdown()
    assert guards == [] and held(world) is None


def test_the_quit_leaves_no_guard_and_no_zombie_of_it(world):
    world.start("sleep", world.nap())
    guard = held(world)
    world.client.shutdown()
    assert guard.returncode == 0 and process_state(guard.pid) is None  # it was not killed


def test_a_command_asked_for_behind_the_quit_starts_no_guard(world, guards):
    world.allow()
    world.client._guard_closed = True  # (as the quit leaves it, with a reactor that is late)
    world.open("true")
    assert world.link.result() == (False, "error")
    world.client.shutdown()
    world.open("true", stream=2)
    assert guards == [] and world.pids == []


# ---- a connection ------------------------------------------------------------------

LAN = "192.168.77.0/24"
HOST = "192.168.77.5"


class Lan:
    """The network the tests lend. No offer may name the loopback, so what
    is dialled at an address of `LAN` is connected to 127.0.0.1, on a real
    socket; `dialled` has every address asked for, wherever it is."""

    def __init__(self, monkeypatch):
        lan = self
        self.dialled = []
        self.fails = None  # what the next connects answer instead of being made
        self.before_recv = lambda: None
        self.narrow = False  # the kernel holds next to nothing for the next ones

        class Dialler(socket.socket):
            def connect_ex(self, address):
                lan.dialled.append(address)
                if lan.narrow:
                    self.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
                return super().connect_ex(("127.0.0.1", address[1])) if lan.fails is None else lan.fails

            def recv(self, size):
                lan.before_recv()
                return super().recv(size)

        own = types.SimpleNamespace(**vars(socket))
        own.socket = Dialler
        monkeypatch.setattr(reachclient, "socket", own)
        self.made = []

    def listen(self, backlog=8):
        """A listening socket of the device at `HOST`."""
        server = socket.create_server(("127.0.0.1", 0), backlog=backlog)
        server.settimeout(WAIT_S)
        self.made.append(server)
        return server

    def accept(self, server):
        peer, _ = server.accept()
        peer.settimeout(WAIT_S)
        self.made.append(peer)
        return peer

    def hole(self):
        """The port of a device that answers nothing: its queue is full, and
        what else comes is dropped."""
        server = self.listen(backlog=0)
        for _ in range(3):
            filler = socket.socket()
            filler.setblocking(False)
            filler.connect_ex(server.getsockname())
            self.made.append(filler)
        return server.getsockname()[1]


@pytest.fixture
def lan(monkeypatch):
    made = Lan(monkeypatch)
    yield made
    for sock in made.made:
        sock.close()


@pytest.fixture
def net(world, lan):
    """`world`, whose client lends `PTY` the network `LAN`."""
    world.routes = [LAN]
    world.build(routes=lambda: world.routes)
    world.client.set_session(PTY, "s", net=True)
    world.settle()
    return world


def ask(world, port, host=HOST, stream=1, pty=PTY):
    event = {"t": "reach.open", "stream": stream, "pty": pty, "kind": "tcp", "host": host, "port": port}
    world.link.on_reach_event(event)


def connect(world, lan, stream=1, pty=PTY, host=HOST):
    """An open connection: the device's end of it."""
    server = lan.listen()
    ask(world, server.getsockname()[1], host=host, stream=stream, pty=pty)
    peer = lan.accept(server)
    assert world.link.result(stream) == (True, "")
    return peer


def everything(peer):
    """What *peer* gets until the connection ends."""
    got = b""
    while data := peer.recv(65536):
        got += data
    return got


def cut_off(peer):
    """Whether the connection ended for the device at the far end."""
    try:
        while peer.recv(65536):
            pass
    except ConnectionResetError:
        pass
    except TimeoutError:
        return False
    return True


def test_no_address_is_dialled_with_the_network_off(world, lan):
    world.build(routes=lambda: [LAN])
    world.allow()  # commands are on, which says nothing of the network
    ask(world, 22)
    assert world.link.result() == (False, "disabled")
    ask(world, 22, stream=2, pty=99)  # a pty nothing was said of
    assert world.link.result(2) == (False, "disabled")
    assert lan.dialled == []


@pytest.mark.parametrize(
    "host",
    ["192.168.78.5", "127.0.0.1", "0.0.0.0", "8.8.8.8", "192.168.77.5.", "192.168.077.5", " 192.168.77.5",
     "192.168.77", "3232255237", "::ffff:192.168.77.5", "router.lan", "", None, 3232255237, ["192.168.77.5"]],
)  # fmt: skip
def test_no_address_outside_the_offer_is_dialled(net, lan, host):
    ask(net, 22, host=host)
    assert net.link.result() == (False, "policy")
    assert lan.dialled == []


def test_with_no_network_to_lend_nothing_is_dialled(world, lan):
    world.client.set_session(PTY, "s", net=True)
    world.settle()
    ask(world, 22)
    assert world.link.result() == (False, "policy")

    def fails():
        raise OSError("no ip")

    world.build(routes=fails)
    world.client.set_session(PTY, "s", net=True)
    world.settle()
    ask(world, 22, stream=2)
    assert world.link.result(2) == (False, "policy")
    assert lan.dialled == []


def test_the_routes_are_read_for_each_offer_and_an_open_goes_by_the_last(net, lan):
    net.routes = ["10.0.0.0/8"]
    assert net.client.state(PTY)["routes"] == [LAN]  # what was offered stands until the next offer
    connect(net, lan)
    net.client.set_session(PTY, "s", net=True)
    net.settle()
    assert net.link.primary[-1]["routes"] == ["10.0.0.0/8"] == net.client.state(PTY)["routes"]
    ask(net, 22, stream=2)
    assert net.link.result(2) == (False, "policy")
    assert len(lan.dialled) == 1


def test_an_offer_that_no_longer_holds_an_address_ends_what_is_dialled_there(net, lan):
    peer = connect(net, lan)
    net.client.set_session(PTY, "s", net=True)
    net.settle()
    assert net.client._connections  # the same networks: it stays
    net.routes = ["10.0.0.0/8"]
    net.client.set_session(PTY, "s", net=True)
    assert cut_off(peer)
    net.settle()
    assert not net.client._connections and net.link.events("reach.close") == []


# -- the networks are followed


@pytest.mark.parametrize("by", ["an edit", "the check"])
def test_a_lent_network_is_offered_anew_when_it_moves(net, lan, monkeypatch, by):
    outside, inside = connect(net, lan), connect(net, lan, stream=2, host="192.168.77.130")
    net.allow()
    nap = net.nap()
    pid = net.start("sleep", nap, stream=3)
    sent = len(net.link.primary)
    net.routes = ["192.168.77.128/25"]
    if by == "an edit":
        net.client.routes_changed()
    else:
        monkeypatch.setattr(reachclient, "ROUTES_CHECK_S", 0.05)
        net.client._check_at = None  # (the one already set was 15 s away)
        net.settle()
    assert cut_off(outside)
    assert wait_for(lambda: len(net.link.primary) > sent)
    assert net.link.primary[sent:] == [
        {"t": "reach.offer", "pty": PTY, "net": True, "routes": ["192.168.77.128/25"], "exec": True}
    ]
    ask(net, 22, stream=4)
    assert net.link.result(4) == (False, "policy")
    net.feed(b"still", stream=2, flags=EOF)
    assert everything(inside) == b"still"
    assert process_state(pid) not in (None, "Z") and net.link.events("reach.close") == []


def test_networks_that_did_not_move_are_offered_once(net, monkeypatch):
    monkeypatch.setattr(reachclient, "ROUTES_CHECK_S", 0.02)
    reads = Reads(LAN)
    net.client._routes = reads
    net.client._check_at = None
    net.settle()
    assert wait_for(lambda: len(reads.threads) >= 4)
    assert len(net.link.primary) == 1
    assert threading.current_thread() not in reads.threads and len(set(reads.threads)) == 1


@pytest.mark.parametrize("lends", ["nothing", "commands", "the network, before"])
def test_nothing_is_read_while_no_session_has_the_network(world, monkeypatch, lends):
    monkeypatch.setattr(reachclient, "ROUTES_CHECK_S", 0.02)
    reads = Reads(LAN)
    world.build(routes=reads)
    if lends == "commands":
        world.allow()
    elif lends == "the network, before":
        world.client.set_session(PTY, "s", net=True)
        world.settle()
        world.client.set_session(PTY, "s", net=False)
    world.settle()
    reads.threads.clear()
    world.client.routes_changed()
    world.settle()
    time.sleep(0.1)
    assert reads.threads == []
    assert world.client._patience() is None


def test_nothing_is_read_after_the_link_has_gone(net, monkeypatch):
    monkeypatch.setattr(reachclient, "ROUTES_CHECK_S", 0.02)
    reads = Reads(LAN)
    net.client._routes = reads
    net.client._check_at = None
    net.settle()
    assert wait_for(lambda: reads.threads)
    net.client.link_lost()
    net.settle()
    reads.threads.clear()
    time.sleep(0.1)
    assert reads.threads == [] and net.client._patience() is None


@pytest.mark.parametrize("facts", [{"local": True}, {"family": False}])
def test_an_edit_is_nothing_to_a_client_that_lends_nothing(world, facts):
    world.build(**facts)
    world.client.routes_changed()
    assert world.client._thread is None and world.client._check_at is None


def test_a_child_is_offered_anew_as_its_parent_is(net):
    net.client.child_started(child_event())
    net.settle()
    sent = len(net.link.primary)
    net.routes = ["10.0.0.0/8"]
    net.client.routes_changed()
    net.settle()
    assert [(m["pty"], m["net"], m["routes"]) for m in net.link.primary[sent:]] == [
        (PTY, True, ["10.0.0.0/8"]), (8, True, ["10.0.0.0/8"]),
    ]  # fmt: skip


@pytest.mark.parametrize("gone", [[], ["fails"]])
def test_a_network_that_went_and_came_back(net, lan, gone):
    reads = Reads(*gone)
    net.client._routes = reads
    peer = connect(net, lan)
    net.client.routes_changed()
    assert cut_off(peer)
    net.settle()
    assert net.link.primary[-1]["net"] is True and net.link.primary[-1]["routes"] == []
    ask(net, 22, stream=2)
    assert net.link.result(2) == (False, "policy")
    reads.routes = [LAN]
    net.client.routes_changed()
    net.settle()
    assert net.link.primary[-1]["routes"] == [LAN]
    connect(net, lan, stream=3)


def look(world):
    """The reactor looks at the networks now, once, as it does when that is due."""
    with world.client._lock:
        world.client._check_at = time.monotonic()
    world.settle()


@pytest.mark.parametrize("unread", [None, ["fails"]])
def test_looks_that_cannot_read_the_networks_change_nothing_until_the_fourth(net, lan, caplog, unread):
    reads = Reads(LAN)
    net.client._routes = reads
    net.client.set_session(8, "s8", net=True)
    net.settle()
    peer, other = connect(net, lan), connect(net, lan, stream=2, pty=8)
    sent = len(net.link.primary)
    for _ in range(2):  # a read that succeeds in between starts the count over
        reads.routes = unread
        for _ in range(3):
            look(net)
        reads.routes = [LAN]
        look(net)
    reads.routes = unread
    for _ in range(3):
        look(net)
    assert len(net.link.primary) == sent and len(net.client._connections) == 2
    assert net.client.state(PTY)["routes"] == net.client.state(8)["routes"] == [LAN]
    connect(net, lan, stream=3)
    assert "none is lent" not in caplog.text
    look(net)
    assert cut_off(peer) and cut_off(other)
    assert [(m["pty"], m["net"], m["routes"]) for m in net.link.primary[sent:]] == [
        (PTY, True, []), (8, True, []),
    ]  # fmt: skip
    ask(net, 22, stream=4)
    assert net.link.result(4) == (False, "policy")
    for _ in range(3):
        look(net)
    assert len(net.link.primary) == sent + 2 and caplog.text.count("none is lent") == 1
    reads.routes = [LAN]
    look(net)
    assert [m["routes"] for m in net.link.primary[sent + 2 :]] == [[LAN], [LAN]]
    connect(net, lan, stream=5)


def test_a_look_that_finds_no_network_ends_what_is_dialled_at_once(net, lan):
    peer = connect(net, lan)
    net.routes = []
    look(net)
    assert cut_off(peer) and net.link.primary[-1]["routes"] == []
    net.routes = [LAN]
    look(net)
    assert net.link.primary[-1]["routes"] == [LAN]


@pytest.mark.parametrize("unread", [None, ["fails"]])
def test_an_offer_asked_for_that_cannot_read_the_networks_names_what_the_session_has(net, lan, unread):
    reads = Reads()
    reads.routes = unread
    net.client._routes = reads
    peer = connect(net, lan)
    net.client.child_started(child_event())
    net.settle()
    assert net.client.state(8)["routes"] == [] and net.client.state(PTY)["routes"] == [LAN]
    assert net.link.primary[-1]["routes"] == [] and net.link.primary[-1]["net"] is True
    net.client.set_session(PTY, "s", exec_=True)
    net.settle()
    assert net.client.state(PTY) == {"net": True, "exec": True, "routes": [LAN]}
    assert net.link.primary[-1]["routes"] == [LAN] and net.link.primary[-1]["exec"] is True
    net.feed(b"still", flags=EOF)
    assert everything(peer) == b"still"


@pytest.mark.parametrize("when", ["before the read", "during the read"])
def test_a_network_switched_off_and_on_again_has_none_that_was_not_read(net, lan, when):
    """What it had went with the switch: a read that fails brings none of it back."""
    peer = connect(net, lan)
    sent, asked = len(net.link.primary), []

    def off_and_on():
        net.client.set_session(PTY, "s", net=False)
        net.client.set_session(PTY, "s", net=True)

    def routes():
        asked.append(1)
        if when == "during the read" and len(asked) == 1:
            off_and_on()

    net.client._routes = routes
    if when == "before the read":
        off_and_on()
    else:
        net.client.set_session(PTY, "s", exec_=True)
    assert cut_off(peer)
    net.settle()
    net.settle()
    said = net.link.primary[sent:]
    assert said and all(offer["routes"] == [] for offer in said) and said[-1]["net"] is True
    assert net.client.state(PTY)["routes"] == []
    ask(net, 22, stream=2)
    assert net.link.result(2) == (False, "policy")


def test_an_offer_asked_for_before_an_edit_is_looked_at_names_none_it_could_not_read(net, lan):
    """The edit comes while the offer's own read is under way: the look it is
    owed runs after that offer has gone out."""
    peer = connect(net, lan)
    sent, asked = len(net.link.primary), []

    def routes():
        asked.append(net.client.state(PTY)["routes"])
        if len(asked) == 1:
            net.client.routes_changed()

    net.client._routes = routes
    net.client.set_session(PTY, "s", exec_=True)
    net.settle()
    assert cut_off(peer)
    assert asked == [[LAN], []]  # the look found it taken back already
    assert [offer["routes"] for offer in net.link.primary[sent:]] == [[]]


def test_an_offer_asked_for_is_no_look(net, lan):
    """One that cannot read the networks neither counts as one nor starts the
    count over; and past the fourth there is nothing left for it to keep."""
    peer = connect(net, lan)
    net.routes = None
    for _ in range(3):
        look(net)
    net.client.set_session(PTY, "s", exec_=True)
    net.settle()
    assert net.link.primary[-1]["routes"] == [LAN] and net.client._connections
    look(net)
    assert cut_off(peer) and net.link.primary[-1]["routes"] == []
    net.client.set_session(PTY, "s", exec_=False)
    net.settle()
    assert net.link.primary[-1] == {"t": "reach.offer", "pty": PTY, "net": True, "routes": [], "exec": False}
    assert net.client.state(PTY)["routes"] == []


def test_a_channel_that_closes_alone_leaves_a_session_the_networks_it_has(net, lan):
    peer = connect(net, lan)
    net.routes = None
    net.link.close_reach()
    assert cut_off(peer)
    assert wait_for(lambda: net.link.reach_open)
    net.client.set_session(PTY, "s", exec_=True)
    net.settle()
    assert net.link.primary[-1]["routes"] == [LAN] == net.client.state(PTY)["routes"]
    connect(net, lan, stream=2)


def test_a_failed_read_is_a_failed_one_for_whoever_asks_next(net, monkeypatch):
    """...while it is fresh, and never the list read before it."""
    monkeypatch.setattr(reachclient, "ROUTES_FRESH_S", 600.0)
    assert net.client.networks() == [LAN]
    net.routes = None
    net.client.routes_changed()
    net.settle()
    net.routes = [LAN]  # not read again yet
    net.client.child_started(child_event())
    net.settle()
    assert net.link.primary[-1]["pty"] == 8 and net.link.primary[-1]["routes"] == []


def test_an_edit_is_no_look_that_may_fail(net, lan):
    """The list may have named what it no longer does: nothing of it stands. And
    an edit made while nothing was lent is not kept for a later look."""
    peer = connect(net, lan)
    net.routes = None
    net.client.routes_changed()
    net.settle()
    assert cut_off(peer) and net.link.primary[-1]["routes"] == []
    net.client.set_session(PTY, "s", net=False)
    net.client.routes_changed()
    net.settle()
    net.routes = [LAN]
    net.client.set_session(PTY, "s", net=True)
    net.settle()
    peer = connect(net, lan, stream=2)
    net.routes = None
    look(net)
    assert net.client.state(PTY)["routes"] == [LAN] and net.client._connections


def test_an_edit_is_read_however_fresh_the_last_read_is(net, monkeypatch):
    monkeypatch.setattr(reachclient, "ROUTES_FRESH_S", 600.0)
    net.client.set_session(PTY, "s", net=True)
    net.settle()
    net.routes = ["10.0.0.0/8"]
    net.client.set_session(PTY, "s", net=True)
    net.settle()
    assert net.client.state(PTY)["routes"] == [LAN]
    net.client.routes_changed()
    net.settle()
    assert net.client.state(PTY)["routes"] == ["10.0.0.0/8"]


def test_an_edit_during_a_read_is_read_too(net, monkeypatch):
    monkeypatch.setattr(reachclient, "ROUTES_FRESH_S", 600.0)
    gave = iter([[LAN], ["10.0.0.0/8"]])

    def routes():
        found = next(gave)
        if found == [LAN]:
            net.client.routes_changed()  # the list was written behind this read's back
        return found

    net.client._routes = routes
    net.client.routes_changed()
    net.settle()
    assert net.link.primary[-1]["routes"] == ["10.0.0.0/8"] == net.client.state(PTY)["routes"]


@pytest.mark.parametrize("where", ["the read", "the open"])
@pytest.mark.parametrize("off", ["exec_", "net"])
def test_the_checks_offer_never_says_a_switch_that_went_off(net, where, off):
    """The person's word comes on another thread while the check reads, or
    waits for the channel: from then on no offer says it is on."""
    net.allow()
    after = []

    def switch_off():
        after.append(len(net.link.primary))
        switch = threading.Thread(target=net.client.set_session, args=(PTY, "s"), kwargs={off: False})
        switch.start()
        switch.join(WAIT_S)

    def routes():
        if where == "the read" and not after:
            switch_off()
        return ["10.0.0.0/8"]

    real_open = net.link.open_reach

    def open_reach():
        if where == "the open" and not after:
            switch_off()
        return real_open()

    net.client._routes = routes
    net.link.open_reach = open_reach
    net.client.routes_changed()
    net.settle()
    net.settle()
    said = net.link.primary[after[0] :]
    assert said and all(offer["exec" if off == "exec_" else "net"] is False for offer in said), said


def test_an_offer_names_only_what_one_may(world, lan):
    many = [f"10.{n}.0.0/16" for n in range(protocol.REACH_ROUTES_MAX + 8)]
    world.build(routes=lambda: ["127.0.0.0/8", "0.0.0.0/0", "x", None, "10.0.0.1/8", *many])
    world.client.set_session(PTY, "s", net=True)
    world.settle()  # (`FakeLink.send_event` holds each to `protocol.validate`)
    assert world.link.primary[-1]["routes"] == many[: protocol.REACH_ROUTES_MAX]
    ask(world, 22, host="127.0.0.1")
    assert world.link.result() == (False, "policy") and lan.dialled == []


def test_the_routes_are_read_off_the_callers_thread(world):
    threads = []
    world.build(routes=lambda: threads.append(threading.current_thread()) or [LAN])
    world.client.set_session(PTY, "s", exec_=True)
    world.settle()
    assert threads == []  # an offer without the network asks for none
    world.client.set_session(PTY, "s", net=True)
    world.settle()
    assert len(threads) == 1 and threads[0] is not threading.current_thread()


class Reads:
    """The `routes` callable of a client: what it gives, and who asked."""

    def __init__(self, *routes):
        self.routes = list(routes)
        self.threads = []

    def __call__(self):
        self.threads.append(threading.current_thread())
        if self.routes == ["fails"]:
            raise OSError("no ip")
        return self.routes


def test_a_parent_and_its_children_cost_one_read(world, monkeypatch):
    monkeypatch.setattr(reachclient, "ROUTES_FRESH_S", 600.0)
    reads = Reads(LAN)
    world.build(routes=reads)
    world.client.set_session(PTY, "s", net=True)
    for pty in (8, 9, 10):
        world.client.child_started(child_event(pty=pty))
    world.client.set_session(PTY, "s", exec_=True)  # a Commands tick right behind a Network one
    world.settle()
    assert len(reads.threads) == 1 and len(world.link.primary) == 5
    assert all(offer["routes"] == [LAN] for offer in world.link.primary)


def test_a_read_that_failed_stands_for_as_long_as_one_that_did_not(world, monkeypatch):
    monkeypatch.setattr(reachclient, "ROUTES_FRESH_S", 600.0)
    reads = Reads()
    reads.routes = None
    world.build(routes=reads)
    world.client.set_session(PTY, "s", net=True)
    for pty in (8, 9, 10):
        world.client.child_started(child_event(pty=pty))
    world.settle()
    assert len(reads.threads) == 1 and [m["routes"] for m in world.link.primary] == [[]] * 4


def test_the_networks_are_read_again_after_a_moment_and_after_the_link(world, monkeypatch):
    monkeypatch.setattr(reachclient, "ROUTES_FRESH_S", 0.2)
    reads = Reads(LAN)
    world.build(routes=reads)
    world.client.set_session(PTY, "s", net=True)
    world.settle()
    time.sleep(0.25)
    world.client.set_session(PTY, "s", net=True)
    world.settle()
    assert len(reads.threads) == 2
    monkeypatch.setattr(reachclient, "ROUTES_FRESH_S", 600.0)
    world.client.set_session(PTY, "s", net=True)
    world.settle()
    assert len(reads.threads) == 2
    world.client.link_lost()
    world.client.set_session(PTY, "s", net=True)
    world.settle()
    assert len(reads.threads) == 3


def test_a_read_the_link_went_under_is_not_the_next_ones_answer(world, monkeypatch):
    monkeypatch.setattr(reachclient, "ROUTES_FRESH_S", 600.0)
    asked = []

    def routes():
        asked.append(1)
        if len(asked) == 1:
            world.client.link_lost()
        return [LAN]

    world.build(routes=routes)
    world.client.set_session(PTY, "s", net=True)
    world.settle()
    assert world.link.primary == []  # its record had gone
    world.client.set_session(PTY, "s", net=True)
    world.settle()
    assert len(asked) == 2 and world.link.primary[-1]["routes"] == [LAN]


def test_a_move_of_what_an_offer_names_is_told(net):
    heard = []
    net.client.on_change(lambda pty: heard.append((pty, net.client.state(PTY)["routes"])))
    net.client.set_session(PTY, "s", net=True)
    net.settle()
    assert heard == []  # the same as before
    net.routes = ["10.0.0.0/8"]
    net.client.set_session(PTY, "s", net=True)
    net.settle()
    assert heard == [(PTY, ["10.0.0.0/8"])]  # and the record had them by then


def test_the_networks_can_be_read_with_nothing_lent(world):
    reads = Reads(LAN)
    world.build(routes=reads)
    heard = []
    world.client.on_change(heard.append)
    assert world.client.networks() is None
    world.client.read_networks()
    world.settle()
    assert world.client.networks() == [LAN] and heard == [None]
    world.client.read_networks()
    world.settle()
    assert heard == [None] and len(reads.threads) == 2  # read, and nothing moved
    for reads.routes in (["fails"], None):  # what was read last stands, and nobody hears
        world.client.read_networks()
        world.settle()
    assert world.client.networks() == [LAN] and heard == [None] and len(reads.threads) == 4
    reads.routes = []
    world.client.read_networks()
    world.settle()
    assert world.client.networks() == [] and heard == [None, None]
    assert threading.current_thread() not in reads.threads
    assert world.link.primary == [] and world.link.opens == []


@pytest.mark.parametrize("facts", [{"local": True}, {"family": False}])
def test_no_networks_are_read_for_a_client_that_lends_nothing(world, facts):
    reads = Reads(LAN)
    world.build(routes=reads, **facts)
    world.client.read_networks()
    world.settle()
    assert reads.threads == [] and world.client.networks() is None


def test_bytes_go_both_ways_and_each_side_ends_its_own(net, lan):
    peer = connect(net, lan)
    assert lan.dialled == [(HOST, peer.getsockname()[1])]
    net.feed(b"hello")
    net.feed(b" there", flags=EOF)
    assert everything(peer) == b"hello there"  # to its end: the half-close reached the device
    peer.sendall(b"and back")  # which can go on talking
    assert wait_for(lambda: net.link.output() == b"and back")
    assert not net.link.output(flags=EOF) and len(net.link.frames()) == 1
    peer.shutdown(socket.SHUT_WR)
    assert wait_for(lambda: net.link.frames()[-1][2:] == (EOF, 8, b""))
    net.settle()
    assert net.link.events("reach.close") == []  # the service's to send, once it has passed both on
    net.close(reason="eof")
    net.settle()
    assert not net.client._connections and not net.client._streams


def test_a_device_that_ends_first_can_still_be_written_to(net, lan):
    peer = connect(net, lan)
    peer.shutdown(socket.SHUT_WR)
    assert wait_for(lambda: net.link.frames() and net.link.frames()[-1][2] == EOF)
    net.feed(b"late", flags=EOF)
    assert everything(peer) == b"late"


def test_a_connection_that_waits_on_the_service_does_not_spin(net, lan):
    """Both ends have ended, so the socket reads ready for ever."""
    peer = connect(net, lan)
    peer.shutdown(socket.SHUT_WR)
    net.feed(b"", flags=EOF)
    assert everything(peer) == b""
    peer.close()
    assert wait_for(lambda: net.link.frames())
    net.settle()
    turns = []
    turn = net.client._turn
    net.client._turn = lambda fd: turns.append(1) or turn(fd)
    net.settle()
    time.sleep(0.1)
    assert len(turns) < 5


def test_a_connections_bytes_stay_under_the_window(net, lan):
    peer = connect(net, lan)
    data = os.urandom(WINDOW * 2 + 777)
    sender = threading.Thread(target=peer.sendall, args=(data,), daemon=True)
    sender.start()
    assert wait_for(lambda: len(net.link.output()) == WINDOW)
    net.settle()
    assert len(net.link.output()) == WINDOW  # and not a byte more without credit
    while len(net.link.output()) < len(data):
        had = len(net.link.output())
        net.credit(WINDOW // 4)
        want = min(had + WINDOW // 4, len(data))
        assert wait_for(lambda want=want: len(net.link.output()) >= want)
    sender.join(WAIT_S)
    frames = net.link.frames()
    assert net.link.output() == data
    assert [f[3] for f in frames] == list(itertools.accumulate((len(f[4]) for f in frames), initial=0))[:-1]


def slow(net, lan):
    """A connection whose device reads nothing, with a window's bytes given
    to it and some of them held: (its end, the bytes)."""
    server = lan.listen()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    lan.narrow = True
    ask(net, server.getsockname()[1])
    peer = lan.accept(server)
    lan.narrow = False
    assert net.link.result() == (True, "")
    given = []

    def held():
        stream = net.client._streams.get(1)
        return stream.held_bytes if stream is not None else 0

    while held() < FRAME * 2:
        net.settle()
        credited = sum(m["bytes"] for m in net.link.events("reach.credit"))
        if len(given) * FRAME - credited + FRAME <= WINDOW - FRAME:  # (room left for a test's own)
            given.append(os.urandom(FRAME))
            net.feed(given[-1])
    return peer, b"".join(given)


def test_what_a_device_does_not_read_is_not_credited(net, lan):
    peer, data = slow(net, lan)
    credited = sum(m["bytes"] for m in net.link.events("reach.credit"))
    assert credited <= len(data) - FRAME * 2
    net.feed(b"", flags=EOF)
    assert everything(peer) == data
    owed = len(data) - WINDOW // 4  # what is less than a quarter is not said
    assert wait_for(lambda: sum(m["bytes"] for m in net.link.events("reach.credit")) > owed)


def test_a_frame_over_the_window_ends_the_connection(net, lan):
    peer, _data = slow(net, lan)
    for _ in range(4):  # a window more, with most of the last still held
        net.feed(bytes(FRAME))
    assert net.closed() == ("window", None)
    assert cut_off(peer)


# -- the dial


def test_a_port_nobody_listens_on_is_refused(net, lan):
    server = lan.listen()
    port = server.getsockname()[1]
    server.close()
    ask(net, port)
    assert net.link.result() == (False, "refused")
    net.settle()
    assert not net.client._connections and net.link.events("reach.close") == []


def test_a_device_that_does_not_answer_is_given_up(net, lan, monkeypatch):
    assert reachclient.DIAL_S < protocol.REACH_DIAL_S  # the service hears it from here
    monkeypatch.setattr(reachclient, "DIAL_S", 0.2)
    began = time.monotonic()
    ask(net, lan.hole())
    assert net.link.result() == (False, "timeout")
    assert time.monotonic() - began >= 0.2
    net.settle()
    assert not net.client._connections and not net.client._streams


@pytest.mark.parametrize(
    "number,reason",
    [("ECONNREFUSED", "refused"), ("EHOSTUNREACH", "unreachable"), ("ENETUNREACH", "unreachable"),
     ("EACCES", "error")],
)  # fmt: skip
def test_a_dial_that_fails_at_once_says_how(net, lan, number, reason):
    lan.fails = getattr(errno, number)
    ask(net, 22)
    assert net.link.result() == (False, reason)
    net.settle()
    assert not net.client._connections


def test_a_port_that_is_none_is_an_error_and_the_next_dial_works(net, lan):
    ask(net, 70_000)
    assert net.link.result() == (False, "error")
    connect(net, lan, stream=2)


def test_frames_before_the_connection_is_open_are_dropped(net, lan):
    ask(net, lan.hole())
    net.feed(b"early")
    net.settle()
    assert net.client._streams[1].held_bytes == 0


# -- this device's own address, on a network it lends


@pytest.fixture
def own():
    """An address of this machine that is no loopback, as an offer names it."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("198.51.100.1", 9))  # (sends nothing)
        except OSError:
            pytest.skip("this machine has no route to have an address on")
        address = probe.getsockname()[0]
    if address.startswith("127."):
        pytest.skip("this machine has no address but the loopback's")
    return address


def test_this_devices_own_address_is_dialled_like_any_other(world, own):
    """Real sockets, nothing mapped: what listens on every address of this
    device is reached at the one on the network lent, and not at the loopback."""
    world.build(routes=lambda: [f"{own}/32"])
    world.client.set_session(PTY, "s", net=True)
    world.settle()
    with socket.create_server(("0.0.0.0", 0)) as server:
        server.settimeout(WAIT_S)
        port = server.getsockname()[1]
        ask(world, port, host=own)
        peer, _ = server.accept()
        with peer:
            peer.settimeout(WAIT_S)
            assert world.link.result() == (True, "")
            world.feed(b"to it", flags=EOF)
            assert everything(peer) == b"to it"
            peer.sendall(b"and back")
        assert wait_for(lambda: world.link.output() + world.link.output(flags=EOF) == b"and back")
        server.settimeout(0.1)
        for stream, host in ((2, "127.0.0.1"), (3, "127.0.1.1"), (4, "0.0.0.0")):
            ask(world, port, host=host, stream=stream)
            assert world.link.result(stream) == (False, "policy")
        with pytest.raises(TimeoutError):
            server.accept()


def test_the_network_switched_off_as_an_address_is_dialled_dials_nothing(net, lan):
    """The switch goes off between the check and the dial, on another
    thread: the call has returned, so nothing may leave this device."""
    may, port = net.client._may_dial, lan.listen().getsockname()[1]
    asked = []

    def off_right_after(*args):
        found = may(*args)
        asked.append(found)
        if len(asked) == 2:  # the last word before the dial
            thread = threading.Thread(target=net.client.set_session, args=(PTY, "s"), kwargs={"net": False})
            thread.start()
            thread.join(WAIT_S)
        return found

    net.client._may_dial = off_right_after
    ask(net, port)
    net.settle()
    assert asked == [HOST, HOST] and lan.dialled == []
    assert not net.client._connections and not net.client._streams
    assert net.link.events("reach.result") == []  # the offer that switched it off says it


# -- its ends


def end_net(world, how):
    if how == "off":
        world.client.set_session(PTY, "s", net=False)
    else:
        end_by(world, how)


NET_ENDS = ["close", "off", "forget", "channel", "link_lost", "shutdown"]


def finish(world, how):
    if how == "shutdown":
        world.client.shutdown()
    else:
        end_net(world, how)


@pytest.mark.parametrize("how", NET_ENDS)
def test_every_end_of_what_is_lent_ends_its_connections(net, lan, how):
    peer = connect(net, lan)
    if how in ("close", "shutdown"):
        finish(net, how)
        assert cut_off(peer)
    else:
        # The reactor is held up: the device hears of it all the same,
        # before anything else runs here.
        busy, held = threading.Event(), threading.Event()
        net.client._queue(lambda: (busy.set(), held.wait(WAIT_S)))
        assert busy.wait(WAIT_S)
        finish(net, how)
        assert cut_off(peer)
        assert len(net.client._connections) == 1  # the reactor alone closes it
        held.set()
    assert wait_for(lambda: not net.client._connections and not net.client._streams)
    assert net.link.events("reach.close") == []
    assert net.link.frames() == []  # nor is it told as the device's own end


@pytest.mark.parametrize("how", NET_ENDS)
def test_every_end_gives_up_a_dial_under_way(net, lan, how):
    ask(net, lan.hole())
    net.settle()
    (connection,) = net.client._connections
    finish(net, how)
    assert wait_for(lambda: connection.closed and not net.client._connections and not net.client._streams)
    assert net.link.events("reach.result") == []


def test_a_cut_between_the_look_and_the_read_is_not_told_as_the_devices_end(net, lan):
    peer = connect(net, lan)

    def off():
        lan.before_recv = lambda: None
        thread = threading.Thread(target=net.client.set_session, args=(PTY, "s"), kwargs={"net": False})
        thread.start()
        thread.join(WAIT_S)

    lan.before_recv = off
    peer.sendall(b"too late")
    assert wait_for(lambda: not net.client._connections)
    net.settle()
    assert net.link.frames() == [] and net.link.events("reach.close") == []


def test_commands_and_the_network_end_apart(net, lan):
    net.allow()
    peer = connect(net, lan)
    pid = net.start("sleep", net.nap(), stream=2)
    net.client.set_session(PTY, "s", exec_=False)
    assert gone(pid)
    net.feed(b"still here", flags=EOF)
    assert everything(peer) == b"still here"
    net.allow()
    pid = net.start("sleep", net.nap(), stream=3)
    net.client.set_session(PTY, "s", net=False)
    assert cut_off(peer)
    assert process_state(pid) is not None


def test_a_network_off_leaves_another_sessions_connection(net, lan):
    net.client.set_session(8, "s8", net=True)
    net.settle()
    peer, other = connect(net, lan), connect(net, lan, stream=2, pty=8)
    net.client.set_session(PTY, "s", net=False)
    assert cut_off(peer)
    net.feed(b"on", stream=2, flags=EOF)
    assert everything(other) == b"on"


def test_a_connection_the_device_resets_is_said_to_be_reset(net, lan):
    peer = connect(net, lan)
    peer.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    peer.close()
    assert net.closed() == ("reset", None)
    net.settle()
    assert not net.client._connections


def test_a_failed_send_ends_the_connection(net, lan):
    peer = connect(net, lan)
    net.link.reach_open = False
    peer.sendall(b"nobody hears this")
    assert cut_off(peer)
    assert wait_for(lambda: not net.client._connections)


# -- the service's clean end with bytes still held (R8)


def test_a_clean_end_writes_what_is_held_and_then_closes(net, lan):
    peer, data = slow(net, lan)
    peer.shutdown(socket.SHUT_WR)
    assert wait_for(lambda: net.link.frames())
    net.feed(b"the last", flags=EOF)
    credits = len(net.link.events("reach.credit"))
    net.close(reason="eof")
    net.settle()
    assert 1 not in net.client._streams and len(net.client._flushing) == 1
    assert everything(peer) == data + b"the last"
    assert wait_for(lambda: not net.client._connections and not net.client._flushing)
    assert len(net.link.events("reach.credit")) == credits  # the number is the service's again
    assert net.link.events("reach.close") == []


def test_any_other_end_drops_what_is_held(net, lan):
    peer, data = slow(net, lan)
    net.close(reason="reset")
    net.settle()
    assert not net.client._connections and not net.client._flushing
    try:
        got = everything(peer)
    except ConnectionResetError:
        got = b""
    assert len(got) <= len(data) - FRAME * 2


def test_a_flush_nobody_reads_is_given_up(net, lan, monkeypatch):
    monkeypatch.setattr(reachclient, "FLUSH_S", 0.2)
    peer, data = slow(net, lan)
    began = time.monotonic()
    net.close(reason="eof")
    assert wait_for(lambda: not net.client._connections)
    assert time.monotonic() - began >= 0.2
    assert not net.client._flushing and net.link.events("reach.close") == []


def test_a_flush_is_given_its_time_again_whenever_some_is_taken(net, lan):
    peer, _data = slow(net, lan)
    net.close(reason="eof")
    net.settle()
    (stream,) = net.client._flushing
    held, due = stream.held_bytes, stream.due
    assert held and time.monotonic() < due <= time.monotonic() + reachclient.FLUSH_S
    while stream.held_bytes == held:
        assert peer.recv(4096)
    assert wait_for(lambda: stream.due > due)


@pytest.mark.parametrize("how", ["off", "forget", "channel", "link_lost", "shutdown"])
def test_an_end_cuts_a_flush_short(net, lan, how):
    """Nothing is lent any more, so nothing more is written, whatever the
    service's end was; and the socket is closed once, by the reactor."""
    peer, data = slow(net, lan)
    net.close(reason="eof")
    net.settle()
    assert len(net.client._flushing) == 1
    finish(net, how)
    assert wait_for(lambda: not net.client._connections and not net.client._flushing)
    try:
        got = everything(peer)
    except ConnectionResetError:
        got = b""
    assert len(got) < len(data)
    assert net.link.events("reach.close") == []


def test_a_number_used_again_during_a_flush_is_another_connection(net, lan):
    first, data = slow(net, lan)
    net.close(reason="eof")
    net.settle()
    net.link.sent.clear()
    second = connect(net, lan)  # stream 1 again
    net.feed(b"mine", flags=EOF)
    assert everything(second) == b"mine"
    assert everything(first) == data


def test_connections_leave_no_descriptor_behind(net, lan):
    net.settle()
    server = lan.listen()
    before = open_fds()
    for stream in range(1, 6):
        ask(net, server.getsockname()[1], stream=stream)
        peer, _ = server.accept()
        assert net.link.result(stream) == (True, "")
        net.close(stream=stream, reason="eof" if stream % 2 else "reset")
        peer.close()
    assert wait_for(lambda: not net.client._connections)
    net.settle()
    assert opened_since(before) == {}


def test_the_log_names_the_address_and_never_what_was_said(net, lan, caplog):
    with caplog.at_level("DEBUG", logger="collins.reachclient"):
        peer = connect(net, lan)
        net.feed(b"a-secret", flags=EOF)
        assert everything(peer) == b"a-secret"
        net.close(reason="eof")
        net.settle()
    assert HOST in caplog.text and "a-secret" not in caplog.text


# ---- the real link and a real service ----------------------------------------------


class Live:
    """A service, a link to it and an agent pty of its own that this window
    is attached to. The `claude` it finds is a stand-in, and its shell is
    `cat` (`LiveService`), so nothing of the CLI's runs."""

    def __init__(self, tmp_path):
        self.service = LiveService(tmp_path, app_id="com.example.Reach")
        programs = tmp_path / "bin"
        programs.mkdir()
        (programs / "claude").write_text("#!/bin/sh\nexec cat\n")
        (programs / "claude").chmod(0o755)
        self.service.env["PATH"] = f"{programs}:{self.service.env['PATH']}"
        # Commands allowed whatever kernel the suite runs on: said in the
        # service's own process, where the e2e checks' stubs are loaded.
        stub = tmp_path / "pins.py"
        stub.write_text("from collins.service import reachserver\nreachserver.pins_callers = lambda: True\n")
        self.service.env["COLLINS_E2E_STUBS"] = str(stub)
        self.service.start()
        self.lost = []
        self.link = SocketLink(
            self.service.socket, app_id=self.service.app_id, device="laptop", on_lost=self.lost.append
        )
        self.reach = ReachClient(self.link, is_local=lambda: False, has_family=lambda _cap: True)
        self.link.connect()
        self.events = []
        self.pty_client = self.link.pty_client(lambda *a: None, self.events.append)
        spawn = {"t": "spawn", "kind": "agent", "cwd": str(tmp_path), "cols": 80, "rows": 24}
        self.pty = self.pty_client.request(spawn)["pty"]
        self.pty_client.request({"t": "attach", "pty": self.pty, "cols": 80, "rows": 24})

    def pump(self, condition, seconds=WAIT_S):
        def turn():
            while GLib.MainContext.default().iteration(False):
                pass
            return condition()

        return wait_for(turn, seconds)

    def core(self, name, *args):
        ask = {"t": "debug.sandbox", "target": "core", "name": name, "args": list(args)}
        return self.link.call(ask)["value"]

    def said(self):
        """The last `reach` event of the pty."""
        said = [e for e in self.events if e["t"] == "reach"]
        return said[-1] if said else {}

    def allow(self):
        self.reach.set_session(self.pty, "s", exec_=True)
        assert self.pump(lambda: self.said().get("exec") is True), self.events

    def run(self, *argv):
        return Run(self, self.core("debug_reach_open_exec", self.pty, list(argv)))

    def stop(self):
        self.reach.shutdown()
        self.link.shutdown()
        self.service.stop()
        shutil.rmtree(self.service.runtime, ignore_errors=True)


class Run:
    """The session's end of one command (`service.reach.BufferEnd`)."""

    def __init__(self, live, handle):
        self.live, self.handle = live, handle
        self.out, self.err, self.last = b"", b"", {}

    def read(self):
        self.last = self.live.core("debug_reach_read", self.handle)
        self.out += bytes.fromhex(self.last["out"])
        self.err += bytes.fromhex(self.last["err"])
        return self.last

    def until(self, condition):
        assert self.live.pump(lambda: condition(self.read())), self.last


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setattr(reachclient, "REACH_KILL_S", 0.3)
    made = Live(tmp_path)
    yield made
    made.stop()


def test_a_real_service_runs_a_command_here_once_it_is_allowed(live):
    refused = live.run("echo", "no")  # nothing was offered
    assert refused.read()["state"] == "refused"
    live.allow()
    assert live.said()["device"] == "laptop"
    run = live.run("sh", "-c", "cat; echo err >&2; exit 3")
    run.until(lambda end: end["state"] == "open")
    assert live.core("debug_reach_write", run.handle, b"hello".hex())
    assert live.core("debug_reach_eof", run.handle)
    run.until(lambda end: end["state"] == "closed")
    assert (run.last["reason"], run.last["code"]) == ("exit", 3)
    assert (run.out, run.err) == (b"hello", b"err\n")
    assert [row["code"] for row in live.reach.commands(live.pty)] == [3]


def test_more_than_a_window_both_ways_through_a_real_service(live):
    live.allow()
    run = live.run("cat")
    run.until(lambda end: end["state"] == "open")
    data = os.urandom(16384) * 40  # two windows and a half
    for at in range(0, len(data), 16384):
        run.until(lambda end: not end["paused"])
        assert live.core("debug_reach_write", run.handle, data[at : at + 16384].hex())
    assert live.core("debug_reach_eof", run.handle)
    run.until(lambda end: end["state"] == "closed")
    assert (run.last["reason"], run.last["code"]) == ("exit", 0)
    assert run.out == data


@pytest.mark.parametrize("how", ["session", "off", "service"])
def test_a_real_command_ends_with_its_stream_its_switch_or_its_service(live, how):
    nap = str(next(_naps))
    live.allow()
    run = live.run("sleep", nap)
    run.until(lambda end: end["state"] == "open")
    assert running(nap)
    if how == "session":
        assert live.core("debug_reach_close", run.handle)
    elif how == "off":
        live.reach.set_session(live.pty, "s", exec_=False)
        run.until(lambda end: end["state"] == "closed")
        assert live.pump(lambda: live.said()["exec"] is False)
    else:
        live.service.stop()  # and the main loop never runs
    assert wait_for(lambda: running(nap) == [])
    assert live.reach.state(live.pty)["exec"] is (how == "session")


@pytest.mark.parametrize("how", ["device", "off", "service"])
def test_a_real_service_reaches_a_device_of_this_network(live, lan, how):
    """The whole road of a connection, until the session's end of it: the
    offer, the relay, the dial, the bytes past a window, and its ends."""
    live.reach._routes = lambda: [LAN]
    live.reach.set_session(live.pty, "s", net=True)
    assert live.pump(lambda: live.said().get("net") is True), live.events
    assert live.said()["routes"] == [LAN]
    server = lan.listen()
    port = server.getsockname()[1]
    refused = Run(live, live.core("debug_reach_open_tcp", live.pty, "192.168.78.5", port))
    assert refused.read()["state"] == "refused" and lan.dialled == []
    run = Run(live, live.core("debug_reach_open_tcp", live.pty, HOST, port))
    peer = lan.accept(server)
    run.until(lambda end: end["state"] == "open")
    if how != "device":
        if how == "off":
            live.reach.set_session(live.pty, "s", net=False)
        else:
            live.service.stop()  # and the main loop never runs
        assert cut_off(peer)
        assert wait_for(lambda: not live.reach._connections)
        return
    data = os.urandom(FRAME) * (WINDOW * 2 // FRAME)
    for end in range(FRAME, len(data) + 1, FRAME):  # (a debug reply holds no whole window)
        peer.sendall(data[end - FRAME : end])
        run.until(lambda _end, end=end: len(run.out) == end)
    peer.shutdown(socket.SHUT_WR)
    assert live.core("debug_reach_write", run.handle, b"hello".hex())
    assert live.core("debug_reach_eof", run.handle)
    run.until(lambda end: end["state"] == "closed")
    assert run.last["reason"] == "eof" and run.out == data
    assert everything(peer) == b"hello"
    assert wait_for(lambda: not live.reach._connections)
