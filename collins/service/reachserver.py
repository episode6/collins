# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The socket a program of a session asks for a client's help on.

`ReachServer` listens on `mcptools.reach_socket_path` (0600, in the 0700
runtime directory) and turns a connection into the session's end of a
client reach stream (`reach.LocalEnd`): the relay (`reach.ReachRelay`)
joins it to a command the serving client runs. Gio for the listening
socket, GLib fd watches for the connections; everything runs on the main
loop, nothing blocks it, and nothing here imports GTK.

**The first line** of a connection is one JSON object of at most
`FIRST_LINE_MAX` bytes, `{"v": 1, "op": …}`, and has `FIRST_LINE_S` to
arrive. The one op served is `exec`, with an `argv`; every other op, and
anything that is no such line, is answered `{"ok":false,"reason":"error"}`
and closed.

**Who is asking** is the kernel's word (`mcpserver.peer_pid`), never the
line's: the socket is open to every process of the user's and is bound
into every sandboxed session's box. The injected *find_pty* says which
agent pty the pid acts for, and a pid that is no live session's is answered
`{"ok":false,"reason":"session"}`, the relay never asked. The pid is held to
the process that connected by a pidfd taken at accept (`peer_of`): the
caller chooses when its first line comes and may be gone by then, its pid
another program's in another session's tree. So the pid is looked up first
and the pidfd asked after it: a process still alive then held its pid all
through the lookup. One that has exited, or that no pidfd could be had for,
is refused as no session's.

**After the answer** `{"ok":true}` the connection carries records both
ways: a type byte, the payload's length as a big-endian u32, the payload
(at most `protocol.REACH_FRAME_MAX` bytes).

    0  stdin          session -> service
    1  stdout         service -> session
    2  stderr         service -> session
    3  end of stdin   session -> service, no payload
    4  exit           service -> session, one byte: the exit status

A record of a type the service does not take, one too long, and one after
the end of stdin end the connection. So does the peer closing its side:
the program that asked was interrupted, and its command ends with it. That
is noticed whether or not the connection is being read (a full window
pauses it, and it is not read before the client's answer).

**How it ends** is `reach.LocalEnd.close`'s rule. After a clean end
(`reach.CLEAN_CLOSES`) what is queued is written, then the exit record,
then the connection closes; a peer that takes nothing for `WRITE_S`
meanwhile is dropped. After any other reason it closes at once, what is
queued dropped and no exit record written, which is how the other end
tells a command that was cut off from one that finished.

Nothing of a stream is logged or kept: a line per connection says its op,
the pty, a command's `argv[0]` and the verdict.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import select
import socket
import struct
from collections import deque
from collections.abc import Callable
from typing import Protocol

from gi.repository import Gio, GLib

from .. import mcpserver
from ..api import protocol
from . import reach

log = logging.getLogger(__name__)

VERSION = 1
FIRST_LINE_MAX = 512 * 1024
FIRST_LINE_S = 5.0
# How long a connection that is closing waits for its peer to take some of
# what is still to be written.
WRITE_S = 10.0

STDIN, STDOUT, STDERR, STDIN_END, EXIT = range(5)
HEADER = struct.Struct(">BI")
# What a command's exit record says when its client reported no status.
NO_STATUS = 255

# Why a caller is refused before the relay is asked. (The relay's own
# reasons are `reach.REFUSALS`.)
REFUSED_ERROR = "error"
REFUSED_SESSION = "session"

# Linux 6.5's option for a pidfd of the process that connected (Python's
# `socket` has no name for it).
SO_PEERPIDFD = 77

_READ = 64 * 1024
_BROKEN = GLib.IOCondition.HUP | GLib.IOCondition.ERR | GLib.IOCondition.NVAL


class Relay(Protocol):
    def open_exec(self, pty_id: int, argv: list[str], local: reach.LocalEnd) -> None: ...


def _line(record: dict) -> bytes:
    return json.dumps(record, separators=(",", ":")).encode("utf-8") + b"\n"


def peer_of(connection: Gio.SocketConnection) -> tuple[int | None, int | None]:
    """The process at the other end of *connection*, just accepted: its pid
    by the kernel's word, and a pidfd that is that process's and nobody
    else's, the caller's to close. Either is None when it can't be had."""
    pid = mcpserver.peer_pid(connection)
    if pid is None or pid <= 0:
        return None, None
    try:
        with socket.socket(fileno=os.dup(connection.get_socket().get_fd())) as sock:
            pidfd = sock.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD)
    except OSError as exc:
        if exc.errno != errno.ENOPROTOOPT:
            return pid, None  # the kernel's word is that it is gone
        try:
            pidfd = os.pidfd_open(pid)
        except (OSError, AttributeError):
            return pid, None
    os.set_inheritable(pidfd, False)
    return pid, pidfd


class _Peer:
    """`peer_of`'s answer, kept until its caller has been looked up."""

    def __init__(self, pid: int | None, pidfd: int | None) -> None:
        self.pid = pid
        self._pidfd = pidfd

    @property
    def pinned(self) -> bool:
        return self.pid is not None and self._pidfd is not None

    def alive(self) -> bool:
        """Whether the process has not exited (its pidfd reads ready once
        it has)."""
        if self._pidfd is None:
            return False
        poll = select.poll()
        poll.register(self._pidfd, select.POLLIN)
        return not poll.poll(0)

    def close(self) -> None:
        pidfd, self._pidfd = self._pidfd, None
        if pidfd is not None:
            os.close(pidfd)


class _Wire:
    """One connection's socket on the main loop: reads while asked to,
    writes what is queued as the peer takes it, and closes once.

    The owner sets `on_read(bytes)` and `on_gone()` (the peer closed, or
    the socket broke: said once, and never after `finish` or `drop`), and
    `on_drained()` if it wants to hear `queued` fall back to zero. None of
    the three is called from inside a method of the wire.
    """

    def __init__(self, sock: socket.socket, on_closed: Callable[[_Wire], None]) -> None:
        self._sock = sock
        self._sock.setblocking(False)
        self._on_closed = on_closed
        self.on_read: Callable[[bytes], None] | None = None
        self.on_gone: Callable[[], None] | None = None
        self.on_drained: Callable[[], None] | None = None
        # [what is left to write, how much of it the owner counts]
        self._out: deque[list] = deque()
        self.queued = 0
        self.closed = False
        self._finishing = False
        self._reading = False
        self._watch = 0
        self._watched: GLib.IOCondition | None = None
        self._deadline = 0
        self._sync()

    def reading(self, on: bool) -> None:
        self._reading = on
        self._sync()

    def write(self, head: bytes, payload: bytes = b"") -> None:
        """Queue *head* and *payload*; only the payload counts in `queued`."""
        if self.closed or self._finishing:
            return
        self._out.append([memoryview(head + payload), len(payload)])
        self.queued += len(payload)
        self._sync()

    def finish(self) -> None:
        """Close once everything queued is written, or once the peer has
        taken none of it for `WRITE_S`. Nothing is read or said any more."""
        if self.closed or self._finishing:
            return
        self._finishing = True
        self._reading = False
        self.on_read = self.on_gone = self.on_drained = None
        if not self._out:
            self.drop()
            return
        self._arm_deadline()
        self._sync()

    def drop(self) -> None:
        """Close now; what is queued is dropped."""
        if self.closed:
            return
        self.closed = True
        self.on_read = self.on_gone = self.on_drained = None
        self._disarm_deadline()
        if self._watch:
            GLib.source_remove(self._watch)
            self._watch = 0
        self._out.clear()
        self.queued = 0
        self._sock.close()
        self._on_closed(self)

    # -- the main loop's side

    def _sync(self) -> None:
        """Watch the socket for what is wanted of it now. A peer that went
        away is always watched for (poll reports it unasked)."""
        if self.closed:
            return
        wanted = _BROKEN
        if self._reading:
            wanted |= GLib.IOCondition.IN
        if self._out:
            wanted |= GLib.IOCondition.OUT
        if self._watch and wanted == self._watched:
            return
        if self._watch:
            GLib.source_remove(self._watch)
        self._watched = wanted
        self._watch = GLib.io_add_watch(self._sock.fileno(), GLib.PRIORITY_DEFAULT, wanted, self._ready)

    def _ready(self, _fd: int, condition: GLib.IOCondition) -> bool:
        watch = self._watch
        if self._out and condition & GLib.IOCondition.OUT:
            self._send()
        if not self.closed:
            # (Bytes the peer wrote before it closed are read first.)
            if self._reading and condition & GLib.IOCondition.IN:
                self._receive()
            elif condition & _BROKEN:
                self.lose()
        # What was called may have closed the wire or changed its watch,
        # which removed this source.
        return GLib.SOURCE_CONTINUE if self._watch == watch else GLib.SOURCE_REMOVE

    def _send(self) -> None:
        held = self.queued
        moved = False
        while self._out:
            entry = self._out[0]
            try:
                sent = self._sock.send(entry[0], socket.MSG_NOSIGNAL)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                self.lose()
                return
            moved = True
            entry[0] = entry[0][sent:]
            left = min(entry[1], len(entry[0]))
            self.queued -= entry[1] - left
            entry[1] = left
            if not entry[0]:
                self._out.popleft()
        if self._finishing:
            if not self._out:
                self.drop()
            elif moved:
                self._arm_deadline()
            return
        self._sync()
        if held and not self.queued and self.on_drained is not None:
            self.on_drained()

    def _receive(self) -> None:
        try:
            data = self._sock.recv(_READ)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if not data:
            self.lose()
        elif self.on_read is not None:
            self.on_read(data)

    def lose(self) -> None:
        """The connection is gone: closed here, and its owner told."""
        said = self.on_gone
        self.drop()
        if said is not None:
            said()

    def _arm_deadline(self) -> None:
        self._disarm_deadline()
        self._deadline = GLib.timeout_add(int(WRITE_S * 1000), self._late, priority=GLib.PRIORITY_DEFAULT)

    def _disarm_deadline(self) -> None:
        if self._deadline:
            GLib.source_remove(self._deadline)
            self._deadline = 0

    def _late(self) -> bool:
        self._deadline = 0
        log.info("reach socket: a closing connection dropped: its peer took nothing for %.0f s", WRITE_S)
        self.drop()
        return GLib.SOURCE_REMOVE


class ExecEnd:
    """A command's `reach.LocalEnd` over the connection of the program that
    asked for it. *held* is what came behind the first line, *said* is told
    the verdict once, for the log."""

    def __init__(self, wire: _Wire, held: bytes, said: Callable[[str], None]) -> None:
        self.on_data: Callable[[bytes], None] | None = None
        self.on_eof: Callable[[], None] | None = None
        self.on_closed: Callable[[], None] | None = None
        self.on_drained: Callable[[], None] | None = None
        self._wire = wire
        self._in = bytearray(held)
        self._said = said
        self._open = False
        self._over = False
        self._paused = False
        self._ended_stdin = False
        self._parse_source = 0
        wire.on_read = self._read
        wire.on_gone = self._gone
        wire.on_drained = self._drained

    @property
    def queued(self) -> int:
        return self._wire.queued

    # -- what the relay calls

    def accept(self) -> None:
        if self._open or self._over:
            return
        self._open = True
        self._said("opened")
        self._wire.write(_line({"ok": True}))
        self._take_up()

    def refuse(self, reason: str) -> None:
        if self._over:
            return
        self._end()
        self._said(reason)
        self._wire.write(_line({"ok": False, "reason": reason}))
        self._wire.finish()

    def write(self, data: bytes, err: bool = False) -> None:
        if self._over:
            return
        for start in range(0, len(data), protocol.REACH_FRAME_MAX):
            piece = data[start : start + protocol.REACH_FRAME_MAX]
            self._wire.write(HEADER.pack(STDERR if err else STDOUT, len(piece)), piece)

    def eof(self) -> None:
        """Nothing: a command's outputs end with its exit record."""

    def close(self, reason: str, code: int | None = None) -> None:
        if self._over:
            return
        self._end()
        if reason not in reach.CLEAN_CLOSES:
            self._wire.drop()
            return
        status = code if isinstance(code, int) and 0 <= code <= 255 else NO_STATUS
        self._wire.write(HEADER.pack(EXIT, 1), bytes([status]))
        self._wire.finish()

    def pause(self) -> None:
        self._paused = True
        self._wire.reading(False)

    def resume(self) -> None:
        self._paused = False
        if self._open and not self._over:
            self._take_up()

    # -- what the connection says

    def _take_up(self) -> None:
        """Read, once the caller has returned: records already here are
        handed on from the main loop, never from inside `accept` or
        `resume`, which the relay calls in the middle of its own work."""
        if self._paused or self._parse_source:
            return
        self._parse_source = GLib.idle_add(self._go_on, priority=GLib.PRIORITY_DEFAULT)

    def _go_on(self) -> bool:
        self._parse_source = 0
        self._parse()
        if not self._over and not self._paused:
            self._wire.reading(True)
        return GLib.SOURCE_REMOVE

    def _read(self, data: bytes) -> None:
        self._in += data
        self._parse()

    def _parse(self) -> None:
        """Hand on every whole record held, until the relay pauses."""
        while not self._over and not self._paused and len(self._in) >= HEADER.size:
            kind, length = HEADER.unpack_from(self._in)
            if (
                kind not in (STDIN, STDIN_END)
                or length > protocol.REACH_FRAME_MAX
                or self._ended_stdin
                or (kind == STDIN_END and length)
            ):
                self._broken(kind, length)
                return
            end = HEADER.size + length
            if len(self._in) < end:
                return
            payload = bytes(self._in[HEADER.size : end])
            del self._in[:end]
            if kind == STDIN_END:
                self._ended_stdin = True
                if self.on_eof is not None:
                    self.on_eof()
            elif payload and self.on_data is not None:
                self.on_data(payload)

    def _broken(self, kind: int, length: int) -> None:
        log.warning("reach socket: a record of type %d and %d bytes: the connection is closed", kind, length)
        self._wire.lose()

    def _drained(self) -> None:
        if self.on_drained is not None:
            self.on_drained()

    def _gone(self) -> None:
        if self._over:
            return
        told = self.on_closed
        self._end()
        if told is not None:
            told()

    def _end(self) -> None:
        """Over: nothing is called back from here on."""
        self._over = True
        self._in.clear()
        self.on_data = self.on_eof = self.on_closed = self.on_drained = None
        if self._parse_source:
            GLib.source_remove(self._parse_source)
            self._parse_source = 0


class _Greeting:
    """A connection until its first line is in: *heard(line, rest)* once,
    with None for a line that is late or too long."""

    def __init__(self, wire: _Wire, heard: Callable[[bytes | None, bytes], None]) -> None:
        self._wire = wire
        self._heard = heard
        self._in = bytearray()
        self._timer = GLib.timeout_add(int(FIRST_LINE_S * 1000), self._late, priority=GLib.PRIORITY_DEFAULT)
        wire.on_read = self._read
        wire.on_gone = self.cancel
        wire.reading(True)

    def _read(self, data: bytes) -> None:
        searched = len(self._in)
        self._in += data
        end = self._in.find(b"\n", searched)
        if end > FIRST_LINE_MAX or (end < 0 and len(self._in) > FIRST_LINE_MAX):
            self._done(None)
        elif end >= 0:
            self._done(bytes(self._in[:end]), bytes(self._in[end + 1 :]))

    def _late(self) -> bool:
        self._timer = 0
        self._done(None)
        return GLib.SOURCE_REMOVE

    def _done(self, line: bytes | None, rest: bytes = b"") -> None:
        self.cancel()
        self._in.clear()
        self._wire.reading(False)
        self._wire.on_read = self._wire.on_gone = None
        self._heard(line, rest)

    def cancel(self) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0


class ReachServer:
    """Owns the listening socket and every connection to it. *relay* is
    asked for the streams (`open_exec`); *find_pty(pid)* is the agent pty of
    the session the process *pid* acts for, None when it is no live
    session's. Both are called on the main loop. *peer* is `peer_of` (a
    test's own answer)."""

    def __init__(
        self,
        socket_path: str,
        relay: Relay,
        find_pty: Callable[[int], int | None],
        peer: Callable[[Gio.SocketConnection], tuple[int | None, int | None]] = peer_of,
    ) -> None:
        self._path = socket_path
        self._relay = relay
        self._find_pty = find_pty
        self._peer_of = peer
        self._service: Gio.SocketService | None = None
        self._wires: set[_Wire] = set()

    def start(self) -> None:
        """Bind the socket (`mcpserver.listen_on`), 0600, and start
        accepting. Raises on failure."""
        service = mcpserver.listen_on(self._path)
        self._service = service
        try:
            os.chmod(self._path, 0o600)
        except OSError:
            self.stop()
            raise
        service.connect("incoming", self._on_incoming)

    def stop(self) -> None:
        """Stop accepting, close every connection (a stream still open
        hears its peer went away), remove the socket file."""
        if self._service is not None:
            self._service.stop()
            self._service.close()
            self._service = None
            try:
                os.unlink(self._path)
            except OSError:
                pass
        for wire in list(self._wires):
            wire.lose()

    # -- a connection's first line

    def _on_incoming(self, _service, connection: Gio.SocketConnection, _source) -> bool:
        try:
            self._welcome(connection)
        except Exception:  # noqa: BLE001 - one connection's failure is not the socket's
            log.exception("reach socket: a connection could not be taken")
        return True

    def _welcome(self, connection: Gio.SocketConnection) -> None:
        peer = _Peer(*self._peer_of(connection))
        try:
            # Its own descriptor, so that when it closes is decided here alone.
            sock = socket.socket(fileno=os.dup(connection.get_socket().get_fd()))
        except OSError:
            peer.close()
            raise
        finally:
            connection.close(None)

        def closed(wire: _Wire) -> None:
            self._wires.discard(wire)
            peer.close()

        wire = _Wire(sock, closed)
        self._wires.add(wire)
        _Greeting(wire, lambda line, rest: self._heard(wire, peer, line, rest))

    def _pty_of(self, peer: _Peer) -> int | None:
        """The agent pty *peer* acts for, asked once, when its first line is
        in; None for one no live session owns, one that has exited and one
        that could not be pinned."""
        if not peer.pinned:
            return None
        pty_id = self._find_pty(peer.pid)
        return pty_id if peer.alive() else None

    def _heard(self, wire: _Wire, peer: _Peer, line: bytes | None, rest: bytes) -> None:
        try:
            self._serve(wire, peer, line, rest)
        except Exception:  # noqa: BLE001 - the lookup failed: this caller's answer, no more
            log.exception("reach socket: a request from pid %s failed", peer.pid)
            self._refuse(wire, REFUSED_ERROR)
        finally:
            peer.close()

    def _serve(self, wire: _Wire, peer: _Peer, line: bytes | None, rest: bytes) -> None:
        request = _request(line)
        op = request.get("op") if request is not None else None
        argv = request.get("argv") if request is not None else None
        if op != "exec" or not isinstance(argv, list) or not reach.argv_fits(argv):
            log.info("reach socket: %s from pid %s: %s", _shown_op(op), peer.pid, REFUSED_ERROR)
            self._refuse(wire, REFUSED_ERROR)
            return
        what = reach.shown_arg(argv[0])
        pty_id = self._pty_of(peer)
        if pty_id is None:
            log.info("reach socket: exec %s from pid %s: no session's: %s", what, peer.pid, REFUSED_SESSION)
            self._refuse(wire, REFUSED_SESSION)
            return

        def said(verdict: str) -> None:
            log.info("reach socket: exec %s from pid %s, pty %s: %s", what, peer.pid, pty_id, verdict)

        end = ExecEnd(wire, rest, said)
        try:
            self._relay.open_exec(pty_id, argv, end)
        except Exception:  # noqa: BLE001 - whatever the relay kept of it hears its end is gone
            log.exception("reach socket: the relay failed on a request from pid %s", peer.pid)
            wire.lose()

    def _refuse(self, wire: _Wire, reason: str) -> None:
        wire.write(_line({"ok": False, "reason": reason}))
        wire.finish()


def _request(line: bytes | None) -> dict | None:
    """The first line's object, None unless it is one with `"v": 1` and a
    string `op` (foreign content: any local process can write it)."""
    if line is None:
        return None
    try:
        request = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(request, dict) or not isinstance(request.get("op"), str):
        return None
    version = request.get("v")
    if isinstance(version, bool) or not isinstance(version, int) or version != VERSION:
        return None
    return request


def _shown_op(op: str | None) -> str:
    return "no request" if op is None else f"op {reach.shown_arg(op)}"
