# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The forwarder of a session launched able to route to a client's network.

It runs in the session's network namespace as that namespace's uid 0, as
the *holder* `reachrun.py` starts (`serve(config)`), and does three things:

- an nftables rule in the namespace **redirects** TCP for the routes the
  serving client offered to a listener of its own on `127.0.0.1`;
- a **control connection** to the service's reach socket (`op:
  "forwarder"`) is told those routes whenever they change. While it is
  lost the list is empty: nothing is redirected, every connection of the
  session goes out natively, and it is tried again every `RETRY_S`;
- each redirected connection becomes a connection of its own to the reach
  socket (`op: "tcp"`) naming the address the program asked for, and the
  bytes are copied both ways.

**It serves only what the redirect sent it.** The listener's port can be
reached by other ways (the namespace's own loopback; pasta forwards it from
the machine's), and such a connection arrives with the listener's own
address as its original destination: it is reset unread. So is one whose
destination is outside the list held here, which is this process's own
copy, not what nft holds. The service checks the address again, and the
client a third time.

A program whose connection is refused sees a reset after a connect that
succeeded: the redirect completes the connect before anybody was asked. It
sees one too when its connection is cut off (the offer taken back, the
window gone) and when it is one this process does not serve, so that a
transfer cut short, or never begun, does not read as a whole one.

One `selectors` loop, no threads, at most `CONNECTIONS_MAX` connections.
Standard library only, nothing of the collins package, and nothing of a
connection is logged or kept. It ends when stdin does: the supervisor
closed its pipe, or died.
"""

from __future__ import annotations

import ipaddress
import json
import os
import select
import selectors
import socket
import struct
import subprocess
import time
from collections.abc import Callable

VERSION = 1
TABLE = "collins_reach"
SO_ORIGINAL_DST = 80
CONNECTIONS_MAX = 64
# How long after losing (or not getting) the control connection it is tried
# again: a service restart is over in about that.
RETRY_S = 2.0
# How long the service has to answer a connection's first line. A `tcp` one
# waits for the client's dial, which the service bounds itself; this is for
# a service that says nothing at all.
ANSWER_S = 60.0
# The reach socket's accept queue is short: a connect that finds it full is
# tried again for this long.
CONNECT_S = 5.0
CONNECT_RETRY_S = 0.02
NFT_S = 10.0
LINE_MAX = 64 * 1024
_CHUNK = 64 * 1024
_BUFFER_MAX = 256 * 1024
# A close that resets the connection instead of ending it.
_RESET = struct.pack("ii", 1, 0)


def table_text(port: int) -> str:
    """The namespace's nftables table, its set empty, as `nft -f -` reads
    it: a rule ends at a newline or a semicolon, never at the brace that
    closes its chain."""
    return (
        f"table ip {TABLE} {{\n"
        "  set routed { type ipv4_addr; flags interval; }\n"
        "  chain out {\n"
        "    type nat hook output priority -100;\n"
        f"    ip daddr @routed meta l4proto tcp redirect to :{port}\n"
        "  }\n"
        "}\n"
    )


def flush_text() -> str:
    return f"flush set ip {TABLE} routed\n"


def routes_text(routes: list[ipaddress.IPv4Network]) -> str:
    """The set's whole content replaced by *routes*, in one run (so at once
    or not at all)."""
    text = flush_text()
    if routes:
        text += f"add element ip {TABLE} routed {{ {', '.join(str(net) for net in routes)} }}\n"
    return text


def delete_text() -> str:
    return f"delete table ip {TABLE}\n"


def read_routes(line: bytes) -> list[ipaddress.IPv4Network] | None:
    """The routes of a control line, collapsed (nft refuses a set with one
    element inside another); None when the line is no route list."""
    try:
        said = json.loads(line)
        routes = said.get("routes") if isinstance(said, dict) else None
        if not isinstance(routes, list) or not all(isinstance(route, str) for route in routes):
            return None
        return list(ipaddress.collapse_addresses(ipaddress.IPv4Network(route) for route in routes))
    except (ValueError, RecursionError):
        return None


def run_nft(nft: str, text: str) -> str:
    """Hand *text* to nft; "" when it took it, else why not."""
    try:
        run = subprocess.run(
            [nft, "-f", "-"], input=text, capture_output=True, text=True, timeout=NFT_S, check=False
        )
    except (OSError, subprocess.SubprocessError) as err:
        return f"nft: {err}"
    if run.returncode == 0:
        return ""
    lines = [line.strip() for line in run.stderr.splitlines() if line.strip()]
    return lines[0] if lines else f"nft exited {run.returncode}"


def original_destination(conn: socket.socket) -> tuple[str, int]:
    """Where the program that made *conn* wanted to go, before the redirect
    (a `sockaddr_in`: family, port and address, the last two big-endian)."""
    raw = conn.getsockopt(socket.SOL_IP, SO_ORIGINAL_DST, 16)
    (port,) = struct.unpack("!H", raw[2:4])
    return socket.inet_ntoa(raw[4:8]), port


def connect_service(path: str) -> socket.socket:
    """A connection to the reach socket, not blocking. BlockingIOError when
    its accept queue is full just now, OSError when nobody listens."""
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        conn.setblocking(False)
        conn.connect(path)
    except OSError:
        conn.close()
        raise
    return conn


def _line(record: dict) -> bytes:
    return json.dumps(record, separators=(",", ":")).encode("utf-8") + b"\n"


def _accepted(line: bytes) -> bool:
    try:
        said = json.loads(line)
    except (ValueError, RecursionError):
        return False
    return isinstance(said, dict) and said.get("ok") is True


def _hung_up(conn: socket.socket) -> bool:
    """Whether the other end is closed whole, not only its writing side."""
    poll = select.poll()
    poll.register(conn, 0)
    return any(events & (select.POLLHUP | select.POLLERR) for _fd, events in poll.poll(0))


class _Pipe:
    """One direction of a joined connection: what was read and is not yet
    written on, and whether its source has ended."""

    def __init__(self) -> None:
        self.held = bytearray()
        self.ended = False  # the source will send no more
        self.shut = False  # ... and the sink has been told


class _Pair:
    """An accepted connection and the service's for it."""

    def __init__(self, app: socket.socket, host: str, port: int, now: float) -> None:
        self.app = app
        self.host = host
        self.port = port
        self.service: socket.socket | None = None
        self.answer: bytearray | None = bytearray()  # None once the service said yes
        self.up = _Pipe()  # the program's bytes, toward the service
        self.down = _Pipe()  # the service's, toward the program
        self.connect_until = now + CONNECT_S
        self.next_connect = now
        self.answer_until = 0.0
        self.next_look = 0.0


class Forwarder:
    """The loop. *nft(text)* runs nftables and answers "" or why not,
    *connect()* is a connection to the reach socket, *original_dst* reads a
    connection's destination before the redirect and *clock* the time; a
    test hands in its own."""

    def __init__(
        self,
        listener: socket.socket,
        pty: int,
        nft: Callable[[str], str],
        connect: Callable[[], socket.socket],
        life: int,
        original_dst: Callable[[socket.socket], tuple[str, int]] = original_destination,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.listener = listener
        self.own = listener.getsockname()[:2]
        self.pty = pty
        self.nft = nft
        self.connect = connect
        self.life = life
        self.original_dst = original_dst
        self.clock = clock
        self.routes: list[ipaddress.IPv4Network] = []
        self.pairs: dict[_Pair, None] = {}
        self.control: socket.socket | None = None
        self._control_in = bytearray()
        self._control_ok = False
        self._control_until = 0.0
        self._next_control = clock()
        self._selector = selectors.DefaultSelector()
        self._watched: dict[socket.socket, int] = {}
        listener.setblocking(False)
        self._selector.register(listener, selectors.EVENT_READ, self._accept)
        self._selector.register(life, selectors.EVENT_READ, self._life)
        self._always = (listener, life)
        self._over = False

    # -- the loop

    def run(self) -> None:
        while not self._over:
            self.step(self._wait())

    def step(self, timeout: float | None = 0.0) -> None:
        """Whatever is due by now, then what arrives within *timeout*."""
        self._timers()
        for key, events in self._selector.select(timeout):
            if self._over:
                return
            # (An earlier callback of this round may have closed it.)
            if key.fileobj in self._always or key.fileobj in self._watched:
                key.data(events)

    def close(self) -> None:
        for pair in list(self.pairs):
            self._drop(pair, reset=True)  # nothing that is still open is whole
        self._lose_control(flush=False)
        self._selector.close()

    def _wait(self) -> float | None:
        due = []
        if self.control is None:
            due.append(self._next_control)
        elif not self._control_ok:
            due.append(self._control_until)
        for pair in self.pairs:
            if pair.service is None:
                due.append(pair.next_connect)
            elif pair.answer is not None:
                due.append(pair.answer_until)
            elif pair.down.shut:
                due.append(pair.next_look)
        return max(0.0, min(due) - self.clock()) if due else None

    def _timers(self) -> None:
        now = self.clock()
        if self.control is None:
            if now >= self._next_control:
                self._open_control(now)
        elif not self._control_ok and now >= self._control_until:
            self._lose_control()
        for pair in list(self.pairs):
            if pair.service is None:
                if now >= pair.next_connect:
                    self._ask(pair, now)
            elif pair.answer is not None:
                if now >= pair.answer_until:
                    self._drop(pair, reset=True)
            elif pair.down.shut and now >= pair.next_look:
                # Nothing is read from the service once it has said its end,
                # so that it has closed whole is not heard: it is asked.
                pair.next_look = now + RETRY_S
                self._sync(pair)

    def _life(self, _events: int) -> None:
        try:
            data = os.read(self.life, 4096)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self._over = True

    def _watch(self, conn: socket.socket, events: int, callback: Callable[[int], None]) -> None:
        """Watch *conn* for *events*, 0 for nothing."""
        before = self._watched.get(conn, 0)
        if events == before:
            return
        if not events:
            self._selector.unregister(conn)
            del self._watched[conn]
            return
        if before:
            self._selector.modify(conn, events, callback)
        else:
            self._selector.register(conn, events, callback)
        self._watched[conn] = events

    # -- the control connection: which routes hold

    def _open_control(self, now: float) -> None:
        try:
            conn = self.connect()
        except OSError:
            self._next_control = now + RETRY_S
            return
        self.control = conn
        self._control_in.clear()
        self._control_ok = False
        self._control_until = now + ANSWER_S
        self._watch(conn, selectors.EVENT_READ, self._control_read)
        try:
            conn.sendall(_line({"v": VERSION, "op": "forwarder", "pty": self.pty}))
        except OSError:
            self._lose_control()

    def _control_read(self, _events: int) -> None:
        try:
            data = self.control.recv(_CHUNK)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self._lose_control()
            return
        self._control_in += data
        while self.control is not None and b"\n" in self._control_in:
            line, _, rest = bytes(self._control_in).partition(b"\n")
            self._control_in = bytearray(rest)
            if not self._control_ok:
                if not _accepted(line):
                    self._lose_control()
                    return
                self._control_ok = True
                continue
            routes = read_routes(line)
            if routes is None:
                self._lose_control()  # what the service means is not known: off
                return
            self.set_routes(routes)
        if len(self._control_in) > LINE_MAX:
            self._lose_control()

    def _lose_control(self, flush: bool = True) -> None:
        conn, self.control = self.control, None
        if conn is None:
            return
        self._watch(conn, 0, self._control_read)
        conn.close()
        self._next_control = self.clock() + RETRY_S
        if flush:
            self.set_routes([])

    def set_routes(self, routes: list[ipaddress.IPv4Network]) -> None:
        """Redirect *routes* and nothing else from now on. When nft refuses,
        nothing at all: off, never what held before."""
        # Emptied while nft runs, so that nothing is served on a list the
        # rule no longer has.
        self.routes = []
        if self.nft(routes_text(routes)):
            self.nft(flush_text())
            return
        self.routes = list(routes)

    # -- a redirected connection

    def _accept(self, _events: int) -> None:
        try:
            conn, _peer = self.listener.accept()
        except OSError:
            return
        if len(self.pairs) >= CONNECTIONS_MAX:
            _reset(conn)
            return
        try:
            host, port = self.original_dst(conn)
            address = ipaddress.IPv4Address(host)
        except (OSError, ValueError):
            _reset(conn)
            return
        if (host, port) == self.own or not any(address in net for net in self.routes):
            _reset(conn)
            return
        conn.setblocking(False)
        pair = _Pair(conn, host, port, self.clock())
        self.pairs[pair] = None
        self._ask(pair, self.clock())

    def _ask(self, pair: _Pair, now: float) -> None:
        try:
            conn = self.connect()
        except BlockingIOError:
            if now >= pair.connect_until:
                self._drop(pair, reset=True)
            else:
                pair.next_connect = now + CONNECT_RETRY_S
            return
        except OSError:
            self._drop(pair, reset=True)
            return
        pair.service = conn
        pair.answer_until = now + ANSWER_S
        try:
            conn.sendall(
                _line({"v": VERSION, "op": "tcp", "pty": self.pty, "host": pair.host, "port": pair.port})
            )
        except OSError:
            self._drop(pair, reset=True)
            return
        self._sync(pair)

    def _drop(self, pair: _Pair, reset: bool = False) -> None:
        """The connection is over, both halves. *reset*: the program sees a
        reset, not an end."""
        if pair not in self.pairs:
            return
        del self.pairs[pair]
        for conn in (pair.app, pair.service):
            if conn is not None:
                self._watch(conn, 0, self._accept)
                if reset and conn is pair.app:
                    _reset(conn)
                else:
                    conn.close()

    def _sync(self, pair: _Pair) -> None:
        """Pass a finished direction's end on, drop a finished pair, and
        watch both sockets for what is wanted of them now."""
        if pair not in self.pairs or pair.service is None:
            return
        if pair.down.ended and not pair.down.shut and not pair.up.shut and _hung_up(pair.service):
            # Closed whole while the program could still send: cut off. (After
            # both ends the service closes too, but then the program's has gone
            # up first.) What is held for the program goes with it.
            self._drop(pair, reset=True)
            return
        for pipe, sink in ((pair.up, pair.service), (pair.down, pair.app)):
            if pipe.ended and not pipe.held and not pipe.shut:
                pipe.shut = True
                try:
                    sink.shutdown(socket.SHUT_WR)
                except OSError:
                    self._drop(pair, reset=True)
                    return
        if pair.down.shut and (pair.up.shut or _hung_up(pair.service)):
            # Both directions are done, or the service has closed its end whole
            # while the program could still send: cut off, after the device's
            # end. (An `eof` close needs the program's end, which the service
            # gets only once `up.shut` is set.) What the program was already
            # sent it still reads; its next write fails.
            self._drop(pair, reset=not pair.up.shut)
            return
        app = service = 0
        if pair.answer is None:
            if not pair.up.ended and len(pair.up.held) < _BUFFER_MAX:
                app |= selectors.EVENT_READ
            if pair.up.held:
                service |= selectors.EVENT_WRITE
        if pair.down.held:
            app |= selectors.EVENT_WRITE
        if not pair.down.ended and len(pair.down.held) < _BUFFER_MAX:
            service |= selectors.EVENT_READ
        self._watch(pair.app, app, lambda events: self._app_ready(pair, events))
        self._watch(pair.service, service, lambda events: self._service_ready(pair, events))

    def _app_ready(self, pair: _Pair, events: int) -> None:
        self._move(pair, events, pair.app, pair.up, pair.down)

    def _service_ready(self, pair: _Pair, events: int) -> None:
        if pair.answer is not None:
            self._answered(pair)
        else:
            self._move(pair, events, pair.service, pair.down, pair.up)

    def _answered(self, pair: _Pair) -> None:
        try:
            data = pair.service.recv(_CHUNK)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        pair.answer += data
        line, newline, rest = bytes(pair.answer).partition(b"\n")
        if newline and _accepted(line):
            pair.answer = None
            pair.down.held += rest  # what the device said right away
            self._sync(pair)
        elif newline or not data or len(pair.answer) > LINE_MAX:
            self._drop(pair, reset=True)

    def _move(self, pair: _Pair, events: int, conn: socket.socket, incoming: _Pipe, outgoing: _Pipe) -> None:
        """*conn* is ready: write what waits for it, read what it has."""
        try:
            if events & selectors.EVENT_WRITE and outgoing.held:
                sent = conn.send(outgoing.held, socket.MSG_NOSIGNAL)
                del outgoing.held[:sent]
            if events & selectors.EVENT_READ and not incoming.ended:
                data = conn.recv(_CHUNK)
                if data:
                    incoming.held += data
                else:
                    incoming.ended = True
        except (BlockingIOError, InterruptedError):
            pass
        except OSError:
            self._drop(pair, reset=True)
            return
        self._sync(pair)


def _reset(conn: socket.socket) -> None:
    """Close *conn* so that its peer reads a reset and no end."""
    try:
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, _RESET)
    except OSError:
        pass
    conn.close()


def listen() -> socket.socket:
    """The listener the redirect sends connections to: a free port of the
    namespace's loopback."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.bind(("127.0.0.1", 0))
        listener.listen(CONNECTIONS_MAX)
    except OSError:
        listener.close()
        raise
    return listener


def say(out: int, why: str = "") -> None:
    """The one status line the supervisor waits for."""
    record = {"ready": False, "why": why[:200]} if why else {"ready": True}
    try:
        os.write(out, _line(record))
    except OSError:
        pass  # the supervisor is gone: stdin says so next


def serve(config: dict, life: int = 0, out: int = 1) -> None:
    """Be the forwarder of `config["pty"]` until *life* reaches its end."""
    nft = config["nft"]
    try:
        listener = listen()
    except OSError as err:
        say(out, f"the forwarder cannot listen: {err}")
        return
    with listener:
        why = run_nft(nft, table_text(listener.getsockname()[1]))
        if why:
            say(out, why)
            return
        say(out)
        forwarder = Forwarder(
            listener,
            config["pty"],
            lambda text: run_nft(nft, text),
            lambda: connect_service(config["socket"]),
            life,
        )
        try:
            forwarder.run()
        finally:
            forwarder.close()
            run_nft(nft, delete_text())


def rehearse(nft: str, life: int = 0, out: int = 1) -> None:
    """The holder of a probe: the table loaded and deleted, nothing served,
    until *life* reaches its end."""
    why = run_nft(nft, table_text(1)) or run_nft(nft, delete_text())
    say(out, why)
    if not why:
        while os.read(life, 4096):
            pass
