# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The client's end of the API: `SocketLink`, an `apilink.Link` over the
service's Unix socket.

Split-service spec §3.20, D26. One `SocketLink` is one client of one
service, with **two WebSockets** on a `Soup.Session` over
`Gio.UnixSocketAddress`:

- the **primary** carries the `hello`, the `subscribe`, every event the
  service sends (the subscription's, the ptys', the sessions', `tool`,
  `job`, ...), every output frame, every input frame, every client event
  (`resize`, `focus`, `theme`, `ack`, `tool-reply`) and the requests made
  with `send`, whose replies land in callbacks on the main loop;
- the **sync channel** (its hello carrying the same ``client_id`` and
  ``channel: "sync"``) answers `call`: the calling thread, the main thread
  included, blocks on a `threading.Event` with a 10 s timeout (``gone``
  after it). Nothing the service sends unasked ever comes down it, so a
  main-thread `call` never has to run the main loop to see its reply, and
  the eighteen synchronous sites of F18 keep their shape.

A third, the **reach channel** (``channel: "reach"``; client-reach spec
§3.4.4), is opened by `open_reach` once this client offers a session its
machine (or its network), and carries the streams the service then opens:
their events and their ``TAG_REACH`` frames, both ways. Nothing of it lands
on the main loop: `on_reach_event` and `on_reach_frame` hear it on the I/O
thread and hand it to `reachclient.ReachClient`'s own thread, which answers
with `send_reach_event` and `send_reach_frame`. It is the one channel that
can fail alone: an open that fails, or a close by the service, leaves the
primary and the sync channel as they are (`on_reach_closed`, D23). An open
belongs to the connection it was started for: one that finishes after the
link closed or reconnected closes its own socket.

The connections are driven by one **daemon thread** running its own
`GLib.MainContext` (libsoup's objects live there and are only touched
there: every send is posted to it. The one exception is `_Channel.open`,
which reads a connection's state from any thread: a snapshot, true as it
was asked, which the posted send checks again). What arrives is handed to the main
loop through one ordered landing queue, drained at `PRIORITY_DEFAULT`
(CI's Xvfb starves the idle priority), so events, output frames and the
replies of `send` reach the mirrors and the terminals in the order the
service sent them. The one request `call` sends on the primary is
`subscribe`: its snapshot arrives as events ahead of its reply on the same
connection, and the main thread drains the queue while it waits, so the
mirrors are filled when `subscribe` returns
(the connection manager asks for it at startup and on every reconnect, and
nowhere else does a main-thread call drain: a call can come from inside a
landing, and a drain there would run other landings inside it).

**Flow control** (§3.2): every live output frame fed is counted per pty,
and an `ack {pty, offset}` goes back every `ACK_BYTES` or `ACK_MS` after
the last unacked frame, whichever first; the service holds its window on
them (`api.server`). A redraw's frames are not acked.

**Lost** (§3.2, F15): both connections set the keepalives; the
connection's `error` signal, or any `closed` the link did not ask for,
makes the link lost: every pending call fails ``gone``, the other channels
are closed, and `on_lost` is called once on the main loop. `on_down` is
called by every `close`, a loss's included, on the thread that closes and
before anything is closed: what must end with the connection (a command
running for a session, `ReachClient.link_lost`) does not wait for a busy
main loop. The link keeps
its handlers and its `PtyClient`s and can `connect` again
(`connection.ConnectionManager` does, with its backoff); a `PtyClient`
is what a tab or a panel shell holds:
`request`, `send_input`, `send_event`, `close`, `closed`, with
output frames and events routed to it by the ptys it spawned or attached.

Gio and libsoup only; nothing here imports GTK. Every frame is foreign
content (rule 5): decoded and validated on its way in, dropped when it
does not fit.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
import uuid
from collections.abc import Callable

import gi

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup  # noqa: E402

from .. import __version__, apilink
from . import protocol
from .protocol import RequestRefused

log = logging.getLogger(__name__)

WS_URL = "ws://collins" + "/api/ws"
CALL_TIMEOUT_S = 10.0
CONNECT_TIMEOUT_S = 10.0

# The events the service sends on the reach channel (and nowhere else).
REACH_CHANNEL_EVENTS = frozenset({"reach.open", "reach.credit", "reach.close"})

OutputCallback = Callable[[int, bytes, int], None]
EventCallback = Callable[[dict], None]


class ConnectionLost(Exception):
    """The connection could not be made or was lost; `str` says why."""


class ProtocolMismatch(ConnectionLost):
    """The service and this client speak no protocol in common (the hello
    refused ``protocol``, or the hello's window and ours do not meet):
    *service* and *client* are the two protocol versions, which the
    mismatch dialog names (§3.21). *caps* is what the server listed, its
    hello's or its refusal's `caps`, and None when it named none, which only a
    pre-family Collins service ever did (spec D18, ruling 18). The dialog
    offers *Restart Service* to that one, and otherwise only with `internal`
    among them (D5)."""

    def __init__(self, message: str, service: int | None, client: int, caps=None) -> None:
        super().__init__(message)
        self.service = service
        self.client = client
        self.caps = None if caps is None else frozenset(str(cap) for cap in caps)


def _named_caps(details: dict) -> list | tuple | None:
    """The caps a `protocol` refusal names: None only when it names none (a
    pre-family service), and what is there but no list reads as listing
    nothing, which offers nothing."""
    if "caps" not in details:
        return None
    caps = details["caps"]
    return caps if isinstance(caps, list) else ()


def new_client_id() -> str:
    return str(uuid.uuid4())


class _Pending:
    """A request waiting on its reply: a blocking waiter (`event`) or a
    pair of callbacks landed on the main loop."""

    __slots__ = ("type", "event", "result", "on_reply", "on_refused", "land")

    def __init__(self, type_: str, *, event=None, on_reply=None, on_refused=None, land=True) -> None:
        self.type = type_
        self.event = event
        self.result = None
        self.on_reply = on_reply
        self.on_refused = on_refused
        self.land = land


class _Channel:
    """One WebSocket and its pending requests (requests are answered on the
    connection that asked)."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.ws: Soup.WebsocketConnection | None = None
        self.pending: dict[int, _Pending] = {}
        self.closing = False  # the link asked for the close
        # TAG_BLOB frames ahead of a chunked reply, by stream (the request
        # id masked to 32 bits): joined back by `protocol.join_reply`.
        self.blobs: dict[int, bytearray] = {}
        # A reach channel's: the link generation it was opened for. None on
        # the two channels `connect` opens, which are the link's own life.
        self.generation: int | None = None

    @property
    def open(self) -> bool:
        ws = self.ws  # read once: another thread's close may clear it meanwhile
        return ws is not None and ws.get_state() == Soup.WebsocketState.OPEN


class SocketLink(apilink.Link):
    """See the module docstring. *on_lost* is called on the main loop once
    per loss; *on_output* hears every output frame that no `PtyClient`
    claimed (a test's recorder; None drops them)."""

    def __init__(
        self,
        path: str,
        *,
        app_id: str = "",
        client_id: str | None = None,
        device: str = "",
        locale: str = "",
        term: dict | None = None,
        version: str = __version__,
        on_lost: Callable[[str], None] | None = None,
        on_output: OutputCallback | None = None,
    ) -> None:
        super().__init__()
        self.path = path
        # The app id the proof file is found by (`prove_local`); "" for a
        # client that never claims to be local.
        self.app_id = app_id
        self.client_id = client_id or new_client_id()
        self.device = device[: protocol.HOST_MAX]
        self.locale = locale
        self.term = dict(term or {})
        self.version = version
        self.on_lost = on_lost
        self._on_output = on_output
        self.hello: dict = {}
        self.families = frozenset()  # the last hello's `caps` (apilink.has)
        self.local = False
        self.connected = False
        self._lock = threading.Lock()
        self._next_id = 1
        self._primary = _Channel(protocol.CHANNEL_PRIMARY)
        self._sync = _Channel(protocol.CHANNEL_SYNC)
        # The reach channel, a new `_Channel` per open, and the one being
        # opened (not the link's until its hello is answered). `close`
        # moves the generation, which an open is held to.
        self._reach = _Channel(protocol.CHANNEL_REACH)
        self._reach_opening: _Channel | None = None
        self._reach_lock = threading.Lock()  # one open at a time
        self._generation = 0
        # Client reach's callables (`reachclient.ReachClient` sets them).
        # The first three are called on the I/O thread and only queue;
        # `on_down` on whatever thread closes the link, ahead of the close:
        # it must not block or call back into the link.
        self.on_reach_event: Callable[[dict], None] | None = None
        self.on_reach_frame: Callable[[int, int, bytes], None] | None = None
        self.on_reach_closed: Callable[[], None] | None = None
        self.on_down: Callable[[], None] | None = None
        self._session: Soup.Session | None = None
        self._pty_clients: list[PtyClient] = []
        # Flow control: live bytes fed per pty, and what of them is acked.
        self._fed: dict[int, int] = {}
        self._acked: dict[int, int] = {}
        self._ack_source = 0
        # The landing queue: what the I/O thread hands the main loop.
        self._landings: queue.SimpleQueue = queue.SimpleQueue()
        self._drain_scheduled = False
        self._lost_reported = False
        # The I/O thread and its context.
        self._context = GLib.MainContext.new()
        self._loop = GLib.MainLoop.new(self._context, False)
        self._thread = threading.Thread(target=self._run, name="collins-api", daemon=True)
        self._thread.start()

    # -- the I/O thread ----------------------------------------------------------------

    def _run(self) -> None:
        self._context.push_thread_default()
        try:
            self._loop.run()
        finally:
            self._context.pop_thread_default()

    def _post(self, fn: Callable[[], None]) -> None:
        """Run *fn* on the I/O thread."""
        source = GLib.idle_source_new()
        source.set_priority(GLib.PRIORITY_DEFAULT)

        def run(*_args):
            try:
                fn()
            except Exception:
                log.exception("api client: a posted call failed")
            return GLib.SOURCE_REMOVE

        source.set_callback(run)
        source.attach(self._context)

    def _on_io_thread(self) -> bool:
        return threading.current_thread() is self._thread

    # -- landing on the main loop ------------------------------------------------------

    def _land(self, fn: Callable[[], None]) -> None:
        self._landings.put(fn)
        with self._lock:
            if self._drain_scheduled:
                return
            self._drain_scheduled = True
        GLib.idle_add(self._drain, priority=GLib.PRIORITY_DEFAULT)

    def _drain(self) -> bool:
        with self._lock:
            self._drain_scheduled = False
        while True:
            try:
                fn = self._landings.get_nowait()
            except queue.Empty:
                return GLib.SOURCE_REMOVE
            try:
                fn()
            except Exception:
                log.exception("api client: a landing failed")

    def _drain_until(self, done: Callable[[], bool], timeout: float) -> bool:
        """The main thread runs landings as they come until *done*."""
        deadline = time.monotonic() + timeout
        while not done():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            try:
                fn = self._landings.get(timeout=min(remaining, 0.25))
            except queue.Empty:
                continue
            try:
                fn()
            except Exception:
                log.exception("api client: a landing failed")
        return True

    # -- connecting --------------------------------------------------------------------

    def connect(self, timeout: float = CONNECT_TIMEOUT_S) -> dict:
        """Open both channels and say hello on each (blocking, from any
        thread but the I/O thread). Returns the service's hello reply.
        Raises `ConnectionLost` when the socket does not answer, the
        protocol windows do not meet (the message names both versions) or
        the hello is refused."""
        if self._on_io_thread():
            raise RuntimeError("connect() cannot run on the link's own thread")
        self.close()
        # The `local` proof is a connection's: a reconnect starts without
        # it, and only this hello's `prove_local` gives it back, so the
        # flag never outlives the service's own view of this client.
        self.local = False
        self._lost_reported = False
        deadline = time.monotonic() + timeout
        self._session_reset()
        try:
            self._open(self._primary, deadline)
            hello = self._hello(self._primary, deadline)
            agreed = protocol.negotiate(
                protocol.PROTOCOL, protocol.MIN_PROTOCOL, int(hello["protocol"]), int(hello["min_protocol"])
            )
            if agreed is None:
                raise ProtocolMismatch(
                    f"the service speaks protocol {hello['protocol']} "
                    f"and this Collins speaks {protocol.PROTOCOL}",
                    int(hello["protocol"]),
                    protocol.PROTOCOL,
                    None if apilink.hello_predates_families(hello) else hello.get("caps") or (),
                )
            self._open(self._sync, deadline)
            self._hello(self._sync, deadline)
        except ConnectionLost:
            # Either of the two failing fails the link (`open_reach` is
            # where a channel fails alone).
            self.close()
            raise
        self.hello = hello
        self.families = frozenset(str(cap) for cap in hello.get("caps") or ())
        self.connected = True
        return hello

    def _session_reset(self) -> None:
        done = threading.Event()

        def make():
            self._session = Soup.Session(remote_connectable=Gio.UnixSocketAddress.new(self.path))
            done.set()

        self._post(make)
        done.wait(CONNECT_TIMEOUT_S)

    def _open(self, channel: _Channel, deadline: float) -> None:
        """Open *channel*'s WebSocket and wire its signals. Raises
        `ConnectionLost`; what that costs is the caller's to say."""
        done = threading.Event()
        box: dict = {}

        def finished(session, result):
            try:
                box["ws"] = session.websocket_connect_finish(result)
            except GLib.Error as err:
                box["error"] = err.message
            if "abandoned" in box and "ws" in box:
                self._close_socket(box["ws"])  # it came after the wait for it ended
            done.set()

        def abandon():
            box["abandoned"] = True
            if "ws" in box:
                self._close_socket(box["ws"])

        def start():
            message = Soup.Message.new("GET", WS_URL)
            self._session.websocket_connect_async(message, None, None, GLib.PRIORITY_DEFAULT, None, finished)

        self._post(start)
        if not done.wait(max(0.0, deadline - time.monotonic())) or "ws" not in box:
            self._post(abandon)
            raise ConnectionLost(box.get("error") or f"no answer from {self.path}")
        ws = box["ws"]
        with self._lock:
            outlived = channel.generation is not None and channel.generation != self._generation
            if not outlived:
                channel.ws = ws
                channel.closing = False
        if outlived:
            self._post(lambda: self._close_socket(ws))
            raise ConnectionLost("the link was closed meanwhile")

        def wire():
            ws.set_max_incoming_payload_size(protocol.MAX_INCOMING)
            ws.set_keepalive_interval(protocol.KEEPALIVE_INTERVAL_S)
            try:
                ws.set_keepalive_pong_timeout(protocol.KEEPALIVE_PONG_TIMEOUT_S)
            except AttributeError:  # libsoup before 3.6
                log.warning("api client: this libsoup has no keepalive pong timeout")
            ws.connect("message", self._on_message, channel)
            ws.connect("error", self._on_error, channel)
            ws.connect("closed", self._on_closed, channel)
            done2.set()

        done2 = threading.Event()
        self._post(wire)
        if not done2.wait(max(0.0, deadline - time.monotonic())):
            raise ConnectionLost(f"the {channel.name} channel could not be wired in time")

    def _hello(self, channel: _Channel, deadline: float) -> dict:
        """Say hello on *channel*. Raises `ConnectionLost` as `_open` does."""
        message = {
            "t": "hello",
            "protocol": protocol.PROTOCOL,
            "min_protocol": protocol.MIN_PROTOCOL,
            "version": self.version,
            "client_id": self.client_id,
            "device": self.device,
        }
        if self.locale:
            message["locale"] = self.locale[:64]
        if self.term:
            message["term"] = dict(self.term)
        if channel.name != protocol.CHANNEL_PRIMARY:
            message["channel"] = channel.name
        try:
            return self._blocking(channel, message, max(0.1, deadline - time.monotonic()))
        except RequestRefused as refusal:
            if refusal.error == protocol.ERROR_PROTOCOL:
                details = refusal.details or {}
                service = details.get("service")
                raise ProtocolMismatch(
                    refusal.msgid.format_map(details),
                    service if isinstance(service, int) and not isinstance(service, bool) else None,
                    protocol.PROTOCOL,
                    _named_caps(details),
                ) from None
            raise ConnectionLost(f"hello refused: {refusal.msgid}") from None

    def prove_local(self) -> bool:
        """Send the local proof (`local`) when this client can read it from
        its own filesystem; True when the service took it.

        The path is **this side's** (`api.server.proof_path(app_id)`, D11
        as amended by PR-1.12b's review), never the one the hello names: a
        hostile remote service could name any file of the client's and be
        sent its first 4 KiB. The hello's `local_proof.length` must be the
        protocol's 32; the file must be a regular file, not a symlink
        (`O_NOFOLLOW`), mode 0600, owned by this user, of exactly 32 bytes.
        Anything else sends no `local` at all, and `self.local` stays as
        `connect` left it: False."""
        proof = (self.hello or {}).get("local_proof") or {}
        if not self.app_id or proof.get("length") != protocol.LOCAL_PROOF_BYTES:
            return False
        data = read_local_proof(self.app_id)
        if data is None:
            return False
        try:
            self.call({"t": "local", "proof": data.hex()})
        except RequestRefused:
            return False
        self.local = True
        return True

    # -- the reach channel -------------------------------------------------------------

    def open_reach(self, timeout: float = CONNECT_TIMEOUT_S) -> bool:
        """Open the reach channel, unless it is open. True when it is open
        on return. Blocking, from any thread but the I/O thread (in the
        window, `ReachClient`'s own); a second caller waits for the first.

        A failure (no answer, a hello refused, the link gone meanwhile) is
        this channel's alone: it is logged, False is the answer, and the
        primary and the sync channel are as they were."""
        if self._on_io_thread():
            raise RuntimeError("open_reach() cannot run on the link's own thread")
        with self._reach_lock:
            with self._lock:
                if not self.connected:
                    return False
                if self._reach.ws is not None:
                    return True
                channel = _Channel(protocol.CHANNEL_REACH)
                channel.generation = self._generation
                self._reach_opening = channel
            deadline = time.monotonic() + timeout
            why = "the channel closed"
            try:
                self._open(channel, deadline)
                self._hello(channel, deadline)
            except Exception as exc:  # ConnectionLost, or whatever a strange answer raises
                why = str(exc) or type(exc).__name__
            else:
                with self._lock:
                    # Installed as the hello was answered (`_on_reach`), and
                    # neither it nor its link closed since.
                    if self.connected and channel is self._reach and channel.ws is not None:
                        self._reach_opening = None
                        return True
            with self._lock:
                self._reach_opening = None
            self._close_channel(channel)
            log.warning("api client: the reach channel did not open: %s", why)
            return False

    @property
    def reach_open(self) -> bool:
        """Whether the reach channel is open now, asked without waiting. It
        reads False before `on_reach_closed` or `on_down` is called for it."""
        return self.connected and self._reach.open

    def send_reach_event(self, message: dict) -> bool:
        """A stream's event on the reach channel. False when it was not
        sent: the channel is not open, or the message does not fit."""
        channel = self._reach
        if not self.connected or not channel.open:
            return False
        try:
            self._check(message)
            text = protocol.encode(dict(message))
        except RequestRefused:
            return False
        except ValueError as exc:
            log.error("api client: %s event not sent: %s", message.get("t"), exc)
            return False
        self._send_text(channel, None, text)
        return True

    def send_reach_frame(self, stream: int, flags: int, offset: int, data: bytes) -> bool:
        """A `TAG_REACH` frame on the reach channel. False as above."""
        channel = self._reach
        if not self.connected or not channel.open:
            return False
        try:
            frame = protocol.pack_frame(protocol.TAG_REACH, flags, stream, offset, data)
        except ValueError as exc:
            log.error("api client: a reach frame the protocol refuses: %s", exc)
            return False
        self._send_binary(channel, frame)
        return True

    @staticmethod
    def _close_socket(ws: Soup.WebsocketConnection) -> None:
        """Close *ws* if it is open (the I/O thread)."""
        try:
            if ws.get_state() == Soup.WebsocketState.OPEN:
                ws.close(Soup.WebsocketCloseCode.NORMAL, None)
        except GLib.Error:
            pass

    def _close_channel(self, channel: _Channel) -> None:
        """Close *channel*: asked for, so its `closed` is nobody's news."""
        with self._lock:
            ws = channel.ws
            channel.closing = True
            channel.ws = None
        if ws is not None:
            self._post(lambda: self._close_socket(ws))
        self._fail_pending(channel, apilink.ANSWER_LOST_MSGID)

    def close(self) -> None:
        """Close every channel: asked for, so not a loss. `on_down` hears
        it first, on this thread, once nothing can be connected any more."""
        with self._lock:
            self.connected = False
            self._generation += 1  # a reach channel still being opened is nobody's now
            # All of them before any is closed: the service ends the others as
            # the primary goes, and word of that may come back before this
            # has got to them. It was asked for, so it is nobody's news.
            for channel in (self._primary, self._sync, self._reach):
                channel.closing = True
        if self.on_down is not None:
            try:
                self.on_down()
            except Exception:
                log.exception("api client: on_down failed")
        with self._lock:
            opening = self._reach_opening
        for channel in (self._primary, self._sync, self._reach, opening):
            if channel is not None:
                self._close_channel(channel)
        # The ack timer and its counters are the main loop's (`_count_fed`,
        # `_ack_all`); a close from the I/O thread (`_lost`) lands their
        # cancel there, ahead of the `on_lost` it lands next (nit 9).
        if threading.current_thread() is threading.main_thread():
            self._cancel_ack_timer()
        else:
            self._land(self._cancel_ack_timer)

    def shutdown(self) -> None:
        """Close and stop the I/O thread (the link is finished with)."""
        self.close()
        self._post(self._loop.quit)

    # -- requests --------------------------------------------------------------------

    def _mint(self) -> int:
        with self._lock:
            request_id = self._next_id
            self._next_id += 1
        return request_id

    def _check(self, message: dict) -> protocol.Message:
        checked = protocol.validate(message, protocol.CLIENT)
        if isinstance(checked, protocol.Refusal):
            text = checked.msgid.format_map(checked.args)
            log.error("api client: %s is not a valid message: %s", message.get("t"), text)
            raise RequestRefused(protocol.ERROR_INVALID, text, {})
        return checked

    def _send_text(self, channel: _Channel, message: dict | None, text: str | None = None) -> None:
        """Post *message* to the I/O thread, encoded here (or *text*, already
        encoded: a request encodes before its pending entry is registered,
        so an oversized one is refused rather than leaked)."""
        if text is None:
            text = protocol.encode(message)

        def do_send():
            ws = channel.ws
            if ws is None or ws.get_state() != Soup.WebsocketState.OPEN:
                return
            try:
                ws.send_text(text)
            except GLib.Error as exc:
                log.error("api client: send failed: %s", exc)

        self._post(do_send)

    def _send_encoded(self, channel: _Channel, frames: list[bytes], text: str) -> None:
        """A request on *channel*, already encoded by `_encode_request`: its
        TAG_BLOB *frames* (if any) ahead of the request's *text* on the same
        connection."""
        if not frames:
            self._send_text(channel, None, text)
            return
        encoded = [GLib.Bytes.new(frame) for frame in frames]

        def do_send():
            # One job for the frames and the request behind them: two
            # threads' chunked requests on one connection must not
            # interleave, or the server joins the wrong bytes.
            ws = channel.ws
            if ws is None or ws.get_state() != Soup.WebsocketState.OPEN:
                return
            try:
                for frame in encoded:
                    ws.send_message(Soup.WebsocketDataType.BINARY, frame)
                ws.send_text(text)
            except GLib.Error as exc:
                log.error("api client: send failed: %s", exc)

        self._post(do_send)

    def _blocking(self, channel: _Channel, message: dict, timeout: float) -> dict:
        """Send on *channel* and wait for the reply (any thread but the I/O
        one)."""
        if self._on_io_thread():
            raise RuntimeError("a blocking call cannot run on the link's own thread")
        message = dict(message)
        message["id"] = self._mint()
        checked = self._check(message)
        if checked.kind != protocol.REQUEST:
            raise RequestRefused(protocol.ERROR_INVALID, f"{checked.type} is an event, not a request", {})
        frames, text = self._encode_request(checked.type, message)  # before the pending: no entry to leak
        pending = _Pending(checked.type, event=threading.Event())
        with self._lock:
            if channel.ws is None:
                raise RequestRefused(protocol.ERROR_GONE, "Not connected to the service", {})
            channel.pending[message["id"]] = pending
        self._send_encoded(channel, frames, text)
        if not pending.event.wait(timeout):
            with self._lock:
                channel.pending.pop(message["id"], None)
            raise RequestRefused(protocol.ERROR_GONE, "The service did not answer in time", {})
        return self._settle(pending)

    @staticmethod
    def _settle(pending: _Pending) -> dict:
        kind, value = pending.result
        if kind == "ok":
            return value
        # A refusal knows the frames it is raised through. One of them naming it
        # is a cycle, which keeps what they all hold, the widget that asked
        # included, until the collector comes by.
        pending.result = None
        try:
            raise value
        finally:
            del value

    def _request(self, message: dict, timeout: float | None = None) -> dict:
        """`Link.call`: the sync channel, blocking; `subscribe` on the
        primary with the main thread draining (see the module docstring).
        *timeout* replaces CALL_TIMEOUT_S for a reply known to take longer
        (a git run with its own timeout)."""
        if not self.connected:
            raise RequestRefused(protocol.ERROR_GONE, "Not connected to the service", {})
        wait = CALL_TIMEOUT_S if timeout is None else max(0.1, float(timeout))
        if message.get("t") == "subscribe" and threading.current_thread() is threading.main_thread():
            return self._primary_blocking(message, wait)
        return self._blocking(self._sync, message, wait)

    def http_get(
        self, path_query: str, headers: dict[str, str] | None = None, timeout: float = 60.0
    ) -> tuple[int, dict[str, str], bytes]:
        """A plain HTTP GET on the service's socket (`GET /api/blob`,
        §3.11): (status, the response's ETag / Content-Type headers, the
        body). Blocking, on the calling thread — a worker's, never the
        I/O thread — with a `Soup.Session` of its own, since libsoup's
        sync API is per thread and the link's session lives on its
        thread. Raises `ConnectionLost` when nothing answers."""
        return self._http("GET", path_query, headers, None, timeout)

    def http_put(
        self, path_query: str, body: bytes, headers: dict[str, str] | None = None, timeout: float = 120.0
    ) -> tuple[int, dict[str, str], bytes]:
        """A plain HTTP PUT of *body* on the service's socket (`PUT
        /api/upload`, §3.11, PR-2.7), as `http_get` does its GET."""
        return self._http("PUT", path_query, headers, body, timeout)

    def _http(
        self,
        method: str,
        path_query: str,
        headers: dict[str, str] | None,
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, dict[str, str], bytes]:
        if self._on_io_thread():
            raise RuntimeError("an HTTP request cannot run on the link's own thread")
        session = Soup.Session(remote_connectable=Gio.UnixSocketAddress.new(self.path))
        session.set_timeout(int(max(1.0, timeout)))
        message = Soup.Message.new(method, "http://collins" + path_query)
        if message is None:
            raise ValueError(f"not a URL path: {path_query!r}")
        # The service confines a blob by the client it is for (its `local`
        # proof): the header names this link's hello (api.server.CLIENT_HEADER).
        message.get_request_headers().replace("Collins-Client", self.client_id)
        for name, value in (headers or {}).items():
            message.get_request_headers().replace(name, value)
        if body is not None:
            message.set_request_body_from_bytes("application/octet-stream", GLib.Bytes.new(body))
        try:
            answer = session.send_and_read(message, None)
        except GLib.Error as err:
            raise ConnectionLost(err.message) from None
        status = int(message.get_status())
        response = message.get_response_headers()
        got = {}
        for name in ("ETag", "Content-Type", "Content-Length"):
            value = response.get_one(name)
            if value is not None:
                got[name] = value
        return status, got, bytes(answer.get_data() or b"")

    def _primary_blocking(self, message: dict, timeout: float) -> dict:
        done: list = []
        self.send(message, lambda fields: done.append(("ok", fields)), lambda r: done.append(("err", r)))
        if not self._drain_until(lambda: bool(done), timeout):
            raise RequestRefused(protocol.ERROR_GONE, "The service did not answer in time", {})
        kind, value = done.pop()
        if kind == "ok":
            return value
        try:
            raise value
        finally:
            del value  # as in `_settle`

    def send(self, message: dict, on_reply=None, on_refused=None) -> None:
        """A request on the primary; its reply lands on the main loop."""
        message = dict(message)
        message["id"] = self._mint()
        try:
            checked = self._check(message)
        except RequestRefused as refusal:
            if on_refused is not None:
                on_refused(refusal)
            return
        if checked.kind != protocol.REQUEST:
            if on_refused is not None:
                on_refused(RequestRefused(protocol.ERROR_INVALID, f"{checked.type} is an event", {}))
            return
        try:
            frames, text = self._encode_request(checked.type, message)
        except RequestRefused as refusal:
            if on_refused is not None:
                on_refused(refusal)
            else:
                log.warning("api client: %s refused: %s", checked.type, refusal.msgid)
            return
        pending = _Pending(checked.type, on_reply=on_reply, on_refused=on_refused)
        with self._lock:
            if not self.connected or self._primary.ws is None:
                refusal = RequestRefused(protocol.ERROR_GONE, "Not connected to the service", {})
                if on_refused is not None:
                    on_refused(refusal)
                else:
                    log.warning("api client: %s refused: not connected", checked.type)
                return
            self._primary.pending[message["id"]] = pending
        self._send_encoded(self._primary, frames, text)

    @staticmethod
    def _encode_request(kind: str, message: dict) -> tuple[list[bytes], str]:
        """The frames of a request: its TAG_BLOB frames (none for one that
        fits a frame; `protocol.split_request` for a `fs.write`'s text)
        and the text frame of the request itself (slim when chunked). Or
        the `invalid` refusal of one the protocol can't carry (over
        CHUNKED_MAX, a lone surrogate): decided before the pending entry
        exists, so nothing is left behind (the review of PR 604,
        should-fix 1 and nit 12)."""
        try:
            frames, slim = protocol.split_request(message)
            return frames, protocol.encode(slim)
        except ValueError as error:
            raise RequestRefused(protocol.ERROR_INVALID, f"{kind}: {error}", {}) from error

    def send_event(self, message: dict) -> None:
        """A client event on the primary (`resize`, `focus`, `theme`,
        `tool-reply`, `ack`)."""
        if not self.connected:
            return
        try:
            checked = self._check(message)
        except RequestRefused:
            return
        try:
            text = protocol.encode(dict(message))
        except ValueError as exc:
            # An event the frame cannot carry is dropped here, logged, not
            # raised into a resize or an ack (the verification of 604's fix pass).
            log.error("api client: %s event not sent: %s", checked.type, exc)
            return
        self._send_text(self._primary, dict(message), text)

    def send_input(self, pty: int, data: bytes) -> None:
        """A `0x02` frame on the primary."""
        if not self.connected or not data:
            return
        try:
            frame = protocol.pack_frame(protocol.TAG_INPUT, 0, pty, 0, bytes(data))
        except ValueError as exc:
            log.error("api client: an input frame the protocol refuses: %s", exc)
            return

        self._send_binary(self._primary, frame)

    def _send_binary(self, channel: _Channel, frame: bytes) -> None:
        def do_send():
            ws = channel.ws
            if ws is None or ws.get_state() != Soup.WebsocketState.OPEN:
                return
            try:
                ws.send_message(Soup.WebsocketDataType.BINARY, GLib.Bytes.new(frame))
            except GLib.Error as exc:
                log.error("api client: send failed: %s", exc)

        self._post(do_send)

    # -- inbound (the I/O thread) -------------------------------------------------------

    def _on_message(self, ws, kind, data: GLib.Bytes, channel: _Channel) -> None:
        if ws is not channel.ws:
            return  # a connection this link has already let go of
        payload = data.get_data() or b""
        try:
            if channel.name == protocol.CHANNEL_REACH:
                self._on_reach(channel, kind, payload)
            elif kind == Soup.WebsocketDataType.TEXT:
                self._on_text(channel, payload)
            elif channel is self._primary:
                self._on_binary(payload)
            else:
                self._on_chunk(channel, payload)
        except Exception:
            log.exception("api client: a frame's handling failed")

    def _on_reach(self, channel: _Channel, kind, payload: bytes) -> None:
        """What the reach channel brings: a stream's event or frame, handed
        on here on the I/O thread (never landed on the main loop), and the
        reply to its hello. Anything else is dropped, and so is everything
        from a channel whose connection is over."""
        if channel.generation != self._generation:
            return
        try:
            if kind == Soup.WebsocketDataType.TEXT:
                message = protocol.decode(payload)
            else:
                header, data = protocol.unpack_frame(payload)
        except ValueError as exc:
            log.warning("api client: a reach frame the protocol can't read: %s", exc)
            return
        if kind != Soup.WebsocketDataType.TEXT:
            if protocol.check_frame(header, protocol.SERVICE) is None and header.tag == protocol.TAG_REACH:
                if self.on_reach_frame is not None:
                    self.on_reach_frame(header.stream, header.flags, data)
            return
        re_id = protocol.response_id(message)
        if re_id is not None:
            if message.get("ok") is True:
                # The channel is the link's from its hello's answer on, here
                # on the thread everything of it arrives on: a stream can be
                # opened right behind that answer, and a close right behind
                # both is then `on_reach_closed`'s news like any other.
                with self._lock:
                    if channel is self._reach_opening and channel.generation == self._generation:
                        self._reach = channel
            self._on_response(channel, re_id, message)
            return
        checked = protocol.validate(message, protocol.SERVICE)
        if isinstance(checked, protocol.Refusal):
            log.warning("api client: a reach event the protocol refuses: %s", checked.msgid)
        elif checked.type in REACH_CHANNEL_EVENTS and self.on_reach_event is not None:
            self.on_reach_event(dict(message))

    def _on_chunk(self, channel: _Channel, payload: bytes) -> None:
        """A TAG_BLOB frame on the sync channel: part of a chunked reply
        (`protocol.split_reply`), kept until its reply arrives. Anything
        else in binary on that channel is dropped."""
        try:
            header, data = protocol.unpack_frame(payload)
        except ValueError as exc:
            log.warning("api client: a binary frame the protocol can't read: %s", exc)
            return
        if protocol.check_frame(header, protocol.SERVICE) is not None or header.tag != protocol.TAG_BLOB:
            return
        with self._lock:
            wanted = any(
                (re_id & protocol.STREAM_MASK) == header.stream for re_id in channel.pending
            )
            if not wanted:
                return  # no request of ours: a late chunk, or not for this link
            buffer = channel.blobs.setdefault(header.stream, bytearray())
            if header.offset != len(buffer) or len(buffer) + len(data) > protocol.CHUNKED_MAX:
                channel.blobs.pop(header.stream, None)  # out of order or over the bound: the reply is refused
                return
            buffer += data

    def _on_text(self, channel: _Channel, payload: bytes) -> None:
        try:
            message = protocol.decode(payload)
        except ValueError as exc:
            log.warning("api client: a frame the protocol can't read: %s", exc)
            return
        re_id = protocol.response_id(message)
        if re_id is not None:
            self._on_response(channel, re_id, message)
            return
        if channel is not self._primary:
            log.warning("api client: an event on the sync channel: %s", message.get("t"))
            return
        checked = protocol.validate(message, protocol.SERVICE)
        if isinstance(checked, protocol.Refusal):
            if checked.error == protocol.ERROR_UNKNOWN:
                # A type this build has never heard of: a newer service's
                # event, sent to every client it concerns. Dropped as the
                # spec has it, and said quietly: such an event can come
                # many times a minute and nothing is wrong.
                log.debug("api client: an event of a type unknown here, dropped: %s", message.get("t"))
            else:
                log.warning("api client: an event the protocol refuses: %s", checked.msgid)
            return
        if checked.kind != protocol.EVENT:
            return
        event = dict(message)
        self._land(lambda: self._dispatch_event(event))

    def _on_response(self, channel: _Channel, re_id: int, message: dict) -> None:
        with self._lock:
            pending = channel.pending.pop(re_id, None)
            chunks = channel.blobs.pop(re_id & protocol.STREAM_MASK, None)
        if pending is None:
            return
        joined = protocol.join_reply(message, bytes(chunks) if chunks is not None else None)
        if joined is None:
            self._complete(
                pending,
                ("err", RequestRefused(protocol.ERROR_INVALID, "The reply's chunks did not all arrive", {})),
            )
            return
        answer = protocol.validate_response(joined, pending.type)
        if isinstance(answer, protocol.Refusal):
            result = ("err", RequestRefused(protocol.ERROR_INVALID, answer.msgid, dict(answer.args)))
        elif answer.ok:
            result = ("ok", dict(answer.fields))
        else:
            result = (
                "err",
                RequestRefused(answer.error or protocol.ERROR_FAILED, answer.msgid or "", dict(answer.args)),
            )
        self._complete(pending, result)

    def _complete(self, pending: _Pending, result) -> None:
        pending.result = result
        if pending.event is not None:
            pending.event.set()
            return

        def land():
            kind, value = pending.result
            if kind == "ok":
                if pending.on_reply is not None:
                    pending.on_reply(value)
            elif pending.on_refused is not None:
                pending.on_refused(value)
            else:
                log.warning("api client: %s refused: %s", pending.type, value.msgid)

        self._land(land)

    def _on_binary(self, payload: bytes) -> None:
        try:
            header, data = protocol.unpack_frame(payload)
        except ValueError as exc:
            log.warning("api client: a binary frame the protocol can't read: %s", exc)
            return
        if protocol.check_frame(header, protocol.SERVICE) is not None or header.tag != protocol.TAG_OUTPUT:
            return
        self._land(lambda: self._dispatch_output(header.stream, data, header.flags))

    def _on_error(self, ws, error: GLib.Error, channel: _Channel) -> None:
        if channel.closing or ws is not channel.ws:
            return
        if channel.name == protocol.CHANNEL_REACH:
            self._reach_closed(channel, error.message)
            return
        self._lost(f"{channel.name}: {error.message}")

    def _on_closed(self, ws, channel: _Channel) -> None:
        # A close this link asked for, or the late close of a connection a
        # reconnect has already replaced, is not a loss.
        if channel.closing or ws is not channel.ws:
            return
        if channel.name == protocol.CHANNEL_REACH:
            self._reach_closed(channel, "the service closed the connection")
            return
        self._lost(f"{channel.name}: the service closed the connection")

    def _reach_closed(self, channel: _Channel, reason: str) -> None:
        """The reach channel closed and nobody here asked (the I/O thread):
        not the link's loss (D23). `on_reach_closed` hears it, unless the
        channel was still being opened, which `open_reach` then answers."""
        with self._lock:
            installed = channel is self._reach and channel.generation == self._generation
            ws, channel.ws = channel.ws, None
            channel.closing = True
        if ws is not None:
            self._close_socket(ws)
        self._fail_pending(channel, apilink.ANSWER_LOST_MSGID)
        if not installed:
            return
        log.warning("api client: the reach channel closed: %s", reason)
        if self.on_reach_closed is not None:
            try:
                self.on_reach_closed()
            except Exception:
                log.exception("api client: on_reach_closed failed")

    def _lost(self, reason: str) -> None:
        """The link is lost (any thread): fail everything, close the other
        channels, tell the owner once on the main loop."""
        with self._lock:
            if self._lost_reported:
                return
            self._lost_reported = True
        log.warning("api client: connection lost: %s", reason)
        self.close()
        if self.on_lost is not None:
            self._land(lambda: self.on_lost(reason))

    def _fail_pending(self, channel: _Channel, why: str) -> None:
        with self._lock:
            pending = list(channel.pending.values())
            channel.pending.clear()
        for entry in pending:
            self._complete(entry, ("err", RequestRefused(protocol.ERROR_GONE, why, {})))

    # -- dispatch (the main loop) -------------------------------------------------------

    def _dispatch_event(self, event: dict) -> None:
        pty = event.get("pty")
        if event.get("table"):
            # A row of the pty table for the subscription (the sidebar's
            # running rows, PR-1.12c): the mirrors hear it, never a view.
            self.dispatch(event)
            return
        if isinstance(pty, int):
            claimed = False
            for client in list(self._pty_clients):
                if pty in client.ptys:
                    claimed = True
                    client.on_event(event)
            if not claimed and event.get("t") in ("pty", "pty-exited"):
                for client in list(self._pty_clients):
                    client.on_event(event)
            if event.get("t") == "pty-exited":
                for client in self._pty_clients:
                    client.ptys.discard(pty)
                self._fed.pop(pty, None)
                self._acked.pop(pty, None)
        self.dispatch(event)

    def _dispatch_output(self, pty: int, data: bytes, flags: int) -> None:
        claimed = False
        for client in list(self._pty_clients):
            if pty in client.ptys:
                claimed = True
                client.on_output(pty, data, flags)
        if not claimed and self._on_output is not None:
            self._on_output(pty, data, flags)
        if flags == 0 and data:
            self._count_fed(pty, len(data))

    # -- acks -------------------------------------------------------------------------

    def _count_fed(self, pty: int, n: int) -> None:
        """*n* more live bytes fed to a VTE for *pty*: ack at once once
        `ACK_BYTES` are unacked, else arm one `ACK_MS` timer that acks
        every pty (one timer for all of them, started by the first unacked
        frame: a frame later than that waits at most ACK_MS too)."""
        fed = self._fed.get(pty, 0) + n
        self._fed[pty] = fed
        if fed - self._acked.get(pty, 0) >= protocol.ACK_BYTES:
            self._ack(pty)
        elif not self._ack_source:
            self._ack_source = GLib.timeout_add(
                protocol.ACK_MS, self._ack_all, priority=GLib.PRIORITY_DEFAULT
            )

    def _ack(self, pty: int) -> None:
        fed = self._fed.get(pty, 0)
        if fed > self._acked.get(pty, 0):
            self._acked[pty] = fed
            self.send_event({"t": "ack", "pty": pty, "offset": fed})

    def _ack_all(self) -> bool:
        self._ack_source = 0
        for pty in list(self._fed):
            self._ack(pty)
        return GLib.SOURCE_REMOVE

    def _cancel_ack_timer(self) -> None:
        if self._ack_source:
            GLib.source_remove(self._ack_source)
            self._ack_source = 0
        self._fed.clear()
        self._acked.clear()

    # -- the per-tab clients -----------------------------------------------------------

    def pty_client(self, on_output: OutputCallback, on_event: EventCallback, device: str = "") -> PtyClient:
        """A client for one tab or panel shell: the surface a tab's
        pty needs (`request`, `send_input`, `send_event`,
        `close`, `closed`), fed the output frames and events of the ptys it
        spawns or attaches."""
        client = PtyClient(self, on_output, on_event, device or self.device)
        self._pty_clients.append(client)
        return client

    def _forget_pty_client(self, client: PtyClient) -> None:
        if client in self._pty_clients:
            self._pty_clients.remove(client)


class PtyClient:
    """One tab's (or panel shell's) view of the link. Built by
    `SocketLink.pty_client`."""

    def __init__(
        self, link: SocketLink, on_output: OutputCallback, on_event: EventCallback, device: str
    ) -> None:
        self.link = link
        self.on_output = on_output
        self.on_event = on_event
        self.device = device
        self.ptys: set[int] = set()
        self.closed = False

    @property
    def term(self) -> dict:
        return self.link.term

    def request(self, message: dict) -> dict:
        """`Link.call`, with the ptys this client shows kept up to date
        (an `attach` or a `spawn` claims its pty; `detach` releases it)."""
        if self.closed:
            raise RequestRefused(protocol.ERROR_GONE, "the connection is closed", {})
        kind = message.get("t")
        if kind == "attach" and isinstance(message.get("pty"), int):
            # Claimed before the reply: the redraw's frames may land first.
            self.ptys.add(message["pty"])
        reply = self.link.call(message)
        if kind == "spawn" and isinstance(reply.get("pty"), int):
            self.ptys.add(reply["pty"])
        elif kind == "detach" and isinstance(message.get("pty"), int):
            self.ptys.discard(message["pty"])
        return reply

    def send(self, message: dict, on_reply=None, on_refused=None) -> None:
        """`Link.send`: the same ask with no wait, its answer landing on
        the main loop (a request the main thread makes on a timer)."""
        if self.closed:
            if on_refused is not None:
                on_refused(RequestRefused(protocol.ERROR_GONE, "the connection is closed", {}))
            return
        self.link.send(message, on_reply, on_refused)

    def claim(self, pty: int) -> None:
        """Hear *pty*'s frames and events without a request (a reattach
        after a reconnect claims before it asks)."""
        self.ptys.add(pty)

    def send_event(self, message: dict) -> None:
        if not self.closed:
            self.link.send_event(message)

    def send_input(self, pty: int, data: bytes) -> None:
        if not self.closed:
            self.link.send_input(pty, data)

    def close(self) -> None:
        """The tab is done with its ptys: nothing is sent (a tab detaches
        or closes its pty itself); the client just stops hearing."""
        if self.closed:
            return
        self.closed = True
        self.ptys.clear()
        self.link._forget_pty_client(self)


def read_local_proof(app_id: str) -> bytes | None:
    """The 32 proof bytes of the service for *app_id* on this filesystem,
    or None when the file is not what the service writes (see
    `SocketLink.prove_local`)."""
    import stat

    from . import server as api_server

    path = api_server.proof_path(app_id)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None
        if stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
            return None
        if info.st_size != protocol.LOCAL_PROOF_BYTES:
            return None
        data = os.read(fd, protocol.LOCAL_PROOF_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(data) != protocol.LOCAL_PROOF_BYTES:
        return None
    return data


def default_locale() -> str:
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(name)
        if value:
            return value.split(":")[0][:64]
    return ""
