# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""Client reach, the window's half: what this device lends a session, the
commands it runs for one and the connections it dials for one (the `reach`
family; the contract is docs/api/sessions.md's "Client reach", the design
`~/specs/collins/client-reach.md` §3.4.3, whose "A command's life and its
ends" is the rule book for everything below that starts or ends a process).

`ReachClient` is one per app, over the app's one `api.client.SocketLink`.
It holds what a person switched on per pty, sends the offers, and serves
the streams the service then opens on the reach channel. **This is the
trust boundary**: a remote service asks, and only what the person ticked at
this window, for that pty, checked again at each `reach.open`, lets a
command start or an address be dialled. Nothing is written to disk, and
nothing is switched on across a disconnect.

**What is lent outlives the tab.** A record is a pty's, not a tab's: it
stands while no tab shows the session, until the person takes it back, the
pty exits (`forget`), or the link goes. `on_change` is how the window keeps
that in sight with no chip to do it. One record is made with nobody ticking
anything: a session that a lent session starts is lent the same
(`child_started`), and that is decided here, off this device's own record of
the parent; the service only says whose child it is. **It stays the parent's to
lose**: what is taken back from a session is taken back from every session that
has it from there, so an agent cannot make a grant outlast the person's stop by
starting sessions. A switch the person moved on the child is the child's own,
and so is everything it has once the parent has ended.

Two kinds of stream are served: a command (`exec`), and a connection (`tcp`)
to an address inside the subnets the pty's last offer named. **Nothing in the
window turns a session's network on yet**, so none of the second is asked for
outside the tests.

**Threads.** One daemon thread, the reactor, reads and writes every
command's pipes and every connection's socket, starts the commands and the
guard, dials, sends the offers (reading this device's networks for each) and
opens the reach channel (which blocks: `SocketLink.open_reach`). The main
loop and the link's I/O thread only record and queue. The exception is the
end of a stream asked for from outside the reactor (a switch turned off, a
session over, the channel or the link down, the quit): a command's `SIGHUP`
goes out, and a connection is shut down, on the caller's own thread before the
call returns, and the `SIGKILL` behind the first has a timer of its own, so
none of them ever waits for a reactor that is inside a connect. Nor for one
that waits for a new guard's answer, which takes milliseconds. On a device too
slow for that the reactor stands still for `GUARD_START_S`, on each try
(`GUARD_RETRY_S`): no other stream's bytes move, and a `reach.close` from the
service waits.

**The channel is opened again** when it closes alone while an offer needs
it: at once if it had been open for `REACH_STEADY_S`, else on the same
schedule as an open that failed (`REACH_RETRY_S`), so that a service that
accepts and closes is not asked in a loop.

**A command is its process group**, whose id is the leader's pid. The
leader is left a zombie until the group has had its last signal: while it is
one the kernel gives its number to nobody, so no signal can reach a
stranger. A command ends cleanly when its leader has exited and both its
pipes are at their end; what it left running in the background by then is
not this module's (as after `ssh host command`). Any other end is a
`SIGHUP` to the group at once and a `SIGKILL` `REACH_KILL_S` later, always.

**A connection's socket is closed by the reactor and by nothing else.** Every
other thread only shuts it down (`_cut_locked`), which ends it for the device
at the far end and leaves the number the reactor watches its own. That holds
for one the service closed with `eof` too, while the last of its bytes are
still being written: a link that goes then cuts the rest short.

**The guard** is for a window that dies without ending what it runs: a
process of its own (`reachguard`), one per app from the first command on,
told each command's group as it starts and that the group is over **before**
its leader is reaped. When the window's end of its pipe closes, and only the
window has one, it ends what is still listed. No command starts without one.
The reactor starts it, starts it again when it is lost, and says every
command's start; the quit's thread says only the ends of what it reaps, and
closes the pipe. A guard that is given up on is killed before its pipe is
closed: one that was merely stopped would read the end of a living window.
While a command runs with none to be had, another is tried for on
`GUARD_RETRY_S`, whatever the link does.

**Locks.** `_lock` guards the records, the logs, the epochs and the schedule;
`_commands_lock` the tables of processes and of connections, and the guard's
pipes, which are written under it and never block. Neither is held while the other is taken,
or while anything blocks.

GTK-free, and it imports no GLib: tests/test_reach_client.py runs it on a
fake link, real processes and real sockets.
"""

from __future__ import annotations

import errno
import ipaddress
import logging
import os
import queue
import select
import selectors
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Collection

from . import apilink, reachguard, reachroutes
from .api import protocol

log = logging.getLogger(__name__)

# From a group's SIGHUP to its SIGKILL.
REACH_KILL_S = 2.0
# When a reach channel that did not open, or closed young, is tried again,
# for as long as an offer needs it: after the first of these, then every one
# of the last. An open that succeeds does not start this over; a channel that
# stayed open for `REACH_STEADY_S` does as it closes, and is opened again at
# once. So a service that closes every channel it accepts is asked for one
# about every 10 s, not in a loop.
REACH_RETRY_S = (2.0, 10.0)
REACH_STEADY_S = 10.0
# How often a command whose kill has yet to be reaped is looked at, and one
# whose leader still runs where the kernel has no pidfd to wait on. Nothing
# ticks otherwise.
TICK_S = 0.05
# How often `shutdown` looks at what it hung up, and how long it waits for
# the reactor.
SHUTDOWN_POLL_S = 0.02
SHUTDOWN_JOIN_S = 1.0
# How long a guard that was started may take to say so, and how long the quit
# waits for it to go.
GUARD_START_S = 2.0
GUARD_EXIT_S = 1.0
# When a guard that could not be started is tried for again, while a command
# runs without one: after the first of these, then every one of the last.
GUARD_RETRY_S = (2.0, 10.0)
# How long a dial may take: inside the `REACH_DIAL_S` the service waits.
DIAL_S = 8.0
# How long a connection the service closed cleanly may go without taking any
# of the bytes still held for it.
FLUSH_S = 10.0
# How long this device's networks, once read, are not read again: a session and
# those it started are offered them in one go.
ROUTES_FRESH_S = 1.0
# How often they are looked at while a session is lent the network: a laptop
# that changes its Wi-Fi stops lending the old one.
ROUTES_CHECK_S = 15.0
# What a dial that failed is refused with; any other failure is an `error`.
_DIAL_REASONS = {
    errno.ECONNREFUSED: "refused",
    errno.EHOSTUNREACH: "unreachable",
    errno.ENETUNREACH: "unreachable",
}
# An address no device has (TEST-NET-1): a kernel that binds it binds anything,
# and cannot be asked which addresses are its own.
_NOBODYS = "192.0.2.1"
_KINDS = frozenset({"net", "exec"})
_LOG_ARG_MAX = 200
# How much of an argv its row of the log keeps, in characters: an open may
# carry megabytes, and a row stays until the link goes.
_ROW_ARGV_MAX = 2000


class _Record:
    """What this device offers one pty's session, as the person last said."""

    __slots__ = ("session_id", "net", "grant", "routes", "offered_at", "lender", "inherited")

    def __init__(self) -> None:
        self.session_id: str | None = None
        self.net = False
        # Commands: None is off. On, an object made when it was switched on,
        # so that a command being started can tell "still on" from "off and
        # on again since".
        self.grant: object | None = None
        # The subnets of the last offer that went out: what an address is
        # held to. Empty while the network is off.
        self.routes: list[str] = []
        # When the offer that says all this went out (monotonic); None while
        # it waits for the reach channel to open, or to fail to.
        self.offered_at: float | None = None
        # The pty whose session started this one, and what this one has from
        # it still ("net", "exec"): on, and never set here by the person.
        self.lender: int | None = None
        self.inherited: set[str] = set()

    def switches(self) -> tuple[bool, bool]:
        """(its network, its commands): whether each is on."""
        return self.net, self.grant is not None

    def lends(self) -> str:
        """What is on, by the stronger of the two: "exec", "net" or ""."""
        return "exec" if self.grant is not None else "net" if self.net else ""


def _offer_of(pty_id: int, record: _Record) -> tuple:
    """`_offer`'s arguments, as *record* has it now."""
    return pty_id, record, record.net, record.grant is not None


class _Command:
    """One process group this device runs for a stream. Its fields after
    `popen` are guarded by `ReachClient._commands_lock`."""

    __slots__ = (
        "pid", "pty", "stream", "popen", "row", "hung_up_at", "killed", "finished", "listed", "timer",
    )  # fmt: skip

    def __init__(self, popen: subprocess.Popen, pty: int, stream: int, row: dict) -> None:
        self.pid = popen.pid
        self.pty = pty
        self.stream = stream
        self.popen = popen  # held until it is reaped: a dropped Popen reaps its child
        self.row = row  # its line of the pty's log
        self.hung_up_at: float | None = None  # ended: SIGHUP went out then
        self.killed = False  # ... and the SIGKILL has too: it may be reaped
        self.finished = False  # it ended cleanly: never signalled any more
        self.listed = False  # the guard there is now was told of it, and not yet that it is over
        self.timer: threading.Timer | None = None


class _ExitWatch:
    """A pidfd of the child *pid*, which reads ready once it has exited
    (reaped or not; what it exited with is `_leader_exit`'s to read). The
    parts of a pipe's file object the reactor uses. Raises as `pidfd_open`."""

    __slots__ = ("_fd", "closed")

    def __init__(self, pid: int) -> None:
        self._fd = os.pidfd_open(pid)
        self.closed = False

    def fileno(self) -> int:
        return self._fd

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            os.close(self._fd)


class _Connection:
    """The socket of one connection this device dials, as the selector watches
    it. `cut` and the socket's end are guarded by `ReachClient._commands_lock`."""

    __slots__ = ("pty", "host", "sock", "cut")

    def __init__(self, pty: int, host: str, sock: socket.socket) -> None:
        self.pty = pty
        self.host = host
        self.sock = sock
        self.cut = False  # ended from outside the reactor, which has yet to close it

    def fileno(self) -> int:
        return self.sock.fileno()

    @property
    def closed(self) -> bool:
        return self.sock.fileno() < 0


class _Stream:
    """One stream (the reactor's alone): what a command's and a connection's
    have in common."""

    __slots__ = ("id", "epoch", "sent", "window", "held", "held_bytes", "eof_in", "received", "credited")

    def __init__(self, stream: int, epoch: int) -> None:
        self.id = stream
        self.epoch = epoch
        self.sent = 0  # bytes sent to the service: the next frame's offset
        self.window = protocol.REACH_WINDOW  # what the service still takes
        self.held: deque[bytes] = deque()  # the service's bytes not yet written on
        self.held_bytes = 0
        self.eof_in = False  # the service will send no more
        self.received = 0
        self.credited = 0

    @property
    def over(self) -> bool:
        """Whether it was ended from outside the reactor."""
        raise NotImplementedError


class _CommandStream(_Stream):
    __slots__ = ("command", "stdin", "outputs", "exit_watch", "exit_code")

    def __init__(self, stream: int, epoch: int, command: _Command) -> None:
        super().__init__(stream, epoch)
        self.command = command
        popen = command.popen
        self.stdin = popen.stdin  # None once closed
        # The command's outputs still open, each with the flag its bytes carry.
        self.outputs = {popen.stdout: 0, popen.stderr: protocol.FLAG_REACH_ERR}
        self.exit_watch: _ExitWatch | None = None  # the leader's pidfd, until it says the leader exited
        self.exit_code: int | None = None  # the leader exited, with this

    @property
    def over(self) -> bool:
        return self.command.hung_up_at is not None


class _ConnectionStream(_Stream):
    __slots__ = ("connection", "open", "eof_out", "shut", "due")

    def __init__(self, stream: int, epoch: int, connection: _Connection) -> None:
        super().__init__(stream, epoch)
        self.connection = connection
        self.open = False  # connected, and the service told so
        self.eof_out = False  # the far end will send no more, and the service was told
        self.shut = False  # nothing more goes to the far end, and it was told
        # When it is given up (monotonic): the dial, or the last bytes of one
        # the service has closed. None in between.
        self.due: float | None = None

    @property
    def over(self) -> bool:
        return self.connection.cut


class ReachClient:
    """See the module docstring. *link* is the app's `SocketLink`;
    *is_local()* and *has_family(cap)* are `apilink`'s, injected; *routes()*
    is the subnets this device offers when a session's network is on, asked
    for at each such offer, on the reactor: it may take its time."""

    def __init__(
        self,
        link,
        *,
        is_local: Callable[[], bool],
        has_family: Callable[[str], bool],
        routes: Callable[[], list[str]] = lambda: [],
        log_size: int = 50,
    ) -> None:
        self._changed: Callable[[int | None], None] = lambda _pty: None
        self._link = link
        self._is_local = is_local
        self._has_family = has_family
        self._routes = routes
        self._log_size = log_size
        self._lock = threading.Lock()
        self._records: dict[int, _Record] = {}
        self._logs: dict[int, deque[dict]] = {}
        # What an event or a frame off the reach channel is stamped with as
        # it arrives; moved when the channel closes and when the link goes,
        # so nothing queued before either is acted on after it.
        self._epoch = 0
        # Moved when the link goes alone: what a retry is held to.
        self._link_epoch = 0
        self._retry_at: float | None = None
        self._retry_step = 0
        # When the reach channel that is open was opened (monotonic).
        self._opened_at: float | None = None
        self._stopped = False
        # This device's networks as last read (None before the first read), when
        # that was (None: read them anew, whatever the time), and a count of the
        # times that was said, for a read that was under way.
        self._networks: list[str] | None = None
        self._networks_at: float | None = None
        self._networks_dropped = 0
        # When they are next looked at; None while no session has the network.
        self._check_at: float | None = None
        self._commands_lock = threading.Lock()
        self._commands: dict[int, _Command] = {}
        self._connections: set[_Connection] = set()  # dialled, or about to be, and not yet closed
        # The guard there is (`_start_guard`), its two pipes in it; None
        # before the first command and between a loss and the next.
        self._guard_held: subprocess.Popen | None = None
        self._guard_closed = False  # the quit is over: none is started any more
        self._guard_lost: str | None = None  # why one was given up, until the reactor has seen to it
        self._guards_to_reap: list[subprocess.Popen] = []
        # The reactor: started by the first thing queued to it.
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._wake_lock = threading.Lock()
        self._wake_fds: tuple[int, int] | None = None
        self._selector: selectors.BaseSelector | None = None
        self._streams: dict[int, _Stream] = {}
        # The connections the service has closed with bytes still held for
        # them: over on the wire, so their numbers are free.
        self._flushing: set[_ConnectionStream] = set()
        self._guard_pipe = None  # the guard's output, as the selector watches it
        # The next try for a guard; None unless a command runs without one.
        self._guard_retry_at: float | None = None
        self._guard_retry_step = 0
        self._told_unsure = False  # the log has it that this device cannot tell its own addresses
        link.on_reach_event = self.on_event
        link.on_reach_frame = self.on_frame
        link.on_reach_closed = self.reach_closed
        link.on_down = self.link_lost

    # ---- the window's side (the main loop) -----------------------------------

    def on_change(self, callback: Callable[[int | None], None]) -> None:
        """Call *callback* with a pty's id each time what it is lent moves
        (its network, its commands, the subnets an offer named) or its record
        goes, and with None when a `read_networks` found other networks than
        `networks` had: on whatever thread did it, with no lock held, once per
        change. One callback, the app's, which lands it on the main loop and
        reads `lent` there."""
        self._changed = callback

    def networks(self) -> list[str] | None:
        """This device's networks as they were last read, for an offer or by
        `read_networks`; None before the first time. For a surface to show:
        what a session may reach is `state`'s `routes`."""
        with self._lock:
            return None if self._networks is None else list(self._networks)

    def read_networks(self) -> None:
        """Have `networks` read anew, behind this call, which never waits.
        `on_change`'s callback hears None if that moved it. Offers nothing."""
        if not self._has_family(protocol.CAP_REACH) or self._is_local():
            return
        with self._lock:
            if self._stopped:
                return
        self._queue(self._read_networks)

    def routes_changed(self) -> None:
        """The person's own list of networks was written: every session lent
        the network is offered it as it is now, and a connection outside it
        ends. Behind this call, which never waits; any thread."""
        if not self._has_family(protocol.CAP_REACH) or self._is_local():
            return
        with self._lock:
            if self._stopped:
                return
            self._drop_networks_locked()
            self._check_at = time.monotonic()
        self._wake()

    def _tell(self, *ptys: int | None) -> None:
        for pty in ptys:
            try:
                self._changed(pty)
            except Exception:
                log.exception("reach client: the word of a change was not taken")

    def set_session(
        self, pty_id: int, session_id: str | None, *, net: bool | None = None, exec_: bool | None = None
    ) -> None:
        """What this device offers *pty_id*'s session from now on: *net* its
        network, *exec_* its machine; None leaves one as it was. The offer
        goes out behind this call, which never waits; the subnets it names are
        read then, and `state` has them from then on. Commands switched off
        are hung up before it returns, and connections cut. What goes off here
        goes off in every session that has it from this one, and what is said
        here of a kind, on or off, makes that kind this session's own. Nothing
        at all happens
        for a client on the service's own machine or a service without the
        family; and with the link down both read off, whatever was asked, and
        no record is kept of it."""
        self._set(pty_id, session_id, net, exec_)

    def child_started(self, event: dict) -> None:
        """A `reach` event off the service. One with a `parent` names a
        session that the parent's session has just started, and it is lent
        what the parent is: decided on this device's own record of the
        parent, which must have something on, and never for a pty that has a
        record already, whatever that one says. Any other event does nothing
        here."""
        if event.get("parent") is not None:
            self._set(event["pty"], event.get("session"), None, None, parent=event["parent"])

    def _set(
        self,
        pty_id: int,
        session_id: str | None,
        net: bool | None,
        exec_: bool | None,
        parent: int | None = None,
    ) -> None:
        """`set_session`, the one place a record is made or moved. With
        *parent*, what is asked is what the parent's record has: read in the
        same step as the child's is made, so that nothing is lent from a
        parent whose access has just ended. What it takes from a record goes
        from those that inherited it in that same step too, so no child being
        made slips between."""
        if not self._has_family(protocol.CAP_REACH) or self._is_local():
            return
        with self._lock:
            if self._stopped:
                return
            held = self._records.get(pty_id)
            connected = self._link.connected
            if parent is not None:
                lender = self._records.get(parent)
                if held is not None or not connected or lender is None or not lender.lends():
                    return
                net, exec_ = lender.net, lender.grant is not None
            before = held.switches() if held is not None else (False, False)
            if connected:
                record = self._records.setdefault(pty_id, _Record())
                record.session_id = session_id
                record.offered_at = None
                asked = {"net": net, "exec": exec_}
                if parent is not None:
                    record.lender = parent
                    record.inherited = {kind for kind, on in asked.items() if on}
                else:
                    record.inherited -= {kind for kind, on in asked.items() if on is not None}
                if net is not None:
                    record.net = net is True
                if exec_ is False:
                    record.grant = None
                elif exec_ is True and record.grant is None:
                    record.grant = object()
                if not record.net:
                    record.routes = []
                after = record.switches()
            else:
                self._records.pop(pty_id, None)
                self._logs.pop(pty_id, None)
                after = (False, False)
            off = {kind for kind, on in zip(("net", "exec"), after, strict=True) if not on}
            heirs = self._take_from_heirs(pty_id, off)
            offers = [_offer_of(pty, self._records[pty]) for pty in (pty_id, *heirs)] if connected else []
            epoch = self._link_epoch
        self._hang_up(pty_id, off)
        for pty, lost in heirs.items():
            self._hang_up(pty, lost)
        for offer in offers:
            self._queue(lambda offer=offer: self._offer(epoch, *offer))
        if after != before or (held is not None and not connected):
            self._tell(pty_id)
        self._tell(*heirs)

    def _take_from_heirs(self, lender: int, kinds: set[str]) -> dict[int, set[str]]:
        """*kinds* ("net", "exec") went off in *lender*'s record: turn them off
        in every record that has them from it, and in those that have them from
        one of these. Which ptys lost what. `_lock` is held."""
        lost: dict[int, set[str]] = {}
        taken = [(lender, kinds)]
        for source, gone in taken:  # (it grows: a child's own children follow)
            for pty, record in self._records.items():
                if record.lender != source or not (mine := record.inherited & gone):
                    continue
                record.inherited -= mine
                if "net" in mine:
                    record.net, record.routes = False, []
                if "exec" in mine:
                    record.grant = None
                record.offered_at = None
                lost[pty] = mine
                taken.append((pty, mine))
        return lost

    def has(self, pty_id: int) -> bool:
        """Whether anything was said of *pty_id* on this connection, be it
        that it is lent nothing."""
        with self._lock:
            return pty_id in self._records

    def lent(self) -> dict[int, str]:
        """Every pty this device lends something now: "exec" when commands
        are on, "net" for its network alone."""
        with self._lock:
            return {pty: record.lends() for pty, record in self._records.items() if record.lends()}

    def state(self, pty_id: int) -> dict:
        """What this device offers *pty_id*'s session now. `routes` is what
        the last offer named, so it is empty until the first with the network
        on has gone out."""
        with self._lock:
            record = self._records.get(pty_id)
            if record is None:
                return {"net": False, "exec": False, "routes": []}
            return {"net": record.net, "exec": record.grant is not None, "routes": list(record.routes)}

    def offered_at(self, pty_id: int) -> float | None:
        """When the service was sent what `state` says (monotonic), None
        while that is still to come: the service's answer can only be
        expected from then on, however long the channel took to open."""
        with self._lock:
            record = self._records.get(pty_id)
            return None if record is None else record.offered_at

    def commands(self, pty_id: int) -> list[dict]:
        """The commands run for *pty_id*'s session, oldest first: when, the
        argv (a long one cut, `_kept_argv`), and the exit status (None while
        it runs). In memory only."""
        with self._lock:
            return [{**row, "argv": list(row["argv"])} for row in self._logs.get(pty_id, ())]

    def forget(self, pty_id: int) -> None:
        """The pty is over (it exited, or its tab's close ends it): what it
        was offered is off, its log goes and its streams end. Sends nothing
        (the service forgets an offer with its pty). Never for a detach.
        Nobody took anything back, so the sessions that have something from
        this one keep it, as their own."""
        with self._lock:
            held = self._records.pop(pty_id, None)
            self._logs.pop(pty_id, None)
            for record in self._records.values():
                if record.lender == pty_id:
                    record.lender = None
                    record.inherited.clear()
        self._hang_up(pty_id)
        if held is not None:
            self._tell(pty_id)

    def link_lost(self) -> None:
        """The connection to the service is over: every stream ends, and
        every record held by pty goes, since a pty's number means nothing on
        the next connection. Any thread, any number of times; never blocks.
        The link's `on_down`, so it runs where the loss is found."""
        with self._lock:
            held = list(self._records)
            self._records.clear()
            self._logs.clear()
            self._epoch += 1
            self._link_epoch += 1
            self._retry_at = None
            self._retry_step = 0
            self._opened_at = None
            self._drop_networks_locked()
        self._hang_up(None)
        self._tell(*held)

    def shutdown(self) -> None:
        """The app is quitting: `link_lost`, then stay until every command
        has ended, which takes `REACH_KILL_S` at most (and no time to speak
        of unless one ignores the hangup): nobody will be here later to send
        the kill. Then the reactor stops, and the guard, which has nothing
        left to do. A second call does nothing."""
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
        self.link_lost()
        while any(self._still_dying()):
            time.sleep(SHUTDOWN_POLL_S)
        self._kill_everything()
        with self._wake_lock:
            thread = self._thread
        if thread is not None:
            self._jobs.put(None)
            self._wake()
            thread.join(SHUTDOWN_JOIN_S)
            # A command whose start was under way when the records went is
            # hung up by the reactor itself; its kill is due here too.
            self._kill_everything()
        self._dismiss_guard()

    # ---- the link's side (its I/O thread) ------------------------------------

    def on_event(self, event: dict) -> None:
        """A `reach.open`, `reach.credit` or `reach.close` off the channel."""
        handler = {
            "reach.open": self._opened,
            "reach.credit": self._credited,
            "reach.close": self._closed,
        }.get(event.get("t"))
        if handler is not None:
            self._queue_stamped(lambda epoch: handler(epoch, event))

    def on_frame(self, stream: int, flags: int, data: bytes) -> None:
        """A `TAG_REACH` frame off the channel."""
        self._queue_stamped(lambda epoch: self._frame(epoch, stream, flags, data))

    def reach_closed(self) -> None:
        """The reach channel closed by itself, the link still up (D23): its
        streams are over, the offers stand, and it is opened again, at once
        or on the schedule (`_channel_closed`). Every stream there is came
        over it (the next channel is not asked for yet), and is ended here:
        the reactor may be inside an open."""
        with self._lock:
            if self._stopped:
                return
            self._epoch += 1
            link_epoch = self._link_epoch
            opened_at, self._opened_at = self._opened_at, None
        steady = opened_at is not None and time.monotonic() - opened_at >= REACH_STEADY_S
        self._hang_up(None)
        self._queue(lambda: self._channel_closed(link_epoch, steady))

    def _queue_stamped(self, job: Callable[[int], None]) -> None:
        with self._lock:
            if self._stopped:
                return
            epoch = self._epoch
        self._queue(lambda: job(epoch))

    # ---- the one place a command starts --------------------------------------

    @staticmethod
    def _spawn(argv: list[str]) -> subprocess.Popen:
        """Start *argv* as this device's user: no shell, no terminal, in the
        home folder, with the window's environment, as the leader of a
        session and so of a process group of its own. Raises what `Popen`
        does. Every command goes through here, and only `_run_command`,
        which has checked that the person allows it, calls it."""
        return subprocess.Popen(
            argv,
            bufsize=0,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=os.path.expanduser("~"),
            start_new_session=True,
            close_fds=True,
        )

    # ---- the guard -----------------------------------------------------------

    def _have_guard(self) -> bool:
        """A guard that runs, started if need be (reactor)."""
        with self._commands_lock:
            guard = self._guard_held
            if guard is not None and guard.poll() is not None:
                self._lose_guard_locked("it exited")
                guard = None
        return guard is not None or self._start_guard()

    def _start_guard(self, again: bool = False) -> bool:
        """Start the guard and tell it of every command that runs. False,
        with nothing left of it, when there is none to be had. The one place
        a guard starts, on the reactor alone and with none held. *again* is
        the schedule's try, whose failure was said in the log already."""
        failed = logging.DEBUG if again else logging.WARNING
        self._log_loss()
        with self._commands_lock:
            if self._guard_closed:
                return False
        try:
            guard = subprocess.Popen(
                [sys.executable, "-I", reachguard.__file__],
                bufsize=0,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd="/",
                start_new_session=True,
                close_fds=True,
            )
        except Exception as exc:
            log.log(failed, "reach client: the guard did not start: %s", type(exc).__name__)
            return False
        ready = _says_ok(guard.stdout.fileno())
        os.set_blocking(guard.stdin.fileno(), False)
        os.set_blocking(guard.stdout.fileno(), False)
        why, told = None, 0
        with self._commands_lock:
            self._guard_held = guard
            if self._guard_closed or not ready:
                self._lose_guard_locked("the window is quitting" if ready else "it did not say so in time")
            else:
                for command in self._commands.values():
                    if not (command.finished or command.killed or self._list_locked(command)):
                        break  # lost again
                told = sum(command.listed for command in self._commands.values())
            if self._guard_held is None:
                why, self._guard_lost = self._guard_lost, None
        self._watch_guard()
        if why is not None:
            log.log(failed, "reach client: the guard did not start: %s", why)
            return False
        log.info("reach client: the guard runs (pid %s), told of %s running", guard.pid, told)
        return True

    def _list_locked(self, command: _Command) -> bool:
        """Tell the guard of *command*: from here on it ends with the window."""
        started = reachguard.start_time(command.pid) or 0
        command.listed = self._tell_guard_locked(b"+ %d %d\n" % (command.pid, started))
        return command.listed

    def _unlist_locked(self, command: _Command) -> None:
        """Tell the guard that *command*'s group is over, once. Always before
        its leader is reaped: a number that was let go of can be another's."""
        if command.listed:
            command.listed = False
            self._tell_guard_locked(b"- %d\n" % command.pid)

    def _tell_guard_locked(self, line: bytes) -> bool:
        """One whole line to the guard, or none of it (it is far shorter than
        a pipe writes at once); a guard that does not take it is lost."""
        if self._guard_held is None:
            return False
        try:
            os.write(self._guard_held.stdin.fileno(), line)
        except OSError as exc:  # a full pipe (it is stopped) or a broken one
            self._lose_guard_locked(type(exc).__name__)
            return False
        return True

    def _lose_guard_locked(self, why: str) -> None:
        """Give up on the guard there is. The kill comes first: to one that
        still lives, the end of its pipe says that this window died."""
        guard, self._guard_held = self._guard_held, None
        guard.kill()
        guard.stdin.close()
        guard.stdout.close()
        if guard.poll() is None:
            self._guards_to_reap.append(guard)
        for command in self._commands.values():
            command.listed = False
        self._guard_lost = why

    def _watch_guard(self) -> None:
        """Have the selector watch the guard there is and no other."""
        with self._commands_lock:  # (the quit closes these pipes on its own thread)
            pipe = self._guard_held.stdout if self._guard_held is not None else None
            if pipe is self._guard_pipe:
                return
            if self._guard_pipe is not None:
                self._selector.unregister(self._guard_pipe)
            self._guard_pipe = pipe
            if pipe is not None:
                self._selector.register(pipe, selectors.EVENT_READ, self._guard_readable)

    def _guard_readable(self) -> None:
        """The guard says nothing after its `ok`: this is its end."""
        with self._commands_lock:
            guard = self._guard_held
            if guard is None or guard.stdout is not self._guard_pipe:
                return
            try:
                ended = not os.read(guard.stdout.fileno(), 4096)
            except BlockingIOError:
                return
            if ended:
                self._lose_guard_locked("it ended")

    def _see_to_guard(self) -> None:
        """While a command runs without a guard, however that came about:
        another, at once after a loss, then on the schedule until one starts
        or nothing runs. With nothing running the next command starts it."""
        self._watch_guard()
        lost = self._log_loss()
        with self._commands_lock:
            running = sum(not (c.finished or c.killed) for c in self._commands.values())
            needed = running and self._guard_held is None and not self._guard_closed
        with self._lock:
            quitting = self._stopped
        if not needed or (quitting and not lost):
            self._guard_retry_at = None
            self._guard_retry_step = 0
            return
        first = self._guard_retry_at is None
        if not first and time.monotonic() < self._guard_retry_at:
            return
        if (lost or not first) and self._start_guard(again=not lost):
            self._guard_retry_at = None
            self._guard_retry_step = 0
            return
        wait = GUARD_RETRY_S[min(self._guard_retry_step, len(GUARD_RETRY_S) - 1)]
        self._guard_retry_step += 1
        self._guard_retry_at = time.monotonic() + wait
        if first:
            log.warning("reach client: %s running without a guard until one starts", running)

    def _log_loss(self) -> bool:
        """Whether a guard was given up since the last call, said in the log."""
        with self._commands_lock:
            why, self._guard_lost = self._guard_lost, None
        if why is not None:
            log.warning("reach client: the guard was lost: %s", why)
        return why is not None

    def _dismiss_guard(self) -> None:
        """The quit's last step: the end of its pipe, with nothing listed,
        and the guard goes at once. One that still has a group to end (a
        leader that could not be reaped in the quit's time) is left to it."""
        with self._commands_lock:
            self._guard_closed = True
            guard, self._guard_held = self._guard_held, None
            if guard is not None:
                guard.stdin.close()
                guard.stdout.close()
                self._guards_to_reap.append(guard)
            going, self._guards_to_reap = self._guards_to_reap, []
        deadline = time.monotonic() + GUARD_EXIT_S
        for guard in going:
            try:
                guard.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                log.info("reach client: the guard (pid %s) is left to finish", guard.pid)

    # ---- the streams' ends (any thread) --------------------------------------

    def _hang_up(self, pty_id: int | None, kinds: Collection[str] = _KINDS) -> None:
        """End every stream of *kinds* ("exec", "net") that *pty_id* has (that
        any pty has when None) from outside the reactor: a command's SIGHUP and
        a connection's cut now, on this thread; the reactor then lets go of the
        streams."""
        with self._commands_lock:
            commands = self._commands.values() if "exec" in kinds else ()
            connections = self._connections if "net" in kinds else ()
            doomed = [one for one in (*commands, *connections) if pty_id is None or one.pty == pty_id]
            for one in doomed:
                if isinstance(one, _Connection):
                    self._cut_locked(one)
                else:
                    self._hang_up_locked(one)
        if doomed:
            self._wake()

    @staticmethod
    def _cut_locked(connection: _Connection) -> None:
        """End *connection* for the device at its far end, a dial under way
        included, and leave closing it to the reactor."""
        if not connection.cut:
            connection.cut = True  # first: an end of file read after this is no device's word
            try:
                connection.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # not dialled yet (and it will not be), or over by itself

    def _hang_up_locked(self, command: _Command) -> None:
        """SIGHUP to the group, and a SIGKILL behind it whatever comes of
        the first: a leader that dies of the hangup can leave members that
        ignored it. Ending a command twice does nothing the second time."""
        if command.hung_up_at is not None or command.finished:
            return
        command.hung_up_at = time.monotonic()
        _signal_group(command.pid, signal.SIGHUP)
        timer = threading.Timer(REACH_KILL_S, self._kill, (command,))
        timer.daemon = True
        try:
            timer.start()
        except RuntimeError:  # no thread to be had: the grace is what goes, not the kill
            self._kill_locked(command)
        else:
            command.timer = timer

    def _kill(self, command: _Command) -> None:
        with self._commands_lock:
            self._kill_locked(command)
        self._wake()

    @staticmethod
    def _kill_locked(command: _Command) -> None:
        if command.killed or command.finished:
            return
        # Before `killed` is set nothing reaps the leader, so the group's
        # number is still its own.
        _signal_group(command.pid, signal.SIGKILL)
        command.killed = True

    def _reap_locked(self, command: _Command) -> bool:
        """Reap a leader whose group has had its last signal, without
        waiting for it, the guard told first. True when it is gone from the
        table."""
        if _leader_exit(command.pid) is None:
            return False  # still listed: should the window die now, the guard ends it
        self._unlist_locked(command)
        status = command.popen.poll()
        if status is None:
            return False
        self._commands.pop(command.pid, None)
        command.row["code"] = _exit_status(status)
        return True

    def _still_dying(self) -> list[_Command]:
        """The hung-up commands whose leader still runs inside its grace."""
        now = time.monotonic()
        with self._commands_lock:
            return [
                command
                for command in self._commands.values()
                if command.hung_up_at is not None
                and not command.killed
                and now - command.hung_up_at < REACH_KILL_S
                and _leader_exit(command.pid) is None
            ]

    def _kill_everything(self) -> None:
        """The quit's last word: SIGKILL to every group that has not had
        one, its leader gone or not, and the leaders reaped."""
        with self._commands_lock:
            for command in self._commands.values():
                self._hang_up_locked(command)
                self._kill_locked(command)
                if command.timer is not None:
                    command.timer.cancel()
        deadline = time.monotonic() + SHUTDOWN_JOIN_S
        while True:
            with self._commands_lock:
                for command in [c for c in self._commands.values() if c.killed or c.finished]:
                    self._reap_locked(command)
                left = bool(self._commands)
            if not left or time.monotonic() >= deadline:
                return
            time.sleep(SHUTDOWN_POLL_S / 4)

    # ---- the reactor: its loop -----------------------------------------------

    def _queue(self, job: Callable[[], None]) -> None:
        """Run *job* on the reactor, behind everything queued before it."""
        self._jobs.put(job)
        with self._wake_lock:
            if self._thread is None:
                read, write = os.pipe()
                os.set_blocking(read, False)
                os.set_blocking(write, False)
                self._wake_fds = (read, write)
                self._thread = threading.Thread(
                    target=self._run, args=(read,), name="collins-reach", daemon=True
                )
                self._thread.start()
        self._wake()

    def _wake(self) -> None:
        with self._wake_lock:
            if self._wake_fds is not None:
                try:
                    os.write(self._wake_fds[1], b"\0")
                except BlockingIOError:
                    pass  # it is awake already

    def _run(self, wake_fd: int) -> None:
        self._selector = selectors.DefaultSelector()
        self._selector.register(wake_fd, selectors.EVENT_READ, None)
        running = True
        try:
            while running:
                try:
                    running = self._turn(wake_fd)
                except Exception:
                    # Whatever it was, no stream runs on unwatched.
                    log.exception("reach client: the reactor failed; ending its streams")
                    for stream in self._every_stream():
                        self._guard(self._end, stream)
                    time.sleep(TICK_S)  # one that keeps failing does not spin
        finally:
            for stream in self._every_stream():
                self._guard(self._end, stream)
            with self._wake_lock:
                fds, self._wake_fds = self._wake_fds, None
                for fd in fds or ():
                    os.close(fd)
            self._selector.close()

    def _turn(self, wake_fd: int) -> bool:
        """One turn of the loop. False when the reactor is to stop."""
        self._watch_guard()
        ready = self._selector.select(self._patience())
        # The ends asked for from outside first: nothing more is read from,
        # written to or sent for a stream that was ended there.
        self._drop_ended()
        for key, _mask in ready:
            if key.data is None:
                try:
                    while os.read(wake_fd, 4096):
                        pass
                except BlockingIOError:
                    pass
                continue
            if callable(key.data):  # the guard's
                self._guard(key.data)
                continue
            stream, move = key.data
            pipe = key.fileobj
            if self._is_live(stream) and not pipe.closed:
                if pipe in self._selector.get_map():  # (this turn may have stopped watching it)
                    self._step(stream, move, pipe)
        while True:
            # (Before each: what is asked for after an edit is held to it.)
            self._guard(self._follow_networks)
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                break
            if job is None:
                return False
            self._guard(job)
        self._look_at_leaders()
        self._give_up()
        self._reap()
        self._guard(self._see_to_guard)
        self._guard(self._retry)
        return True

    def _patience(self) -> float | None:
        """How long the loop may sleep: a tick while there is a process that
        has to be looked at, until the channel's next try or the guard's, the next
        look at the networks or a connection is given up, or until it is
        woken."""
        waits = []
        with self._commands_lock:
            if self._guards_to_reap or any(c.killed or c.finished for c in self._commands.values()):
                waits.append(TICK_S)
        if any(s.exit_code is None and s.exit_watch is None for s in self._command_streams()):
            waits.append(TICK_S)
        waits += [max(0.0, s.due - time.monotonic()) for s in self._connection_streams() if s.due is not None]
        if self._guard_retry_at is not None:
            waits.append(max(0.0, self._guard_retry_at - time.monotonic()))
        with self._lock:
            if self._retry_at is not None:
                waits.append(max(0.0, self._retry_at - time.monotonic()))
            if (check_at := self._next_check_locked()) is not None:
                waits.append(max(0.0, check_at - time.monotonic()))
        return min(waits) if waits else None

    def _guard(self, call: Callable, *args) -> None:
        try:
            call(*args)
        except Exception:
            log.exception("reach client: %s failed", getattr(call, "__qualname__", call))

    def _step(self, stream: _Stream, move: Callable, *args) -> None:
        """One thing done for *stream*; what it did not expect ends it."""
        try:
            move(stream, *args)
        except Exception:
            log.exception("reach client: stream %s failed", stream.id)
            self._end(stream, "error")

    def _every_stream(self) -> list[_Stream]:
        return [*self._streams.values(), *self._flushing]

    def _command_streams(self) -> list[_CommandStream]:
        return [s for s in self._streams.values() if isinstance(s, _CommandStream)]

    def _connection_streams(self) -> list[_ConnectionStream]:
        return [s for s in self._every_stream() if isinstance(s, _ConnectionStream)]

    def _is_live(self, stream: _Stream) -> bool:
        return self._streams.get(stream.id) is stream or stream in self._flushing

    # ---- the reactor: offers and the channel ---------------------------------

    def _current_routes(self) -> list[str]:
        """This device's networks, as an offer may name them: those of the last
        read for `ROUTES_FRESH_S`, then read again. The one place that reads
        them, on the reactor, which may take `2 * reachroutes.DETECT_S`."""
        with self._lock:
            at, dropped = self._networks_at, self._networks_dropped
            if at is not None and time.monotonic() - at < ROUTES_FRESH_S:
                return list(self._networks or ())
        try:
            routes = [str(network) for network in reachroutes.parse_routes(self._routes())]
        except Exception:
            log.exception("reach client: this device's networks could not be read")
            routes = []
        with self._lock:
            self._networks = routes
            # One dropped while it was being made is old already.
            self._networks_at = time.monotonic() if dropped == self._networks_dropped else None
        return list(routes)

    def _drop_networks_locked(self) -> None:
        """Whatever was read, or is being read, is not what the next one gets."""
        self._networks_at = None
        self._networks_dropped += 1

    def _read_networks(self) -> None:
        before = self.networks()
        if self._current_routes() != before:
            self._tell(None)

    def _next_check_locked(self) -> float | None:
        """When this device's networks are looked at next: never while no
        session is lent them."""
        if not any(record.net for record in self._records.values()):
            self._check_at = None
        elif self._check_at is None:
            self._check_at = time.monotonic() + ROUTES_CHECK_S
        return self._check_at

    def _follow_networks(self) -> None:
        """Look at the networks when that is due, and offer them anew to each
        session whose last offer named others."""
        with self._lock:
            due = self._next_check_locked()
            if due is None or time.monotonic() < due:
                return
            self._check_at = time.monotonic() + ROUTES_CHECK_S  # (first: an edit meanwhile is due again)
        routes = self._current_routes()
        with self._lock:
            epoch = self._link_epoch
            behind = [(pty, one) for pty, one in self._records.items() if one.net and one.routes != routes]
        for pty_id, record in behind:
            self._guard(self._offer, epoch, pty_id, record, None, None, routes)

    def _offer(
        self,
        epoch: int,
        pty_id: int,
        record: _Record,
        net: bool | None,
        exec_: bool | None,
        routes: list[str] | None = None,
    ) -> None:
        """Send an offer, the channel its streams would come on opened
        first. One that fails to open costs the offer nothing: the service
        keeps it, and serves nobody by it until the channel is there. An
        offer for a pty forgotten since, or for a link that went, is not
        sent: the service has forgotten it by the same end.

        An offer of the network reads what that is now, and from here on that
        and nothing else can be dialled: a connection to an address it no
        longer holds ends, as it does on the service when the offer is there.

        An offer nobody asked for (`_follow_networks`: *net* and *exec_* None,
        with the *routes* it read) says the switches as they are at the last
        moment, never as they were when it began: nothing at all with the
        network off by then, since the offer that says that is behind this
        one."""
        asked = net is not None
        if not apilink.has(protocol.CAP_REACH) or not self._stands(pty_id, record):
            return
        if (net or exec_ or not asked) and not self._open_channel():
            self._retry_later(epoch, first=True)
        if routes is None:
            routes = self._current_routes() if net else []
        moved = False
        with self._lock:
            if self._records.get(pty_id) is not record:
                return  # (the open, or the reading, can have outlived either)
            if not record.net:
                if not asked:
                    return
                routes = []  # switched off since: the offer that says so is behind this one
            elif net or not asked:
                moved, record.routes = record.routes != routes, routes
        if net or not asked:
            networks = [ipaddress.IPv4Network(route) for route in routes]
            for stream in self._connection_streams():
                if stream.connection.pty == pty_id and _inside(stream.connection.host, networks) is None:
                    self._guard(self._end, stream)
        with self._lock:
            stands = self._records.get(pty_id) is record
            if not asked:
                net, exec_ = record.switches()
                stands = stands and net
        if stands:
            self._link.send_event(
                {"t": "reach.offer", "pty": pty_id, "net": net, "routes": routes, "exec": exec_}
            )
            with self._lock:
                record.offered_at = time.monotonic()
        if moved:
            self._tell(pty_id)

    def _open_channel(self) -> bool:
        """`SocketLink.open_reach`, with the time it opened noted. Never
        raises: an offer waits behind it, and a retry is owed for a False."""
        opened = False
        try:
            opened = self._link.open_reach()
            with self._lock:
                # It can have closed before this line: then `reach_closed`
                # found no stamp (it closed young) and none is left for the
                # next one. The link reads closed before it says so, so
                # whichever of the two takes the lock first, no stamp
                # outlives its channel.
                if opened and self._opened_at is None and self._link.reach_open:
                    self._opened_at = time.monotonic()
        except Exception:
            log.exception("reach client: opening the reach channel failed")
        return opened

    def _stands(self, pty_id: int, record: _Record) -> bool:
        with self._lock:
            return self._records.get(pty_id) is record

    def _retry_later(self, epoch: int, first: bool) -> None:
        with self._lock:
            if epoch != self._link_epoch or (first and self._retry_at is not None):
                return
            if first:
                self._retry_step = 0
            self._schedule_locked()

    def _schedule_locked(self) -> None:
        """The next try, after the schedule's next delay."""
        wait = REACH_RETRY_S[min(self._retry_step, len(REACH_RETRY_S) - 1)]
        self._retry_step += 1
        self._retry_at = time.monotonic() + wait

    def _retry(self) -> None:
        with self._lock:
            if self._retry_at is None or time.monotonic() < self._retry_at:
                return
            self._retry_at = None
        self._reopen(first=False)

    def _reopen(self, first: bool) -> None:
        """Open the channel if an offer needs it; on a failure, later."""
        with self._lock:
            epoch = self._link_epoch
            needed = any(record.net or record.grant is not None for record in self._records.values())
        if needed and self._link.connected and not self._open_channel():
            self._retry_later(epoch, first)

    def _channel_closed(self, link_epoch: int, steady: bool) -> None:
        """End the streams of a channel that closed alone and see to the
        next. One that was *steady* starts the schedule over, its first try
        now; one that closed young counts as a try that failed."""
        with self._lock:
            epoch = self._epoch
        for stream in self._every_stream():
            if stream.epoch != epoch:
                self._guard(self._end, stream)
        with self._lock:
            if link_epoch != self._link_epoch:
                return  # the link went as well: the next one has its own schedule
            if steady:
                self._retry_at = None  # whatever was scheduled
                self._retry_step = 0
            elif self._retry_at is None:
                self._schedule_locked()
        if steady:
            self._reopen(first=True)

    # ---- the reactor: a stream's life ----------------------------------------

    def _opened(self, epoch: int, event: dict) -> None:
        """`reach.open`: the person's switches are read here, at this
        moment, and nowhere else is anything started."""
        stream, pty_id = event.get("stream"), event.get("pty")
        with self._lock:
            if epoch != self._epoch:
                return  # its channel is gone, and the service's stream with it
            record = self._records.get(pty_id)
            net = record is not None and record.net
            grant = record.grant if record is not None else None
        known = self._streams.get(stream)
        if known is not None and (known.epoch != epoch or known.over):
            self._end(known)  # over already, and its number another connection's now
            known = None
        if known is not None:
            log.warning("reach client: a reach.open for stream %s, which is live: dropped", stream)
        elif event.get("kind") == protocol.REACH_TCP:
            address = self._may_dial(epoch, pty_id, event.get("host"))
            if address is None:
                self._refuse(stream, "policy" if net else "disabled")
            else:
                self._dial(epoch, stream, pty_id, address, event.get("port"))
        elif event.get("kind") != protocol.REACH_EXEC:
            self._refuse(stream, "error")
        elif grant is None:
            self._refuse(stream, "disabled")
        elif not _is_argv(event.get("argv")):
            self._refuse(stream, "error")
        else:
            self._run_command(epoch, stream, pty_id, grant, list(event["argv"]))

    def _run_command(self, epoch: int, stream_id: int, pty_id: int, grant: object, argv: list[str]) -> None:
        shown = repr(argv[0][:_LOG_ARG_MAX])
        if not self._have_guard():
            self._refuse(stream_id, "error")
            return
        if not self._allowed(epoch, pty_id, grant):
            return  # a guard takes a moment to start: switched off, or its channel gone, meanwhile
        try:
            popen = self._spawn(argv)
        except Exception as exc:  # OSError, ValueError (a NUL, a surrogate), anything: no command
            log.warning("reach client: pty %s: %s did not start: %s", pty_id, shown, type(exc).__name__)
            self._refuse(stream_id, "error")
            return
        row = {"at": time.time(), "argv": _kept_argv(argv), "code": None}
        command = _Command(popen, pty_id, stream_id, row)
        with self._commands_lock:
            self._commands[command.pid] = command
            listed = self._list_locked(command)
        stream = _CommandStream(stream_id, epoch, command)
        self._streams[stream_id] = stream
        if not listed and not self._start_guard():  # (which tells it of this one with the rest)
            self._end(stream)
            self._refuse(stream_id, "error")
            return
        # In the table now, so an end asked for from outside finds it; one
        # asked for while it was starting is found here.
        with self._lock:
            record = self._records.get(pty_id)
            allowed = record is not None and record.grant is grant and epoch == self._epoch
            if allowed:
                self._logs.setdefault(pty_id, deque(maxlen=self._log_size)).append(row)
        if not allowed:
            self._end(stream)
            return
        log.info("reach client: stream %s: pty %s runs %s (pid %s)", stream_id, pty_id, shown, popen.pid)
        self._step(stream, self._begin)

    def _allowed(self, epoch: int, pty_id: int, grant: object) -> bool:
        """Whether *grant*, read when a command was asked for, still stands,
        the channel it was asked on with it."""
        with self._lock:
            record = self._records.get(pty_id)
            return record is not None and record.grant is grant and epoch == self._epoch

    def _begin(self, stream: _CommandStream) -> None:
        for pipe in (stream.stdin, *stream.outputs):
            os.set_blocking(pipe.fileno(), False)
        stream.exit_watch = _watch_exit(stream.command.pid)
        if stream.exit_watch is not None:
            self._selector.register(stream.exit_watch, selectors.EVENT_READ, (stream, self._leader_exited))
        if not self._send_result(stream.id, True):
            self._end(stream)
            return
        self._watch_outputs(stream)

    def _refuse(self, stream: int, reason: str) -> None:
        log.info("reach client: stream %s refused: %s", stream, reason)
        self._send_result(stream, False, reason)

    def _send_result(self, stream: int, ok: bool, reason: str = "") -> bool:
        if not apilink.has(protocol.CAP_REACH):
            return False
        return self._link.send_reach_event(
            {"t": "reach.result", "stream": stream, "ok": ok, "reason": reason}
        )

    def _of(self, epoch: int, stream: object) -> _Stream | None:
        """The live stream an event or a frame stamped *epoch* names; one
        that was ended from outside is live no more."""
        found = self._streams.get(stream)
        return None if found is None or found.epoch != epoch or found.over else found

    # -- the command's output, to the service

    def _watch_outputs(self, stream: _CommandStream) -> None:
        """Read the command's outputs while the service's window has room,
        and leave them in their pipes, which stops the command, while not."""
        watched = self._selector.get_map()
        for pipe in stream.outputs:
            if stream.window > 0 and pipe not in watched:
                self._selector.register(pipe, selectors.EVENT_READ, (stream, self._read_output))
            elif stream.window <= 0 and pipe in watched:
                self._selector.unregister(pipe)

    def _read_output(self, stream: _CommandStream, pipe) -> None:
        room = min(protocol.REACH_FRAME_MAX, stream.window)
        if room <= 0:
            return  # its other output took the last of the window this turn
        try:
            data = os.read(pipe.fileno(), room)
        except BlockingIOError:
            return
        if not data:
            self._selector.unregister(pipe)
            pipe.close()
            del stream.outputs[pipe]
            return  # (`_look_at_leaders` ends the stream once the leader has exited)
        offset = stream.sent
        stream.sent += len(data)
        stream.window -= len(data)
        flags = stream.outputs[pipe]
        if not self._link.send_reach_frame(stream.id, flags, offset, data):
            self._end(stream)
            return
        self._watch_outputs(stream)

    def _credited(self, epoch: int, event: dict) -> None:
        stream = self._of(epoch, event.get("stream"))
        if stream is not None:
            stream.window = min(protocol.REACH_WINDOW, stream.window + event.get("bytes", 0))
            connection = isinstance(stream, _ConnectionStream)
            self._step(stream, self._watch_socket if connection else self._watch_outputs)

    # -- the service's bytes, to the command's stdin or the connection

    def _frame(self, epoch: int, stream_id: int, flags: int, data: bytes) -> None:
        stream = self._of(epoch, stream_id)
        if stream is not None:
            self._step(stream, self._take, flags, data)

    def _take(self, stream: _Stream, flags: int, data: bytes) -> None:
        if isinstance(stream, _ConnectionStream) and not stream.open:
            return  # nothing is sent on a stream before its `reach.result`
        if stream.eof_in or len(data) > protocol.REACH_FRAME_MAX:
            self._end(stream, "error")
            return
        if stream.received - stream.credited + len(data) > protocol.REACH_WINDOW:
            self._end(stream, "window")
            return
        stream.received += len(data)
        if data:
            stream.held.append(data)
            stream.held_bytes += len(data)
        if flags & protocol.FLAG_REACH_EOF:
            stream.eof_in = True
        if isinstance(stream, _ConnectionStream):
            self._move_socket(stream)
        else:
            self._write_stdin(stream)

    @staticmethod
    def _write_held(stream: _Stream, fd: int) -> bool:
        """Write on to *fd* as much of what is held as it takes: whether that
        was anything. Raises what `os.write` does, but for a full one."""
        moved = False
        while stream.held:
            try:
                written = os.write(fd, stream.held[0])
            except BlockingIOError:
                break
            if written == len(stream.held[0]):
                stream.held.popleft()
            else:
                stream.held[0] = stream.held[0][written:]
            stream.held_bytes -= written
            moved = True
        return moved

    def _write_stdin(self, stream: _CommandStream, _pipe=None) -> None:
        if stream.stdin is not None:
            try:
                self._write_held(stream, stream.stdin.fileno())
            except BrokenPipeError:
                self._close_stdin(stream)  # the command reads no more; it may well run on
        if stream.stdin is None:
            # Nobody will read these: dropped, and credited like the rest,
            # so that the session's side is not left stuck on its window.
            stream.held.clear()
            stream.held_bytes = 0
        elif stream.eof_in and not stream.held:
            self._close_stdin(stream)
        if stream.stdin is not None:
            watched = stream.stdin in self._selector.get_map()
            if stream.held and not watched:
                self._selector.register(stream.stdin, selectors.EVENT_WRITE, (stream, self._write_stdin))
            elif watched and not stream.held:
                self._selector.unregister(stream.stdin)
        self._credit(stream)

    def _credit(self, stream: _Stream) -> None:
        """Tell the service of the bytes written on (or dropped, with nobody
        to read them), once a quarter window of them is owed."""
        taken = stream.received - stream.held_bytes
        owed = taken - stream.credited
        if owed >= protocol.REACH_WINDOW // 4:
            stream.credited = taken
            if not self._send_credit(stream.id, owed):
                self._end(stream)

    def _close_stdin(self, stream: _CommandStream) -> None:
        if stream.stdin in self._selector.get_map():
            self._selector.unregister(stream.stdin)
        stream.stdin.close()
        stream.stdin = None

    def _send_credit(self, stream: int, n: int) -> bool:
        if not apilink.has(protocol.CAP_REACH):
            return False
        return self._link.send_reach_event({"t": "reach.credit", "stream": stream, "bytes": n})

    # -- a connection

    def _may_dial(self, epoch: int, pty_id: int, host: object) -> str | None:
        """*host* as it may be dialled for *pty_id* now: a literal address
        inside the subnets of its last offer, its network on and the channel
        it was asked on there. None when it may not."""
        with self._lock:
            record = self._records.get(pty_id)
            if record is None or not record.net or epoch != self._epoch:
                return None
            routes = list(record.routes)
        return _inside(host, [ipaddress.IPv4Network(route) for route in routes])

    @staticmethod
    def _is_own(host: str) -> bool | None:
        """Whether *host* is an address of this device, on any interface, a
        broadcast address of its networks included: what a socket can be bound
        to. Asked of the kernel each time, since addresses move with the
        network; nothing is sent. None when it cannot be told. (Not to be had
        from the connected socket: one to a second address of this device
        leaves from the first.)"""
        for address in (_NOBODYS, host):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                    probe.bind((address, 0))
            except OSError as exc:
                if exc.errno != errno.EADDRNOTAVAIL:
                    return None
            else:
                return True if address == host else None
        return False

    def _dial(self, epoch: int, stream_id: int, pty_id: int, host: str, port: int) -> None:
        """Dial *host*, which `_may_dial` gave: the one place this device
        connects anywhere for a session. The socket is in the table before that
        is asked for the last time, so a network switched off meanwhile was
        either read here or finds the socket there, and one it has cut is
        not dialled. Nor is this device itself, whatever subnet its address is
        in: what listens here is lent by nobody (D35)."""
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        except OSError as exc:  # no descriptor left
            log.warning("reach client: stream %s: no socket: %s", stream_id, type(exc).__name__)
            self._refuse(stream_id, "error")
            return
        connection = _Connection(pty_id, host, sock)
        stream = _ConnectionStream(stream_id, epoch, connection)
        with self._commands_lock:
            self._connections.add(connection)
        self._streams[stream_id] = stream
        allowed = self._may_dial(epoch, pty_id, host) == host
        failed: int | None = None
        own: bool | None = False
        try:
            sock.setblocking(False)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self._commands_lock:
                if allowed and not connection.cut:
                    own = self._is_own(host)
                    if own is False:
                        failed = sock.connect_ex((host, port))
        except Exception as exc:  # a port that is none
            log.warning("reach client: stream %s: not dialled: %s", stream_id, type(exc).__name__)
            self._not_dialled(stream, "error")
            return
        if own is None:
            if not self._told_unsure:
                self._told_unsure = True
                log.warning(
                    "reach client: this device cannot tell which addresses are its own"
                    " (net.ipv4.ip_nonlocal_bind?): it dials none for a session"
                )
            log.info("reach client: stream %s: pty %s: %s not dialled", stream_id, pty_id, host)
            self._not_dialled(stream, "error")
        elif own:
            log.info("reach client: stream %s: pty %s: %s is this device's own", stream_id, pty_id, host)
            self._not_dialled(stream, "policy")
        elif failed is None:
            self._end(stream)  # the service hears of that end from the offer that made it
        elif failed not in (0, errno.EINPROGRESS):
            self._not_dialled(stream, _DIAL_REASONS.get(failed, "error"))
        else:
            log.info("reach client: stream %s: pty %s dials %s:%s", stream_id, pty_id, host, port)
            stream.due = time.monotonic() + DIAL_S
            self._step(stream, self._watch_socket)

    def _not_dialled(self, stream: _ConnectionStream, reason: str) -> None:
        self._drop(stream)
        self._refuse(stream.id, reason)

    def _watch_socket(self, stream: _ConnectionStream) -> None:
        """Watch for what the connection waits on, and for nothing when it
        waits on the service: one whose far end hung up reads ready for ever."""
        events = 0
        if stream.held or not stream.open:
            events |= selectors.EVENT_WRITE
        if stream.open and not stream.eof_out and stream.window > 0 and stream not in self._flushing:
            events |= selectors.EVENT_READ
        connection = stream.connection
        watched = self._selector.get_map().get(connection)
        if not events:
            if watched is not None:
                self._selector.unregister(connection)
        elif watched is None:
            self._selector.register(connection, events, (stream, self._socket_ready))
        elif watched.events != events:
            self._selector.modify(connection, events, (stream, self._socket_ready))

    def _socket_ready(self, stream: _ConnectionStream, connection: _Connection) -> None:
        if not stream.open:
            failed = connection.sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            if connection.cut:
                return  # that is why it reads ready; `_drop_ended` has it next
            if failed:
                self._not_dialled(stream, _DIAL_REASONS.get(failed, "error"))
                return
            stream.open = True
            stream.due = None
            if not self._send_result(stream.id, True):
                self._end(stream)
                return
        self._move_socket(stream)

    def _move_socket(self, stream: _ConnectionStream) -> None:
        """What can be moved now, each way: what the far end said first, so
        that it goes to the service before the news that the far end is gone."""
        flushing = stream in self._flushing
        if not flushing and not self._read_socket(stream):
            return
        connection = stream.connection
        try:
            moved = self._write_held(stream, connection.fileno())
            if stream.eof_in and not stream.held and not stream.shut:
                stream.shut = True
                connection.sock.shutdown(socket.SHUT_WR)
        except OSError:
            if not connection.cut:
                self._end(stream, "reset")
            return
        if not flushing:
            self._credit(stream)
        elif not stream.held:
            self._drop(stream)  # the last of it is written
        elif moved:
            stream.due = time.monotonic() + FLUSH_S
        if self._is_live(stream):
            self._watch_socket(stream)

    def _read_socket(self, stream: _ConnectionStream) -> bool:
        """One frame's worth from the far end. False when the stream is over."""
        room = min(protocol.REACH_FRAME_MAX, stream.window)
        if stream.eof_out or room <= 0:
            return True
        connection = stream.connection
        data = None
        try:
            data = connection.sock.recv(room)
        except BlockingIOError:
            return True
        except OSError:
            pass  # it was reset
        if connection.cut:
            return False  # what was read may be the cut's doing: never told as the far end's
        if data is None:
            self._end(stream, "reset")
            return False
        offset = stream.sent
        stream.sent += len(data)
        stream.window -= len(data)
        stream.eof_out = not data
        flags = 0 if data else protocol.FLAG_REACH_EOF
        if not self._link.send_reach_frame(stream.id, flags, offset, data):
            self._end(stream)
            return False
        return True

    def _flush(self, stream: _ConnectionStream) -> None:
        """The service closed *stream* cleanly: it is over on the wire, and
        what is still held for the far end is written on before the socket is
        closed (R8), for as long as that end takes some of it."""
        del self._streams[stream.id]
        self._flushing.add(stream)
        stream.due = time.monotonic() + FLUSH_S
        self._move_socket(stream)

    def _give_up(self) -> None:
        """The dials that took too long, and the flushes nobody reads."""
        now = time.monotonic()
        for stream in self._connection_streams():
            if stream.due is None or now < stream.due:
                continue
            if stream in self._flushing:
                log.info("reach client: stream %s: %s bytes were not taken", stream.id, stream.held_bytes)
                self._guard(self._end, stream)
            else:
                self._guard(self._not_dialled, stream, "timeout")

    # -- its ends

    def _closed(self, epoch: int, event: dict) -> None:
        """`reach.close` from the service: whatever its reason, a command is
        over. So is a connection, once what is held for it is written on when
        the end is a clean one."""
        stream = self._of(epoch, event.get("stream"))
        if stream is None:
            return
        reason = event.get("reason")
        log.info("reach client: stream %s closed by the service: %s", stream.id, reason)
        if reason == "eof" and isinstance(stream, _ConnectionStream) and stream.open:
            self._step(stream, self._flush)
        else:
            self._end(stream)

    def _drop_ended(self) -> None:
        """Let go of the streams that were ended from outside."""
        for stream in self._every_stream():
            if stream.over:
                self._drop(stream)

    def _end(self, stream: _Stream, reason: str | None = None) -> None:
        """End *stream* and its command: the hangup first, then the pipes (a
        connection has its socket to close and nothing else), then the service
        is told, when *reason* gives it something to hear (it knows of an end
        it caused, and cannot be told of a channel's). Never of one it has
        closed itself, whose number may be another stream's by now."""
        if stream in self._flushing:
            reason = None
        if isinstance(stream, _CommandStream):
            with self._commands_lock:
                self._hang_up_locked(stream.command)
        self._drop(stream)
        if reason is not None:
            self._send_close(stream.id, reason)

    def _drop(self, stream: _Stream) -> None:
        """Forget *stream* for the wire, its pipes or its socket closed."""
        if self._streams.get(stream.id) is stream:
            del self._streams[stream.id]
        stream.held.clear()
        if isinstance(stream, _ConnectionStream):
            self._flushing.discard(stream)
            connection = stream.connection
            if not connection.closed and connection in self._selector.get_map():
                self._selector.unregister(connection)
            with self._commands_lock:  # (nobody shuts down a number that is another's by now)
                self._connections.discard(connection)
                connection.sock.close()
            return
        for pipe in (stream.stdin, stream.exit_watch, *stream.outputs):
            if pipe is not None:
                if pipe in self._selector.get_map():
                    self._selector.unregister(pipe)
                pipe.close()
        stream.stdin = stream.exit_watch = None
        stream.outputs.clear()

    def _send_close(self, stream: int, reason: str, code: int | None = None) -> bool:
        if not apilink.has(protocol.CAP_REACH):
            return False
        message = {"t": "reach.close", "stream": stream, "reason": reason}
        if code is not None:
            message["code"] = code
        return self._link.send_reach_event(message)

    def _leader_exited(self, stream: _CommandStream, watch) -> None:
        """The pidfd's one word: `_look_at_leaders` reads the exit now."""
        self._selector.unregister(watch)
        watch.close()
        stream.exit_watch = None

    def _look_at_leaders(self) -> None:
        """Which commands' leaders have exited, seen without reaping them;
        a command that has, with both its outputs at their end, is done."""
        for stream in self._command_streams():
            if stream.exit_code is None and stream.exit_watch is None:
                stream.exit_code = _leader_exit(stream.command.pid)
            if stream.exit_code is not None and not stream.outputs:
                self._step(stream, self._finish)

    def _finish(self, stream: _CommandStream) -> None:
        """The clean end: the service hears the exit status, nothing is
        signalled, and the leader is reaped behind that word. The guard is
        told first: what the service was told is over is left alone by it
        too, whatever the command left running."""
        command = stream.command
        with self._commands_lock:
            if command.hung_up_at is not None:
                return  # ended from outside this instant: that end stands
            command.finished = True
            self._unlist_locked(command)
        self._drop(stream)
        self._send_close(stream.id, "exit", stream.exit_code)
        with self._commands_lock:
            self._reap_locked(command)
        log.info("reach client: stream %s: exit %s", stream.id, stream.exit_code)

    def _reap(self) -> None:
        with self._commands_lock:
            for command in [c for c in self._commands.values() if c.killed or c.finished]:
                self._reap_locked(command)
            self._guards_to_reap = [guard for guard in self._guards_to_reap if guard.poll() is None]


# ---- helpers ------------------------------------------------------------------


def _says_ok(fd: int) -> bool:
    """Whether a guard just started says `ok` on *fd* in `GUARD_START_S`."""
    said = b""
    deadline = time.monotonic() + GUARD_START_S
    poll = select.poll()
    poll.register(fd, select.POLLIN)
    while said != b"ok\n":
        if not poll.poll(max(0.0, deadline - time.monotonic()) * 1000):
            return False
        more = os.read(fd, 3)
        if not more:
            return False
        said += more
    return True


def _signal_group(pid: int, number: int) -> None:
    try:
        os.killpg(pid, number)
    except (ProcessLookupError, PermissionError):
        pass


def _leader_exit(pid: int) -> int | None:
    """The exit status of a child that has exited, which is left a zombie;
    None while it runs."""
    try:
        info = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return 255  # somebody else reaped it: how it ended is lost
    if info is None:
        return None
    return info.si_status if info.si_code == os.CLD_EXITED else 128 + info.si_status


def _watch_exit(pid: int) -> _ExitWatch | None:
    """None where there is no pidfd to be had: the reactor looks every
    `TICK_S` instead."""
    try:
        return _ExitWatch(pid)
    except (AttributeError, OSError):  # not Linux; an old kernel, or no fd left
        return None


def _kept_argv(argv: list[str]) -> list[str]:
    """What a log row keeps of *argv*: all of it, or its first
    `_ROW_ARGV_MAX` characters with an ellipsis where it was cut."""
    kept: list[str] = []
    room = _ROW_ARGV_MAX
    for arg in argv:
        if room <= 0:
            kept.append("\u2026")
            break
        kept.append(arg if len(arg) <= room else arg[:room] + "\u2026")
        room -= len(arg) + 1
    return kept


def _exit_status(returncode: int) -> int:
    """A `Popen.returncode` as the wire has it: 128 plus the signal's number
    for a process a signal ended."""
    return returncode if returncode >= 0 else 128 - returncode


def _is_argv(argv: object) -> bool:
    return isinstance(argv, list) and bool(argv) and all(isinstance(a, str) for a in argv) and bool(argv[0])


def _inside(host: object, networks: list[ipaddress.IPv4Network]) -> str | None:
    """*host*, a literal IPv4 address, when it is inside one of *networks*;
    None for any other, and for what is no address. What is dialled is what
    this read, written out again, and never the text it was asked with."""
    try:
        address = ipaddress.IPv4Address(host) if isinstance(host, str) else None
    except ValueError:
        return None
    if address is None or not any(address in network for network in networks):
        return None
    return str(address)
