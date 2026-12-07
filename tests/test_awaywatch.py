"""The window's away watch (awaywatch.py): the verdict and when it is sent."""

from __future__ import annotations

import pytest

from collins import awaywatch


@pytest.mark.parametrize(
    ("idle", "minutes", "away"),
    [
        (None, 2, False),  # no idle clock: never away
        (119.9, 2, False),
        (120, 2, True),
        (10_000, 0, False),  # 0 is off
    ],
)
def test_the_verdict(idle, minutes, away):
    assert awaywatch.is_away(idle, minutes) is away


@pytest.mark.parametrize(("value", "minutes"), [(2, 2), (2.7, 2), (-3, 0), ("5", 0), (None, 0), (True, 0)])
def test_the_setting_reads_as_whole_minutes(value, minutes):
    assert awaywatch.minutes(value) == minutes


def test_the_override_stands_in_for_the_compositor(monkeypatch):
    monkeypatch.delenv(awaywatch.ENV, raising=False)
    assert awaywatch.idle_override() == (False, None)
    monkeypatch.setenv(awaywatch.ENV, "none")
    assert awaywatch.idle_override() == (True, None)
    monkeypatch.setenv(awaywatch.ENV, "300")
    assert awaywatch.idle_override() == (True, 300.0)


def test_the_verdict_is_sent_when_it_moves_and_again_after_a_reset(monkeypatch):
    sent = []
    minutes = [2]
    up = [True]
    watch = awaywatch.AwayWatch(sent.append, lambda: minutes[0], connected=lambda: up[0])
    monkeypatch.setenv(awaywatch.ENV, "30")
    watch._tick()
    watch._tick()
    assert sent == [{"t": "away", "away": False}]
    monkeypatch.setenv(awaywatch.ENV, "600")
    watch._tick()
    assert sent[-1] == {"t": "away", "away": True} and len(sent) == 2
    minutes[0] = 0  # turned off: back, at once
    watch._tick()
    assert sent[-1] == {"t": "away", "away": False}
    minutes[0] = 2
    up[0] = False
    watch._tick()  # nothing goes out on a link that is down
    assert len(sent) == 3
    up[0] = True
    watch._sent = True
    watch.reset()  # not started: the next tick sends whatever it reads
    watch._tick()
    assert sent[-1] == {"t": "away", "away": True} and len(sent) == 4
