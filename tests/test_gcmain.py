# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The window's collector runs on its main thread (collins/gcmain.py)."""

import gc
import threading

import pytest
from gi.repository import GObject

from collins import gcmain


@pytest.fixture(autouse=True)
def _the_interpreters_collector_back():
    was = gc.isenabled()
    yield
    gcmain.uninstall()
    (gc.enable if was else gc.disable)()


class Page(GObject.Object):
    """A widget's shape: it holds an object whose handler is its own method."""

    def __init__(self, freed: list) -> None:
        super().__init__()
        self.gesture = GObject.Object()
        self.gesture.connect("notify", self._on_notify)
        self.gesture.weak_ref(lambda: freed.append(threading.current_thread()))

    def _on_notify(self, *_args) -> None:
        pass


def churn() -> None:
    """Enough cyclic garbage for the interpreter to collect many times over."""
    for _ in range(50 * (gc.get_threshold()[0] or 700)):
        loop = []
        loop.append(loop)


def run_on_a_worker(work) -> None:
    thread = threading.Thread(target=work, name="worker")
    thread.start()
    thread.join()


@pytest.fixture
def collections():
    """The thread of every collection that starts, in order."""
    seen: list = []

    def note(phase, _info) -> None:
        if phase == "start":
            seen.append(threading.current_thread())

    gc.callbacks.append(note)
    yield seen
    gc.callbacks.remove(note)


def test_a_worker_thread_collects_and_finalizes_nothing_once_installed(collections):
    freed: list = []
    gc.collect()
    gcmain.install()
    del collections[:]
    for _ in range(20):
        Page(freed)
    run_on_a_worker(churn)
    # The interpreter's own schedule collects on the worker, dozens of times.
    assert collections == [] and freed == []
    now = [0.0]
    collector = gcmain.MainCollector(clock=lambda: now[0])
    collector.rounds, now[0] = gcmain.FULL_EVERY - 1, gcmain.FULL_MIN_S
    assert collector.tick() == 2  # a full one is due, and frees them whatever their age
    assert collections == [threading.main_thread()]
    assert len(freed) == 20 and set(freed) == {threading.main_thread()}


def test_the_interpreters_own_schedule_collects_on_the_worker(collections):
    """What install is for."""
    gc.enable()
    run_on_a_worker(churn)
    assert collections and {thread.name for thread in collections} == {"worker"}


def test_install_is_idempotent_and_uninstall_hands_it_back():
    gc.enable()
    gcmain.install()
    source = gcmain._source
    gcmain.install()
    assert source and gcmain._source == source and not gc.isenabled()
    gcmain.uninstall()
    assert gcmain._source == 0 and gc.isenabled()
    gcmain.uninstall()


def collector(monkeypatch, counts: list, now: list):
    ran: list = []
    monkeypatch.setattr(gc, "get_count", lambda: (counts[0], 0, 0))
    monkeypatch.setattr(gc, "collect", lambda generation=2: ran.append(generation))
    monkeypatch.setattr(gc, "isenabled", lambda: False)
    made = gcmain.MainCollector(clock=lambda: now[0])
    made.young = 100
    return made, ran


def test_nothing_is_collected_below_the_young_threshold(monkeypatch):
    made, ran = collector(monkeypatch, counts := [99], [0.0])
    assert made.tick() is None and ran == []
    counts[0] = 100
    assert made.tick() == 0 and ran == [0]


def test_the_older_generations_come_up_by_rounds(monkeypatch):
    made, ran = collector(monkeypatch, [100], now := [0.0])
    for _ in range(9):
        made.tick()
    assert ran == [0] * 9
    assert made.tick() == 1  # the tenth round
    now[0] = 60.0
    for _ in range(89):
        made.tick()
    assert made.tick() == 2 and ran.count(2) == 1 and ran.count(1) == 9


def test_a_busy_second_is_one_collection_of_the_oldest_due(monkeypatch):
    made, ran = collector(monkeypatch, counts := [100 * 250], now := [0.0])
    now[0] = 60.0
    assert made.tick() == 2 and ran == [2] and made.rounds == 250
    assert made.tick() == 1  # 500: a full one is due again, and too soon
    now[0] = 69.0
    assert made.tick() == 1
    counts[0] = 0
    assert made.tick() is None
    now[0] = 70.0
    assert made.tick() == 2  # the one that was held, with nothing allocated since
    assert made.tick() is None


def test_a_collector_turned_on_again_is_turned_off(monkeypatch):
    gc.enable()
    gcmain.MainCollector().tick()
    assert not gc.isenabled()
