# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""Popping a hand-built context menu at the pointer.

Every right-click menu in Collins is built the same way: a Gio.Menu made on
the spot, a Gtk.PopoverMenu over it, parented on the nearest box around the
clicked widget and pointed at the click. Two things matter.

**The parent is a box, never the clicked widget itself.** GTK frees a widget
that still has a popover of ours on it in three ways: a `Gtk.Box`, a
`Gtk.Grid`, a `Gtk.Overlay` and a `Gtk.Fixed` take the popover along; most
others leave it behind for good, with a warning; and a `Gtk.TextView`, a
`Gtk.ListBox`, a `Gtk.Stack` and a `Gtk.FlowBox` never come back from their
dispose, which hangs the app. "Still" is an open menu whose place a reload
throws away, and also one that closed a turn ago. So `popup_at` and
`popup_from` put the popover on the first of those four at or above the widget
they are given, at the same place on screen. The menu's actions are looked up
from there: a group belongs on that box or above it. And the menu outlives
what was clicked: whoever drops that closes the menu (`close`). The keyboard
goes back to what was clicked (`_on_closed`), as it does by itself from a menu
that sits on it, or to what had it before the menu.

**It is popped a turn later**, never in the main-loop iteration it was built
in. A hand-parented popover measures its surface once, at popup(), and GTK
fills a sectioned menu in two steps: the items land at once, the separators
between the sections only from an idle GtkMenuSectionBox schedules (its
separator sync). A popup() that runs before that idle sizes the surface without
the separators, and the menu scrolls by exactly their height — a
three-item menu with a scrollbar (the git page's files list, 2026-09-09).

popup_at (a menu at the pointer) and popup_from (a menu hanging off a
button) parent the popover, then pop it from a zero timeout: one iteration
later, after the separator sync (both run at GLib.PRIORITY_DEFAULT; the
sync was queued first, so it dispatches first), and never starved under
CI's Xvfb the way a default-idle callback is. The delay is a single
main-loop turn — nothing a hand can notice. Both unparent the popover a turn
after it closed: the item's action runs after `closed`, and is looked up from
where the menu sits.
"""

from __future__ import annotations

import logging

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Graphene, Gtk  # noqa: E402

from . import weakly  # noqa: E402

log = logging.getLogger(__name__)

# What takes a popover along when it is freed (the module docstring).
_HOSTS = (Gtk.Box, Gtk.Grid, Gtk.Overlay, Gtk.Fixed)


def _host_of(widget: Gtk.Widget) -> Gtk.Widget:
    """The nearest widget at or above *widget* that a popover can be left on."""
    host = widget
    while host is not None and not isinstance(host, _HOSTS):
        host = host.get_parent()
    if host is None:
        log.warning("no box above a %s: its menu is parented on it", type(widget).__name__)
        return widget
    return host


def popup_at(
    popover: Gtk.Popover,
    parent: Gtk.Widget,
    x: float,
    y: float,
    *,
    halign: Gtk.Align | None = None,
) -> None:
    """Point *popover* at (*x*, *y*) in the coordinates of *parent* and pop it
    up on the next main-loop turn, parented on the nearest box at or above
    *parent* (the module docstring has both reasons). *halign* START keeps a
    wide menu from centering on the click. The popover unparents itself once
    closed."""
    host = _host_of(parent)
    if host is not parent:
        found, point = parent.compute_point(host, Graphene.Point().init(x, y))
        if found:
            x, y = point.x, point.y
        else:  # no way from one to the other: the coordinates are the parent's alone
            host = parent
    popover.set_parent(host)
    popover.set_has_arrow(False)
    if halign is not None:
        popover.set_halign(halign)
    rect = Gdk.Rectangle()
    rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
    popover.set_pointing_to(rect)
    _pop_next_turn(popover, parent)


def popup_from(popover: Gtk.Popover, parent: Gtk.Widget) -> None:
    """Pop *popover* up from *parent* itself — arrow and all, the way a
    MenuButton's menu hangs off its button — on the next main-loop turn,
    parented on the nearest box like `popup_at`'s. The popover unparents
    itself once closed."""
    host = _host_of(parent)
    if host is not parent:
        found, bounds = parent.compute_bounds(host)
        if found:
            rect = Gdk.Rectangle()
            rect.x, rect.y = int(bounds.get_x()), int(bounds.get_y())
            rect.width, rect.height = int(bounds.get_width()), int(bounds.get_height())
            popover.set_pointing_to(rect)
        else:
            host = parent
    popover.set_parent(host)
    _pop_next_turn(popover, parent)


def close(popover: Gtk.Popover | None) -> None:
    """Close a menu opened here whose place is going, and nothing if it is
    closed already. One that has not popped yet does not."""
    if popover is None or popover.get_parent() is None:
        return
    if popover.get_visible():
        popover.popdown()  # unparents it, a turn later
    else:
        popover.unparent()


def _has_keyboard(root: Gtk.Root, widget: Gtk.Widget) -> bool:
    focus = root.get_focus()
    return focus is not None and (focus is widget or focus.is_ancestor(widget))


def _on_closed(popover: Gtk.Popover, parent_ref, before_ref) -> None:
    """Take the keyboard out of the menu, and unparent it.

    It goes to what was clicked, where GTK gives it by itself for a menu that
    sits on the clicked widget; or, when that takes no focus (a row of the
    session sidebar), to what had it before the menu, or to nothing. It cannot
    stay: a `Gtk.PopoverMenu` unparented with the keyboard in it is never
    freed (GTK 4.22). An item's action runs after this: one that sends the
    keyboard elsewhere has the last word."""
    root = popover.get_root()
    if root is not None and _has_keyboard(root, popover):
        parent = parent_ref()
        there = parent is not None and parent.get_root() is root
        if there and parent.get_focusable() and parent.get_can_focus():
            root.set_focus(parent)
        if _has_keyboard(root, popover):
            before = before_ref() if before_ref is not None else None
            if before is not None and before.get_root() is not root:
                before = None  # it left the window meanwhile
            # Not the window's own set_focus, which selects an entry's text.
            Gtk.Root.set_focus(root, before)
    GLib.idle_add(popover.unparent, priority=GLib.PRIORITY_DEFAULT)


def _pop_next_turn(popover: Gtk.Popover, parent: Gtk.Widget) -> None:
    # The menu may outlive what was clicked, and what had the keyboard.
    before = popover.get_root().get_focus() if popover.get_root() is not None else None
    popover.connect(
        "closed", _on_closed, weakly.ref(parent), weakly.ref(before) if before is not None else None
    )

    def pop() -> bool:
        # The parent can go between the click and this turn (a row the
        # store just rebuilt): a popover with no root has nowhere to pop.
        if popover.get_parent() is not None and popover.get_root() is not None:
            popover.popup()
        return False

    GLib.timeout_add(0, pop)
