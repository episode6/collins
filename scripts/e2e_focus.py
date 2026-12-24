# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Where the keyboard is, for the checks that say nothing moved it.

Ask the window for its focus widget and never a widget for `has_focus()`:
that is False in a window that is not active, as behind a headless
compositor, so "it never took the keyboard" said with it cannot fail there.

Moving widgets about leaves two things behind it: a landing of the app's own
(a grab queued with `GLib.idle_add`) and GTK's move of the focus, which comes
after the next frame. Which is first is the machine's to say, and a fault that
needs one order hides for as long as the other one runs: `landings` sets it.
"""

import contextlib

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

# What `landings` can have come first.
ORDERS = ("landing", "frame")


class _QueuedGLib:
    """GLib as a module under test sees it, but for its idles: kept here."""

    def __init__(self):
        self._queue = []

    def __getattr__(self, name):
        return getattr(GLib, name)

    def idle_add(self, function, *args, **_kwargs) -> int:
        self._queue.append((function, args))
        return 0

    def land(self) -> None:
        while self._queue:
            function, args = self._queue.pop(0)
            function(*args)


def frames(win, count: int = 2) -> None:
    """Return once *win* has painted *count* frames."""
    clock, loop, left = win.get_frame_clock(), GLib.MainLoop(), [count]

    def painted(_clock) -> None:
        left[0] -= 1
        if left[0] > 0:
            clock.request_phase(Gdk.FrameClockPhase.PAINT)
        else:
            loop.quit()

    handler = clock.connect("after-paint", painted)
    clock.request_phase(Gdk.FrameClockPhase.PAINT)
    loop.run()
    clock.disconnect(handler)


@contextlib.contextmanager
def landings(win, first: str, *modules):
    """What the body queues with `GLib.idle_add` in *modules* lands before
    the window's next frame (*first* "landing") or after it ("frame"). Yields
    a list that gets the focus widget the frame left, in the second order:
    what a key typed in between would have reached."""
    if first not in ORDERS:
        raise ValueError(first)
    between: list = []
    queued = _QueuedGLib()
    for module in modules:
        module.GLib = queued
    try:
        yield between
        if first == "frame":
            frames(win)
            between.append(win.get_focus())
        queued.land()
        frames(win)
        queued.land()
    finally:
        for module in modules:
            module.GLib = GLib


def broken_links(widget) -> list:
    """The parents of *widget*, up to the window, whose focus child is not
    the way down to it: what Tab walks, and what moving widgets about can
    leave broken with the keyboard itself still in place."""
    if widget is None:
        return ["nothing has the keyboard"]
    if not isinstance(widget.get_root(), Gtk.Root):
        return [f"{type(widget).__name__} has left the window"]
    broken = []
    while (parent := widget.get_parent()) is not None:
        if parent.get_focus_child() is not widget:
            broken.append(f"{type(parent).__name__} -> {type(widget).__name__}")
        widget = parent
    return broken


class Told:
    """Whether *widget* has heard that it has the keyboard since it was last
    realized. Moving a widget realizes it again, and what a VTE types through
    is new then: its input method context hears of the keyboard when the focus
    comes in, never from being where the focus already is."""

    def __init__(self, widget):
        self.widget = widget
        self.told = False
        widget.connect("realize", self._hears, False)
        focus = Gtk.EventControllerFocus()
        focus.connect("enter", self._hears, True)
        focus.connect("leave", self._hears, False)
        widget.add_controller(focus)

    def _hears(self, _source, told: bool) -> None:
        self.told = told
