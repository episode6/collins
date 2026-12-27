# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""A terminal of this device in a session's panel: the *Local terminal*.

With the service on another machine every panel shell is that machine's. This
is the other one: the person's own shell on the computer they sit at, in their
home folder, opened from the Client access chip or a panel tab's menu.

It is the one terminal of the window with a child of its own. The service is
not told of it, and that is what keeps it the person's: it lends the session
nothing, so it needs neither box of the chip, and it is a page of the kind
`local`, never `shell`, so nothing that goes over a session's shells finds it
(`read_terminal`, `run_in_terminal`, Ctrl+J, the panel history, the saved
layout). Never file it under `shell`.

Nothing keeps it either: it ends with its page, and its page with the tab. A
command running in it keeps the tab open and is asked about like any other
(`TerminalTab.keeps_panel_commands`).
"""

from __future__ import annotations

import logging
import os
import signal

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Vte", "3.91")
from gi.repository import Gdk, GLib, GObject, Gtk, Pango, Vte  # noqa: E402

from . import keybindings, keymap, themes, vtekeys, weakly  # noqa: E402
from .copylabel import open_uri  # noqa: E402
from .i18n import _  # noqa: E402
from .linkpatterns import URL_PATTERN, scheme_is_remote_safe  # noqa: E402

_log = logging.getLogger(__name__)

ICON = "computer-symbolic"

_PCRE2_MULTILINE = 0x00000400


class LocalTerminal(Gtk.Box):
    """See the module docstring. A PanelPage (see panelstrip); *number* is the
    one its tab shows. The shell starts with the page."""

    page_kind = "local"

    __gsignals__ = {
        "shell-exited": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "bell": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, number: int = 1) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.number = number
        # The shell, a session leader whose pid is its group's; None before it
        # runs and from the moment it is reaped, so no signal meets a stranger.
        self._child_pid: int | None = None
        self._over = False  # the page is closed: a shell still starting ends at once
        self._easy_copy_paste = False
        self._keys = keymap.KeyMatcher(keybindings.current())

        self.terminal = Vte.Terminal()
        self.terminal.set_scrollback_lines(10_000)
        self.terminal.set_scroll_on_output(False)
        self.terminal.set_scroll_on_keystroke(True)
        self.terminal.set_mouse_autohide(True)
        self.terminal.set_audible_bell(False)  # the window's to sound
        weakly.connect_fn(self.terminal, "bell", self, lambda page, _terminal: page.emit("bell"))
        weakly.connect(self.terminal, "child-exited", self._on_child_exited)
        self._setup_links()
        vtekeys.setup_smooth_scroll(self.terminal)
        vtekeys.setup_scroll_zoom(self.terminal)
        self.append(Gtk.ScrolledWindow(child=self.terminal, vexpand=True))

        keys = Gtk.EventControllerKey()
        weakly.connect(keys, "key-pressed", self._on_key_pressed)
        self.terminal.add_controller(keys)
        self._spawn()

    # -- the shell ---------------------------------------------------------------

    def _spawn(self) -> None:
        shell = os.environ.get("SHELL") or Vte.get_user_shell() or "/bin/sh"
        self.terminal.spawn_async(
            Vte.PtyFlags.DEFAULT,
            GLib.get_home_dir(),
            [shell],
            None,  # this app's environment, with VTE's TERM
            GLib.SpawnFlags.SEARCH_PATH,
            None,
            None,
            -1,
            None,
            self._on_spawned,  # keeps the page until then, for one closed meanwhile
        )

    def _on_spawned(self, _terminal: Vte.Terminal, pid: int, error: GLib.Error | None) -> None:
        if error is not None or pid <= 0:
            _log.warning("the local terminal's shell did not start: %s", error)
            if not self._over:
                reason = error.message if error is not None else ""
                text = _("Could not start a shell: {error}").format(error=reason)
                self.terminal.feed(f"{text}\r\n".encode())
            return
        self._child_pid = pid
        if self._over:
            self._hang_up()

    def _on_child_exited(self, _terminal: Vte.Terminal, _status: int) -> None:
        self._child_pid = None
        if not self._over:
            self.emit("shell-exited")

    def _foreground(self) -> int:
        """The process group that has the terminal, -1 for none."""
        pty = self.terminal.get_pty()
        if pty is None:
            return -1
        try:
            return os.tcgetpgrp(pty.get_fd())
        except OSError:
            return -1

    def _hang_up(self) -> None:
        """What closing a terminal does: a SIGHUP to the shell, which passes it
        on to its jobs, and to the command in front. Nothing harder follows:
        what the person made ignore it (`nohup`) is meant to run on."""
        pid = self._child_pid
        if pid is None:
            return
        for group in {pid, self._foreground()}:
            if group > 1:
                try:
                    os.killpg(group, signal.SIGHUP)
                except OSError:
                    pass

    def end(self) -> None:
        """The page or its tab is over, and the shell with it: said here, by
        whoever closes them (`page_closed`, `TerminalTab._end_local_terminals`),
        and never left to the widget's finalize. Idempotent."""
        if not self._over:
            self._over = True
            self._hang_up()

    def has_running_command(self) -> bool:
        """Whether something other than the shell has the terminal."""
        return self._child_pid is not None and self._foreground() not in (-1, self._child_pid)

    # -- links -------------------------------------------------------------------

    def _setup_links(self) -> None:
        """Ctrl+click opens a web or mail address. A path is left alone: the
        editor and the lightbox read the service's files, not these."""
        self.terminal.set_allow_hyperlink(True)
        try:
            regex = Vte.Regex.new_for_match(URL_PATTERN, len(URL_PATTERN.encode()), _PCRE2_MULTILINE)
            self.terminal.match_set_cursor_name(self.terminal.match_add_regex(regex, 0), "pointer")
        except GLib.Error:
            pass  # VTE built without PCRE2: OSC 8 links still work
        click = Gtk.GestureClick(button=1)
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        weakly.connect(click, "pressed", self._on_pressed)
        self.terminal.add_controller(click)

    def _on_pressed(self, gesture: Gtk.GestureClick, _n_press: int, x: float, y: float) -> None:
        if not gesture.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK:
            return
        uri = self.terminal.check_hyperlink_at(x, y) or self.terminal.check_match_at(x, y)[0]
        if uri and uri.startswith("www."):
            uri = "http://" + uri
        if uri and scheme_is_remote_safe(uri):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            open_uri(self, uri)

    # -- PanelPage protocol (see panelstrip) ---------------------------------------

    def page_title(self) -> str:
        return _("Local {number}").format(number=self.number)

    def page_icon(self) -> str:
        return ICON

    def grab_page_focus(self) -> None:
        self.terminal.grab_focus()

    def page_busy(self) -> bool:
        return self.has_running_command()

    def holds_escape(self) -> bool:
        return self.has_running_command()

    def page_closed(self) -> None:
        self.end()

    def apply_settings(self, settings: dict) -> None:
        font = settings.get("font") or ""
        self.terminal.set_font(Pango.FontDescription.from_string(font) if font else None)
        try:
            self.terminal.set_scrollback_lines(int(settings.get("scrollback") or 10_000))
        except (TypeError, ValueError):
            pass
        themes.apply_terminal_theme(self.terminal, settings.get("terminal_theme"))
        self._easy_copy_paste = bool(settings.get("easy_copy_paste"))
        self._keys = keymap.KeyMatcher.from_settings(settings)

    def _on_key_pressed(self, ctrl, _keyval: int, _keycode: int, _state: Gdk.ModifierType) -> bool:
        event = ctrl.get_current_event()
        return event is not None and vtekeys.handle_panel_key(
            self.terminal, self._keys, self._easy_copy_paste, event
        )
