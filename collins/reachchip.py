# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The footer's *Client access* chip: what this device lends one session.

A `Gtk.MenuButton` built like the Sandboxed chip beside it, on the footer of
every agent tab whose client is on another machine than the service and whose
service carries commands (`TerminalTab._sync_reach_chip`). Its popover holds
one switch, **Commands**: while it is ticked the session may run commands on
this device, as the person at it. It takes effect at once, with no dialog,
and outlives the tab: the session keeps it with no tab here, its sidebar row
says so, and the next tab finds the box ticked. It is never remembered past
the connection, which starts with it off for everybody (client-reach spec D3).

On the new-chat screen there is no session to lend to yet, so a tick there is
the person's word for the one Send starts: held here, in the tab's memory
alone, spent by the first attach of its pty (`take_ahead`), before the first
prompt is typed, and dropped with the screen or the connection.

The chip draws and decides nothing. The box shows what
`reachclient.ReachClient.state` says of this tab's pty and nothing else, read
again after every toggle, so it is never ticked for commands that are off
(before there is a pty, it shows the tick that waits for one);
who serves the session is the service's word, the last `reach` event
(`reachstatus.serving`); and what ran here is `ReachClient.commands`.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from . import apilink, reachstatus  # noqa: E402
from .i18n import _  # noqa: E402

# A filled path in data/icons/hicolor/scalable/actions/.
ICON = "collins-client-access-symbolic"

_CHIP_ICON_PX = 12
_CAPTION_CHARS = 44

# How often an open popover reads its facts again: a command that is being
# ended has its status only once it is gone, and an offer that changes nothing
# on the service gets no event to answer it.
_TICK_MS = 1000


def user_name() -> str:
    """Whose account a command runs under here."""
    return GLib.get_user_name()


class ReachChip(Gtk.MenuButton):
    """See the module docstring. *pty* is the agent pty of the tab (None with
    none to lend to), *session* its session's id, *client* the app's
    `ReachClient` (None with no app behind the tab), *upcoming* whether the tab
    is a new-chat screen, whose Send starts the session a tick is for."""

    def __init__(
        self,
        pty: Callable[[], int | None],
        session: Callable[[], str | None],
        client: Callable[[], object | None],
        upcoming: Callable[[], bool] = lambda: False,
    ) -> None:
        super().__init__()
        self._pty = pty
        self._session = session
        self._client = client
        self._upcoming = upcoming
        self._ahead = False  # ticked on the new-chat screen, for its session
        self._event: dict | None = None
        self._rows: list | None = None
        self._ticker = 0
        self.add_css_class("flat")

        icon = Gtk.Image.new_from_icon_name(ICON)
        icon.set_pixel_size(_CHIP_ICON_PX)
        self._label = Gtk.Label(label=_("Client access"))
        self._label.add_css_class("caption")
        self._face = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._face.append(icon)
        self._face.append(self._label)
        self.set_child(self._face)

        title = Gtk.Label(label=_("Client access"), xalign=0.0)
        title.add_css_class("heading")
        self._box = Gtk.CheckButton(label=_("Commands"))
        self._toggled = self._box.connect("toggled", self._on_toggled)
        self._note = _caption("")
        self._log = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for set_margin in (
            self._content.set_margin_top,
            self._content.set_margin_bottom,
            self._content.set_margin_start,
            self._content.set_margin_end,
        ):
            set_margin(6)
        self._content.append(title)
        self._content.append(self._box)
        self._content.append(
            _caption(_("Let this session run commands on this device as {user}").format(user=user_name()))
        )
        self._content.append(self._note)
        self._content.append(self._log)
        popover = Gtk.Popover()
        popover.set_child(self._content)
        popover.connect("show", lambda *_a: self.sync())  # before it is measured
        # Not for as long as it is "visible": a tab that goes with its popover
        # open leaves it so for good, and only takes it off the screen.
        popover.connect("map", lambda *_a: self._start_ticking())
        popover.connect("unmap", lambda *_a: self._stop_ticking())
        self.set_popover(popover)
        # After it is the button's: taking it, a menu button points it down.
        popover.set_position(Gtk.PositionType.TOP)
        self.sync()

    # -- what the tab tells it --------------------------------------------------

    def on_reach_event(self, event: dict) -> None:
        """A `reach` event for this tab's pty: who serves it now."""
        self._event = event
        self.sync()

    def forget(self) -> None:
        """The pty is this tab's no more, or the connection is gone: nobody is
        known to serve, and no tick waits. (What is lent is the record's to
        say, which an exit and a lost connection have dropped already and a
        detach keeps.)"""
        self._event = None
        self._ahead = False
        self.sync()

    def take_ahead(self) -> bool:
        """Whether the person ticked the box on the new-chat screen, for the
        session just started. Good once, and only while the chip shows: a
        tick nobody can see or take back grants nothing."""
        ahead, self._ahead = self._ahead and self.get_visible(), False
        return ahead

    # -- the drawing ------------------------------------------------------------

    def _lends(self) -> bool:
        pty, client = self._pty(), self._client()
        if pty is None:
            return self._ahead and self._upcoming()
        return client is not None and client.state(pty)["exec"] is True

    def _can_lend(self) -> bool:
        return (
            (self._pty() is not None or self._upcoming())
            and self._client() is not None
            and bool(getattr(apilink.current(), "connected", False))
        )

    def sync(self) -> None:
        """Draw the chip and its popover from what is so now."""
        lends = self._lends()
        self._label.set_visible(lends)
        self._face.remove_css_class("dim-label" if lends else "warning")
        self._face.add_css_class("warning" if lends else "dim-label")
        if not lends:
            tooltip = _("Client access")
        elif self._pty() is None:
            tooltip = _("This session can run commands on this device once it starts")
        else:
            tooltip = _("This session can run commands on this device")
        self.set_tooltip_text(tooltip)
        self._box.handler_block(self._toggled)
        self._box.set_active(lends)
        self._box.handler_unblock(self._toggled)
        self._box.set_sensitive(self._can_lend())
        self._sync_note(lends)
        self._sync_log()

    def _sync_note(self, lends: bool) -> None:
        pty, client = self._pty(), self._client()
        offered = client.offered_at(pty) if pty is not None and client is not None else None
        since = None if offered is None else time.monotonic() - offered
        device = str(getattr(apilink.current(), "device", "") or "")
        who, name = reachstatus.serving(self._event, lends, device, since)
        text = ""
        if who == reachstatus.OTHER:
            text = _("Served by {device}").format(device=name) if name else _("Served by another device")
        elif who == reachstatus.WAITING:
            text = _("Not in effect: the service is passing no commands to this device")
        self._note.set_text(text)
        self._note.set_visible(bool(text))

    def _sync_log(self) -> None:
        pty, client = self._pty(), self._client()
        ran = client.commands(pty) if pty is not None and client is not None else ()
        rows = reachstatus.command_rows(ran)
        if rows == self._rows:
            return
        self._rows = rows
        while (child := self._log.get_first_child()) is not None:
            self._log.remove(child)
        for line, whole, code in rows:
            self._log.append(_command_row(line, whole, _("running") if code is None else str(code)))
        self._log.set_visible(bool(rows))

    # -- the person -------------------------------------------------------------

    def _on_toggled(self, box: Gtk.CheckButton) -> None:
        """The person moved the switch, and nothing else does: `sync` holds
        this handler off while it draws."""
        pty, client = self._pty(), self._client()
        if pty is not None and client is not None:
            client.set_session(pty, self._session(), exec_=box.get_active())
        elif self._can_lend():
            self._ahead = box.get_active()
        self.sync()

    # -- the clock of an open popover -------------------------------------------

    def _start_ticking(self) -> None:
        self.sync()
        if not self._ticker:
            self._ticker = GLib.timeout_add(_TICK_MS, self._tick)

    def _stop_ticking(self) -> None:
        if self._ticker:
            GLib.source_remove(self._ticker)
            self._ticker = 0

    def _tick(self) -> bool:
        self.sync()
        return GLib.SOURCE_CONTINUE


def _caption(text: str) -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=0.0)
    label.add_css_class("caption")
    label.add_css_class("dim-label")
    label.set_wrap(True)
    label.set_max_width_chars(_CAPTION_CHARS)
    return label


def _command_row(line: str, whole: str, status: str) -> Gtk.Widget:
    """One command: its argv, and its exit status (or that it runs) at the
    end of the line."""
    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    argv = Gtk.Label(label=line, xalign=0.0, hexpand=True)
    argv.add_css_class("caption")
    argv.add_css_class("monospace")
    argv.set_ellipsize(Pango.EllipsizeMode.END)
    argv.set_max_width_chars(reachstatus.ARGV_CHARS)
    argv.set_tooltip_text(whole)
    ended = Gtk.Label(label=status)
    ended.add_css_class("caption")
    ended.add_css_class("dim-label")
    row.append(argv)
    row.append(ended)
    return row
