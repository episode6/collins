# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Unit tests for the tab-DnD constraint policy (tabguard)."""

import gc
import weakref

from collins.tabguard import TabGuard, stays_with_its_session


class View:
    """A stand-in tab view: the guard only ever uses identity."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:  # pragma: no cover - test diagnostics
        return f"<View {self.name}>"


def make_guard():
    guard = TabGuard()
    session = View("session")
    strip_a = View("strip-a")
    strip_b = View("strip-b")
    guard.register(session, "session")
    guard.register(strip_a, "dock-1")
    guard.register(strip_b, "dock-1")
    return guard, session, strip_a, strip_b


def test_same_group_transfer_passes():
    guard, _session, strip_a, strip_b = make_guard()
    page = object()
    guard.on_detached(strip_a, page)
    assert guard.should_bounce(strip_b, page) is None


def test_cross_group_drop_bounces_to_origin():
    guard, session, strip_a, _strip_b = make_guard()
    page = object()
    guard.on_detached(strip_a, page)
    verdict = guard.should_bounce(session, page)
    assert verdict == ("dock-1", strip_a)
    group, origin = verdict
    assert guard.bounce_target(group, prefer=origin) is strip_a


def test_bounce_target_prefers_origin_then_group_then_fallback():
    guard, _session, strip_a, strip_b = make_guard()
    assert guard.bounce_target("dock-1", prefer=strip_a) is strip_a
    guard.unregister(strip_a)
    assert guard.bounce_target("dock-1", prefer=strip_a) is strip_b
    guard.unregister(strip_b)
    rescue = View("rescue")
    guard.set_fallback("dock-1", lambda: rescue)
    assert guard.bounce_target("dock-1", prefer=strip_a) is rescue
    guard.clear_fallback("dock-1")
    assert guard.bounce_target("dock-1", prefer=strip_a) is None


def test_fresh_page_attach_is_not_judged():
    guard, session, _a, _b = make_guard()
    assert guard.should_bounce(session, object()) is None


def test_stale_close_record_does_not_misjudge_the_next_attach():
    guard, session, strip_a, _b = make_guard()
    closed = object()
    guard.on_detached(strip_a, closed)  # a close: no attach ever follows
    fresh = object()
    # The next attach is a different widget: the stale record must not
    # bounce it, and must survive for... nothing — it's simply ignored.
    assert guard.should_bounce(session, fresh) is None


def test_each_detach_judges_exactly_one_attach():
    guard, session, strip_a, _b = make_guard()
    page = object()
    guard.on_detached(strip_a, page)
    assert guard.should_bounce(session, page) is not None
    # The record is consumed: re-attaching the same widget elsewhere
    # later (e.g. the bounce's own suppressed transfer already ran) is
    # not judged again.
    assert guard.should_bounce(session, page) is None


def test_unregistered_destination_is_not_judged():
    guard, _session, strip_a, _b = make_guard()
    page = object()
    guard.on_detached(strip_a, page)
    assert guard.should_bounce(View("stranger"), page) is None


def test_detach_from_unregistered_view_records_nothing():
    guard, session, _a, _b = make_guard()
    page = object()
    guard.on_detached(View("stranger"), page)
    assert guard.should_bounce(session, page) is None


def test_suppression_blinds_both_sides():
    guard, session, strip_a, strip_b = make_guard()
    page = object()
    # A bounce transfer in flight: its detach/attach pair crosses groups
    # by construction and must not re-trigger.
    guard.suppressed = True
    guard.on_detached(session, page)
    assert guard.should_bounce(strip_a, page) is None
    guard.suppressed = False
    # And suppression didn't eat an earlier legitimate record.
    other = object()
    guard.on_detached(strip_a, other)
    guard.suppressed = True
    assert guard.should_bounce(session, other) is None
    guard.suppressed = False
    assert guard.should_bounce(session, other) == ("dock-1", strip_a)


def test_group_comparison_is_equality_not_identity():
    guard = TabGuard()
    a, b = View("a"), View("b")
    guard.register(a, ("dock", 1))
    guard.register(b, ("dock", 1))
    page = object()
    guard.on_detached(a, page)
    assert guard.should_bounce(b, page) is None


def test_a_panel_page_never_lands_in_another_session_s_dock():
    """Whatever its kind; of a Network terminal the person is told why."""

    class Page:
        def __init__(self, network: bool | None) -> None:
            if network is not None:
                self.network = network

    guard = TabGuard()
    here, elsewhere = View("strip"), View("another tab's strip")
    guard.register(here, "dock-1")
    guard.register(elsewhere, "dock-2")
    for network, told in ((True, True), (False, False), (None, False)):
        page = object()
        guard.on_detached(here, page)
        assert guard.should_bounce(elsewhere, page) == ("dock-1", here)
        assert stays_with_its_session(Page(network)) is told


# -- the guard outlives what it hears of, and holds none of it ---------------


class Dock:
    def __init__(self) -> None:
        self.rescue = View("rescue")

    def bounce_view(self):
        return self.rescue


def gone(ref) -> bool:
    gc.collect()
    return ref() is None


def test_a_closed_page_is_not_kept_by_its_detach():
    guard, session, strip_a, _b = make_guard()
    page = View("page")
    guard.on_detached(strip_a, page)
    ref = weakref.ref(page)
    del page
    assert gone(ref)
    assert guard.should_bounce(session, View("the next page")) is None


def test_a_view_nobody_unregistered_is_not_kept_and_no_page_is_sent_to_it():
    guard, session, strip_a, strip_b = make_guard()
    page = View("page")
    guard.on_detached(strip_a, page)
    ref = weakref.ref(strip_a)
    del strip_a
    assert gone(ref)
    group, origin = guard.should_bounce(session, page)
    assert (group, origin) == ("dock-1", None)
    assert guard.bounce_target(group, prefer=origin) is strip_b


def test_a_dock_is_not_kept_by_its_strips_nor_by_its_fallback():
    guard = TabGuard()
    dock, strip, session = Dock(), View("strip"), View("session")
    guard.register(strip, dock)
    guard.register(session, "session")
    guard.set_fallback(dock, dock.bounce_view)
    guard.unregister(strip)
    assert guard.bounce_target(dock, prefer=strip) is dock.rescue
    guard.register(strip, dock)
    page = View("page")
    guard.on_detached(strip, page)
    ref = weakref.ref(dock)
    del dock
    assert gone(ref)
    # There is no dock to send the page back to, nor one to send another to.
    assert guard.should_bounce(session, page) is None
    assert guard.bounce_target(None, prefer=strip) is None


def test_a_view_registered_again_is_in_its_new_group_alone():
    guard, session, strip_a, strip_b = make_guard()
    guard.register(strip_a, "dock-2")
    page = View("page")
    guard.on_detached(strip_b, page)
    assert guard.should_bounce(strip_a, page) == ("dock-1", strip_b)
    guard.unregister(strip_a)
    assert guard.bounce_target("dock-2", prefer=strip_a) is None


def test_a_group_has_one_fallback():
    guard = TabGuard()
    first, second = View("first"), View("second")
    guard.set_fallback("dock-1", lambda: first)
    guard.set_fallback("dock-1", lambda: second)
    assert guard.bounce_target("dock-1") is second
    guard.clear_fallback("dock-1")
    assert guard.bounce_target("dock-1") is None
