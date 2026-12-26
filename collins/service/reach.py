# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""Client reach, the service's half: the relay between a session and the
client that serves it (the `reach` family of the API; the contract is
docs/api/sessions.md's "Client reach").

A session reaches a network of one of its clients, or runs a command on
that client's machine, over **streams**. A stream has two ends. The
client's end is a TCP connection the client dials or a command it runs,
asked for with `reach.open` on the client's reach channel. The session's
end is a `LocalEnd`: a connection the session's forwarder accepted, or the
command helper's socket. `ReachRelay` joins the two and is all the policy
the service has:

- **who serves** a pty, per kind (`tcp`, `exec`): of the clients that can
  serve it (an offer saying the kind, a reach channel open now, and for
  `exec` a hello that listed `reach-exec`), attached to the pty or not,
  the pty's active client when it is one of them, else the one whose
  offer is the most recent, else nobody. A stream stays with the client
  it was opened to; a change of serving client moves only later streams.
- **what may be asked**: a `tcp` stream only to an address inside the
  serving client's offered routes; an `exec` stream only while the
  service's own switch allows commands, and only of a client that was
  told so in its hello. The client checks both again at its end, and its
  check is the one that counts: the service can switch nothing on.
- **when a stream ends**: on either end's close, when the client's offer
  stops saying the stream's kind, when the service's switch for commands
  goes off (every command stream), when either of the client's
  connections closes, when the pty exits, and when a frame breaks the
  window. **Not when the client detaches**: what a person lent a session
  outlives the tab it was lent from. Only a clean end (`CLEAN_CLOSES`:
  both halves finished, a command exited) lets a `LocalEnd` write on what
  it still holds; every other end drops it.
- **flow control**: each direction has a window of
  `protocol.REACH_WINDOW` bytes, given back by `reach.credit`. The relay
  stops reading a `LocalEnd` (`pause`) while the client's window is full,
  and credits the client only for bytes the `LocalEnd` has written on.

Every effect is injected (who is attached, who is active, the three
sends, the timers, the clock), so this module imports neither GLib nor
Gio and tests/test_reach_relay.py runs it on fakes. Everything runs on
the service's main loop.

The module also asks the machine whether a session can be launched able to
route at all (`probe`, and `MachineProbe`, which asks once on a thread of
its own), writes the config each such launch reads (`write_config`) and
says which of them came up without its forwarder (`ReadyWatch`): the launch
is `collins/reachrun.py`'s, and so is the asking.

**Nothing of a stream is kept.** The relay holds bytes only while a
window is full, and bounds that; it writes none to a file, a log or
`state.json`. It logs a stream's destination (an address, or a command's
`argv[0]` and nothing after it), the serving client's device, the verdict,
and at the end the reason, the seconds and the byte counts.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

from .. import reachrun, sandboxplan
from ..api import protocol

log = logging.getLogger(__name__)

TCP = protocol.REACH_TCP
EXEC = protocol.REACH_EXEC

# Why a client would not open a stream (`reach.result`'s `reason`, and what
# a `LocalEnd` is refused with).
REFUSALS = frozenset({"disabled", "policy", "refused", "unreachable", "timeout", "limit", "error"})
# Why a stream ended (`reach.close`'s `reason`). (`detach` is the published
# list's and is sent by nobody: a detach ends no stream.)
CLOSE_REASONS = frozenset(
    {"eof", "reset", "exit", "offer", "detach", "gone", "pty", "limit", "window", "timeout", "error"}
)
# The ends after which what an end still holds is written on before it
# closes: both directions finished (`eof`), or a command exited (`exit`).
# Every other reason is an abort, and what is held is dropped.
CLEAN_CLOSES = frozenset({"eof", "exit"})
# Why a session cannot route (`reach`'s `reason` while `ready` is false).
# `starting` is the one that passes by itself: launched able to, its forwarder
# is on its way, or on its way back.
REASON_OFF = "off"
REASON_STARTING = "starting"
REASON_UNAVAILABLE = "unavailable"
REASON_FAILED = "failed"
READY_REASONS = frozenset({REASON_OFF, REASON_STARTING, REASON_UNAVAILABLE, REASON_FAILED})
# Why a panel shell asked for in its session's network was not started. It is
# there or it is not started: a plain shell would look the same.
REACH_SHELL_SESSION_MSGID = "A network terminal needs a session — the shell was not started"
REACH_SHELL_NOT_READY_MSGID = "This session is not on a client's network — the shell was not started"
REACH_SHELL_NOT_LENT_MSGID = "No window lends this session its network — the shell was not started"
REACH_SHELL_SANDBOX_MSGID = "A sandboxed shell cannot join the client's network — the shell was not started"

# How long a client has to answer `reach.open` before the relay gives up:
# the client's own bound, and room for the answer to cross.
DIAL_GRACE_S = 2
# `streams` and `commands` changes of the `reach` event, one per this long
# per pty.
COUNTS_HOLD_MS = 500
# What an offer's routes must not overlap: this network, the loopback (what
# listens on a client's alone is never lent), multicast and above.
_FORBIDDEN = tuple(ipaddress.IPv4Network(net) for net in ("0.0.0.0/8", "127.0.0.0/8", "224.0.0.0/3"))
_ROUTE_RE = re.compile(r"(?:(?:0|[1-9][0-9]{0,2})\.){3}(?:0|[1-9][0-9]{0,2})/(?:0|[1-9][0-9]?)")
_HOST_RE = re.compile(r"(?:(?:0|[1-9][0-9]{0,2})\.){3}(?:0|[1-9][0-9]{0,2})")
# The offers the relay keeps for one client. An offer needs no attach, and
# stands until it is withdrawn, its client goes or its pty exits, so the
# table is bounded here whatever a client names.
OFFERS_PER_CLIENT = 1024
# The most bytes of a stream the relay holds for a client whose window is
# full. A `LocalEnd` that honours `pause` never gets near it.
PENDING_MAX = 4 * protocol.REACH_WINDOW
_LOG_ARG_MAX = 200


class LocalEnd(Protocol):
    """The session's half of a stream, supplied by whoever opens it.

    The relay calls the methods and sets the four callbacks before it
    returns from `open_tcp` / `open_exec`; the end calls them on the main
    loop, and never after it called `on_closed` or was told `refuse` or
    `close`.
    """

    # Bytes handed to `write` that the end has not written on yet.
    queued: int
    on_data: Callable[[bytes], None] | None  # bytes read from the session's side
    on_eof: Callable[[], None] | None  # the session's side will send no more
    on_closed: Callable[[], None] | None  # the session's side went away
    on_drained: Callable[[], None] | None  # `queued` fell back to zero

    def accept(self) -> None:
        """The client opened the stream: start reading."""

    def refuse(self, reason: str) -> None:
        """The stream was not opened (`REFUSALS`); the end is finished."""

    def write(self, data: bytes, err: bool = False) -> None:
        """Bytes from the client; *err*: a command's stderr."""

    def eof(self) -> None:
        """The client will send no more: shut the write side once what is
        queued has been written."""

    def close(self, reason: str, code: int | None = None) -> None:
        """The stream is over, for *reason* (one of `CLOSE_REASONS`);
        *code* is a command's exit status when the client reported one.

        After a clean end (*reason* in `CLEAN_CLOSES`: `eof`, `exit`) the
        end first writes on every byte it was handed and still holds
        (`queued`), and only then closes (handing a command's *code* on
        after its output): a command's last output and a connection's last
        bytes arrive. That flush is the end's own to bound; the relay has
        forgotten the stream and calls nothing more. After any other
        reason the end drops what it holds and closes at once: an offer
        taken back, a client or a pty gone are over now, not when a slow
        reader has caught up."""

    def pause(self) -> None:
        """Stop reading the session's side (the client's window is full)."""

    def resume(self) -> None:
        """Read again."""


def clean_routes(routes: object) -> list[str]:
    """The routes of an offer the relay uses: each an IPv4 network written
    `a.b.c.d/n` with no host bits set, outside `0.0.0.0/8`, `127.0.0.0/8`
    and `224.0.0.0/3`, in the order given, each once, at most
    `protocol.REACH_ROUTES_MAX`. Everything else is dropped: an offer is
    foreign content."""
    out: list[str] = []
    if not isinstance(routes, (list, tuple)):
        return out
    for text in routes:
        if not isinstance(text, str) or not _ROUTE_RE.fullmatch(text):
            continue
        try:
            network = ipaddress.IPv4Network(text, strict=True)
        except ValueError:
            continue
        if any(network.overlaps(forbidden) for forbidden in _FORBIDDEN):
            continue
        canonical = str(network)
        if canonical not in out:
            out.append(canonical)
        if len(out) >= protocol.REACH_ROUTES_MAX:
            break
    return out


def host_in_routes(host: object, routes: Iterable[str]) -> bool:
    """Whether *host*, a literal IPv4 address, is inside one of *routes*
    (cleaned ones). A name, or anything else that is no address, is not."""
    if not isinstance(host, str) or not _HOST_RE.fullmatch(host):
        return False
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return any(address in ipaddress.IPv4Network(route) for route in routes)


class _Offer:
    __slots__ = ("net", "routes", "exec", "at")

    def __init__(self, net: bool, routes: list[str], exec_: bool, at: tuple[float, int]) -> None:
        self.net = net
        self.routes = routes
        self.exec = exec_
        self.at = at

    def says(self, kind: str) -> bool:
        return self.net if kind == TCP else self.exec


class _Stream:
    __slots__ = (
        "id", "pty", "client", "local", "kind", "dest", "host", "state", "sent", "credit_out", "received",
        "owed", "pending", "pending_bytes", "paused", "eof_in", "eof_out", "eof_sent", "timer",
        "opened_at",
    )  # fmt: skip

    def __init__(self, stream: int, pty: int, client: object, local: LocalEnd, kind: str, dest: str) -> None:
        self.id = stream
        self.pty = pty
        self.client = client
        self.local = local
        self.kind = kind
        self.dest = dest
        self.host = ""  # a connection's address, held to its client's routes for the stream's life
        self.state = "asked"
        self.sent = 0  # bytes sent to the client: the next frame's offset
        self.credit_out = protocol.REACH_WINDOW  # what the client's window still takes
        self.received = 0  # bytes the client sent
        self.owed = 0  # of them, not yet credited back
        self.pending: deque[bytes] = deque()  # the session's bytes waiting on the client's window
        self.pending_bytes = 0
        self.paused = False
        self.eof_in = False  # the client said EOF
        self.eof_out = False  # the session's side said EOF
        self.eof_sent = False  # ... and the client has been told
        self.timer: object | None = None
        self.opened_at = 0.0


class ReachRelay:
    """The streams between the service's sessions and their clients.

    *attached_clients(pty_id)* yields the clients attached to a pty and
    *active_client(pty_id)* is the one whose size it takes, or None. A
    client is any object; the relay reads only its `device` (for the
    `reach` event and the log). *send_primary(client, event)* sends an
    event on a client's primary connection; *send_reach(client, event)*
    and *send_frame(client, stream, flags, offset, data)* send on its
    reach channel and answer False when it has none (or the send failed).
    *exec_allowed()* is the service's switch for commands. *timeout_add(ms,
    callback)* runs *callback* once after *ms* and returns what
    *source_remove* cancels it with. *session_id(pty_id)* is the session a
    pty runs, or None. *has_reach(client)* says whether a client's reach
    channel is open now (a client without one serves nothing), and
    *exec_told(client)* whether its hello listed `reach-exec` (a client
    told that this server opens no command is asked for none); left out,
    each answers yes.
    """

    def __init__(
        self,
        *,
        attached_clients: Callable[[int], Iterable[object]],
        active_client: Callable[[int], object | None],
        send_primary: Callable[[object, dict], None],
        send_reach: Callable[[object, dict], bool],
        send_frame: Callable[[object, int, int, int, bytes], bool],
        exec_allowed: Callable[[], bool],
        timeout_add: Callable[[int, Callable[[], object]], object],
        source_remove: Callable[[object], None],
        clock: Callable[[], float] = time.monotonic,
        session_id: Callable[[int], str | None] | None = None,
        has_reach: Callable[[object], bool] | None = None,
        exec_told: Callable[[object], bool] | None = None,
    ) -> None:
        self._attached_clients = attached_clients
        self._active_client = active_client
        self._send_primary = send_primary
        self._send_reach = send_reach
        self._send_frame = send_frame
        self._exec_allowed = exec_allowed
        self._timeout_add = timeout_add
        self._source_remove = source_remove
        self._clock = clock
        self._session_id = session_id
        self._has_reach = has_reach
        self._exec_told = exec_told
        # client -> {pty -> its offer}. A client is keyed by identity.
        self._offers: dict[object, dict[int, _Offer]] = {}
        self._offer_seq = 0
        self._streams: dict[int, _Stream] = {}
        self._next_stream = 1
        self._forwarders: dict[int, object] = {}
        self._pushed: dict[int, list[str]] = {}  # the routes each forwarder was last given
        self._reasons: dict[int, str] = {}
        # The `reach` event as last sent for each pty, when its counts were
        # last sent, and the timer of a held counts change.
        self._announced: dict[int, dict] = {}
        self._counts_at: dict[int, float] = {}
        self._hold: dict[int, object] = {}

    # ---- the client's side -------------------------------------------------

    def offer(self, client: object, pty_id: int, net: bool, routes: object, exec_: bool) -> None:
        """A client's `reach.offer`: what it serves for *pty_id* from now
        on, replacing what it said before. Its streams of a kind the offer
        no longer says end (`offer`), and so do its connections to an
        address the offer's routes no longer hold: what a client takes
        back is over at once, not at the connection's own end.

        The client need not be attached to the pty. One that is not hears
        the pty's `reach` event for as long as its offer stands, whole when
        it first makes one."""
        net, exec_ = net is True, exec_ is True
        cleaned = clean_routes(routes) if net else []
        mine = self._offers.get(client)
        first = (net or exec_) and (mine is None or pty_id not in mine)
        if not net and not exec_:
            if mine is not None:
                mine.pop(pty_id, None)
                if not mine:
                    del self._offers[client]
        else:
            if mine is None:
                mine = self._offers[client] = {}
            if pty_id not in mine and len(mine) >= OFFERS_PER_CLIENT:
                log.warning("reach: an offer for pty %s dropped: too many offers from one client", pty_id)
                return
            self._offer_seq += 1
            mine[pty_id] = _Offer(net, cleaned, exec_, (self._clock(), self._offer_seq))
        for stream in self._streams_of(client=client, pty_id=pty_id):
            stays = net and host_in_routes(stream.host, cleaned) if stream.kind == TCP else exec_
            if not stays:
                self._end(stream, "offer")
        if not self._refresh(pty_id) and first and not self._is_attached(client, pty_id):
            self._send_primary(client, self.snapshot(pty_id))

    def offer_unread(self, client: object, pty_id: int | None = None) -> None:
        """A `reach.offer` from *client* that could not be read (the table
        refused it): it withdraws. What a client meant by a message nobody
        can read is not known, and the one reading that never leaves a
        client serving what it tried to take back is "nothing": its offer
        for *pty_id* becomes `net: false, exec: false`, and when the pty
        could not be read either (None), every offer it has does."""
        mine = self._offers.get(client, {})
        for pty in [pty_id] if pty_id is not None else list(mine):
            if pty in mine or self._streams_of(client=client, pty_id=pty):
                log.warning(
                    "reach: an offer from %s that cannot be read withdraws its offer for pty %s",
                    _device(client), pty,
                )  # fmt: skip
                self.offer(client, pty, False, [], False)

    def result(self, client: object, stream: int, ok: bool, reason: str | None = None) -> None:
        """A client's `reach.result`: its answer to a `reach.open`."""
        entry = self._streams.get(stream)
        if entry is None or entry.client is not client or entry.state != "asked":
            return
        self._cancel_timer(entry)
        if ok is not True:
            self._end(entry, reason if reason in REFUSALS else "error", tell_client=False)
            return
        entry.state = "open"
        log.info(
            "reach: stream %s open: pty %s %s %s by %s",
            entry.id, entry.pty, entry.kind, entry.dest, _device(client),
        )  # fmt: skip
        self._guard(entry.local.accept)
        if stream in self._streams:
            self._pump(entry)

    def credit(self, client: object, stream: int, n: int) -> None:
        """A client's `reach.credit`: it passed *n* more bytes on."""
        entry = self._streams.get(stream)
        if entry is None or entry.client is not client or entry.state != "open":
            return
        if not isinstance(n, int) or isinstance(n, bool) or n <= 0:
            return
        entry.credit_out = min(protocol.REACH_WINDOW, entry.credit_out + n)
        self._pump(entry)

    def close(self, client: object, stream: int, reason: str | None = None, code: int | None = None) -> None:
        """A client's `reach.close`: the stream is over in both directions.
        A second one finds no stream and is dropped. The session's end is
        told the reason: after `eof` or `exit` it writes on what the client
        sent before the close (a command's last output), after any other
        it drops it."""
        entry = self._streams.get(stream)
        if entry is None or entry.client is not client:
            return
        if entry.state == "asked":
            reason = reason if reason in REFUSALS else "error"
        else:
            reason = reason if reason in CLOSE_REASONS else "error"
        if entry.kind != EXEC or not isinstance(code, int) or isinstance(code, bool):
            code = None
        self._end(entry, reason, tell_client=False, code=code)

    def frame(self, client: object, stream: int, flags: int, data: bytes) -> None:
        """A `TAG_REACH` frame from a client: bytes for the session's end."""
        entry = self._streams.get(stream)
        if entry is None or entry.client is not client or entry.state != "open":
            return  # unknown, ended or not opened yet: dropped
        err = bool(flags & protocol.FLAG_REACH_ERR)
        if err and entry.kind != EXEC:
            return  # only a command has a stderr: the frame is dropped
        if entry.eof_in or len(data) > protocol.REACH_FRAME_MAX:
            self._end(entry, "error")
            return
        if entry.owed + len(data) > protocol.REACH_WINDOW:
            self._end(entry, "window")
            return
        if data:
            entry.received += len(data)
            entry.owed += len(data)
            self._guard(entry.local.write, bytes(data), err)
            if stream not in self._streams:
                return
        if flags & protocol.FLAG_REACH_EOF:
            entry.eof_in = True
            self._guard(entry.local.eof)
            if stream not in self._streams:
                return
        self._settle(entry)

    # ---- the session's side ------------------------------------------------

    def register_forwarder(self, pty_id: int, forwarder: object | None) -> None:
        """The forwarder of a session launched able to route: an object
        with `set_routes(list[str])`, given the serving client's routes now
        and whenever they change. None takes it away. A pty with a
        forwarder is `ready`."""
        if forwarder is None:
            self._forwarders.pop(pty_id, None)
            self._pushed.pop(pty_id, None)
        else:
            self._forwarders[pty_id] = forwarder
            self._pushed.pop(pty_id, None)
        self._refresh(pty_id)

    def has_forwarder(self, pty_id: int) -> bool:
        """Whether *pty_id* is `ready`."""
        return pty_id in self._forwarders

    def forwarder(self, pty_id: int) -> object | None:
        """The forwarder of *pty_id*, as it was registered."""
        return self._forwarders.get(pty_id)

    def reason(self, pty_id: int | None) -> str:
        """What was last said of *pty_id* by `set_reason`."""
        return self._reasons.get(pty_id, REASON_OFF)

    def set_reason(self, pty_id: int, reason: str) -> None:
        """Why *pty_id* cannot route while it has no forwarder: one of
        `READY_REASONS` (`off` when nothing was said)."""
        reason = reason if reason in READY_REASONS else REASON_OFF
        if reason == REASON_OFF:
            self._reasons.pop(pty_id, None)
        else:
            self._reasons[pty_id] = reason
        self._announce(pty_id)

    def open_tcp(self, pty_id: int, host: str, port: int, local: LocalEnd) -> None:
        """Ask the client serving *pty_id*'s network to dial *host*:*port*
        and join it to *local*. *local* is refused at once when nobody
        serves it, the address is outside what that client offered, or the
        pty has its fill of streams."""
        port_ok = isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535
        host_ok = isinstance(host, str) and _HOST_RE.fullmatch(host) is not None
        dest = f"{host}:{port}" if host_ok and port_ok else "(no address)"
        client = self._serving(pty_id, TCP)
        if client is None:
            return self._refuse(local, pty_id, TCP, dest, None, "disabled")
        if not port_ok:
            return self._refuse(local, pty_id, TCP, dest, client, "error")
        if not host_in_routes(host, self._offers[client][pty_id].routes):
            return self._refuse(local, pty_id, TCP, dest, client, "policy")
        if len(self._streams_of(pty_id=pty_id)) >= protocol.REACH_STREAMS_MAX:
            return self._refuse(local, pty_id, TCP, dest, client, "limit")
        self._ask(pty_id, client, local, TCP, dest, {"host": host, "port": port})

    def open_exec(self, pty_id: int, argv: list[str], local: LocalEnd) -> None:
        """Ask the client serving *pty_id*'s commands to run *argv* and
        join it to *local*. Refused at once when the service's switch is
        off, nobody serves it, or the pty has its fill."""
        dest = shown_arg(argv[0]) if isinstance(argv, (list, tuple)) and argv else "(no command)"
        if not self._exec_allowed():
            return self._refuse(local, pty_id, EXEC, dest, None, "disabled")
        client = self._serving(pty_id, EXEC)
        if client is None:
            return self._refuse(local, pty_id, EXEC, dest, None, "disabled")
        if not argv_fits(argv):
            return self._refuse(local, pty_id, EXEC, dest, client, "error")
        live = self._streams_of(pty_id=pty_id)
        commands = sum(1 for stream in live if stream.kind == EXEC)
        if len(live) >= protocol.REACH_STREAMS_MAX or commands >= protocol.REACH_EXEC_MAX:
            return self._refuse(local, pty_id, EXEC, dest, client, "limit")
        self._ask(pty_id, client, local, EXEC, dest, {"argv": list(argv)})

    # ---- the service's own edges -------------------------------------------

    def client_attached(self, client: object, pty_id: int) -> None:
        """*client* attached to *pty_id*: it is sent the `reach` event
        whole. An offer it made before serves already, and this attach
        gives it no later place among the offers."""
        if not self._refresh(pty_id):
            self._send_primary(client, self.snapshot(pty_id))

    def client_detached(self, client: object, pty_id: int) -> None:
        """*client* detached from *pty_id*. Its offer stands and its
        streams go on (what was lent is the client's to take back, not the
        tab's); only who is active may have moved, so who serves is picked
        again for later streams."""
        self._refresh(pty_id)

    def child_started(self, pty_id: int, parent: int) -> None:
        """*pty_id* is a new session that the session on *parent* started.
        Its `reach` event goes out now, naming *parent*, to whoever would
        hear it anyway and to every client that holds an offer for
        *parent*: such a client may choose to lend the new session what it
        lends that one. **The relay copies nothing**: a pty is served by
        what its own clients offered for it and by nothing else."""
        event = self.snapshot(pty_id)
        self._announced[pty_id] = event
        for client in self._audience(pty_id, parent):
            self._send_primary(client, {**event, "parent": parent})

    def client_gone(self, client: object, offers: bool = True) -> None:
        """One of *client*'s connections closed: every stream of its ends
        (`gone`, with no event: there is nowhere to send one in order).
        *offers*: forget its offers too (its primary closed; a reach
        channel that closed alone leaves them, and a new one serves them)."""
        ptys = {stream.pty for stream in self._streams_of(client=client)}
        for stream in self._streams_of(client=client):
            self._end(stream, "gone", tell_client=False)
        # (With its offers kept, each pty it offered is picked for again
        # all the same: a client with no reach channel serves nothing.)
        ptys.update(self._offers.pop(client, {}) if offers else self._offers.get(client, {}))
        for pty_id in ptys:
            self._refresh(pty_id)

    def channel_opened(self, client: object) -> None:
        """*client* opened its reach channel: the offers it has count
        again, so who serves each pty it offered is picked again and
        announced."""
        for pty_id in list(self._offers.get(client, {})):
            self._refresh(pty_id)

    def pty_exited(self, pty_id: int) -> None:
        """*pty_id* is over: its streams end (`pty`) and everything kept
        for it is forgotten."""
        for stream in self._streams_of(pty_id=pty_id):
            self._end(stream, "pty", announce=False)
        for client in list(self._offers):
            self._offers[client].pop(pty_id, None)
            if not self._offers[client]:
                del self._offers[client]
        self._forwarders.pop(pty_id, None)
        self._pushed.pop(pty_id, None)
        self._reasons.pop(pty_id, None)
        self._announced.pop(pty_id, None)
        self._counts_at.pop(pty_id, None)
        hold = self._hold.pop(pty_id, None)
        if hold is not None:
            self._source_remove(hold)

    def role_changed(self, pty_id: int) -> None:
        """*pty_id*'s active client changed: who serves it is picked again
        for later streams, and announced. Live streams stay where they are."""
        self._refresh(pty_id)

    def session_changed(self, pty_id: int) -> None:
        """*pty_id*'s session got its id: the `reach` event names it."""
        self._announce(pty_id)

    def exec_switched(self) -> None:
        """The service's switch for commands moved. Off, every command
        stream ends at once (`offer`: commands are no longer served, and
        the close ends the command on its client), one still being asked
        for included, and none is opened while it stays off. Either way
        every `reach` event that says whether a client serves commands is
        sent again where it changed."""
        if not self._exec_allowed():
            for stream in [stream for stream in self._streams.values() if stream.kind == EXEC]:
                self._end(stream, "offer", announce=False)
        for pty_id in list(self._announced):
            self._announce(pty_id)

    def snapshot(self, pty_id: int) -> dict:
        """The `reach` event for *pty_id*, whole."""
        net = self._serving(pty_id, TCP)
        exec_ = self._serving(pty_id, EXEC) if self._exec_allowed() else None
        ready = pty_id in self._forwarders
        live = self._streams_of(pty_id=pty_id)
        serving = net if net is not None else exec_
        event = {
            "t": "reach",
            "pty": pty_id,
            "ready": ready,
            "reason": "" if ready else self._reasons.get(pty_id, REASON_OFF),
            "net": net is not None,
            "exec": exec_ is not None,
            "device": _device(serving) if serving is not None else "",
            "routes": list(self._offers[net][pty_id].routes) if net is not None else [],
            "streams": len(live),
            "commands": sum(1 for stream in live if stream.kind == EXEC),
        }
        session = self._session_id(pty_id) if self._session_id is not None else None
        if session:
            event["session"] = session
        return event

    def stop_all(self, reason: str) -> None:
        """The service is stopping (or handing its ptys on): every stream
        ends with *reason*, and every offer, forwarder and timer goes."""
        for stream in list(self._streams.values()):
            self._end(stream, reason, tell_client=reason != "gone", announce=False)
        for hold in self._hold.values():
            self._source_remove(hold)
        self._hold.clear()
        self._offers.clear()
        self._forwarders.clear()
        self._pushed.clear()
        self._reasons.clear()
        self._announced.clear()
        self._counts_at.clear()

    def stream_count(self) -> int:
        """Live streams, every pty's."""
        return len(self._streams)

    # ---- who serves --------------------------------------------------------

    def _serving(self, pty_id: int, kind: str) -> object | None:
        """The client serving *kind* for *pty_id* now. Of the clients that
        can (an offer saying the kind, a reach channel open now, and for a
        command a hello that listed `reach-exec`), attached or not: the
        active client when it is one, else the one whose offer is the most
        recent, else None."""
        candidates = []
        for client, offers in self._offers.items():
            offer = offers.get(pty_id)
            if offer is None or not offer.says(kind):
                continue
            if self._has_reach is not None and not self._has_reach(client):
                continue
            if kind == EXEC and self._exec_told is not None and not self._exec_told(client):
                continue
            candidates.append((offer.at, client))
        if not candidates:
            return None
        active = self._active_client(pty_id)
        for _at, client in candidates:
            if client is active:
                return client
        return max(candidates, key=lambda pair: pair[0])[1]

    def _refresh(self, pty_id: int) -> bool:
        """Who serves *pty_id* may have changed: give its forwarder the
        routes that now hold, and announce. True when the `reach` event
        went to its whole audience just now."""
        forwarder = self._forwarders.get(pty_id)
        if forwarder is not None:
            net = self._serving(pty_id, TCP)
            routes = list(self._offers[net][pty_id].routes) if net is not None else []
            if self._pushed.get(pty_id) != routes:
                self._pushed[pty_id] = routes
                self._guard(forwarder.set_routes, list(routes))
        return self._announce(pty_id)

    # ---- the `reach` event -------------------------------------------------

    def _is_attached(self, client: object, pty_id: int) -> bool:
        return any(attached is client for attached in self._attached_clients(pty_id))

    def _audience(self, pty_id: int, parent: int | None = None) -> list[object]:
        """Who hears *pty_id*'s `reach` event: the clients attached to it
        and those holding an offer for it, each once. *parent*: those
        holding an offer for that pty too."""
        out = list(self._attached_clients(pty_id))
        for client, offers in self._offers.items():
            if pty_id in offers or (parent is not None and parent in offers):
                if not any(known is client for known in out):
                    out.append(client)
        return out

    def _announce(self, pty_id: int) -> bool:
        """Send *pty_id*'s `reach` event to its audience when it differs
        from the one last sent. A change of only its counts is held to one
        event per `COUNTS_HOLD_MS`. True when it was sent."""
        event = self.snapshot(pty_id)
        last = self._announced.get(pty_id)
        if event == last:
            return False
        counts = ("streams", "commands")
        # (The first event of a pty reports no change of its counts, so it
        # does not start their clock.)
        counts_moved = last is not None and any(event[name] != last[name] for name in counts)
        only_counts = last is not None and all(
            event.get(name) == last.get(name) for name in set(event) | set(last) if name not in counts
        )
        now = self._clock()
        if only_counts:
            elapsed_ms = (now - self._counts_at.get(pty_id, float("-inf"))) * 1000
            if elapsed_ms < COUNTS_HOLD_MS:
                if pty_id not in self._hold:
                    wait = max(1, int(COUNTS_HOLD_MS - elapsed_ms + 0.999))
                    self._hold[pty_id] = self._timeout_add(wait, lambda: self._held(pty_id))
                return False
        if counts_moved:
            self._counts_at[pty_id] = now
            hold = self._hold.pop(pty_id, None)
            if hold is not None:
                self._source_remove(hold)
        self._announced[pty_id] = event
        for client in self._audience(pty_id):
            self._send_primary(client, dict(event))
        return True

    def _held(self, pty_id: int) -> bool:
        self._hold.pop(pty_id, None)
        self._announce(pty_id)
        return False

    # ---- a stream's life ---------------------------------------------------

    def _streams_of(self, *, client: object | None = None, pty_id: int | None = None) -> list[_Stream]:
        return [
            stream
            for stream in self._streams.values()
            if (client is None or stream.client is client) and (pty_id is None or stream.pty == pty_id)
        ]

    def _new_stream_id(self) -> int:
        while True:
            stream = self._next_stream
            self._next_stream = stream + 1 if stream < protocol.U32_MAX else 1
            if stream not in self._streams:
                return stream

    def _refuse(
        self, local: LocalEnd, pty_id: int, kind: str, dest: str, client: object | None, reason: str
    ) -> None:
        log.info(
            "reach: pty %s %s %s by %s: refused (%s)",
            pty_id, kind, dest, _device(client) if client is not None else "nobody", reason,
        )  # fmt: skip
        self._guard(local.refuse, reason)

    def _ask(self, pty_id: int, client: object, local: LocalEnd, kind: str, dest: str, what: dict) -> None:
        stream = _Stream(self._new_stream_id(), pty_id, client, local, kind, dest)
        stream.host = what.get("host", "")
        event = {"t": "reach.open", "stream": stream.id, "pty": pty_id, "kind": kind, **what}
        verdict = protocol.validate(event, protocol.SERVICE)
        if isinstance(verdict, protocol.Refusal):
            log.error("reach: a reach.open the table refuses (%s): pty %s %s", verdict.msgid, pty_id, kind)
            return self._refuse(local, pty_id, kind, dest, client, "error")
        try:
            # Each argument fits and the whole may still not: a command is
            # asked in one frame or not at all.
            protocol.encode(event)
        except ValueError:
            log.error("reach: a reach.open that fits no frame: pty %s %s", pty_id, kind)
            return self._refuse(local, pty_id, kind, dest, client, "error")
        stream.opened_at = self._clock()
        self._streams[stream.id] = stream
        local.on_data = lambda data: self._local_data(stream, data)
        local.on_eof = lambda: self._local_eof(stream)
        local.on_closed = lambda: self._local_closed(stream)
        local.on_drained = lambda: self._local_drained(stream)
        if not self._sent(self._send_reach, client, event):
            log.error("reach: no reach channel to %s for pty %s", _device(client), pty_id)
            self._end(stream, "error", tell_client=False)
            return
        log.info("reach: stream %s asked: pty %s %s %s of %s", stream.id, pty_id, kind, dest, _device(client))
        wait_ms = (protocol.REACH_DIAL_S + DIAL_GRACE_S) * 1000
        stream.timer = self._timeout_add(wait_ms, lambda: self._timed_out(stream))
        self._announce(pty_id)

    def _timed_out(self, stream: _Stream) -> bool:
        stream.timer = None
        if self._streams.get(stream.id) is stream and stream.state == "asked":
            self._end(stream, "timeout")
        return False

    def _cancel_timer(self, stream: _Stream) -> None:
        if stream.timer is not None:
            self._source_remove(stream.timer)
            stream.timer = None

    def _end(
        self,
        stream: _Stream,
        reason: str,
        *,
        tell_client: bool = True,
        tell_local: bool = True,
        code: int | None = None,
        announce: bool = True,
    ) -> None:
        """The one way a stream ends: forgotten first (so ending twice does
        nothing), then `reach.close` to its client, its `LocalEnd` refused
        (never opened) or closed with the reason (which says whether it
        writes on what it holds, `CLEAN_CLOSES`), its timer removed, the
        count announced."""
        if self._streams.get(stream.id) is not stream:
            return
        del self._streams[stream.id]
        self._cancel_timer(stream)
        local = stream.local
        local.on_data = local.on_eof = local.on_closed = local.on_drained = None
        stream.pending.clear()
        stream.pending_bytes = 0
        if tell_client:
            closed = {"t": "reach.close", "stream": stream.id, "reason": reason}
            self._sent(self._send_reach, stream.client, closed)
        if tell_local:
            if stream.state == "asked":
                self._guard(local.refuse, reason if reason in REFUSALS else "disabled")
            else:
                self._guard(local.close, reason, code)
        log.info(
            "reach: stream %s ended: pty %s %s %s by %s: %s after %.1f s, %d bytes out, %d in",
            stream.id, stream.pty, stream.kind, stream.dest, _device(stream.client), reason,
            max(0.0, self._clock() - stream.opened_at), stream.sent, stream.received,
        )  # fmt: skip
        if announce:
            self._announce(stream.pty)

    # ---- the session's end talking -----------------------------------------

    def _local_data(self, stream: _Stream, data: bytes) -> None:
        if self._streams.get(stream.id) is not stream or stream.state != "open" or stream.eof_out:
            return
        if not data:
            return
        stream.pending.append(bytes(data))
        stream.pending_bytes += len(data)
        if stream.pending_bytes > PENDING_MAX:
            log.error("reach: stream %s: its end kept sending past a full window", stream.id)
            self._end(stream, "error")
            return
        self._pump(stream)

    def _local_eof(self, stream: _Stream) -> None:
        if self._streams.get(stream.id) is not stream or stream.state != "open":
            return
        stream.eof_out = True
        self._pump(stream)

    def _local_closed(self, stream: _Stream) -> None:
        if self._streams.get(stream.id) is not stream:
            return
        self._end(stream, "reset", tell_local=False)

    def _local_drained(self, stream: _Stream) -> None:
        if self._streams.get(stream.id) is stream and stream.state == "open":
            self._settle(stream)

    def _pump(self, stream: _Stream) -> None:
        """Send what the session's end gave, as far as the client's window
        goes; stop reading that end while something waits, read again when
        nothing does; then the EOF, which needs no window."""
        while stream.pending and stream.credit_out > 0:
            chunk = stream.pending[0]
            size = min(len(chunk), protocol.REACH_FRAME_MAX, stream.credit_out)
            piece = chunk[:size]
            if size == len(chunk):
                stream.pending.popleft()
            else:
                stream.pending[0] = chunk[size:]
            stream.pending_bytes -= size
            offset = stream.sent
            stream.sent += size
            stream.credit_out -= size
            if not self._sent(self._send_frame, stream.client, stream.id, 0, offset, piece):
                self._end(stream, "error", tell_client=False)
                return
        if stream.pending:
            if not stream.paused:
                stream.paused = True
                self._guard(stream.local.pause)
            return
        if stream.paused:
            stream.paused = False
            self._guard(stream.local.resume)
            if self._streams.get(stream.id) is not stream or stream.pending:
                return
        if stream.eof_out and not stream.eof_sent:
            stream.eof_sent = True
            if not self._sent(
                self._send_frame, stream.client, stream.id, protocol.FLAG_REACH_EOF, stream.sent, b""
            ):
                self._end(stream, "error", tell_client=False)
                return
            self._settle(stream)

    def _settle(self, stream: _Stream) -> None:
        """After bytes moved toward the session's end: credit the client
        for what that end has written on, once a quarter window is owed;
        and end a connection both of whose halves are done."""
        drained = _queued(stream.local) == 0
        # (After the client's EOF it sends no more, so it needs no credit.)
        if drained and stream.owed >= protocol.REACH_WINDOW // 4 and not stream.eof_in:
            owed, stream.owed = stream.owed, 0
            credit = {"t": "reach.credit", "stream": stream.id, "bytes": owed}
            if not self._sent(self._send_reach, stream.client, credit):
                self._end(stream, "error", tell_client=False)
                return
        if stream.kind == TCP and stream.eof_in and stream.eof_sent and drained:
            # Both halves said EOF and nothing waits: the connection is over.
            # (A command's end is its client's `reach.close`, with the code.)
            self._end(stream, "eof")

    # ---- helpers -----------------------------------------------------------

    def _guard(self, call: Callable, *args) -> None:
        """Call into an injected object; whatever it raises is logged, so
        one broken end never leaves the relay's own books half done."""
        try:
            call(*args)
        except Exception:  # noqa: BLE001 - an injected effect, anything can come out of it
            log.exception("reach: %s raised", getattr(call, "__qualname__", call))

    def _sent(self, send: Callable[..., bool], *args) -> bool:
        try:
            return send(*args) is not False
        except Exception:  # noqa: BLE001 - as above
            log.exception("reach: a send raised")
            return False


def _queued(local: LocalEnd) -> int:
    queued = getattr(local, "queued", 0)
    return queued if isinstance(queued, int) and queued > 0 else 0


def _device(client: object | None) -> str:
    device = getattr(client, "device", "")
    return device[: protocol.HOST_MAX] if isinstance(device, str) else ""


def shown_arg(arg: object) -> str:
    """A command's first argument as the log carries it: bounded, and with
    nothing that could break a log line."""
    text = arg if isinstance(arg, str) else ""
    return repr(text[:_LOG_ARG_MAX])


def argv_fits(argv: object) -> bool:
    """Whether *argv* is a command a `reach.open` can carry: a non-empty
    list of at most `REACH_ARGV_MAX` strings without NUL, each at most
    `REACH_ARG_MAX` bytes of UTF-8, the first not empty."""
    if not isinstance(argv, (list, tuple)) or not 1 <= len(argv) <= protocol.REACH_ARGV_MAX:
        return False
    for arg in argv:
        if not isinstance(arg, str) or "\0" in arg:
            return False
        try:
            if len(arg.encode("utf-8")) > protocol.REACH_ARG_MAX:
                return False
        except UnicodeEncodeError:
            return False
    return bool(argv[0])


class BufferEnd:
    """A `LocalEnd` that keeps what it is handed in memory: the debug
    API's, which is how a check opens a stream with no forwarder and no
    program of a session to supply a real one (`reachserver`'s). Never built
    outside the debug API (a real end writes on and keeps nothing)."""

    def __init__(self) -> None:
        self.queued = 0
        self.on_data = None
        self.on_eof = None
        self.on_closed = None
        self.on_drained = None
        self.state = "asked"  # -> "open" -> "closed", or "refused"
        self.reason = ""  # why it was refused, or why it closed
        self.code: int | None = None
        self.out = bytearray()
        self.err = bytearray()
        self.eof_seen = False
        self.paused = False

    def accept(self) -> None:
        self.state = "open"

    def refuse(self, reason: str) -> None:
        self.state = "refused"
        self.reason = reason

    def write(self, data: bytes, err: bool = False) -> None:
        (self.err if err else self.out).extend(data)

    def eof(self) -> None:
        self.eof_seen = True

    def close(self, reason: str, code: int | None = None) -> None:
        # (It writes on at once and so holds nothing: a clean close and an
        # abort end it the same way, and the reason is kept to be read.)
        self.state = "closed"
        self.reason = reason
        self.code = code

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def take(self) -> dict:
        """What the end has seen, its bytes as hex and handed over once."""
        out, err = bytes(self.out), bytes(self.err)
        self.out.clear()
        self.err.clear()
        return {
            "state": self.state,
            "reason": self.reason,
            "code": self.code,
            "out": out.hex(),
            "err": err.hex(),
            "eof": self.eof_seen,
            "paused": self.paused,
        }


# -- can this machine launch a session able to route? ------------------------------

AVAILABLE = "available"
# What the launch is made of, and the environment variable that names
# another one for a test (a path that does not exist reads as "not
# installed", as `COLLINS_BWRAP`'s does).
TOOLS = ("pasta", "nft", "nsenter", "unshare")
_OVERRIDES = {"pasta": "COLLINS_PASTA", "nft": "COLLINS_NFT"}
# Where a tool may be that a user's PATH does not reach (nft lives there).
_SYSTEM_DIRS = ("/usr/sbin", "/sbin")
_HELP_S = 3
_PROBE_S = 8
# How long whoever asks for the verdict waits for one that has not landed,
# counted from the probe's start: it takes about 0.1 s.
PROBE_WAIT_S = 2.0
# How long a session launched able to route may be without its forwarder
# before it reads `failed`: a forwarder that lost the service is back within
# about 2 s of the next one's socket, and one that never comes was a launch
# that fell back to a plain one.
READY_GRACE_S = 10
NOT_ASKED = "this machine has not been asked yet"


@dataclass(frozen=True)
class Probed:
    """What the machine answered: `verdict` is `AVAILABLE` or why not;
    `tools` the path of each of `TOOLS` that was found; `flags` the options
    this pasta knows of those the launch would give it."""

    verdict: str
    tools: Mapping[str, str] = field(default_factory=dict)
    flags: tuple[str, ...] = ()

    @property
    def available(self) -> bool:
        return self.verdict == AVAILABLE

    def described(self) -> str:
        """The tools, for `collins-service --check`."""
        pasta, nft = self.tools.get("pasta"), self.tools.get("nft")
        options = f" [{' '.join(self.flags)}]" if self.flags else ""
        return f"pasta {pasta or 'none'}{options}; nft {nft or 'none'}"


def find_tool(name: str, env: Mapping[str, str]) -> str | None:
    """The absolute path of one of `TOOLS`, or None: what its override
    names, else the first on the `PATH` of *env*, else in the system's own
    directories."""
    override = env.get(_OVERRIDES.get(name, ""))
    if override:
        return override if os.path.isabs(override) and shutil.which(override) else None
    entries = [entry for entry in env.get("PATH", "").split(os.pathsep) if os.path.isabs(entry)]
    return shutil.which(name, path=os.pathsep.join([*entries, *_SYSTEM_DIRS]))


def pasta_flags(help_text: str) -> list[str] | None:
    """Of the options a launch gives pasta (`reachrun.PASTA_FLAGS`), those
    that *help_text* (`pasta --help`) lists, in their order; None without
    the one it can't do without. pasta ends at an option it does not know,
    and an older one lacks `--host-lo-to-ns-lo`. An option another one's
    description mentions is not listed by that."""
    flags = [
        flag
        for flag in reachrun.PASTA_FLAGS
        if re.search(rf"^\s*(?:-\w, )?{re.escape(flag)}(?:\s|$)", help_text, re.MULTILINE)
    ]
    return flags if reachrun.PASTA_FLAGS[0] in flags else None


def probe(env: Mapping[str, str], run: Callable = subprocess.run) -> Probed:
    """Ask this machine whether it can launch a session able to route, by
    doing it with nothing in it (`reachrun.py --probe`: pasta, the table,
    the join). *env* is the environment sessions start with. Blocks for up
    to `_HELP_S` + `_PROBE_S`."""
    found = {name: find_tool(name, env) for name in TOOLS}
    tools = {name: path for name, path in found.items() if path is not None}
    for name in TOOLS:
        if name not in tools:
            return Probed(f"{name} is not installed", tools)

    def ask(argv: list[str], bound: int):
        return run(
            argv, env=dict(env), stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors="replace", timeout=bound, check=False,
        )  # fmt: skip

    try:
        answer = ask([tools["pasta"], "--help"], _HELP_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return Probed(_not_allowed(f"pasta --help: {type(exc).__name__}"), tools)
    flags = pasta_flags(f"{answer.stdout}\n{answer.stderr}")
    if flags is None:
        return Probed("this pasta cannot configure a namespace (no --config-net)", tools)
    argv = [sys.executable, reachrun.__file__, "--probe", *tools.values(), "--", *flags]
    try:
        answer = ask(argv, _PROBE_S)
    except subprocess.TimeoutExpired:
        return Probed(_not_allowed(f"no answer within {_PROBE_S} s"), tools, tuple(flags))
    except (OSError, subprocess.SubprocessError) as exc:
        return Probed(_not_allowed(f"{type(exc).__name__}: {exc}"), tools, tuple(flags))
    if answer.returncode != 0:
        said = answer.stderr.strip().splitlines()
        return Probed(_not_allowed(said[-1] if said else "no reason given"), tools, tuple(flags))
    return Probed(AVAILABLE, tools, tuple(flags))


def _not_allowed(why: str) -> str:
    shown = "".join(char if char.isprintable() else " " for char in why).strip()
    return f"this machine does not allow it: {shown[:200]}"


class MachineProbe:
    """`probe`, asked once on a daemon thread, and its answer kept: a pasta
    replaced under a running service is read again by the next one."""

    def __init__(self, env: Mapping[str, str], run: Callable[..., Probed] = probe) -> None:
        self._env, self._run = dict(env), run
        self._answer = Probed(NOT_ASKED)
        self._landed = threading.Event()
        self._until = time.monotonic() + PROBE_WAIT_S
        threading.Thread(target=self._ask, name="reach-probe", daemon=True).start()

    def _ask(self) -> None:
        try:
            self._answer = self._run(self._env)
        except Exception as exc:  # whatever it is, sessions launch plainly
            log.exception("reach: asking the machine failed")
            self._answer = Probed(_not_allowed(type(exc).__name__))
        log.info("reach: client network: %s; %s", self._answer.verdict, self._answer.described())
        self._landed.set()

    def answer(self) -> Probed:
        """What the machine said. Right after the service's start it may not
        have yet, and is waited for: until `PROBE_WAIT_S` after the probe
        began, whoever asks and however often."""
        self._landed.wait(max(0.0, self._until - time.monotonic()))
        return self._answer if self._landed.is_set() else Probed(NOT_ASKED)


# ---- a launch's config -------------------------------------------------------------


def write_config(
    path: str, probed: Probed, socket: str, pty_id: int, env: Mapping[str, str] | None = None
) -> bool:
    """Write what `reachrun.py` needs to launch *pty_id*'s session able to
    route: the tools as the machine was *probed*, the reach socket its
    forwarder connects to, whose session it is and the variables (*env*) the
    session starts with when it is really able to. 0600, in a directory of
    this user's own, never over a file. False when it can't be: the
    launcher then finds no config and starts the session plainly."""
    config = {
        "v": reachrun.VERSION,
        **probed.tools,
        "pasta_flags": list(probed.flags or ()),
        "socket": socket,
        "pty": pty_id,
        "uid": os.getuid(),
        "gid": os.getgid(),
    }
    if env:
        config["env"] = dict(env)
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(config, fh)
    except OSError as exc:
        log.warning("reach: pty %d: the launch's config can't be written (%s)", pty_id, exc.strerror)
        return False
    return True


def release_config(path: str | None) -> None:
    """Remove a config a launch is done with, and what pasta said beside it."""
    for name in (path, reachrun.errors_path(path)) if path else ():
        try:
            os.unlink(name)
        except OSError:
            pass


def sweep_configs(app_id: str, keep: Iterable[str]) -> int:
    """Remove the configs a killed service's sessions left; *keep* are those
    of the sessions that run on. How many went."""
    directory = sandboxplan.reach_config_dir(app_id)
    kept = {os.path.basename(path) for path in keep if path}
    try:
        names = os.listdir(directory)
    except OSError:
        return 0
    stale = {name.removesuffix(reachrun.ERR_SUFFIX) for name in names} - kept
    for name in stale:
        release_config(os.path.join(directory, name))
    return len(stale)


# ---- a launch that came up without its forwarder -----------------------------------


class ReadyWatch:
    """Who has waited too long for its forwarder. A session launched able to
    route has `READY_GRACE_S`, from when its CLI is seen running or its
    forwarder is lost, to have one; then *failed(pty_id)* is called, once.
    *timeout_add* and *source_remove* are `ReachRelay`'s."""

    def __init__(
        self,
        failed: Callable[[int], None],
        timeout_add: Callable[[int, Callable[[], object]], object],
        source_remove: Callable[[object], None],
    ) -> None:
        self._failed, self._timeout_add, self._source_remove = failed, timeout_add, source_remove
        self._waiting: dict[int, object] = {}  # pty -> its timer, None once it has failed

    def expect(self, pty_id: int) -> None:
        """*pty_id* should have a forwarder and has none. Said again while
        it is waited for, or after it failed, it changes nothing."""
        if pty_id not in self._waiting:
            self._waiting[pty_id] = self._timeout_add(READY_GRACE_S * 1000, lambda: self._over(pty_id))

    def settle(self, pty_id: int) -> bool:
        """*pty_id* has its forwarder, or is owed none any more. Whether it
        was being waited for, or had failed."""
        if pty_id not in self._waiting:
            return False
        timer = self._waiting.pop(pty_id)
        if timer is not None:
            self._source_remove(timer)
        return True

    def _over(self, pty_id: int) -> bool:
        self._waiting[pty_id] = None
        self._failed(pty_id)
        return False
