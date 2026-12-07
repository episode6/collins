# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`ConnectionManager`: how the client finds, starts and keeps its service.

Split-service spec §3.20, D5. A state machine, GTK-free, with every side
effect injectable so `tests/test_connection.py` drives it with fakes:

    find ──► start ──► wait ──► connect ──► connected
     ▲                                          │
     └──────────── backoff ◄──── lost ◄─────────┘

- **find**: the socket path for this app id (`api.server.socket_path`)
  and whether a service answers on it (`probe_socket`).
- **start**: when nothing answers, `systemctl --user start
  collins-service.service` where `systemctl` exists and the app id is the
  default (the unit the packages ship and `collins --install-desktop`
  installs; `Restart=on-failure` is systemd's), else spawn
  `collins-service --app-id <id>` detached (`start_new_session=True`), the
  fallback with no systemd (the debug instance, a check, the macOS port).
  A `systemctl` that fails (no unit installed) falls back to the spawn.
  The start is `--no-block`: `systemctl start` otherwise waits for the
  start job, which for a `Type=notify` unit is the whole startup (the
  login-shell capture, the store's first scan), and after a `stop` or a
  `service.restart` queues behind the deactivating unit's stop sequence
  (up to `STOP_BOUND_S`) — on a reconnect that is the window's main loop
  frozen with the banner unpainted. The wait that follows polls the
  socket anyway, so nothing is lost. What `--no-block` cannot report is a
  unit that starts and then dies (a stale `ExecStart` from an older
  `--install-desktop`, a service exiting 1): the start is "queued" and no
  socket ever appears. A **wait** that times out after a systemd start
  asks systemd for the unit's `ActiveState` and obeys the one rule in
  `ConnectionManager._timeout_ask`'s docstring: every wait is bounded,
  a unit still starting or stopping buys more time (at most
  `WAIT_EXTENSIONS_MAX` extensions in all), a unit that is up but
  unreachable or over marks systemd failed (`systemd_failed`), tells the
  owner once (`on_notice`: the service will run unmanaged), and every
  later start spawns `collins-service` itself (*fallback*) until a
  systemd-started service connects again, which clears the mark.
  `started_how` is this round's word alone: cleared at the top of every
  attempt, so a round that skipped the start never reads an older one's.
- **wait**: poll the socket every `POLL_MS` for up to `WAIT_S`, extended
  by the rule above; never longer than `WAIT_S * (WAIT_EXTENSIONS_MAX + 1)`
  plus one spawn's `WAIT_S`.
- **connect**: both channels and the hello (`SocketLink.connect`), the
  local proof from the client's own filesystem (`prove_local`), then the
  owner's `on_connected(first)` (the app binds the mirrors on the first,
  resets and refills them on a reconnect, and subscribes in both).
- **lost** (the link's `on_lost`): the owner's `on_lost` (the banner), then
  backoff 1, 2, 5, 10, 30 s and every 30 s after, each attempt a fresh
  find + start + wait + connect: a service that died is restarted by the
  client that notices (the unit's `Restart=on-failure` first).

`start_local()` runs the first connect synchronously at startup (no window
exists yet to show a banner); the reconnects run on the main loop through
the injected `schedule` (`GLib.timeout_add` in the app), never blocking
longer than one connect's handshake.

**Remote** (spec §3.24, PR-3.1): `start_remote(transport)` and
`switch(transport)` put a `sshforward.RemoteTransport` where find and
start were: *find* is the forward's local socket (`none` while no forward
runs), *start* is `ssh TARGET collins-service --print-socket` and then the
`-L` child, both bounded, and the forward's exit is this manager's `lost`
(the transport calls it, landed on the owner's loop). The same backoff
ladder follows, each attempt a fresh print-socket (which restarts a remote
service that died) and a fresh forward; a hello that failed over a live
forward tells the transport (`connect_failed`), so the next find says
`none` instead of looping on a socket ssh accepts and nobody answers. A
remote start can take the print-socket's 10 s, so on a reconnect it runs
on the owner's thread (`run_async`) and lands; the first connect at
startup blocks, as the local one does. `switch` is D2's one service at a
time: the owner has detached every tab first; the manager closes the link,
stops the old transport and goes down the lost road with no backoff. The
`local` proof fails over a forward by construction (D11). `last_error` is
the last reason given — a lost link's, a start's, a connect's — for the
"Reconnecting to <name>" banner's detail.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from . import APP_ID
from .api import protocol
from .api import server as api_server
from .i18n import N_

log = logging.getLogger(__name__)

UNIT = "collins-service.service"
POLL_MS = 100
WAIT_S = 10.0
BACKOFF_S = (1, 2, 5, 10, 30)
# How much of a reason the banner gets (`last_error`): ssh's line is cut to
# `sshforward.DETAIL_MAX` already; a link's or a handshake's error is not.
ERROR_MAX = 240

IDLE = "idle"
STARTING = "starting"
WAITING = "waiting"
CONNECTING = "connecting"
CONNECTED = "connected"
LOST = "lost"
# The service answered and speaks no protocol this client does (§3.21):
# no retry, the owner asks the person.
MISMATCH = "mismatch"

# How long a reconnect after a restart this client asked for waits for the
# old service to finish ending its sessions before it starts another.
RESTART_WAIT_S = 20.0


def _is_mismatch(exc: BaseException) -> bool:
    from .api.client import ProtocolMismatch

    return isinstance(exc, ProtocolMismatch)


def pid_is_alive(pid: int) -> bool:
    """Whether *pid* names a process that has not exited (a zombie counts
    as gone)."""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as fh:
            state = fh.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state not in ("Z", "X")


def service_pid(path: str) -> int | None:
    """The pid of the process listening on the service socket at *path*
    (the peer's credentials, SO_PEERCRED: the listener's at its listen),
    or None when nothing answers or it is another user's. What the
    mismatch dialog's *Restart service* stops, since a service that
    refused our hello serves no `service.restart`."""
    import socket
    import struct

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2.0)
            sock.connect(path)
            raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    except OSError:
        return None
    pid, uid, _gid = struct.unpack("3i", raw)
    if pid <= 0 or uid != os.getuid():
        return None
    return pid


def stop_service(path: str) -> int | None:
    """SIGTERM the service listening at *path* (its stop sequence ends the
    sessions, recorded to resume, and exits); returns its pid, None when
    there was nothing to stop."""
    import signal

    pid = service_pid(path)
    if pid is None:
        return None
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as exc:
        log.warning("connection: could not stop the service (pid %d): %s", pid, exc)
        return None
    return pid


def service_argv(app_id: str) -> list[str]:
    """How to run the service for *app_id*: the installed `collins-service`
    when there is one, else this interpreter on the module (a source
    checkout, `start-debug`)."""
    found = shutil.which("collins-service")
    if found:
        return [found, "--app-id", app_id]
    return [sys.executable, "-m", "collins.service.main", "--app-id", app_id]


def spawn_service(app_id: str, env: dict[str, str] | None = None) -> int:
    """Spawn the service detached; returns its pid. Raises OSError.

    Its stdio is its own: a detached service that inherited the window's
    stdout and stderr would hold them open after the window is gone (a
    harness reading the window's output never sees its end), so both go
    to the null device, unless ``COLLINS_LOG`` is set, when whoever set it
    wants the service's lines beside the window's."""
    env = dict(os.environ if env is None else env)
    output = None if env.get("COLLINS_LOG") else subprocess.DEVNULL
    proc = subprocess.Popen(
        service_argv(app_id),
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=output,
        stderr=output,
        env=env,
        close_fds=True,
    )
    return proc.pid


def systemctl_start(app_id: str) -> bool:
    """`systemctl --user start --no-block` the unit: True when the start
    job was queued. Only for the default app id (the unit runs the
    default). `--no-block` because the caller may be the main loop (see
    the module docstring); the wait polls the socket."""
    if app_id != APP_ID or shutil.which("systemctl") is None:
        return False
    try:
        result = subprocess.run(
            ["systemctl", "--user", "start", "--no-block", UNIT],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.info("systemctl --user start %s: %s", UNIT, exc)
        return False
    if result.returncode != 0:
        log.info("systemctl --user start %s failed: %s", UNIT, result.stderr.decode(errors="replace").strip())
        return False
    return True


def unit_state(app_id: str) -> str:
    """The unit's ``ActiveState`` (`systemctl --user show -p ActiveState
    --value`): ``active``, ``activating``, ``deactivating``, ``reloading``,
    ``inactive`` or ``failed``; ``""`` when systemctl is absent, errors or
    the id is not the default. Asked after a wait ran out on a systemd
    start, off the main loop."""
    if app_id != APP_ID or shutil.which("systemctl") is None:
        return ""
    try:
        result = subprocess.run(
            ["systemctl", "--user", "show", "-p", "ActiveState", "--value", UNIT],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.info("systemctl --user show %s: %s", UNIT, exc)
        return ""
    if result.returncode != 0:
        return ""
    word = result.stdout.decode(errors="replace").strip().split("\n")[0]
    return word if word.isalpha() else ""


# The rule a timed-out wait obeys (`ConnectionManager._timeout_ask`): how
# many extensions of WAIT_S one round may buy in all — about 90 s with
# WAIT_S 10, systemd's own default start and stop timeouts — and the
# three verdicts.
WAIT_EXTENSIONS_MAX = 9
EXTEND = "extend"  # the unit is still at it: another WAIT_S of polling
OVER = "over"  # this round is over, systemd still trusted: LOST / ConnectionLost
FAILED = "failed"  # the unit is over or unreachable: mark systemd failed, spawn from now on
UNIT_IN_PROGRESS = frozenset({"activating", "deactivating", "reloading"})


class StartCancelled(Exception):
    """Raised by a pump (`ConnectionManager.start_remote`'s) whose person
    gave up waiting: the first connect ends at once, its worker left to the
    transport's stop. A `--print-socket` run already under way is not
    killed (a plain subprocess on the worker): it ends on its own bound,
    and may still have started the remote service."""


class _Reach:
    """A pumped first connect in flight (`ConnectionManager._start_pumped`):
    whether the pump gave it up, and the word of a loss
    that landed while it ran (the forward's, when one came)."""

    def __init__(self) -> None:
        self.abandoned = False
        self.lost: str | None = None


@dataclass
class _Wait:
    """One round's wait: what the rule in `_timeout_ask` has already
    granted it."""

    extensions: int = 0  # WAIT_S extensions granted so far, every kind together
    active_seen: bool = False  # `active` has bought its one extension
    inactive_seen: bool = False  # `inactive` has had its grace round


# The owner's one word to the user when the fallback takes over (a msgid;
# the app translates it with `_()`).
FALLBACK_NOTICE = N_(
    "The Collins service is running unmanaged: its systemd unit failed. "
    "See journalctl --user -u collins-service.service"
)


def default_starter(app_id: str) -> str:
    """Start a service for *app_id* and say how: ``"systemd"``,
    ``"spawned"``. Raises OSError when neither way works."""
    if systemctl_start(app_id):
        return "systemd"
    return spawn_starter(app_id)


def spawn_starter(app_id: str) -> str:
    """Start a service for *app_id* by spawning it: the fallback once a
    systemd start was queued and no socket followed."""
    spawn_service(app_id)
    return "spawned"


# What a refused subscription says (spec D6): a failed connect, not a failed
# startup, on the first subscribe and on a reconnect's alike (the app
# translates it with `_()`).
SUBSCRIPTION_REFUSED = N_("The service refused the subscription")
RESUBSCRIBE_GONE = "the resubscribe found the link gone"


def resubscribe_refused_words(error: str | None) -> str:
    """Why a refused resubscribe is a lost link, whatever its code (§5 ruling
    32): the owner hands this to `lost`, so the banner goes up and the retry is
    scheduled, where a window left connected would sit on empty mirrors with no
    word. `gone` keeps its own words: that link is dead, the service refused
    nothing."""
    return RESUBSCRIBE_GONE if error == protocol.ERROR_GONE else SUBSCRIPTION_REFUSED


class ConnectionManager:
    """See the module docstring.

    *link* has `connect()`, `prove_local()`, `close()` and takes `on_lost`
    (a `SocketLink`); *find* answers ``(path, state)`` for the app id
    (`probe_socket`'s word); *start* starts a service; *schedule(ms, fn)*
    runs *fn* later on the owner's loop (*fn* returns False to stop);
    *sleep* and *now* are the clock. The owner hears `on_state(state)`,
    `on_connected(first)` and `on_lost(reason)`."""

    def __init__(
        self,
        app_id: str,
        link,
        *,
        find: Callable[[str], tuple[str, str]] | None = None,
        start: Callable[[str], str] | None = None,
        fallback: Callable[[str], str] | None = None,
        unit_state: Callable[[str], str] | None = None,
        schedule: Callable[[int, Callable[[], bool]], object] | None = None,
        run_async: Callable[[Callable[[], None]], None] | None = None,
        land: Callable[[Callable[[], None]], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], float] = time.monotonic,
        on_state: Callable[[str], None] | None = None,
        on_connected: Callable[[bool], None] | None = None,
        on_lost: Callable[[str], None] | None = None,
        on_notice: Callable[[str], None] | None = None,
        on_mismatch: Callable[[Exception], None] | None = None,
        cancel: Callable[[object], None] | None = None,
        pid_alive: Callable[[int], bool] | None = None,
    ) -> None:
        self.app_id = app_id
        self.link = link
        # The local service's find and start (the defaults, or what the
        # owner injected), kept so a switch back from a remote restores them.
        self._local_find = find or self._default_find
        self._local_start = start or default_starter
        self._local_fallback = fallback or spawn_starter
        self._find = self._local_find
        self._start = self._local_start
        self._fallback = self._local_fallback
        # The remote transport in use (sshforward.RemoteTransport), None
        # for the local service; and the last reason given for a loss, a
        # failed start or a failed connect (the banner's detail).
        self._transport = None
        self._last_error = ""
        self._unit_state = unit_state or globals()["unit_state"]
        self.on_notice = on_notice  # the owner's one-line word to the user (a toast)
        # Set when a systemd start was queued, the wait found no socket and
        # systemd says the unit is over (`inactive` / `failed`: a stale
        # ExecStart, an exit 1), which `--no-block` cannot report. Every
        # later start is the fallback, until a systemd-started service
        # connects again. A unit still `activating` or `deactivating` (a
        # slow cold start, a graceful stop ahead of the start job) is
        # trusted and waited for.
        self.systemd_failed = False
        self._schedule = schedule
        # A reconnect's handshake (up to CONNECT_TIMEOUT_S of waiting) runs
        # on a thread the owner provides and lands on its loop, so the
        # window keeps drawing its banner meanwhile; the first connect at
        # startup is synchronous, no window exists yet.
        self._run_async = run_async or self._thread
        self._land = land or (lambda fn: fn())
        # A pumped first connect (`_start_pumped`): `_reach` on the owner's
        # thread while its pump runs, and the same record in the worker's
        # thread-local, so that what the worker says lands on the owner's loop.
        self._reach: _Reach | None = None
        self._forward_word = ""  # the forward's word for a pumped reach's loss
        self._worker = threading.local()
        self._sleep = sleep
        self._now = now
        self.on_state = on_state
        self.on_connected = on_connected
        self.on_lost = on_lost
        self.on_mismatch = on_mismatch
        self._cancel = cancel
        self._pid_alive = pid_alive or pid_is_alive
        # The service a restart this client asked for is waiting on (its
        # pid), and how long the reconnect has waited for it to go.
        self._restart_pid: int | None = None
        self._restart_waited = 0
        self.state = IDLE
        self.path = ""
        self.started_how = ""  # "", "systemd" or "spawned": how this client started it
        self.attempts = 0  # reconnect attempts since the last loss
        # What `attempts` was as a connect landed, while the owner's
        # `on_connected` runs (`_land_connected`); None outside it.
        self._landing_attempts: int | None = None
        self.connected_once = False
        self.stopped = False
        # Each handshake is one attempt: a landing from an attempt the link
        # has lost since (or a newer attempt superseded) is ignored.
        self._generation = 0
        self._pending = None  # the scheduled retry, if the schedule hands one back
        link.on_lost = self._on_link_lost

    @staticmethod
    def _thread(fn: Callable[[], None]) -> None:
        import threading

        threading.Thread(target=fn, name="collins-reconnect", daemon=True).start()

    @property
    def last_error(self) -> str:
        """The last reason given (a loss, a failed start, a failed connect),
        bounded to `ERROR_MAX` for the banner."""
        return self._last_error

    @last_error.setter
    def last_error(self, reason: str) -> None:
        self._last_error = (reason or "")[:ERROR_MAX]

    def _cancel_pending(self) -> None:
        """Drop the scheduled retry or poll, if the owner's loop can."""
        if self._pending is not None and self._cancel is not None:
            try:
                self._cancel(self._pending)
            except Exception:
                pass
        self._pending = None

    @staticmethod
    def _default_find(app_id: str) -> tuple[str, str]:
        path = api_server.socket_path(app_id)
        return path, api_server.probe_socket(path)

    def _start_service(self) -> None:
        """Start the service the way this process still trusts: systemd (or
        the injected starter) until a systemd start was found over with no
        socket behind it, the spawn fallback from then on."""
        starter = self._fallback if self.systemd_failed else self._start
        self.started_how = starter(self.app_id)

    def _timeout_ask(self, wait: _Wait) -> tuple[str, str]:
        """**The rule every wait obeys.** A wait is `WAIT_S` of polling the
        socket. When it runs out:

        - A start that was not systemd's (a spawn, or none this round), or
          systemd already marked failed: the round is OVER.
        - Otherwise ask systemd for the unit's ActiveState (`unit_state`,
          one `systemctl show`; callers keep this off the main loop):
          - `activating` / `deactivating` / `reloading`: the unit is still
            at it (a slow cold start; a graceful stop of up to STOP_BOUND_S
            the start job is queued behind): EXTEND by one more WAIT_S —
            but at most `WAIT_EXTENSIONS_MAX` extensions in one round, of
            every kind together; past that the round is OVER (systemd is
            not blamed: LOST and the backoff on a reconnect, ConnectionLost
            at startup, never a hang).
          - `active`: EXTEND once (the socket may be a beat behind
            READY=1); a second `active` means the unit is up but
            unreachable at this client's path (its XDG_RUNTIME_DIR differs
            from the window's, its socket was removed): FAILED.
          - `inactive`: EXTEND once as a grace round (a restart's
            deactivating → inactive → activating moment); a second
            `inactive` is FAILED.
          - `failed`, or no answer (``""``): FAILED at once.
        - FAILED marks systemd failed for this process (`systemd_failed`,
          the owner told once): every later start is the spawn fallback,
          and the flock in the service settles any collision with a unit
          that comes up after all. The mark clears when a systemd-started
          service connects again.

        Returns ``(verdict, state)``; the caller applies the verdict on its
        own thread (`_mark_systemd_failed` runs the owner's notice, so on
        the main loop)."""
        if self.started_how != "systemd" or self.systemd_failed:
            return OVER, ""
        state = self._unit_state(self.app_id)
        if wait.extensions >= WAIT_EXTENSIONS_MAX:
            log.warning("connection: %s is %s after %d extensions; this round is over",
                        UNIT, state or "unknown", wait.extensions)
            return OVER, state
        if state in UNIT_IN_PROGRESS:
            wait.extensions += 1
            log.info("connection: %s is %s; waiting on (%d/%d)", UNIT, state, wait.extensions,
                     WAIT_EXTENSIONS_MAX)
            return EXTEND, state
        if state == "active":
            if not wait.active_seen:
                wait.active_seen = True
                wait.extensions += 1
                log.info("connection: %s is active with no socket at %s yet; one more wait", UNIT, self.path)
                return EXTEND, state
            log.warning("connection: %s is active but no socket at %s: up but unreachable", UNIT, self.path)
            return FAILED, state
        if state == "inactive" and not wait.inactive_seen:
            wait.inactive_seen = True
            wait.extensions += 1
            log.info("connection: %s is inactive; one grace wait for a restart's gap", UNIT)
            return EXTEND, state
        return FAILED, state

    def _mark_systemd_failed(self, state: str) -> None:
        """FAILED: the fallback from now on, the owner told once."""
        if self.systemd_failed:
            return
        log.warning("connection: %s started but no socket appeared (unit %s); spawning from now on",
                    UNIT, state or "unknown")
        self.systemd_failed = True
        if self.on_notice is not None:
            try:
                self.on_notice(FALLBACK_NOTICE)
            except Exception:
                log.exception("connection: on_notice failed")

    def _systemd_regained(self) -> bool:
        """Asked at a successful handshake, off the main loop: True when the
        service answering is systemd's — one this round's own systemd start
        brought up, or, while the mark is set, one found live that this
        client did not start and whose unit systemd reports `active` (the
        user repaired and restarted the unit by hand)."""
        if self.started_how == "systemd":
            return True
        if self.systemd_failed and self.started_how == "":
            return self._unit_state(self.app_id) == "active"
        return False

    def _connected_how(self, regained: bool) -> None:
        """Connected: a service systemd started earns systemd its trust back."""
        if regained and self.systemd_failed:
            log.info("connection: %s answers again; systemd starts from now on", UNIT)
            self.systemd_failed = False

    def _set_state(self, state: str) -> None:
        self.state = state
        reach = getattr(self._worker, "reach", None)
        if reach is not None:
            # Said on a pumped first connect's worker (`_start_pumped`): the
            # owner hears it on its own loop, never on this thread. A state
            # the manager has moved past by the landing, or one of a reach
            # the pump gave up, is stale there and dropped.
            if self.on_state is not None:
                self._land(
                    lambda: self._say_state(state)
                    if self.state == state and not reach.abandoned else None
                )
            return
        self._say_state(state)

    def _say_state(self, state: str) -> None:
        if self.on_state is not None:
            try:
                self.on_state(state)
            except Exception:
                log.exception("connection: on_state failed")

    # -- the first connect, blocking ---------------------------------------------------

    def start_local(self, wait_s: float = WAIT_S) -> None:
        """find → start → wait → connect, synchronously, for the local
        service. Raises `api.client.ConnectionLost` when no service can be
        reached, or OSError from the starter — the systemd-or-spawn one, or
        the spawn fallback taken once the unit was found over with no socket
        (`spawn_service` could not exec `collins-service`)."""
        self._use_transport(None)
        self._start_blocking(wait_s)

    def start_remote(self, transport, wait_s: float = WAIT_S, pump=None) -> None:
        """The same, synchronously, for a remote service behind *transport*
        (`sshforward.RemoteTransport`: `find`, `start`, `connect_failed`,
        `stop`, `name`). Raises `ConnectionLost` when the forward's socket
        never answered and `sshforward.ForwardError` (an OSError) when the
        print-socket run or the forward failed, with the person's word.

        With *pump* (`pump(done: threading.Event)`, the owner's "connecting"
        window running its own loop until *done* is set), the slow part —
        print-socket, the forward, the wait and the hello — runs on a worker
        thread so the calling thread's loop keeps drawing; every state change
        on the worker is handed to `land`, and the connect lands on the
        calling thread once the pump returns, as it does without one. A pump
        that raises (`StartCancelled`) ends the first connect at once."""
        self._use_transport(transport)
        try:
            if pump is None:
                self._start_blocking(wait_s)
            else:
                self._start_pumped(wait_s, pump)
        except StartCancelled:
            raise  # given up: no failure to word
        except Exception as exc:
            # The forward's own word, when it died under a pumped reach,
            # says more than what the reach ran into after it.
            self.last_error = self._forward_word or str(exc)
            raise
        finally:
            self._forward_word = ""

    @property
    def is_remote(self) -> bool:
        return self._transport is not None

    @property
    def transport(self):
        return self._transport

    def _use_transport(self, transport) -> None:
        """Put *transport*'s find and start where the local ones were (or
        the local ones back, for None); the old transport, if any, is
        stopped."""
        old = self._transport
        if old is not None and old is not transport:
            try:
                old.stop()
            except Exception:
                log.exception("connection: the old transport did not stop")
        self._transport = transport
        self.last_error = ""
        if transport is None:
            if old is not None:  # back from a remote: the local ones again
                self._find = self._local_find
                self._start = self._local_start
                self._fallback = self._local_fallback
        else:
            self._find = transport.find
            self._start = transport.start
            self._fallback = transport.start

    def switch(self, transport, reason: str = "switching connections") -> None:
        """Change services while running (D2: one at a time): the owner has
        detached every tab and will reset its mirrors on `on_connected`.
        The link is closed (no loss is reported for it), the old transport
        stopped, and the lost road taken at once, without backoff: find,
        start, wait, connect, the banner meanwhile."""
        if self.stopped:
            return
        self._cancel_pending()
        self._generation += 1  # a handshake or a start in flight is nobody's now
        self.link.close()
        self._use_transport(transport)
        self.attempts = 0
        self._restart_pid = None
        self._restart_waited = 0
        self._set_state(LOST)
        if self.on_lost is not None:
            try:
                self.on_lost(reason)
            except Exception:
                log.exception("connection: on_lost failed")
        self._retry()

    def _start_blocking(self, wait_s: float) -> None:
        self._connected_how(self._reach_blocking(wait_s))
        self._land_connected()

    def _start_pumped(self, wait_s: float, pump) -> None:
        """`_start_blocking` with its reach on a worker (`start_remote`'s
        *pump*). The pump returns when the worker is done; the worker's
        exception is raised here, on the calling thread."""
        from .api.client import ConnectionLost

        done = threading.Event()
        outcome: dict = {}
        record = _Reach()

        def run() -> None:
            self._worker.reach = record
            try:
                outcome["regained"] = self._reach_blocking(wait_s)
            except BaseException as exc:  # handed to the calling thread
                outcome["error"] = exc
            finally:
                done.set()

        # Held until the pump is over, not the worker: what the worker
        # landed is still being run by the pump's loop after it ends, and a
        # loss landing then is this reach's (`_on_link_lost`).
        self._reach = record
        try:
            threading.Thread(target=run, name="collins-first-connect", daemon=True).start()
            try:
                pump(done)
            except BaseException:
                # Given up: whatever the worker still says is nobody's, and
                # it stops at its next poll (`_wait_blocking`).
                record.abandoned = True
                raise
            done.wait()  # a pump that returned early (its window closed) still waits for the reach
        finally:
            self._reach = None
        if "error" in outcome:
            raise outcome["error"]
        if record.lost is not None or not getattr(self.link, "connected", True):
            # The link or the forward died after the hello but before the
            # landing: no connect lands on a dead link. The owner's question
            # follows, with the loss's word (`start_remote` keeps it).
            self.link.close()
            raise ConnectionLost(record.lost or "the connection closed as it opened")
        self._connected_how(outcome["regained"])
        self._land_connected()

    def _reach_blocking(self, wait_s: float) -> bool:
        """find → start → wait → hello, synchronously: everything of the
        first connect but its landing. Returns `_systemd_regained`'s word."""
        # A loss can land while the owner's startup dialog runs its own
        # loop (a forward that died under a failed first connect): the
        # retry it scheduled, or the start it has in flight, is nobody's
        # once a blocking connect begins, or its landing would connect a
        # second time behind this one.
        self._cancel_pending()
        self._generation += 1
        self.started_how = ""
        self.path, found = self._find(self.app_id)
        if found != "live":
            self._set_state(STARTING)
            self._start_service()
            self._set_state(WAITING)
            wait = _Wait()
            while not self._wait_blocking(wait_s):
                verdict, state = self._timeout_ask(wait)  # bounded: see the rule
                if verdict == EXTEND:
                    continue
                if verdict == OVER:
                    self._give_up(wait_s)
                # FAILED: the unit is over or unreachable. Spawn once, here,
                # and wait once more before giving up (a stale unit must not
                # block every launch; a hang never happens).
                self._mark_systemd_failed(state)
                self._set_state(STARTING)
                self._start_service()
                self._set_state(WAITING)
                if not self._wait_blocking(wait_s):
                    self._give_up(wait_s)
                break
        return self._hello()

    def _give_up(self, wait_s: float) -> None:
        from .api.client import ConnectionLost

        raise ConnectionLost(f"no service answered on {self.path} within {wait_s:.0f} s")

    def _wait_blocking(self, wait_s: float) -> bool:
        from .api.client import ConnectionLost

        deadline = self._now() + wait_s
        reach = getattr(self._worker, "reach", None)  # a pumped first connect's
        while self._now() < deadline:
            if reach is not None and reach.abandoned:
                raise ConnectionLost("given up")
            if reach is not None and reach.lost is not None:
                # The forward died under the wait: nothing will answer, and
                # the question can come now, with its word.
                raise ConnectionLost(reach.lost)
            self.path, found = self._find(self.app_id)
            if found == "live":
                return True
            self._sleep(POLL_MS / 1000)
        return False

    def _hello(self) -> bool:
        """The link's two channels and the hello on the found socket (any
        thread but the link's own); returns `_systemd_regained`'s word."""
        self._set_state(CONNECTING)
        self.link.path = self.path  # the socket find named: the local one's or the forward's
        self.link.connect()
        if self._transport is None:
            # The proof is this device's and names this device's service; over
            # a forward it would only be refused (D11): it never leaves.
            self.link.prove_local()
        return self._systemd_regained()

    def _land_connected(self) -> None:
        """A connect landed: connected, and the owner told. The ladder starts
        over, unless the owner loses the link from inside `on_connected` (a
        subscribe it was refused, §5 ruling 32): that is the same round failing,
        and a service refusing every time climbs the ladder as one that does not
        answer does, instead of a reconnect, its mirrors reset, once a second
        for ever."""
        first = not self.connected_once
        self.connected_once = True
        self._landing_attempts, self.attempts = self.attempts, 0
        self._set_state(CONNECTED)
        try:
            if self.on_connected is not None:
                self.on_connected(first)
        finally:
            self._landing_attempts = None

    # -- loss and reconnect, on the owner's loop ----------------------------------------

    def lost(self, reason: str) -> None:
        """The owner found the link dead (a resubscribe refused ``gone``),
        or the transport's forward ended: the same road as the link's own
        `on_lost`."""
        self._on_link_lost(reason, from_link=False)

    def _on_link_lost(self, reason: str, from_link: bool = True) -> None:
        if self.stopped:
            return
        reach = self._reach
        if reach is not None:
            # A pumped first connect is reaching (`_start_pumped`): a retry
            # scheduled here would connect a second time behind it. The
            # reach ends on the loss instead (its wait stops, a hello that
            # made it is not landed), and the forward's word, when it comes,
            # is kept for the question that follows.
            if not from_link and reason:
                reach.lost = self.last_error = self._forward_word = reason
            elif reach.lost is None:
                reach.lost = reason or "the connection closed"
            return
        if self.state == LOST:
            # Already lost: a second word for the same loss. Over a forward
            # the socket's close and the ssh child's exit (with its stderr's
            # last line, the word the person should read) land a beat
            # apart, in either order: the forward's word is taken whenever
            # it comes, the socket's never replaces it, and the state is
            # said again so the banner shows it. The retry already
            # scheduled stands.
            if not from_link and self._transport is not None and reason and reason != self.last_error:
                self.last_error = reason
                self._set_state(LOST)
            return
        if self._landing_attempts is not None:
            self.attempts = self._landing_attempts  # the same round: `_land_connected`
        self._generation += 1  # a handshake in flight is nobody's now
        # A poll chain still running from a WAITING round (the forward died
        # before it bound) is cancelled too: two chains would find the
        # retry's socket together and shake hands twice (S1 of PR 623's
        # review); `_poll` also stops on its own when the generation moved.
        self._cancel_pending()
        self.last_error = reason
        self._set_state(LOST)
        if self.on_lost is not None:
            try:
                self.on_lost(reason)
            except Exception:
                log.exception("connection: on_lost failed")
        self._retry_later()

    def backoff_s(self) -> float:
        index = min(self.attempts, len(BACKOFF_S) - 1)
        return float(BACKOFF_S[index])

    def _retry_later(self) -> None:
        if self.stopped or self._schedule is None:
            return
        delay = self.backoff_s()
        self.attempts += 1
        self._pending = self._schedule(int(delay * 1000), self._retry)

    def _retry(self) -> bool:
        """One reconnect attempt: find + start, then a polled wait that
        yields to the loop between polls."""
        self._pending = None
        if self.stopped or self.state == CONNECTED:
            return False
        self.started_how = ""  # this round's own word, or none when the start is skipped
        if self._old_service_alive():
            # The service this client restarted is still on its way out
            # (ending its sessions): look again in a beat, without
            # counting an attempt, for a bounded while.
            if self._restart_waited < RESTART_WAIT_S * 1000:
                self._restart_waited += POLL_MS * 5
                self._pending = self._schedule(POLL_MS * 5, self._retry)
                return False
            self._restart_pid = None
        self._restart_waited = 0
        self._generation += 1  # a start or a handshake still in flight is nobody's now
        try:
            self.path, found = self._find(self.app_id)
            if found != "live":
                self._set_state(STARTING)
                if self._transport is not None:
                    # A remote start runs ssh twice (up to the print-socket's
                    # 10 s): off the owner's loop, so the banner paints.
                    self._start_async()
                    return False
                self._start_service()
        except Exception as exc:
            self._start_failed(exc, None)
            return False
        self._set_state(WAITING)
        self._poll(self._now() + WAIT_S, _Wait(), self._generation)
        return False

    def _start_async(self) -> None:
        generation = self._generation

        def work() -> None:
            try:
                self._start_service()
            except Exception as exc:
                error = exc
                self._land(lambda: self._start_failed(error, generation))
                return
            self._land(lambda: self._started(generation))

        self._run_async(work)

    def _started(self, generation: int) -> None:
        if self.stopped or generation != self._generation or self.state != STARTING:
            return  # a loss, a switch or a newer attempt moved on meanwhile
        self._set_state(WAITING)
        self._poll(self._now() + WAIT_S, _Wait(), generation)

    def _start_failed(self, exc: BaseException, generation: int | None) -> None:
        if self.stopped or (generation is not None and generation != self._generation):
            return
        log.warning("connection: could not start the service: %s", exc)
        self._cancel_pending()
        self.last_error = str(exc)
        self._set_state(LOST)
        self._retry_later()

    def _poll(self, deadline: float, wait: _Wait, generation: int | None = None) -> bool:
        """One poll of the socket; at *deadline* the rule of `_timeout_ask`
        decides, asked off the main loop, and its verdict lands in
        `_timeout_verdict`. *generation* is the round this chain belongs
        to: a chain whose round a loss or a switch has ended stops here
        rather than finding the next round's socket beside it (S1)."""
        if self.stopped:
            return False
        self._pending = None  # the timer that ran this poll (if one did) is spent
        if generation is None:
            generation = self._generation
        elif generation != self._generation or self.state != WAITING:
            return False
        self.path, found = self._find(self.app_id)
        if found == "live":
            self._try_connect()
            return False
        if self._now() >= deadline:

            def ask() -> None:
                verdict, state = self._timeout_ask(wait)
                self._land(lambda: self._timeout_verdict(verdict, state, wait, generation))

            self._run_async(ask)
            return False
        self._pending = self._schedule(POLL_MS, lambda: self._poll(deadline, wait, generation))
        return False

    def _timeout_verdict(self, verdict: str, state: str, wait: _Wait, generation: int) -> None:
        if self.stopped or self.state != WAITING or generation != self._generation:
            return  # a loss or a newer attempt moved on meanwhile
        if verdict == EXTEND:
            self._poll(self._now() + WAIT_S, wait, generation)
            return
        if verdict == FAILED:
            self._mark_systemd_failed(state)  # the next attempt's start is the spawn fallback
        self._set_state(LOST)
        self._retry_later()

    def _try_connect(self) -> None:
        """The handshake on the owner's thread, the outcome on its loop."""
        self._set_state(CONNECTING)
        self._generation += 1
        generation = self._generation

        def handshake() -> None:
            try:
                self.link.path = self.path
                self.link.connect()
                if self._transport is None:
                    self.link.prove_local()  # never over a forward (D11): see _hello
                regained = self._systemd_regained()  # may ask systemctl: here, off the loop
            except Exception as exc:
                error = exc  # the except name is cleared before the landing runs
                self._land(lambda: self._connect_failed(error, generation))
                return
            self._land(lambda: self._connect_landed(generation, regained))

        self._run_async(handshake)

    def _connect_landed(self, generation: int | None = None, regained: bool = False) -> None:
        if self.stopped:
            return
        if generation is not None and generation != self._generation:
            return  # a newer attempt is under way
        if not getattr(self.link, "connected", True):
            # Lost between the handshake and this landing: the loss's own
            # retry is scheduled (or will be); nothing to celebrate.
            if self.state != LOST:
                self._set_state(LOST)
                self._retry_later()
            return
        self._connected_how(regained)
        self._land_connected()

    def _connect_failed(self, exc: Exception, generation: int | None = None) -> None:
        if self.stopped or (generation is not None and generation != self._generation):
            return
        if _is_mismatch(exc):
            # No retry speaks a protocol the service does not: the owner
            # asks the person (the mismatch dialog, §3.21).
            log.warning("connection: %s", exc)
            self._set_state(MISMATCH)
            if self.on_mismatch is not None:
                try:
                    self.on_mismatch(exc)
                except Exception:
                    log.exception("connection: on_mismatch failed")
            return
        log.warning("connection: connect failed: %s", exc)
        self.last_error = str(exc)
        if self._transport is not None:
            # The forward accepted and nobody answered the hello: the remote
            # service is gone; the next find says so and the start runs
            # --print-socket again, which brings it back.
            self._transport.connect_failed()
        self._set_state(LOST)
        self._retry_later()

    # -- a restart this client asked for (PR-1.12c) ------------------------------------

    def expect_restart(self, pid: int | None) -> None:
        """The service (*pid*, from `service.status`) was asked to restart:
        the next reconnect waits for that process to be gone before it
        starts another, so the two never share the state files."""
        self._restart_pid = pid if isinstance(pid, int) and pid > 0 else None

    def _old_service_alive(self) -> bool:
        pid = self._restart_pid
        if pid is None:
            return False
        if not self._pid_alive(pid):
            self._restart_pid = None
            return False
        return True

    def reconnect_now(self) -> None:
        """Try again at once (the mismatch dialog's *Restart service*, once
        the old service is gone): the lost path, with no backoff."""
        if self.stopped:
            return
        self._cancel_pending()
        self.attempts = 0
        self._set_state(LOST)
        self._retry()

    def stop(self) -> None:
        """The client is quitting: no more retries. A forward ends with the
        client (the remote service runs on)."""
        self.stopped = True
        self.link.on_lost = None
        self.link.close()
        if self._transport is not None:
            try:
                self._transport.stop()
            except Exception:
                log.exception("connection: the transport did not stop")
