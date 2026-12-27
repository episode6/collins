# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""Output kept while VTE's own selection is being dragged (collins.selectionhold)."""

from collins import selectionhold
from collins.selectionhold import SelectionHold


def test_nothing_is_kept_without_a_press():
    hold = SelectionHold()
    assert not hold.take(b"a", 0)
    assert hold.drain() == []


def test_a_drag_keeps_the_frames_in_order_until_the_release():
    hold = SelectionHold()
    hold.press()
    assert hold.take(b"a", 0)
    assert hold.take(b"b", 1)
    assert hold.release()
    assert hold.drain() == [(b"a", 0), (b"b", 1)]
    assert not hold.take(b"c", 0)


def test_a_release_with_nothing_kept_has_nothing_to_feed():
    hold = SelectionHold()
    hold.press()
    assert not hold.release()


def test_a_press_reported_to_the_program_is_no_selection():
    for report in (b"\x1b[<0;13;8M", b"\x1b[M !!"):
        hold = SelectionHold()
        hold.press()
        assert not hold.commit(report)
        assert not hold.take(b"a", 0)


def test_output_kept_before_the_report_is_given_back():
    hold = SelectionHold()
    hold.press()
    assert hold.take(b"a", 0)
    assert hold.commit(b"\x1b[<0;13;8M")
    assert hold.drain() == [(b"a", 0)]


def test_each_press_is_a_drag_of_its_own():
    hold = SelectionHold()
    hold.press()
    first = hold.presses
    hold.take(b"a", 0)
    hold.release()
    hold.press()
    assert hold.presses != first
    assert hold.take(b"b", 0)
    assert hold.drain() == [(b"a", 0), (b"b", 0)]


def test_typing_and_focus_reports_leave_the_hold_alone():
    hold = SelectionHold()
    hold.press()
    for data in (b"x", b"\x1b[I", b"\x1b[A"):
        assert not hold.commit(data)
    assert hold.take(b"a", 0)


def test_too_much_output_gives_the_selection_up(monkeypatch):
    monkeypatch.setattr(selectionhold, "HOLD_MAX_BYTES", 4)
    hold = SelectionHold()
    hold.press()
    assert hold.take(b"abc", 0)
    assert not hold.take(b"de", 0)
    assert hold.drain() == [(b"abc", 0)]
    assert not hold.take(b"f", 0)
