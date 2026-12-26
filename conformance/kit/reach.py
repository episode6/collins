# SPDX-License-Identifier: MIT
# Copyright (c) 2026 episode6, Inc.
#
# Part of the conformance kit for the Collins service API (conformance/),
# licensed MIT like the specification it tests (see conformance/LICENSE),
# unlike the rest of Collins. Standard library only.
"""The client's end of client reach, as the kit plays it.

`ReachEnd` sits on one `Client`: it opens the reach channel, makes offers
and keeps every stream the server opened, with what came on it. **It runs
nothing and dials nothing**: a check answers a `reach.open`, sends the
output and the exit status it wants the session to see, and reads what the
session wrote (docs/api/sessions.md, Client reach).

What the page asks of any server is held on every stream as it arrives and
noted in `faults`: a frame's payload within `REACH_FRAME_MAX`, its `offset`
the count of the bytes before it, never more than `REACH_WINDOW` bytes
outstanding, nothing after the last frame or after the stream's end, no
credit for bytes that were never sent, and a connection asked for by a literal
IPv4 address inside the networks this client offers for that pty.
"""

from __future__ import annotations

import ipaddress
import time
from dataclasses import dataclass, field

from . import client as apiclient
from . import proto
from .reporter import CheckFailed


@dataclass
class Stream:
    """One stream, from the `reach.open` that made it."""

    id: int
    pty: int | None
    kind: str
    argv: list[str]
    opened: apiclient.Event
    connection: object  # the reach channel it came on
    host: str = ""  # of a `tcp` one
    port: int = 0
    received: bytearray = field(default_factory=bytearray)  # what the session's end sent
    eof: bool = False  # the server's last frame has come
    owed: int = 0  # bytes received and not yet credited
    hold: bool = False  # leave them so: the check credits by hand
    sent: int = 0
    credited: int = 0  # of what was sent, by the server
    closed: apiclient.Event | None = None  # the server's `reach.close`
    ended: bool = False  # by either side

    @property
    def outstanding(self) -> int:
        return self.sent - self.credited

    @property
    def reason(self) -> str | None:
        return self.closed.get("reason") if self.closed is not None else None


def _number(value: object) -> int:
    """*value* where it is a number, else 0: that it is none is the client's to
    report, and this end only has to go on."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _networks(fields: dict) -> list:
    """The networks an offer names, of those the page lets a server use. One
    it cannot read names none; the kit reads what its own checks send."""
    if fields.get("net") is not True or not isinstance(fields.get("exec"), bool):
        return []
    networks = []
    for entry in fields.get("routes") or []:
        try:
            networks.append(ipaddress.IPv4Network(entry if isinstance(entry, str) and "/" in entry else ""))
        except ValueError:
            pass
    return networks


class ReachEnd:
    def __init__(self, client: apiclient.Client) -> None:
        self.client = client
        self.streams: list[Stream] = []  # in the order they were opened
        self.faults: list[str] = []
        self.p = proto.load()
        self.routes: dict[object, list] = {}  # by pty, the networks this client offers
        client.listeners.append(self._event)
        client.on_reach_frame = self._frame

    # -- the channel and the offers -------------------------------------------

    def open(self) -> None:
        """Open the reach channel, or replace the one that is open."""
        reply = self.client.open_reach()
        if not reply.ok:
            raise CheckFailed(f"the reach channel's hello: {reply.describe()}")

    def offer(self, pty: int, net: bool = False, routes: list | None = None, exec_: bool = False) -> None:
        """An offer on the primary, taken by the server when this returns."""
        fields = {"pty": pty, "net": net, "exec": exec_}
        if routes is not None:
            fields["routes"] = routes
        self.send_offer(fields)

    def send_offer(self, fields: dict) -> None:
        pty, routes = fields.get("pty"), _networks(fields)
        withdrawn = [pty] if isinstance(pty, int) else list(self.routes)
        before = self.routes.get(pty, [])
        # An open sent before the server read this one goes by the offer it
        # replaces: either counts until the server has answered behind it.
        self.routes[pty] = before + routes
        self.client.send_event("reach.offer", **fields)
        self.settle()
        for each in withdrawn:  # every pty, when an offer names none that can be read
            self.routes[each] = routes if each == pty else []

    def settle(self) -> None:
        """A request behind what was sent on the primary: answered, so the
        server has read all of it (one connection's messages keep their order,
        two clients' do not)."""
        reply = self.client.call("service.status")
        if not reply.ok:
            raise CheckFailed(f"service.status: {reply.describe()}")

    # -- what arrives ---------------------------------------------------------

    def find(self, stream_id: int) -> Stream | None:
        return next((s for s in reversed(self.streams) if s.id == stream_id), None)

    def _event(self, event: apiclient.Event) -> None:
        if event.connection != "reach":
            return
        if event.type == "reach.open":
            before = self.find(event.get("stream"))
            if before is not None and not before.ended:
                self.faults.append(f"reach.open reused the live stream {before.id}")
            self.streams.append(
                Stream(event.get("stream"), event.get("pty"), str(event.get("kind")),
                       list(event.get("argv") or []), event, self.client.reach,
                       str(event.get("host") or ""), _number(event.get("port")))
            )  # fmt: skip
            self._asked(self.streams[-1])
            return
        stream = self.find(event.get("stream"))
        if stream is None:
            self.faults.append(f"{event.type} for stream {event.get('stream')}, which was never opened")
            return
        if event.type == "reach.credit":
            stream.credited += _number(event.get("bytes"))
            if stream.credited > stream.sent:
                self.faults.append(
                    f"stream {stream.id}: {stream.credited} bytes credited of {stream.sent} sent"
                )
        elif event.type == "reach.close" and stream.closed is None:
            stream.closed = event
            stream.ended = True

    def _asked(self, stream: Stream) -> None:
        """Rule 3, of a connection: a literal address inside what was offered."""
        if stream.kind != "tcp":
            return
        try:
            host = ipaddress.IPv4Address(stream.host)
        except ValueError:
            self.faults.append(f"stream {stream.id}: `host` is {stream.host!r}, no literal IPv4 address")
            return
        if not any(host in network for network in self.routes.get(stream.pty, [])):
            self.faults.append(f"stream {stream.id}: asked for {host}, outside the networks offered")

    def _frame(self, connection, header, data: bytes) -> None:
        stream = self.find(header.stream)
        if stream is None:
            self.faults.append(f"a frame for stream {header.stream}, which was never opened")
            return
        p = self.p
        if stream.closed is not None:
            self.faults.append(f"stream {stream.id}: a frame after the server's own reach.close")
        if stream.eof:
            self.faults.append(f"stream {stream.id}: a frame after the server's last one")
        if len(data) > p.REACH_FRAME_MAX:
            self.faults.append(f"stream {stream.id}: a frame of {len(data)} payload bytes")
        if header.offset != len(stream.received):
            self.faults.append(
                f"stream {stream.id}: offset {header.offset} after {len(stream.received)} payload bytes"
            )
        stream.received.extend(data)
        stream.owed += len(data)
        if stream.owed > p.REACH_WINDOW:
            self.faults.append(f"stream {stream.id}: {stream.owed} bytes outstanding, over REACH_WINDOW")
        stream.eof = stream.eof or bool(header.flags & p.FLAG_REACH_EOF)
        if not stream.hold and not stream.ended:
            self.credit(stream)

    # -- what a check sends ---------------------------------------------------

    def _send(self, stream: Stream, message: dict) -> None:
        if self.client.reach is stream.connection and stream.connection is not None:
            stream.connection.send(message)

    def answer(self, stream: Stream, ok: bool = True, reason: str | None = None) -> None:
        message = {"t": "reach.result", "stream": stream.id, "ok": ok}
        if reason is not None:
            message["reason"] = reason
        stream.ended = stream.ended or not ok
        self._send(stream, message)

    def credit(self, stream: Stream, count: int | None = None) -> None:
        count = stream.owed if count is None else count
        if count > 0:
            stream.owed -= count
            self._send(stream, {"t": "reach.credit", "stream": stream.id, "bytes": count})

    def frame(self, stream: Stream, data: bytes = b"", err: bool = False, eof: bool = False) -> None:
        """One frame, whatever the window says."""
        p = self.p
        flags = (p.FLAG_REACH_ERR if err else 0) | (p.FLAG_REACH_EOF if eof else 0)
        if self.client.reach is stream.connection and stream.connection is not None:
            stream.connection.send_binary(p.pack_frame(p.TAG_REACH, flags, stream.id, stream.sent, data))
        stream.sent += len(data)

    def write(self, stream: Stream, data: bytes, err: bool = False, timeout: float = 20.0) -> None:
        """*data* in frames, inside the window, waiting for credit where it is spent."""
        p = self.p
        deadline = time.monotonic() + timeout
        view = memoryview(data)
        while len(view):
            room = min(p.REACH_WINDOW - stream.outstanding, p.REACH_FRAME_MAX, len(view))
            if room > 0:
                self.frame(stream, bytes(view[:room]), err=err)
                view = view[room:]
                self.client.pump(0.0)
                continue
            if stream.ended:
                raise CheckFailed(f"the stream ended ({stream.reason!r}) with {len(view)} bytes to send")
            if time.monotonic() >= deadline:
                raise CheckFailed(
                    f"no credit within {timeout:.0f} s: {stream.credited} of {stream.sent} bytes credited"
                )
            self.client.pump(0.05)

    def close(self, stream: Stream, reason: str = "exit", code: int | None = None) -> None:
        message: dict = {"t": "reach.close", "stream": stream.id, "reason": reason}
        if code is not None:
            message["code"] = code
        stream.ended = True
        self._send(stream, message)

    # -- waiting --------------------------------------------------------------

    def wait_open(self, since: int, timeout: float = 10.0) -> Stream | None:
        """The first stream opened after the *since*th."""
        self.client.wait_until(lambda: len(self.streams) > since, timeout)
        return self.streams[since] if len(self.streams) > since else None
