# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""Whether the person at this client's desktop is away, told to the service.

The service runs `notify_command` (the push sink) when no client is
attached; it runs it too when every attached client says its person is
away (the `away` event). A client is away once its desktop has had no
keyboard or pointer input for the service's `notify_idle_minutes`; 0 turns
the rule off, so a client is never away.

The idle time is the compositor's, read every `POLL_S` seconds:
`org.gnome.Mutter.IdleMonitor.GetIdletime` on the session bus (GNOME).
Where nothing answers (another desktop, no session bus) the idle time is
unknown and the client is never away, so the command runs only with no
client attached, as before; once the bus says the monitor has no owner the
watch stops asking until the next connection (`reset`). `COLLINS_IDLE_SECONDS` stands in for the
compositor (a number of seconds, or ``none`` for unknown): the headless
wrapper sets ``none`` so a check never reads the real desktop's clock.

Gio only; nothing here imports GTK.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable

from gi.repository import Gio, GLib

log = logging.getLogger(__name__)

SETTING = "notify_idle_minutes"
POLL_S = 10
ENV = "COLLINS_IDLE_SECONDS"
_MUTTER = ("org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core",
           "org.gnome.Mutter.IdleMonitor", "GetIdletime")
_CALL_TIMEOUT_MS = 2000
# The bus's words for "nobody owns that name": no point asking again soon.
_NO_OWNER = ("org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.NameHasNoOwner",
             "org.freedesktop.DBus.Error.UnknownObject", "org.freedesktop.DBus.Error.UnknownMethod")


def minutes(value: object) -> int:
    """The setting as whole minutes, 0 (off) for anything that is not a
    non-negative number."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return max(0, int(value))


def is_away(idle_s: float | None, threshold_minutes: int) -> bool:
    """Away: the idle time is known and has reached a threshold that is on."""
    return idle_s is not None and threshold_minutes > 0 and idle_s >= threshold_minutes * 60


def idle_override() -> tuple[bool, float | None]:
    """``(True, seconds or None)`` when `COLLINS_IDLE_SECONDS` stands in
    for the compositor, ``(False, None)`` when it does not."""
    raw = os.environ.get(ENV)
    if raw is None:
        return False, None
    try:
        value = float(raw)
    except ValueError:
        return True, None
    return True, value if value >= 0 else None


class AwayWatch:
    """Polls the idle time and calls *send* with ``{"t": "away", "away": b}``
    whenever the verdict moves, and again after `reset` (a new connection
    starts not away on the service). *threshold* reads the setting's
    minutes; *connected* says whether the link is up; *bus* is the session
    bus to ask (the application's own; looked up once when None)."""

    def __init__(
        self,
        send: Callable[[dict], None],
        threshold: Callable[[], object],
        connected: Callable[[], bool] = lambda: True,
        bus: Gio.DBusConnection | None = None,
    ) -> None:
        self._send = send
        self._threshold = threshold
        self._connected = connected
        self._sent: bool | None = None
        self._source = 0
        self._bus: Gio.DBusConnection | None = bus
        self._bus_tried = bus is not None
        self._cancel: Gio.Cancellable | None = None
        # The monitor has no owner on this bus: unknown until `reset`.
        self._unanswered = False

    def start(self) -> None:
        if not self._source:
            self._source = GLib.timeout_add_seconds(POLL_S, self._tick, priority=GLib.PRIORITY_DEFAULT)
            self._tick()

    def stop(self) -> None:
        if self._source:
            GLib.source_remove(self._source)
            self._source = 0
        if self._cancel is not None:
            self._cancel.cancel()
            self._cancel = None

    def reset(self) -> None:
        """A new connection: the service has this client not away, so the
        next verdict is sent whatever it is, and it is read now."""
        self._sent = None
        self._unanswered = False
        if self._source:
            self._tick()

    # -- the poll ----------------------------------------------------------

    def _tick(self) -> bool:
        if not self._connected():
            return True
        threshold = minutes(self._threshold())
        if threshold <= 0:
            self._verdict(False)
            return True
        overridden, seconds = idle_override()
        if overridden:
            self._verdict(is_away(seconds, threshold))
            return True
        bus = None if self._unanswered else self._session_bus()
        if bus is None or self._cancel is not None:
            if bus is None:
                self._verdict(False)
            return True
        cancel = self._cancel = Gio.Cancellable()
        name, path, iface, method = _MUTTER
        bus.call(
            name, path, iface, method, None, GLib.VariantType.new("(t)"),
            Gio.DBusCallFlags.NO_AUTO_START, _CALL_TIMEOUT_MS, cancel,
            self._on_idletime, (threshold, cancel),
        )
        return True

    def _on_idletime(self, bus: Gio.DBusConnection, result: Gio.AsyncResult, data) -> None:
        threshold, cancel = data
        if cancel is self._cancel:
            self._cancel = None
        try:
            (idle_ms,) = bus.call_finish(result).unpack()
            seconds: float | None = idle_ms / 1000.0
        except GLib.Error as error:
            if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                return
            if Gio.DBusError.get_remote_error(error) in _NO_OWNER:
                log.info("away: no idle monitor on this desktop: %s", error.message)
                self._unanswered = True
            else:
                log.debug("away: no idle time: %s", error.message)
            seconds = None
        except Exception:
            log.exception("away: the idle time didn't read")
            seconds = None
        if cancel.is_cancelled():
            return  # stopped meanwhile
        self._verdict(is_away(seconds, threshold))

    def _session_bus(self) -> Gio.DBusConnection | None:
        if not self._bus_tried:
            self._bus_tried = True
            try:
                self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            except GLib.Error as error:
                log.info("away: no session bus: %s", error.message)
                self._bus = None
        return self._bus

    def _verdict(self, away: bool) -> None:
        if away == self._sent or not self._connected():
            return
        try:
            self._send({"t": "away", "away": away})
        except Exception:
            log.exception("away: the event didn't send")
            return
        self._sent = away
