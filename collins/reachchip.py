# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The footer's *Client access* chip: what this device lends one session.

A `Gtk.MenuButton` built like the Sandboxed chip beside it, on the footer of
every agent tab whose client is on another machine than the service, where the
service has the family (`TerminalTab._sync_reach_chip`). Its popover holds two
switches. **Network**: while it is ticked the session's connections to the
networks this device is on are made from here. **Commands**, where the service
carries them (`reach-exec`): while it is ticked the session may run commands on
this device, as the person at it. Each takes effect at once, with no dialog,
and outlives the tab: the session keeps it with no tab here, its sidebar row
says so, and the next tab finds the box ticked. Network is remembered on this
device while the session keeps running (`reachnet.NetMemory`), Commands never
past the connection, which starts with them off for everybody (client-reach spec
D3).

A session is launched able to use a client's network or it is not, so Network
can also be out of reach: *Restart to enable* is then under it, or the word of
a service whose machine cannot do it at all (`reachstatus.network_box`). That
is about ticking it: a box that is ticked can be unticked wherever it stands.
One that is being launched so is said to be starting, by the service's word, and
offered no restart, in every tab on it.

On the new-chat screen there is no session to lend to yet, so a tick there is
the person's word for the one Send starts: held here, in the tab's memory
alone, spent by the first attach of its pty (`take_ahead`), before the first
prompt is typed, and dropped with the screen or the connection.

The chip draws and decides nothing. The boxes show what
`reachclient.ReachClient.state` says of this tab's pty and nothing else, read
again after every toggle, so none is ever ticked for what is off
(before there is a pty, they show the ticks that wait for one);
who serves the session is the service's word, the last `reach` event
(`reachstatus.serving`); what ran here is `ReachClient.commands`; and the
networks named are the ones lent, or `ReachClient.networks` while none is.

Under the networks is *Open Network Terminal*, where the service can start a
panel shell in the session's network (`reach-shell`); the tab opens it. Whether
one can be opened now is `offers_shell`, off the same facts as the boxes, for the
tab's other ways to one as well.

Last is *Open Local Terminal*, a terminal of this device (`localterminal`). It
lends the session nothing, so no box, cap or connection is asked for it: where
there is a chip, it works.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import NamedTuple

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from . import apilink, reachstatus, weakly  # noqa: E402
from .api import protocol  # noqa: E402
from .i18n import _, translate  # noqa: E402

# A filled path in data/icons/hicolor/scalable/actions/.
ICON = "collins-client-access-symbolic"

_CHIP_ICON_PX = 12
_CAPTION_CHARS = 44

# How long a click that opens a terminal waits for the popover to be gone:
# its closing puts the keyboard back where it was, over any grab made meanwhile.
_POPDOWN_MS = 50

# How often an open popover reads its facts again: a command that is being
# ended has its status only once it is gone, and an offer that changes nothing
# on the service gets no event to answer it.
_TICK_MS = 1000


def user_name() -> str:
    """Whose account a command runs under here."""
    return GLib.get_user_name()


class Ahead(NamedTuple):
    """What the person ticked on the new-chat screen."""

    net: bool
    exec: bool


class ReachChip(Gtk.MenuButton):
    """See the module docstring. *pty* is the agent pty of the tab (None with
    none to lend to), *session* its session's id, *client* the app's
    `ReachClient` and *memory* its `NetMemory` (None with no app behind the
    tab), *upcoming* whether the tab is a new-chat screen, whose Send starts
    the session a tick is for, *on_toast* what says a refusal, *on_open_shell*
    the tab's way to open a Network terminal, *on_open_local* a Local one."""

    def __init__(
        self,
        pty: Callable[[], int | None],
        session: Callable[[], str | None],
        client: Callable[[], object | None],
        memory: Callable[[], object | None],
        on_toast: Callable[[str], None],
        upcoming: Callable[[], bool] = lambda: False,
        on_open_shell: Callable[[], None] = lambda: None,
        on_open_local: Callable[[], None] = lambda: None,
    ) -> None:
        super().__init__()
        self._pty = pty
        self._session = session
        self._client = client
        self._memory = memory
        self._on_toast = on_toast
        self._upcoming = upcoming
        self._on_open_shell = on_open_shell
        self._on_open_local = on_open_local
        # Ticked on the new-chat screen, for its session.
        self._ahead_net = False
        self._ahead = False
        self._event: dict | None = None
        # The service has taken a restart from here and has not said since how
        # it goes: the timer that ends the wait for that, else 0.
        self._restarting = 0
        self._clicked_on: tuple[object, object] = (None, None)  # how it stood at the click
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
        self._net_box = Gtk.CheckButton(label=_("Network"))
        self._net_toggled = weakly.connect(self._net_box, "toggled", self._on_net_toggled)
        self._net_caption = _caption("")
        self._restart = Gtk.Button(label=_("Restart to enable"), halign=Gtk.Align.START)
        self._restart.add_css_class("suggested-action")
        weakly.connect(self._restart, "clicked", self._on_restart)
        self._net_note = _caption("")
        self._shell = Gtk.Button(label=_("Open Network Terminal"), halign=Gtk.Align.START)
        weakly.connect_fn(
            self._shell, "clicked", self, lambda chip, _b: chip._open_after(chip._on_open_shell)
        )
        self._open = _caption("")
        self._box = Gtk.CheckButton(label=_("Commands"))
        self._toggled = weakly.connect(self._box, "toggled", self._on_toggled)
        self._note = _caption("")
        self._log = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self._local = Gtk.Button(label=_("Open Local Terminal"), halign=Gtk.Align.START)
        self._local.set_tooltip_text(_("A shell on this device, for you and not for the session"))
        weakly.connect_fn(
            self._local, "clicked", self, lambda chip, _b: chip._open_after(chip._on_open_local)
        )
        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for set_margin in (
            self._content.set_margin_top,
            self._content.set_margin_bottom,
            self._content.set_margin_start,
            self._content.set_margin_end,
        ):
            set_margin(6)
        # What goes with a service that carries no commands.
        self._commands = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        lets = _("Let this session run commands on this device as {user}").format(user=user_name())
        for widget in (self._box, _caption(lets), self._note, self._log):
            self._commands.append(widget)
        for widget in (
            title,
            self._net_box,
            self._net_caption,
            self._restart,
            self._net_note,
            self._open,
            self._shell,
            self._commands,
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
            self._local,
        ):
            self._content.append(widget)
        popover = Gtk.Popover()
        popover.add_css_class("chip-popover")
        popover.set_child(self._content)
        weakly.connect(popover, "show", self._on_show)
        # Not for as long as it is "visible": a tab that goes with its popover
        # open leaves it so for good, and only takes it off the screen.
        weakly.connect(popover, "map", self._start_ticking, drop=True)
        weakly.connect(popover, "unmap", self._stop_ticking, drop=True)
        self.set_popover(popover)
        # After it is the button's: taking it, a menu button points it down.
        popover.set_position(Gtk.PositionType.TOP)
        self.sync()

    # -- what the tab tells it --------------------------------------------------

    def on_reach_event(self, event: dict) -> None:
        """A `reach` event for this tab's pty: who serves it now."""
        self._event = event
        if reachstatus.restart_told(event, self._clicked_on):
            self._restart_over()
        self.sync()

    @property
    def network_standing(self) -> tuple:
        """What a Network terminal the service refused is worth asking for
        again on: whether one can be opened, and who serves the network. The
        service hears of a tick here a moment after it is made."""
        event = self._event or {}
        return self.offers_shell(), event.get("net") is True, tuple(event.get("routes") or ())

    def offers_shell(self) -> bool:
        """Whether a Network terminal can be opened for this tab's session now
        (`reachstatus.shell_offer`)."""
        pty, client = self._pty(), self._client()
        return reachstatus.shell_offer(
            apilink.is_local(),
            {cap for cap in reachstatus.SHELL_CAPS if apilink.has(cap)},
            self._event,
            pty is not None and client is not None and client.state(pty)["net"] is True,
        )

    def lent_routes(self) -> list[str]:
        """The networks this device lends the tab's session, as last offered."""
        pty, client = self._pty(), self._client()
        return client.state(pty)["routes"] if pty is not None and client is not None else []

    def forget(self) -> None:
        """The pty is this tab's no more, or the connection is gone: nobody is
        known to serve, and no tick waits. (What is lent is the record's to
        say, which an exit and a lost connection have dropped already and a
        detach keeps.)"""
        self._event = None
        self._ahead_net = self._ahead = False
        self._restart_over()
        self.sync()

    def take_ahead(self) -> Ahead:
        """What the person ticked on the new-chat screen, for the session just
        started. Good once, and only while the chip shows and the box can be
        moved: a tick nobody can see or take back grants nothing."""
        shown = self.get_visible()
        ahead = Ahead(
            net=shown and self._ahead_net and self._net_look(upcoming=True).sensitive,
            exec=shown and self._ahead and self._commands.get_visible(),
        )
        self._ahead_net = self._ahead = False
        return ahead

    def read_networks(self) -> None:
        """Have this device's networks read anew: the chip is about to be
        looked at. What comes of it lands in a `sync`."""
        client = self._client()
        if client is not None:
            client.read_networks()

    # -- the drawing ------------------------------------------------------------

    def _lends(self) -> bool:
        pty, client = self._pty(), self._client()
        if pty is None:
            return self._ahead and self._upcoming()
        return client is not None and client.state(pty)["exec"] is True

    def _lends_net(self) -> bool:
        pty, client = self._pty(), self._client()
        if pty is None:
            return self._ahead_net and self._upcoming()
        return client is not None and client.state(pty)["net"] is True

    def _can_lend(self) -> bool:
        return (self._pty() is not None or self._upcoming()) and self._connected()

    def _connected(self) -> bool:
        return self._client() is not None and bool(getattr(apilink.current(), "connected", False))

    def _networks(self) -> list[str] | None:
        """What the session is lent, and until its first offer has gone out
        with the network on, or with it off, what it would be."""
        pty, client = self._pty(), self._client()
        if client is None:
            return None
        if pty is not None and self._lends_net():
            routes = client.state(pty)["routes"]
            if routes or client.offered_at(pty) is not None:
                return routes
        return client.networks()

    def _net_look(self, upcoming: bool) -> reachstatus.NetworkBox:
        """The Network box; *upcoming*: of the session a new-chat screen will
        start, or is just starting."""
        look = reachstatus.network_box(
            reachstatus.service_reach(),
            self._networks(),
            self._event,
            upcoming=upcoming,
            on=self._lends_net(),
        )
        if self._restarting:
            look = look._replace(restart=False)
        if self._connected() and (upcoming or self._pty() is not None):
            return look
        return look._replace(sensitive=False, restart=False)

    def sync(self) -> None:
        """Draw the chip and its popover from what is so now."""
        look = self._net_look(upcoming=self._pty() is None and self._upcoming())
        net, lends = self._lends_net(), self._lends()
        if self._pty() is None:
            net = net and look.sensitive  # `take_ahead` grants no other
        self._label.set_text(_("Client access") if lends else _("Client network"))
        self._label.set_visible(net or lends)
        now = "warning" if lends else "accent" if net else "dim-label"
        for css in ("dim-label", "accent", "warning"):
            if css == now:
                self._face.add_css_class(css)
            else:
                self._face.remove_css_class(css)
        self.set_tooltip_text(self._tooltip(net, lends) or _("Client access"))
        for box, handler, active in (
            (self._net_box, self._net_toggled, net),
            (self._box, self._toggled, lends),
        ):
            box.handler_block(handler)
            box.set_active(active)
            box.handler_unblock(handler)
        self._net_box.set_sensitive(look.sensitive)
        self._box.set_sensitive(self._can_lend())
        self._restart.set_visible(look.restart)
        _say(self._net_caption, look.caption)
        _say(self._open, reachstatus.connections_open(self._event))
        self._sync_note(self._net_note, "net", net)
        self._shell.set_visible(apilink.has(protocol.CAP_REACH_SHELL) and apilink.has(protocol.CAP_SHELLS))
        self._shell.set_sensitive(self.offers_shell())
        self._commands.set_visible(apilink.has(protocol.CAP_REACH) and apilink.has(protocol.CAP_REACH_EXEC))
        self._sync_note(self._note, "exec", lends)
        self._sync_log()

    def _tooltip(self, net: bool, lends: bool) -> str:
        if self._pty() is not None:
            return reachstatus.lent_sentences(
                {"net": net, "exec": lends, "routes": self._networks() or []},
                usable=reachstatus.starting(self._event) or (self._event or {}).get("ready") is not False,
            )
        lines = []
        if net:
            networks = ", ".join(self._networks() or [])
            lines.append(
                _("This session can reach {networks} through this device once it starts").format(
                    networks=networks
                )
            )
        if lends:
            lines.append(_("This session can run commands on this device once it starts"))
        return "\n".join(lines)

    def _sync_note(self, note: Gtk.Label, kind: str, lends: bool) -> None:
        """Who serves this *kind* of the session, under its box, when that is
        not this device."""
        pty, client = self._pty(), self._client()
        offered = client.offered_at(pty) if pty is not None and client is not None else None
        since = None if offered is None else time.monotonic() - offered
        device = str(getattr(apilink.current(), "device", "") or "")
        who, name = reachstatus.serving(self._event, lends, device, since, kind)
        text = ""
        if who == reachstatus.OTHER:
            text = _("Served by {device}").format(device=name) if name else _("Served by another device")
        elif who == reachstatus.WAITING and kind == "net":
            text = _("Not in effect: the service is passing no connections to this device")
        elif who == reachstatus.WAITING:
            text = _("Not in effect: the service is passing no commands to this device")
        _say(note, text)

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

    def _on_net_toggled(self, box: Gtk.CheckButton) -> None:
        """The person moved the Network switch, and nothing else does: `sync`
        holds this handler off while it draws. An untick is out of the record
        before anything else, so that no reconnect brings it back."""
        pty, client, memory = self._pty(), self._client(), self._memory()
        if pty is not None and client is not None:
            if memory is not None and not box.get_active():
                memory.forget_pty(pty, self._session())
            client.set_session(pty, self._session(), net=box.get_active())
            if memory is not None and box.get_active():
                memory.ticked(pty)
        elif self._can_lend():
            self._ahead_net = box.get_active()
        self.sync()

    def _open_after(self, opens: Callable[[], None]) -> None:
        """Close the popover, then have the tab open a terminal."""
        self.get_popover().popdown()

        def gone() -> bool:
            opens()
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(_POPDOWN_MS, gone)

    def _on_restart(self, _button: Gtk.Button) -> None:
        """Exit the CLI and resume it able to use a client's network. It
        lends nothing: the box is the person's to tick once it can be."""
        self.get_popover().popdown()
        pty, link = self._pty(), apilink.current()
        if pty is None or link is None or not apilink.has(protocol.CAP_REACH):
            return
        self._clicked_on = reachstatus.standing(self._event)
        link.send(
            {"t": "reach.restart", "pty": pty, "ready": True},
            weakly.fn(self, lambda chip, _reply: chip._on_restarting(pty)),
            weakly.fn(self, lambda chip, refusal: chip._on_toast(translate(refusal.msgid, refusal.details))),
        )

    def _on_restarting(self, pty: int) -> None:
        """The service took the restart: until it says how that goes, no other
        is offered (`reachstatus.RESTART_WAIT_S` at most: nothing is said of
        one the CLI never left for)."""
        if self._pty() == pty:
            self._restart_over()
            wait = int(reachstatus.RESTART_WAIT_S * 1000)
            self._restarting = GLib.timeout_add(wait, weakly.callback(self._restart_waited))
            self.sync()

    def _restart_waited(self) -> bool:
        self._restarting = 0
        self.sync()
        return GLib.SOURCE_REMOVE

    def _restart_over(self) -> None:
        if self._restarting:
            GLib.source_remove(self._restarting)
            self._restarting = 0

    def _on_toggled(self, box: Gtk.CheckButton) -> None:
        """The person moved the Commands switch; as `_on_net_toggled`, but it
        is remembered nowhere."""
        pty, client = self._pty(), self._client()
        if pty is not None and client is not None:
            client.set_session(pty, self._session(), exec_=box.get_active())
        elif self._can_lend():
            self._ahead = box.get_active()
        self.sync()

    # -- the clock of an open popover -------------------------------------------

    def _on_show(self, _popover: Gtk.Popover) -> None:
        self.sync()  # before it is measured
        self.read_networks()

    def _start_ticking(self) -> None:
        self.sync()
        if not self._ticker:
            self._ticker = GLib.timeout_add(_TICK_MS, weakly.callback(self._tick))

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


def _say(label: Gtk.Label, text: str) -> None:
    label.set_text(text)
    label.set_visible(bool(text))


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
