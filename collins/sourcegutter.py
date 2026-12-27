# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Letting go of a `GtkSource.View` whose gutter was drawn.

GtkSourceView 5 (5.18 for one) never frees such a view, by two leaks of its
own: what a gutter keeps of its last drawing holds the view, and the list a
gutter keeps its renderers in is never let go. The view then keeps its buffer,
its renderers and whatever its handlers reach. `adopt` cuts both while the
view is out of a window, where nobody sees its gutter: the renderers are taken
out and the empty gutter is drawn once, which replaces what it kept.

**An unrealized view is not a dead one**: a page moved to another strip or
window is unrealized and realized again. So what is taken out at `unrealize`
is put back at `realize`, and a dropped view is freed because nobody realizes
it again.

**Put a renderer in, or take one out, while the view is realized.** What is done
to the gutter of a view that is out of a window is undone or reordered when the
renderers go back. Hiding and showing one is fine at any time.

There is no version check. Where the library lets go by itself this takes
renderers out of a view nobody draws and puts them back.
"""

from __future__ import annotations

import logging

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GtkSource", "5")
from gi.repository import Gtk, GtkSource  # noqa: E402

from . import weakly  # noqa: E402

log = logging.getLogger(__name__)

# The renderers of a view that is out of a window, in their order. On the view
# itself: they go with it.
_PARKED = "_sourcegutter_parked"

_warned: set[str] = set()


def adopt(view: GtkSource.View, *, first: int = 0) -> None:
    """Have *view* let go of its left gutter whenever it is unrealized, and
    take it back when it is realized. Once per view, before it is shown, for
    every view whose left gutter ever holds a renderer.

    *first* is the position the first renderer goes back in at, the others
    after it: 0 where the order is all that matters, and
    `GtkSource.ViewGutterPosition.LINES` for a view with its own line numbers
    (`set_show_line_numbers`)."""
    weakly.connect_fn(view, "unrealize", view, _take_out)
    weakly.connect_fn(view, "realize", view, _put_back, int(first))


def _take_out(view: GtkSource.View, _source) -> None:
    try:
        gutter = view.get_gutter(Gtk.TextWindowType.LEFT)
        parked = list(gutter)
        view.__dict__[_PARKED] = parked
        for renderer in parked:
            gutter.remove(renderer)
        GtkSource.Gutter.do_snapshot(gutter, Gtk.Snapshot())
    except Exception:
        _failed("taking the gutter out")


def _put_back(view: GtkSource.View, _source, first: int) -> None:
    parked = view.__dict__.pop(_PARKED, None)
    if not parked:
        return
    try:
        gutter = view.get_gutter(Gtk.TextWindowType.LEFT)
        inside = set(gutter)
        for index, renderer in enumerate(parked):
            if renderer not in inside:  # a take-out that failed half way
                gutter.insert(renderer, first + index)
    except Exception:
        _failed("putting the gutter back")


def _failed(what: str) -> None:
    """Once per half: a view that leaks or has no gutter is no reason to fail."""
    if what not in _warned:
        _warned.add(what)
        log.warning("sourcegutter: %s failed", what, exc_info=True)
