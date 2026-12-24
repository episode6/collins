# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The socket a program of a session asks for a client's help on.

`ReachServer` listens on `mcptools.reach_socket_path` (0600, in a 0700
directory of its own, which a sandboxed session's box is given whole and
read-only: the next service's socket then shows in a box that outlived this
one) and turns a connection into the session's end of a
client reach stream (`reach.LocalEnd`): the relay (`reach.ReachRelay`)
joins it to a command the serving client runs, or to a connection it dials.
Gio for the listening
socket, GLib fd watches for the connections; everything runs on the main
loop, nothing blocks it, and nothing here imports GTK.

**The first line** of a connection is one JSON object of at most
`FIRST_LINE_MAX` bytes, `{"v": 1, "op": …}`, and has `FIRST_LINE_S` to
arrive. Three ops are served: `exec`, with an `argv`, which
`collins-client` asks, and `forwarder` (a `pty`) and `tcp` (a `pty`, a `host`
and a `port`), which the forwarder of a session launched able to route does
(`collins/reachfwd.py`). Every other op, and anything that is no such line,
is answered `{"ok":false,"reason":"error"}` and closed.

**Who is asking** is the kernel's word (`mcpserver.peer_pid`), never the
line's: the socket is open to every process of the user's and is bound
into every sandboxed session's box. For an `exec` the injected *find_pty*
says which agent pty the pid acts for, and a pid that is no live session's
is answered `{"ok":false,"reason":"session"}`, the relay never asked. A
`forwarder` or `tcp` line names its pty, and is answered `error` unless the
pid descends from that very pty's shell (*shell_of*), as the namespace a
session is launched in does. The pid is held to
the process that connected by a pidfd taken at accept (`peer_of`): the
caller chooses when its first line comes and may be gone by then, its pid
another program's in another session's tree. So the pid is looked up first
and the pidfd asked after it: a process still alive then held its pid all
through the lookup. One that has exited, or that no pidfd could be had for,
is refused as no session's. A kernel that hands out no such pidfd (before
Linux 6.5) cannot tell one caller from the next holder of its pid, so there
the service serves no command and never starts this server (`pins_callers`).

**How many**: a connection is held from its accept to its close, at most
`CONNECTIONS_MAX` at once, since every sandboxed session can open them. A
new one that finds the house full takes the place of the connection that
has been silent (its first line not in) the longest, else of the one that
has been closing the longest; when every one held is a stream, it is
answered `{"ok":false,"reason":"limit"}` and closed. The oldest goes rather
than the newest, so that a program opening connections and saying nothing
keeps nobody out, and a stream is never dropped for room.

**After the answer** `{"ok":true}` a `tcp` connection is the stream's bytes
and nothing else: a write side shut on one end is the end of that direction
alone, as it was on the program's own socket. A `forwarder`'s is told the
pty's routes, a line `{"routes":["a.b.c.d/n",…]}` now and at every change,
and says nothing itself; while it stands the pty is `ready`, and when it
closes it is not. An `exec`'s carries records both
ways: a type byte, the payload's length as a big-endian u32, the payload
(at most `protocol.REACH_FRAME_MAX` bytes).

    0  stdin          session -> service
    1  stdout         service -> session
    2  stderr         service -> session
    3  end of stdin   session -> service, no payload
    4  exit           service -> session, one byte: the exit status

A record of a type the service does not take, one too long, and one after
the end of stdin end the connection. So does the peer closing it: the
program that asked was interrupted, and its command ends with it. That is
noticed whether or not the connection is being read (a full window pauses
it, and it is not read before the client's answer). A peer that shuts down
its writing side alone ends the connection too, but is noticed only while
the connection is being read: stdin ends with record 3 and by nothing else.

**How it ends** is `reach.LocalEnd.close`'s rule. After a clean end
(`reach.CLEAN_CLOSES`) what is queued is written, then a command's exit record,
then the connection closes; a peer that takes nothing for `WRITE_S`
meanwhile is dropped. After any other reason it closes at once, what is
queued dropped and no exit record written, which is how the other end
tells a command that was cut off from one that finished.

Nothing of a stream is logged or kept: a line per connection says its op,
the pty, a command's `argv[0]` (a connection's address is the relay's to
log) and the verdict.
"""

from __future__ import annotations

import functools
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

from .. import mcpserver, proctree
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
REFUSED_LIMIT = "limit"

# How many connections are held at once, over all callers: whose one is, is
# known only once its line is in.
CONNECTIONS_MAX = 128
# How many route lists wait for a forwarder that reads none of them.
ROUTE_LINES_MAX = 64

# Linux 6.5's option for a pidfd of the process that connected (Python's
# `socket` has no name for it). The number is asm-generic's: x86, arm, riscv
# and the rest. parisc and sparc have others, and nothing is built for them.
SO_PEERPIDFD = 77

# Why client network is not available on a kernel where `pins_callers` is False.
OLD_KERNEL = "it needs Linux 6.5 or later"

_READ = 64 * 1024
_BROKEN = GLib.IOCondition.HUP | GLib.IOCondition.ERR | GLib.IOCondition.NVAL


class Relay(Protocol):
    def open_exec(self, pty_id: int, argv: list[str], local: reach.LocalEnd) -> None: ...

    def open_tcp(self, pty_id: int, host: str, port: int, local: reach.LocalEnd) -> None: ...


def _line(record: dict) -> bytes:
    return json.dumps(record, separators=(",", ":")).encode("utf-8") + b"\n"


def _peer_pidfd(sock: socket.socket) -> int:
    """A pidfd (close-on-exec, the caller's to close) of the process that
    connected *sock*'s other end; OSError when the kernel gives none."""
    pidfd = sock.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD)
    os.set_inheritable(pidfd, False)
    return pidfd


@functools.cache
def pins_callers() -> bool:
    """Whether this kernel can say which process connected in a way a
    recycled pid cannot fake (`SO_PEERPIDFD`, Linux 6.5): asked once, of a
    socket pair of our own. Where it can't, no command is served
    (`ServiceCore.reach_exec_allowed`)."""
    ours, theirs = socket.socketpair()
    with ours, theirs:
        try:
            os.close(_peer_pidfd(ours))
        except OSError:
            return False
    return True


def peer_of(connection: Gio.SocketConnection) -> tuple[int | None, int | None]:
    """The process at the other end of *connection*, just accepted: its pid
    by the kernel's word, and a pidfd that is that process's and nobody
    else's, the caller's to close. Either is None when it can't be had.

    There is no second way to the pidfd: `os.pidfd_open` of the pid would
    pin whoever holds the number by now, which is what the pidfd is for
    telling apart."""
    pid = mcpserver.peer_pid(connection)
    if pid is None or pid <= 0:
        return None, None
    try:
        with socket.socket(fileno=os.dup(connection.get_socket().get_fd())) as sock:
            return pid, _peer_pidfd(sock)
    except OSError:
        return pid, None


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
    them is called from inside a method of the wire.

    An owner that sets `on_eof()` as well keeps the two directions apart:
    the peer shutting its write side alone is told by that, once and after
    the last `on_read`, and `end_writing` shuts this one's. Once this side
    has ended, a peer that closes whole has only ended too.
    """

    def __init__(self, sock: socket.socket, on_closed: Callable[[_Wire], None]) -> None:
        self._sock = sock
        self._sock.setblocking(False)
        self._on_closed = on_closed
        self.on_read: Callable[[bytes], None] | None = None
        self.on_gone: Callable[[], None] | None = None
        self.on_drained: Callable[[], None] | None = None
        self.on_eof: Callable[[], None] | None = None
        # [what is left to write, how much of it the owner counts]
        self._out: deque[list] = deque()
        self.queued = 0
        self.closed = False
        # What it is to `ReachServer._make_room`: silent until its first
        # line is in, then a stream, then finishing.
        self.silent = True
        self.finishing = False
        self._reading = False
        self._read_out = False  # the peer's end was read (`on_eof`)
        self._ending = False  # `end_writing` was asked for...
        self._write_shut = False  # ...and done
        self._watch = 0
        self._watched: GLib.IOCondition | None = None
        self._deadline = 0
        self._sync()

    def reading(self, on: bool) -> None:
        self._reading = on
        self._sync()

    @property
    def waiting(self) -> int:
        """How many writes are queued."""
        return len(self._out)

    def write(self, head: bytes, payload: bytes = b"") -> None:
        """Queue *head* and *payload*; only the payload counts in `queued`."""
        if self.closed or self.finishing or self._ending:
            return
        self._out.append([memoryview(head + payload), len(payload)])
        self.queued += len(payload)
        self._sync()

    def end_writing(self) -> None:
        """Shut this side's writing once everything queued is written."""
        if self.closed or self.finishing or self._ending:
            return
        self._ending = True
        self._shut_when_written()
        self._sync()

    def finish(self) -> None:
        """Close once everything queued is written, or once the peer has
        taken none of it for `WRITE_S`. Nothing is read or said any more."""
        if self.closed or self.finishing:
            return
        self.finishing = True
        self._reading = False
        self._deafen()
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
        self._deafen()
        self._disarm_deadline()
        if self._watch:
            GLib.source_remove(self._watch)
            self._watch = 0
        self._out.clear()
        self.queued = 0
        self._sock.close()
        self._on_closed(self)

    def _deafen(self) -> None:
        self.on_read = self.on_gone = self.on_drained = self.on_eof = None

    # -- the main loop's side

    def _sync(self) -> None:
        """Watch the socket for what is wanted of it now. A peer that went
        away is always watched for (poll reports it unasked), but for one
        this side has nothing more to say to: whatever it did, what it sent
        is still to be read, when it is wanted."""
        if self.closed:
            return
        reading = self._reading and not self._read_out
        if self._write_shut and not reading:
            if self._watch:
                GLib.source_remove(self._watch)
                self._watch = 0
            return
        wanted = _BROKEN
        if reading:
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
            if self._reading and not self._read_out and condition & GLib.IOCondition.IN:
                self._receive(bool(condition & _BROKEN))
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
        if self.finishing:
            if not self._out:
                self.drop()
            elif moved:
                self._arm_deadline()
            return
        self._shut_when_written()
        self._sync()
        if held and not self.queued and self.on_drained is not None:
            self.on_drained()

    def _shut_when_written(self) -> None:
        if not self._ending or self._write_shut or self._out:
            return
        try:
            self._sock.shutdown(socket.SHUT_WR)
        except OSError:
            return  # the peer went away: the watch says so
        self._write_shut = True

    def _receive(self, broken: bool) -> None:
        try:
            data = self._sock.recv(_READ)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self.lose()
            return
        if not data and self.on_eof is not None and (self._write_shut or not broken):
            self._read_out = True
            self._sync()
            self.on_eof()
        elif not data:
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


class _StreamEnd:
    """What a stream's `reach.LocalEnd` over a connection is whatever it
    carries. *held* is what came behind the first line, *said* is told the
    verdict once, for the log."""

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

    def pause(self) -> None:
        self._paused = True
        self._wire.reading(False)

    def resume(self) -> None:
        self._paused = False
        if self._open and not self._over:
            self._take_up()

    # -- what the connection says

    def _take_up(self) -> None:
        """Read, once the caller has returned: what is already here is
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
        """Hand on what is held, until the relay pauses."""
        raise NotImplementedError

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


class ExecEnd(_StreamEnd):
    """A command's end, over the connection of the program that asked for
    it: records both ways."""

    def __init__(self, wire: _Wire, held: bytes, said: Callable[[str], None]) -> None:
        super().__init__(wire, held, said)
        self._ended_stdin = False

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


class TcpEnd(_StreamEnd):
    """The end of a connection a program in a session made, over the one its
    forwarder opened for it: bytes, and an end for each direction."""

    def __init__(self, wire: _Wire, held: bytes, said: Callable[[str], None]) -> None:
        super().__init__(wire, held, said)
        self._ended = False  # the program sends no more...
        self._told = False  # ...and the relay knows
        wire.on_eof = self._ended_reading

    def write(self, data: bytes, err: bool = False) -> None:
        if not self._over:
            self._wire.write(b"", data)

    def eof(self) -> None:
        if not self._over:
            self._wire.end_writing()

    def close(self, reason: str, code: int | None = None) -> None:
        if self._over:
            return
        self._end()
        if reason in reach.CLEAN_CLOSES:
            self._wire.finish()
        else:
            self._wire.drop()

    def _ended_reading(self) -> None:
        self._ended = True
        self._parse()

    def _parse(self) -> None:
        if self._in and not self._over and not self._paused:
            data = bytes(self._in)
            self._in.clear()
            if self.on_data is not None:
                self.on_data(data)
        if self._ended and not self._told and not self._over and not self._paused:
            self._told = True
            if self.on_eof is not None:
                self.on_eof()


class ForwarderEnd:
    """The control connection of a ready session's forwarder, as the relay
    has it (`ReachRelay.register_forwarder`)."""

    def __init__(self, wire: _Wire, gone: Callable[[ForwarderEnd], None]) -> None:
        self._wire = wire
        wire.on_read = lambda _data: None  # it has nothing to say
        wire.on_gone = lambda: gone(self)
        wire.write(_line({"ok": True}))
        wire.reading(True)

    def set_routes(self, routes: list[str]) -> None:
        """What to redirect from now on, the whole list."""
        if self._wire.waiting >= ROUTE_LINES_MAX:
            # It has stopped reading, so what it redirects is not known:
            # closed, it redirects nothing, and one that lives comes back.
            log.warning("reach socket: a forwarder that reads no routes: its connection is closed")
            GLib.idle_add(self._lose, priority=GLib.PRIORITY_DEFAULT)
            return
        self._wire.write(_line({"routes": routes}))

    def end(self) -> None:
        self._wire.lose()

    def _lose(self) -> bool:
        self.end()
        return GLib.SOURCE_REMOVE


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
    asked for the streams (`open_exec`, `open_tcp`); *find_pty(pid)* is the
    agent pty of the session the process *pid* acts for, None when it is no
    live session's; *shell_of(pty)* is the pid of the shell on a live agent
    pty, None for any other; *on_forwarder(pty, forwarder)* is told a
    forwarder has come, and with None that the pty has none any more. All are
    called on the main loop. *peer* is `peer_of` (a test's own answer)."""

    def __init__(
        self,
        socket_path: str,
        relay: Relay,
        find_pty: Callable[[int], int | None],
        shell_of: Callable[[int], int | None],
        on_forwarder: Callable[[int, ForwarderEnd | None], None],
        peer: Callable[[Gio.SocketConnection], tuple[int | None, int | None]] = peer_of,
    ) -> None:
        self._path = socket_path
        self._relay = relay
        self._find_pty = find_pty
        self._shell_of = shell_of
        self._on_forwarder = on_forwarder
        self._forwarders: dict[int, ForwarderEnd] = {}  # the newest of each pty
        self._peer_of = peer
        self._service: Gio.SocketService | None = None
        self._wires: dict[_Wire, None] = {}  # every one held, in accept order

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
        if len(self._wires) >= CONNECTIONS_MAX and not self._make_room():
            self._turn_away(connection)
            return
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
            self._wires.pop(wire, None)
            peer.close()

        wire = _Wire(sock, closed)
        self._wires[wire] = None
        _Greeting(wire, lambda line, rest: self._heard(wire, peer, line, rest))

    def _make_room(self) -> bool:
        """Close the connection held longest of the silent ones, else of the
        closing ones. False when every one held is a stream."""
        found = next((wire for wire in self._wires if wire.silent), None)
        if found is None:
            found = next((wire for wire in self._wires if wire.finishing), None)
        if found is None:
            return False
        log.info("reach socket: %d connections held: one dropped for a new one", len(self._wires))
        found.lose()
        return True

    @staticmethod
    def _turn_away(connection: Gio.SocketConnection) -> None:
        """Answer that there is no room, if the peer takes it at once, and
        close: nothing of the connection is held."""
        log.info("reach socket: every connection held is a stream: %s", REFUSED_LIMIT)
        sock = connection.get_socket()
        try:
            sock.set_blocking(False)
            sock.send(_line({"ok": False, "reason": REFUSED_LIMIT}), None)
        except GLib.Error:
            pass
        finally:
            connection.close(None)

    def _pty_of(self, peer: _Peer) -> int | None:
        """The agent pty *peer* acts for, asked once, when its first line is
        in; None for one no live session owns, one that has exited and one
        that could not be pinned."""
        if not peer.pinned:
            return None
        pty_id = self._find_pty(peer.pid)
        return pty_id if peer.alive() else None

    def _is_in(self, peer: _Peer, pty_id: int) -> bool:
        """Whether *peer* is the shell on agent pty *pty_id* or descends from
        it, and is alive after that was read, as in `_pty_of`."""
        shell = self._shell_of(pty_id) if peer.pinned else None
        if not isinstance(shell, int) or shell <= 1:
            return False
        return shell in proctree.ancestor_pids(peer.pid) and peer.alive()

    def _heard(self, wire: _Wire, peer: _Peer, line: bytes | None, rest: bytes) -> None:
        wire.silent = False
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
        if op == "exec" and reach.argv_fits(request.get("argv")):
            self._serve_exec(wire, peer, request["argv"], rest)
            return
        if op in ("forwarder", "tcp") and _is_int(request.get("pty")):
            if self._is_in(peer, request["pty"]):
                serve = self._serve_forwarder if op == "forwarder" else self._serve_tcp
                serve(wire, peer, request, rest)
                return
        log.info("reach socket: %s from pid %s: %s", _shown_op(op), peer.pid, REFUSED_ERROR)
        self._refuse(wire, REFUSED_ERROR)

    def _serve_exec(self, wire: _Wire, peer: _Peer, argv: list[str], rest: bytes) -> None:
        what = reach.shown_arg(argv[0])
        pty_id = self._pty_of(peer)
        if pty_id is None:
            log.info("reach socket: exec %s from pid %s: no session's: %s", what, peer.pid, REFUSED_SESSION)
            self._refuse(wire, REFUSED_SESSION)
            return
        end = ExecEnd(wire, rest, self._verdict(f"exec {what}", peer.pid, pty_id))
        self._ask(wire, peer, self._relay.open_exec, pty_id, argv, end)

    def _serve_tcp(self, wire: _Wire, peer: _Peer, request: dict, rest: bytes) -> None:
        """(An address that is none is the relay's to refuse.)"""
        pty_id = request["pty"]
        end = TcpEnd(wire, rest, self._verdict("tcp", peer.pid, pty_id))
        self._ask(wire, peer, self._relay.open_tcp, pty_id, request.get("host"), request.get("port"), end)

    def _serve_forwarder(self, wire: _Wire, peer: _Peer, request: dict, _rest: bytes) -> None:
        pty_id = request["pty"]

        def gone(end: ForwarderEnd) -> None:
            if self._forwarders.get(pty_id) is not end:
                return  # another has taken its place
            del self._forwarders[pty_id]
            log.info("reach socket: the forwarder of pty %s went away", pty_id)
            self._on_forwarder(pty_id, None)

        before = self._forwarders.get(pty_id)
        end = self._forwarders[pty_id] = ForwarderEnd(wire, gone)
        log.info("reach socket: forwarder from pid %s, pty %s: registered", peer.pid, pty_id)
        self._on_forwarder(pty_id, end)
        if before is not None:
            before.end()  # nobody tells it of a change any more

    @staticmethod
    def _verdict(what: str, pid: int | None, pty_id: int) -> Callable[[str], None]:
        return lambda verdict: log.info(
            "reach socket: %s from pid %s, pty %s: %s", what, pid, pty_id, verdict
        )

    @staticmethod
    def _ask(wire: _Wire, peer: _Peer, open_stream: Callable, *args) -> None:
        try:
            open_stream(*args)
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


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _shown_op(op: str | None) -> str:
    return "no request" if op is None else f"op {reach.shown_arg(op)}"
