# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Python's cyclic collector, run on the window's main thread only.

The collector runs on whichever thread happens to make the allocation that
fills its young generation, and a widget is nearly always in a cycle (it
holds its children, and their handlers are its bound methods), so with the
interpreter's own schedule a closed page's widgets, gestures and models are
finalized by GTK on the API thread, a git worker or a directory scan: off
the one thread GTK allows them on. Measured on the diff view's
`Gtk.GestureDrag`s, dozens at a time.

`install` turns the automatic collector off for this process and collects
from a timer of the main loop instead, about as often as the interpreter
would have, once a second at most. What a worker thread drops by its own
last reference is not this module's: nothing here can see that.

GTK-free (GLib alone), and the window's only: the service has no widget.
"""

from __future__ import annotations

import gc
import time

from gi.repository import GLib

TICK_S = 1  # how often the main loop looks whether a collection is due
MIDDLE_EVERY = 10  # the interpreter's own ratios: a middle collection after
FULL_EVERY = 100  # ten young ones, a full one after ten of those
FULL_MIN_S = 10.0  # ...but a full one, which stops the main loop, this far apart


class MainCollector:
    """When a collection is due and of which generation; `tick` runs it, on
    the thread that calls it."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        # Allocations (less frees) of container objects that make one young
        # collection due: the interpreter's own number.
        self.young = gc.get_threshold()[0] or 700
        self.rounds = 0  # young collections the interpreter would have run
        self._full_due = False
        self._full_at = clock()

    def tick(self) -> int | None:
        """Collect if enough was allocated since the last time, or a full
        collection that was due can now run: the generation collected, or
        None. One collection a tick, however much was allocated: the older
        generations come up by the count of young collections that would
        have run."""
        if gc.isenabled():
            gc.disable()  # something turned it on again: ours is the schedule
        count = gc.get_count()[0]
        before = self.rounds
        self.rounds += count // self.young
        if self.rounds // FULL_EVERY != before // FULL_EVERY:
            self._full_due = True
        now = self._clock()
        if self._full_due and now - self._full_at >= FULL_MIN_S:
            # Also one that was held back, with nothing allocated since.
            self._full_due, self._full_at, generation = False, now, 2
        elif count < self.young:
            return None
        elif self.rounds // MIDDLE_EVERY != before // MIDDLE_EVERY:
            generation = 1
        else:
            generation = 0
        gc.collect(generation)
        return generation


_source = 0


def install() -> None:
    """From here on the collector runs on the main loop's thread alone. Call
    it on that thread, once the application starts; again is a no-op."""
    global _source
    if _source:
        return
    gc.disable()
    collector = MainCollector()

    def tick() -> bool:
        collector.tick()
        return GLib.SOURCE_CONTINUE

    _source = GLib.timeout_add_seconds(TICK_S, tick)


def uninstall() -> None:
    """Hand the collector back to the interpreter (the application is over)."""
    global _source
    if _source:
        GLib.source_remove(_source)
        _source = 0
        gc.enable()
