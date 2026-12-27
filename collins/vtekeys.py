# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What every terminal of the window does with a key or the wheel, whoever its
child is: zooming the font, smooth scrolling, copy and paste. Shared by the
session tab and the panel shells (`terminal`) and by the terminals of this
device (`localterminal`)."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Vte", "3.91")
from gi.repository import Gdk, Gtk, Vte  # noqa: E402

from . import keymap  # noqa: E402

# Font zoom (Ctrl+scroll / Ctrl+plus/minus/0): multiplicative steps on VTE's
# font-scale, clamped to the range Ptyxis and GNOME Terminal allow.
# The chords themselves are keybindings.BINDINGS' terminal.zoom-* entries:
# `plus` is what most layouts produce only with Shift held, which GDK's own
# matching folds away (see keymap.KeyMatcher).
_FONT_SCALE_MIN = 0.25
_FONT_SCALE_MAX = 4.0
_FONT_SCALE_STEP = 1.1


def setup_smooth_scroll(terminal: Vte.Terminal) -> None:
    """Scroll by pixels instead of whole lines (as Ptyxis does), so touchpad
    flicks glide like the rest of the desktop instead of stepping."""
    terminal.set_enable_fallback_scrolling(False)
    terminal.set_scroll_unit_is_pixels(True)


def _zoom_by(terminal: Vte.Terminal, factor: float | None) -> None:
    """Multiply the terminal's font scale, clamped; None resets to 1.0."""
    scale = 1.0
    if factor is not None:
        scale = max(_FONT_SCALE_MIN, min(_FONT_SCALE_MAX, terminal.get_font_scale() * factor))
    terminal.set_font_scale(scale)


def handle_zoom_key(terminal: Vte.Terminal, keys: keymap.KeyMatcher, event: Gdk.KeyEvent) -> bool:
    """Ctrl+plus / Ctrl+minus / Ctrl+0 by default, the zoom keys every GNOME
    terminal claims from the shell (see keybindings for the chords)."""
    if keys.matches("terminal.zoom-in", event):
        _zoom_by(terminal, _FONT_SCALE_STEP)
        return True
    if keys.matches("terminal.zoom-out", event):
        _zoom_by(terminal, 1 / _FONT_SCALE_STEP)
        return True
    if keys.matches("terminal.zoom-reset", event):
        _zoom_by(terminal, None)
        return True
    return False


def setup_scroll_zoom(terminal: Vte.Terminal) -> None:
    """Ctrl+scroll zooms the font, like Ptyxis's enable-zoom-scroll-ctrl.

    The step is raised to the delta, so a wheel notch (|dy| = 1) is one full
    step while a touchpad's stream of small deltas zooms smoothly instead of
    compounding a full step per event.
    """

    def on_scroll(controller: Gtk.EventControllerScroll, _dx: float, dy: float) -> bool:
        if not controller.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK:
            return False
        _zoom_by(controller.get_widget(), _FONT_SCALE_STEP ** -dy)
        return True

    # Capture phase: the zoom must win over VTE's own scrolling (and mouse
    # reporting) while Ctrl is down.
    scroller = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
    scroller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    scroller.connect("scroll", on_scroll)
    terminal.add_controller(scroller)


def handle_panel_key(
    terminal: Vte.Terminal, keys: keymap.KeyMatcher, easy_copy_paste: bool, event: Gdk.KeyEvent
) -> bool:
    """A key in a terminal of the panel: the zoom, and copy and paste. False
    for one that is the shell's."""
    if handle_zoom_key(terminal, keys, event):
        return True
    if easy_copy_paste:
        if keys.matches("terminal.copy", event) and terminal.get_has_selection():
            terminal.copy_clipboard_format(Vte.Format.TEXT)
            return True
        if keys.matches("terminal.paste", event):
            terminal.paste_clipboard()
            return True
    if keys.matches("terminal.copy-always", event):
        terminal.copy_clipboard_format(Vte.Format.TEXT)
        return True
    if keys.matches("terminal.paste-always", event):
        terminal.paste_clipboard()
        return True
    return False
