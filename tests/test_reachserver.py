# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The reach socket (collins.service.reachserver), on socketpairs with a
relay that records what it is asked and an injected caller lookup: the first
line and its bounds, who is refused and how, the records both ways, and the
rule for what a command's end still holds when it closes. The relay's own
logic is tests/test_reach_relay.py's, the wiring tests/test_reach_core.py's."""

import errno
import json
import os
import select
import socket
import stat
import struct
import time

import pytest
from gi.repository import Gio, GLib

from collins.api import protocol
from collins.service import reach, reachserver

PTY = 7
OK = b'{"ok":true}\n'
ERROR = b'{"ok":false,"reason":"error"}\n'
SESSION = b'{"ok":false,"reason":"session"}\n'


def refused(reason):
    return json.dumps({"ok": False, "reason": reason}, separators=(",", ":")).encode() + b"\n"


def record(kind, payload=b""):
    return struct.pack(">BI", kind, len(payload)) + payload


def records(data):
    out = []
    while data:
        kind, length = struct.unpack_from(">BI", data)
        assert len(data) >= 5 + length, "a record cut short"
        out.append((kind, bytes(data[5 : 5 + length])))
        data = data[5 + length :]
    return out


def pump(until=None, seconds=5.0):
    """Turn the main loop until *until* holds (it must), or for *seconds*."""
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        context.iteration(False)
        if until is not None and until():
            return True
        time.sleep(0.001)
    assert until is None, "it never came"
    return True


class Relay:
    """`open_exec` and `open_tcp` recorded, each end given the relay's four
    callbacks."""

    def __init__(self):
        self.asked = []
        self.heard = []  # ("data", bytes), ("eof",), ("closed",), ("drained",)
        self.end = None
        self.broken = False

    def open_exec(self, pty_id, argv, local):
        self._open((pty_id, argv), local)

    def open_tcp(self, pty_id, host, port, local):
        self._open((pty_id, host, port), local)

    def _open(self, asked, local):
        self.asked.append(asked)
        self.end = local
        local.on_data = lambda data: self.heard.append(("data", data))
        local.on_eof = lambda: self.heard.append(("eof",))
        local.on_closed = lambda: self.heard.append(("closed",))
        local.on_drained = lambda: self.heard.append(("drained",))
        if self.broken:
            raise RuntimeError("the relay broke")

    def said(self, name):
        return [entry for entry in self.heard if entry[0] == name]


class Peer:
    """The program's side of a connection."""

    def __init__(self, sock):
        self.sock = sock
        self.sock.setblocking(False)
        self.got = bytearray()
        self.ended = False

    def send(self, data):
        view = memoryview(data)

        def sent():
            nonlocal view
            try:
                view = view[self.sock.send(view) :]
            except BlockingIOError:
                pass
            return not view

        pump(sent)

    def take(self, most=1 << 20):
        try:
            data = self.sock.recv(most)
        except BlockingIOError:
            return
        except ConnectionResetError:  # closed with bytes of ours unread
            data = b""
        self.got += data
        self.ended = self.ended or not data

    def read(self, size):
        """The next *size* bytes, exactly."""
        pump(lambda: self.take(max(0, size - len(self.got)) or 1) or len(self.got) >= size or self.ended)
        assert len(self.got) >= size, bytes(self.got)
        out = bytes(self.got[:size])
        del self.got[:size]
        return out

    def rest(self):
        """Everything to the end of the connection."""
        pump(lambda: self.take() or self.ended)
        out, self.got = bytes(self.got), bytearray()
        return out


def pinned(connection):
    """`peer_of` on any kernel: the peers here are this process, alive."""
    pid = reachserver.mcpserver.peer_pid(connection)
    return pid, (os.pidfd_open(pid) if pid and pid > 0 else None)


class World:
    def __init__(self, path):
        self.relay = Relay()
        self.owners = {os.getpid(): PTY}
        self.asked_for = []
        # Who holds each agent pty's namespace: the peers here (this process)
        # PTY's, and no other's.
        self.holders = {PTY: os.getpid()}
        self.forwarders = []  # as told: (pty, whether it has one)
        self.forwarder = None
        self.server = reachserver.ReachServer(
            path, self.relay, self.find, self.holds, self.forwarder_is, peer=pinned
        )
        self.peers = []

    def holds(self, pty_id, pid):
        return self.holders.get(pty_id) == pid

    def forwarder_is(self, pty_id, forwarder):
        self.forwarders.append((pty_id, forwarder is not None))
        self.forwarder = forwarder

    def find(self, pid):
        self.asked_for.append(pid)
        return self.owners.get(pid)

    def connect(self, sndbuf=None, early=b""):
        """*early* is what the program wrote before it was accepted."""
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        ours.sendall(early)
        if sndbuf:
            theirs.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, sndbuf)
        connection = Gio.Socket.new_from_fd(theirs.detach()).connection_factory_create_connection()
        assert self.server._on_incoming(None, connection, None)
        peer = Peer(ours)
        self.peers.append(peer)
        return peer

    def ask(self, line, **kwargs):
        peer = self.connect(**kwargs)
        peer.send(line if isinstance(line, bytes) else json.dumps(line).encode() + b"\n")
        return peer

    def dialled(self, **kwargs):
        """A `tcp` asked for and accepted: (the peer, its end)."""
        before = len(self.relay.asked)
        peer = self.ask({"v": 1, "op": "tcp", "pty": PTY, "host": "192.168.1.5", "port": 80}, **kwargs)
        pump(lambda: len(self.relay.asked) > before)
        self.relay.end.accept()
        assert peer.read(len(OK)) == OK
        return peer, self.relay.end

    def command(self, *argv, **kwargs):
        """An `exec` asked for and accepted: (the peer, its end)."""
        before = len(self.relay.asked)
        peer = self.ask({"v": 1, "op": "exec", "argv": list(argv or ("true",))}, **kwargs)
        pump(lambda: len(self.relay.asked) > before)
        self.relay.end.accept()
        assert peer.read(len(OK)) == OK
        return peer, self.relay.end


@pytest.fixture
def world(tmp_path):
    world = World(str(tmp_path / "reach.sock"))
    yield world
    world.server.stop()
    for peer in world.peers:
        peer.sock.close()
    pump(seconds=0.02)
    assert not world.server._wires


# ---- the first line ---------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        b"\n",
        b"not json\n",
        b"[1]\n",
        b'"exec"\n',
        b"\xff\xfe\n",
        b"[" * 200_000 + b"\n",
        b'{"op":"exec","argv":["true"]}\n',
        b'{"v":2,"op":"exec","argv":["true"]}\n',
        b'{"v":true,"op":"exec","argv":["true"]}\n',
        b'{"v":"1","op":"exec","argv":["true"]}\n',
        b'{"v":1,"argv":["true"]}\n',
        b'{"v":1,"op":["exec"],"argv":["true"]}\n',
        b'{"v":1,"op":"forwarder"}\n',
        b'{"v":1,"op":"forwarder","pty":"7"}\n',
        b'{"v":1,"op":"forwarder","pty":true}\n',
        b'{"v":1,"op":"tcp","host":"192.168.1.5","port":80}\n',
        b'{"v":1,"op":"shell"}\n',
        b'{"v":1,"op":""}\n',
    ],
)
def test_a_first_line_that_is_no_request_it_serves_is_an_error(world, line):
    assert world.ask(line).rest() == ERROR
    assert world.relay.asked == []
    assert world.asked_for == []  # nobody is looked up for a line like that


def test_a_first_line_over_the_bound_is_an_error(world):
    peer = world.connect()
    head = b'{"v":1,"op":"exec","argv":["true"],"pad":"'
    # At the bound: a request like any other.
    line = head + b"x" * (reachserver.FIRST_LINE_MAX - len(head) - 2) + b'"}'
    assert len(line) == reachserver.FIRST_LINE_MAX
    peer.send(line + b"\n")
    pump(lambda: world.relay.asked)
    # One byte more, with its newline and without ever sending one.
    for over in (line[:-2] + b'x"}\n', line + b" "):
        assert world.ask(over).rest() == ERROR
    assert len(world.relay.asked) == 1


def test_a_first_line_that_never_ends_is_an_error_at_the_bound(world, monkeypatch):
    monkeypatch.setattr(reachserver, "FIRST_LINE_S", 0.1)
    assert world.ask(b'{"v":1,"op":"exec"').rest() == ERROR
    assert world.connect().rest() == ERROR  # one that says nothing at all
    assert world.relay.asked == []


def test_a_first_line_in_pieces_is_one_line(world):
    peer = world.connect()
    for piece in (b'{"v":1,', b'"op":"exec",', b'"argv":["ls","-l"]}', b"\n"):
        peer.send(piece)
        pump(seconds=0.02)
    pump(lambda: world.relay.asked)
    assert world.relay.asked == [(PTY, ["ls", "-l"])]


def test_a_peer_gone_before_its_first_line_is_forgotten(world, monkeypatch):
    monkeypatch.setattr(reachserver, "FIRST_LINE_S", 0.05)
    peer = world.ask(b'{"v":1')
    peer.sock.close()
    pump(lambda: not world.server._wires)
    pump(seconds=0.1)  # its timer went with it
    assert world.relay.asked == []


# ---- who asks, and for what --------------------------------------------------


def test_the_caller_is_the_peer_the_kernel_names_and_its_pty_is_asked_once(world):
    peer = world.ask({"v": 1, "op": "exec", "argv": ["git", "status"], "pid": 1, "pty": 99})
    pump(lambda: world.relay.asked)
    assert world.asked_for == [os.getpid()]
    assert world.relay.asked == [(PTY, ["git", "status"])]
    pump(seconds=0.02)
    assert not peer.take() and peer.got == b"" and not peer.ended  # no answer before the client's


def test_a_caller_no_session_owns_is_refused_and_the_relay_never_asked(world):
    world.owners.clear()
    assert world.ask({"v": 1, "op": "exec", "argv": ["true"]}).rest() == SESSION
    assert world.relay.asked == []


def test_a_peer_the_kernel_will_not_name_is_refused(world, monkeypatch):
    for pid in (None, 0, -1):
        monkeypatch.setattr(reachserver.mcpserver, "peer_pid", lambda _connection, pid=pid: pid)
        assert world.ask({"v": 1, "op": "exec", "argv": ["true"]}).rest() == SESSION
    assert world.relay.asked == [] and world.asked_for == []


class Pin:
    """A pidfd of the test's: a pipe's read end, which polls ready once
    `exits` is called, and is known closed by the write end's POLLERR."""

    def __init__(self):
        self.fd, self._write = os.pipe()

    def exits(self):
        os.write(self._write, b"x")

    @property
    def closed(self):
        poll = select.poll()
        poll.register(self._write, 0)
        return bool(poll.poll(0))  # POLLERR: nobody holds the read end

    def done(self):
        os.close(self._write)


@pytest.fixture
def pin(world):
    pin = Pin()
    world.server._peer_of = lambda _connection: (os.getpid(), pin.fd)
    assert not pin.closed
    yield pin
    pin.done()


ASK = {"v": 1, "op": "exec", "argv": ["true"]}


def test_a_caller_that_exited_by_the_end_of_the_lookup_is_refused(world, pin):
    """Its pid may have been another program's while it was looked up: the
    pidfd is asked after the lookup, not before."""
    found = world.find

    def find(pid):
        pin.exits()
        return found(pid)

    world.server._find_pty = find
    assert world.ask(ASK).rest() == SESSION
    assert world.asked_for == [os.getpid()] and world.relay.asked == []
    assert pin.closed


def test_a_caller_that_no_pidfd_could_be_had_for_is_refused(world):
    world.server._peer_of = lambda _connection: (os.getpid(), None)
    assert world.ask(ASK).rest() == SESSION
    assert world.relay.asked == [] and world.asked_for == []


def test_the_pidfd_is_closed_once_its_caller_is_accepted(world, pin):
    world.command("true")
    assert pin.closed


def test_the_pidfd_is_closed_after_a_refusal(world, pin):
    world.owners.clear()
    assert world.ask(ASK).rest() == SESSION
    assert pin.closed


def test_the_pidfd_is_closed_after_a_bad_first_line(world, pin):
    assert world.ask(b"nonsense\n").rest() == ERROR
    assert pin.closed


def test_the_pidfd_is_closed_after_a_late_first_line(world, pin, monkeypatch):
    monkeypatch.setattr(reachserver, "FIRST_LINE_S", 0.05)
    peer = world.connect()
    assert not pin.closed
    assert peer.rest() == ERROR
    assert pin.closed


def test_the_pidfd_is_closed_when_the_caller_goes_first(world, pin):
    world.connect().sock.close()
    pump(lambda: not world.server._wires)
    assert pin.closed


def test_the_pidfd_is_closed_at_the_stop(world, pin):
    world.connect()
    pump(seconds=0.02)
    assert not pin.closed
    world.server.stop()
    assert pin.closed


def _connection(sock):
    return Gio.Socket.new_from_fd(sock.detach()).connection_factory_create_connection()


@pytest.mark.skipif(not reachserver.pins_callers(), reason="this kernel has no SO_PEERPIDFD")
def test_peer_of_names_and_pins_the_process_that_connected():
    ours, theirs = socket.socketpair()
    connection = _connection(theirs)
    pid, pidfd = reachserver.peer_of(connection)
    try:
        assert pid == os.getpid()
        assert not os.get_inheritable(pidfd)
        with open(f"/proc/self/fdinfo/{pidfd}") as fh:
            assert f"Pid:\t{pid}\n" in fh.read()
    finally:
        os.close(pidfd)
        connection.close(None)
        ours.close()


@pytest.fixture
def no_option(monkeypatch):
    """A kernel that answers the pidfd's option with `state["errno"]`; what
    was asked is in `state["asked"]`."""
    state = {"errno": errno.ENOPROTOOPT, "asked": 0}

    class Sock(socket.socket):
        def getsockopt(self, level, option, *size):
            if option == reachserver.SO_PEERPIDFD:
                state["asked"] += 1
                raise OSError(state["errno"], "no")
            return super().getsockopt(level, option, *size)

    monkeypatch.setattr(reachserver.socket, "socket", Sock)
    reachserver.pins_callers.cache_clear()
    yield state
    reachserver.pins_callers.cache_clear()


def test_no_pidfd_is_no_session_whatever_the_reason(no_option, monkeypatch):
    """The pid alone may be another program's by the time it is read: it is
    never pinned by its number."""
    opened = []
    monkeypatch.setattr(os, "pidfd_open", opened.append, raising=False)
    for no_option["errno"] in (errno.ENOPROTOOPT, errno.ESRCH, errno.EMFILE):
        ours, theirs = socket.socketpair()
        connection = _connection(theirs)
        assert reachserver.peer_of(connection) == (os.getpid(), None)
        connection.close(None)
        ours.close()
    assert no_option["asked"] == 3 and opened == []


def test_pins_callers_asks_once(no_option):
    assert reachserver.pins_callers() is False
    assert reachserver.pins_callers() is False
    assert no_option["asked"] == 1


@pytest.mark.parametrize(
    "argv",
    [
        None,
        [],
        "true",
        {"0": "true"},
        ["true", 1],
        ["true", None],
        [""],
        ["true", "a\0b"],
        ["true", "\ud800"],
        ["x"] * (protocol.REACH_ARGV_MAX + 1),
        ["true", "x" * (protocol.REACH_ARG_MAX + 1)],
        ["true", "é" * (protocol.REACH_ARG_MAX // 2 + 1)],
    ],
)
def test_an_argv_that_is_no_command_is_an_error(world, argv):
    assert world.ask({"v": 1, "op": "exec", "argv": argv}).rest() == ERROR
    assert world.relay.asked == []


def test_an_argv_at_its_bounds_is_asked(world):
    longest = ["é" * (protocol.REACH_ARG_MAX // 2)] + ["x"] * (protocol.REACH_ARGV_MAX - 1)
    world.ask({"v": 1, "op": "exec", "argv": longest})
    pump(lambda: world.relay.asked)
    assert world.relay.asked == [(PTY, longest)]


def test_a_lookup_that_fails_is_that_callers_error_alone(world, monkeypatch):
    monkeypatch.setattr(world.server, "_find_pty", lambda _pid: 1 / 0)
    assert world.ask({"v": 1, "op": "exec", "argv": ["true"]}).rest() == ERROR
    monkeypatch.undo()
    world.command("true")


def test_a_relay_that_fails_closes_the_connection_and_hears_it_is_gone(world):
    world.relay.broken = True
    assert world.ask({"v": 1, "op": "exec", "argv": ["true"]}).rest() == b""
    assert world.relay.heard == [("closed",)]


# ---- the client's answer -----------------------------------------------------


@pytest.mark.parametrize("reason", sorted(reach.REFUSALS))
def test_a_refusal_is_written_and_the_connection_closed(world, reason):
    peer = world.ask({"v": 1, "op": "exec", "argv": ["true"]})
    pump(lambda: world.relay.asked)
    world.relay.end.refuse(reason)
    assert peer.rest() == refused(reason)
    # Finished: whatever is still said to it, nothing comes of it.
    world.relay.end.accept()
    world.relay.end.write(b"late")
    world.relay.end.close("exit", 0)
    pump(seconds=0.02)
    assert world.relay.heard == []


def test_a_program_interrupted_before_the_answer_is_heard_going(world):
    peer = world.ask(b'{"v":1,"op":"exec","argv":["true"]}\n' + record(0, b"typed ahead"))
    pump(lambda: world.relay.asked)
    pump(seconds=0.02)
    assert world.relay.heard == []  # not read before the answer
    peer.sock.close()
    pump(lambda: world.relay.heard)
    pump(seconds=0.02)
    assert world.relay.heard == [("closed",)]
    world.relay.end.accept()  # the answer, too late
    world.relay.end.close("exit", 0)


# ---- from the program --------------------------------------------------------


def test_stdin_records_are_handed_on_in_order_and_then_their_end(world):
    # The first two came right behind the request, before any answer.
    peer = world.ask(b'{"v":1,"op":"exec","argv":["cat"]}\n' + record(0, b"one ") + record(0, b"two ")[:7])
    pump(lambda: world.relay.asked)
    world.relay.end.accept()
    assert world.relay.heard == []  # nothing from inside accept
    peer.send(record(0, b"two ")[7:] + record(0) + record(0, b"x" * protocol.REACH_FRAME_MAX) + record(3))
    pump(lambda: world.relay.said("eof"))
    assert world.relay.heard == [
        ("data", b"one "), ("data", b"two "), ("data", b"x" * protocol.REACH_FRAME_MAX), ("eof",),
    ]  # fmt: skip


@pytest.mark.parametrize(
    "broken",
    [
        struct.pack(">BI", 0, protocol.REACH_FRAME_MAX + 1),
        struct.pack(">BI", 0, 0xFFFFFFFF),
        record(1, b"out"),
        record(2, b"err"),
        record(4, b"\0"),
        record(9),
        record(3, b"x"),
        record(3) + record(0, b"more"),
        record(3) + record(3),
    ],
)
def test_a_record_it_does_not_take_ends_the_connection(world, broken):
    peer, end = world.command("cat")
    peer.send(record(0, b"fine") + broken)
    assert peer.rest() == b""  # no exit record
    pump(seconds=0.02)
    assert world.relay.said("data") == [("data", b"fine")]
    assert world.relay.heard[-1] == ("closed",) and len(world.relay.said("closed")) == 1
    end.write(b"late")
    end.close("exit", 0)


def test_a_paused_end_is_not_read_and_takes_up_where_it_was(world):
    peer, end = world.command("cat")
    real = world.relay.end.on_data

    def once(data):
        real(data)
        end.pause()  # as the relay does, from inside its own callback

    end.on_data = once
    peer.send(record(0, b"a") + record(0, b"b"))
    pump(lambda: world.relay.heard)
    pump(seconds=0.05)
    assert world.relay.heard == [("data", b"a")]
    # Nothing more is read off the socket: what the kernel holds fills up.
    stuck = 0
    try:
        while True:
            stuck += peer.sock.send(b"\0" * 4096)
            pump(seconds=0.002)
            assert stuck < 8 << 20, "a paused end is still read"
    except BlockingIOError:
        pass
    end.on_data = real
    end.resume()
    assert world.relay.heard == [("data", b"a")]  # nothing from inside resume
    pump(lambda: len(world.relay.said("data")) >= 2)
    assert world.relay.heard[1] == ("data", b"b")


def test_a_program_that_goes_while_its_end_is_paused_is_heard(world):
    """The window is full and the program is interrupted: its command ends
    now, not when the client has caught up."""
    peer, end = world.command("cat")
    end.pause()
    peer.send(record(0, b"unread"))
    peer.sock.close()
    pump(lambda: world.relay.heard)
    assert world.relay.heard == [("closed",)]


def test_a_program_that_closes_is_heard_once_after_what_it_sent(world):
    peer, end = world.command("cat")
    peer.send(record(0, b"last"))
    peer.sock.close()
    pump(lambda: world.relay.said("closed"))
    pump(seconds=0.02)
    assert world.relay.heard == [("data", b"last"), ("closed",)]
    end.write(b"late")
    end.close("offer")
    pump(seconds=0.02)
    assert len(world.relay.heard) == 2


# ---- to the program ----------------------------------------------------------


def test_outputs_are_records_of_their_own_types(world):
    peer, end = world.command("make")
    end.write(b"out")
    end.write(b"err", err=True)
    end.write(b"more", False)
    end.eof()  # says nothing: the exit record is the outputs' end
    end.close("exit", 0)
    assert records(peer.rest()) == [(1, b"out"), (2, b"err"), (1, b"more"), (4, b"\0")]


def test_a_write_over_the_record_bound_is_split(world):
    peer, end = world.command("cat")
    data = bytes(range(256)) * 700
    end.write(data)
    end.close("exit", 0)
    got = records(peer.rest())
    assert [len(payload) for _kind, payload in got] == [65536, 65536, len(data) - 131072, 1]
    assert b"".join(payload for _kind, payload in got[:-1]) == data


def test_queued_counts_what_the_socket_has_not_taken_and_drained_says_when_it_has(world):
    peer, end = world.command("yes", sndbuf=4096)
    assert end.queued == 0 and world.relay.heard == []  # the answer line counts for nothing
    data = b"y" * 60_000
    for _ in range(4):
        end.write(data)
    assert end.queued == 240_000
    pump(seconds=0.05)
    assert 0 < end.queued < 240_000 and world.relay.said("drained") == []
    held = end.queued
    peer.read(100_000)
    pump(lambda: end.queued < held)
    peer.read(4 * 60_005 - 100_000)
    pump(lambda: world.relay.heard)
    assert end.queued == 0 and world.relay.heard == [("drained",)]
    end.write(b"again")
    pump(lambda: len(world.relay.heard) == 2)
    assert world.relay.heard == [("drained",)] * 2


# ---- the close, and what is still held (`reach.LocalEnd.close`) ----------------


def held(world, sndbuf=4096):
    """A command whose peer has read nothing of its 200 KB yet."""
    peer, end = world.command("yes", sndbuf=sndbuf)
    data = bytes(range(250)) * 800
    for start in range(0, len(data), 50_000):
        end.write(data[start : start + 50_000])
    pump(seconds=0.05)
    assert end.queued > 0
    return peer, end, data


def test_a_clean_exit_writes_everything_held_and_then_the_status(world):
    peer, end, data = held(world)
    end.close("exit", 3)
    pump(seconds=0.05)
    got = records(peer.rest())
    assert b"".join(payload for kind, payload in got if kind == 1) == data
    assert got[-1] == (4, b"\x03") and [kind for kind, _payload in got].count(4) == 1
    assert world.relay.heard == []  # not even `drained`: the relay has forgotten it


def test_every_clean_reason_flushes(world):
    for reason in sorted(reach.CLEAN_CLOSES):
        peer, end, data = held(world)
        end.close(reason, 0)
        got = records(peer.rest())
        assert b"".join(payload for kind, payload in got if kind == 1) == data and got[-1] == (4, b"\0")


@pytest.mark.parametrize("code", [None, -1, 256, "3"])
def test_an_exit_with_no_status_is_255(world, code):
    peer, end = world.command("true")
    end.close("exit", code)
    assert peer.rest() == record(4, b"\xff")


@pytest.mark.parametrize("reason", sorted(reach.CLOSE_REASONS - reach.CLEAN_CLOSES))
def test_any_other_reason_closes_at_once_with_no_status(world, reason):
    peer, end, data = held(world)
    end.close(reason, 3)
    assert end.queued == 0 and not world.server._wires  # closed inside the call
    raw = peer.rest()
    assert len(raw) < len(data)
    # What did arrive is output cut short, never followed by a status.
    assert raw == b"".join(record(1, data[s : s + 50_000]) for s in range(0, len(data), 50_000))[: len(raw)]
    assert world.relay.heard == []


def test_a_peer_that_takes_nothing_is_dropped_at_the_write_deadline(world, monkeypatch):
    monkeypatch.setattr(reachserver, "WRITE_S", 0.2)
    _peer, end, _data = held(world)
    started = time.monotonic()
    end.close("exit", 0)
    assert world.server._wires
    pump(lambda: not world.server._wires)
    assert time.monotonic() - started >= 0.19
    assert world.relay.heard == []


def test_a_slow_peer_that_keeps_taking_gets_it_all(world, monkeypatch):
    """The deadline is for a reader that stopped: each byte taken starts it
    over."""
    monkeypatch.setattr(reachserver, "WRITE_S", 0.4)
    peer, end, data = held(world)
    end.close("exit", 0)
    started = time.monotonic()
    raw = b""
    for _ in range(10):
        raw += peer.read(15_000)
        pump(seconds=0.08)
    assert time.monotonic() - started > 0.8  # past the deadline, twice over
    got = records(raw + peer.rest())
    assert b"".join(payload for kind, payload in got if kind == 1) == data and got[-1] == (4, b"\0")


def test_a_peer_that_goes_during_the_flush_ends_it(world):
    peer, end, _data = held(world)
    end.close("exit", 0)
    peer.sock.close()
    pump(lambda: not world.server._wires)
    assert world.relay.heard == []


# ---- the forwarder of a ready session, and whose it may be ------------------------

FORWARDER = {"v": 1, "op": "forwarder", "pty": PTY}
TCP = {"v": 1, "op": "tcp", "pty": PTY, "host": "192.168.1.5", "port": 80}


def routes_said(peer):
    pump(lambda: peer.take() or b"\n" in peer.got)
    line, _, rest = bytes(peer.got).partition(b"\n")
    peer.got[:] = rest
    return json.loads(line)


def test_a_forwarder_is_registered_and_told_the_routes_at_every_change(world):
    peer = world.ask(FORWARDER)
    assert peer.read(len(OK)) == OK
    assert world.forwarders == [(PTY, True)] and world.asked_for == []
    assert world.forwarder.pid == os.getpid()  # the kernel's word for who it is
    world.forwarder.set_routes([])
    world.forwarder.set_routes(["192.168.1.0/24", "10.0.0.0/8"])
    assert routes_said(peer) == {"routes": []}
    assert routes_said(peer) == {"routes": ["192.168.1.0/24", "10.0.0.0/8"]}
    peer.send(b"whatever it says is not read as anything\n")
    pump(seconds=0.02)
    assert not peer.ended
    peer.sock.close()
    pump(lambda: len(world.forwarders) == 2)
    assert world.forwarders == [(PTY, True), (PTY, False)]
    assert world.relay.asked == []


@pytest.mark.parametrize("line", [FORWARDER, TCP])
def test_only_the_holder_of_the_ptys_namespace_is_served(world, line):
    """Any other program that says it is one is refused, the session's own
    too, and the forwarder there is stays the one."""
    real = world.ask(FORWARDER)
    assert real.read(len(OK)) == OK
    world.holders[PTY] = os.getppid()
    assert world.ask(line).rest() == ERROR
    world.holders[PTY] = os.getpid()
    assert world.ask({**line, "pty": PTY + 1}).rest() == ERROR
    assert world.relay.asked == [] and world.forwarders == [(PTY, True)]
    world.forwarder.set_routes(["10.0.0.0/8"])
    assert routes_said(real) == {"routes": ["10.0.0.0/8"]}


@pytest.mark.parametrize("line", [FORWARDER, TCP])
def test_a_forwarder_nobody_can_vouch_for_is_refused(world, line, pin):
    """As in the lookup of a command's caller: its pid may be another's by
    the time its place is read, so the pidfd is asked after it."""
    world.server._peer_of = lambda _connection: (os.getpid(), None)
    assert world.ask(line).rest() == ERROR

    def is_holder(_pty, _pid):
        pin.exits()
        return True

    world.server._peer_of = lambda _connection: (os.getpid(), pin.fd)
    world.server._is_holder = is_holder
    assert world.ask(line).rest() == ERROR
    assert world.relay.asked == [] and world.forwarders == []


def test_the_newest_forwarder_of_a_pty_is_the_one(world):
    first = world.ask(FORWARDER)
    pump(lambda: world.forwarders)
    second = world.ask(FORWARDER)
    pump(lambda: len(world.forwarders) == 2)
    assert first.rest() == OK  # closed: it would redirect by an old list
    assert world.forwarders == [(PTY, True)] * 2  # and never "none any more"
    world.forwarder.set_routes(["10.0.0.0/8"])
    assert second.read(len(OK)) == OK and routes_said(second) == {"routes": ["10.0.0.0/8"]}
    second.sock.close()
    pump(lambda: len(world.forwarders) == 3)
    assert world.forwarders[-1] == (PTY, False)


def test_a_forwarder_that_reads_nothing_is_closed(world, monkeypatch):
    monkeypatch.setattr(reachserver, "ROUTE_LINES_MAX", 3)
    world.ask(FORWARDER, sndbuf=4096)
    pump(lambda: world.forwarders)
    pump(seconds=0.02)
    for n in range(200):
        if world.forwarder is None:
            break
        world.forwarder.set_routes([f"10.{n}.0.0/16"] * 32)
        pump(seconds=0.002)
    assert world.forwarders == [(PTY, True), (PTY, False)]


def test_the_stop_ends_a_forwarder(world):
    peer = world.ask(FORWARDER)
    assert peer.read(len(OK)) == OK
    world.server.stop()
    assert peer.rest() == b"" and world.forwarders[-1] == (PTY, False)


# ---- a connection's bytes ---------------------------------------------------------


def test_a_connection_is_asked_of_the_relay_as_it_was_said(world):
    peer = world.ask({**TCP, "host": "nonsense", "port": "80"})
    pump(lambda: world.relay.asked)
    # (What is no address is the relay's to refuse, `open_tcp`.)
    assert world.relay.asked == [(PTY, "nonsense", "80")] and world.asked_for == []
    world.relay.end.refuse("policy")
    assert peer.rest() == refused("policy")
    assert world.relay.heard == []


def test_bytes_go_both_ways_as_they_are(world):
    peer, end = world.dialled()
    peer.send(b"GET / HTTP/1.1\r\n\r\n")
    pump(lambda: world.relay.heard)
    assert world.relay.heard == [("data", b"GET / HTTP/1.1\r\n\r\n")]
    data = bytes(range(256)) * 700  # past a record's bound: there are no records here
    end.write(data)
    assert peer.read(len(data)) == data


def test_what_came_with_the_request_waits_for_the_answer(world):
    peer = world.ask(json.dumps(TCP).encode() + b"\nearly")
    peer.sock.shutdown(socket.SHUT_WR)
    pump(lambda: world.relay.asked)
    pump(seconds=0.02)
    assert world.relay.heard == []
    world.relay.end.accept()
    assert world.relay.heard == []  # not from inside the relay's own call
    pump(lambda: len(world.relay.heard) == 2)
    assert world.relay.heard == [("data", b"early"), ("eof",)]


def test_each_direction_ends_by_itself(world):
    peer, end = world.dialled()
    peer.send(b"request")
    peer.sock.shutdown(socket.SHUT_WR)
    pump(lambda: world.relay.said("eof"))
    assert world.relay.heard == [("data", b"request"), ("eof",)]
    end.write(b"answer")
    end.eof()
    assert peer.rest() == b"answer"
    end.close("eof")
    assert not world.server._wires and world.relay.said("closed") == []


def test_the_clients_end_is_the_write_sides_once_everything_is_written(world):
    peer, end = world.dialled(sndbuf=4096)
    data = bytes(range(250)) * 800
    end.write(data)
    end.eof()
    assert end.queued > 0
    pump(seconds=0.02)
    assert not peer.ended
    got = peer.rest()
    assert got == data
    assert world.relay.heard == [("drained",)]
    # The program may go on sending, for as long as it likes, and then go.
    peer.send(b"more")
    pump(lambda: world.relay.said("data"))
    peer.sock.close()
    pump(lambda: world.relay.said("eof"))
    pump(seconds=0.05)
    assert world.relay.said("closed") == []  # both directions ended: nothing was cut
    end.close("eof")


def test_the_last_bytes_of_a_peer_that_went_are_read_when_the_window_opens(world):
    """The client ended first and its window is full: what the program sent
    before it closed is in the socket still, and is neither lost nor
    waited on in a busy loop."""
    peer, end = world.dialled()
    end.eof()
    assert peer.rest() == b""
    end.pause()
    pump(seconds=0.02)
    peer.send(b"last words")
    peer.sock.close()
    pump(seconds=0.05)
    assert world.relay.heard == [] and end._wire._watch == 0
    end.resume()
    pump(lambda: world.relay.said("eof"))
    assert world.relay.heard == [("data", b"last words"), ("eof",)]
    end.close("eof")


def test_a_connection_dropped_by_its_program_is_closed_and_not_ended(world):
    for paused in (False, True):
        world.relay.heard.clear()
        peer, end = world.dialled()
        if paused:
            end.pause()
        peer.sock.close()  # both directions at once, the client's not over
        pump(lambda: world.relay.said("closed"))
        assert world.relay.heard == [("closed",)]
        end.write(b"nobody")
        end.close("reset")


def test_a_paused_connection_is_not_read(world):
    peer, end = world.dialled()
    end.pause()
    peer.send(b"one")
    peer.sock.shutdown(socket.SHUT_WR)
    pump(seconds=0.03)
    assert world.relay.heard == []
    end.resume()
    pump(lambda: world.relay.said("eof"))
    assert world.relay.heard == [("data", b"one"), ("eof",)]


def test_a_pause_from_inside_the_data_holds_the_end_back(world):
    peer, end = world.dialled()

    def data(got):
        world.relay.heard.append(("data", got))
        end.pause()

    end.on_data = data
    peer.send(b"one")
    peer.sock.shutdown(socket.SHUT_WR)
    pump(lambda: world.relay.said("data"))
    pump(seconds=0.03)
    assert world.relay.heard == [("data", b"one")]
    end.resume()
    pump(lambda: world.relay.said("eof"))


def tcp_held(world):
    """A connection whose peer has read nothing of its 200 KB yet."""
    peer, end = world.dialled(sndbuf=4096)
    data = bytes(range(250)) * 800
    for start in range(0, len(data), 50_000):
        end.write(data[start : start + 50_000])
    pump(seconds=0.05)
    assert 0 < end.queued < len(data)
    return peer, end, data


def test_a_finished_connection_writes_every_byte_to_a_slow_reader(world):
    peer, end, data = tcp_held(world)
    end.close("eof")
    pump(seconds=0.05)
    assert world.server._wires
    assert peer.rest() == data
    assert world.relay.heard == []  # nothing is called back after a close


@pytest.mark.parametrize("reason", sorted(reach.CLOSE_REASONS - reach.CLEAN_CLOSES))
def test_a_connection_ended_for_any_other_reason_is_closed_at_once(world, reason):
    peer, end, data = tcp_held(world)
    end.close(reason)
    assert end.queued == 0 and not world.server._wires
    got = peer.rest()
    assert len(got) < len(data) and got == data[: len(got)]
    assert world.relay.heard == []


def test_a_reader_that_stopped_is_dropped_at_the_write_deadline(world, monkeypatch):
    monkeypatch.setattr(reachserver, "WRITE_S", 0.2)
    _peer, end, _data = tcp_held(world)
    end.close("eof")
    assert world.server._wires
    pump(lambda: not world.server._wires)


def test_a_connections_queue_and_its_draining(world):
    peer, end, data = tcp_held(world)
    held = end.queued
    peer.read(50_000)
    pump(lambda: end.queued < held)
    peer.read(len(data) - 50_000)
    pump(lambda: world.relay.said("drained"))
    assert end.queued == 0 and world.relay.heard == [("drained",)]


def test_nothing_is_said_after_a_refusal(world):
    peer = world.ask(TCP)
    pump(lambda: world.relay.asked)
    end = world.relay.end
    end.refuse("unreachable")
    peer.sock.close()
    pump(seconds=0.03)
    end.write(b"late")
    end.eof()
    end.close("eof")
    end.accept()
    assert world.relay.heard == []


# ---- how many are held -------------------------------------------------------------


@pytest.fixture
def full(world, monkeypatch):
    """A house of three; each connection's pidfd is a `Pin`, in the order
    they were asked for: `world.pins`."""
    monkeypatch.setattr(reachserver, "CONNECTIONS_MAX", 3)
    world.pins = []

    def peer(_connection):
        world.pins.append(Pin())
        return os.getpid(), world.pins[-1].fd

    world.server._peer_of = peer
    yield world
    for pin in world.pins:
        pin.done()


def test_a_full_house_drops_its_longest_silent_connection(full):
    silent = [full.connect() for _ in range(3)]
    silent[1].send(b'{"v":1,')  # said something, and not yet a line
    fourth = full.ask(ASK)
    assert silent[0].rest() == b""  # nothing written
    assert full.pins[0].closed
    pump(lambda: full.relay.asked)
    full.relay.end.accept()
    assert fourth.read(len(OK)) == OK
    assert len(full.server._wires) == 3 and not full.pins[1].closed and not full.pins[2].closed
    # The two that stand are still served.
    silent[1].send(b'"op":"exec","argv":["true"]}\n')
    pump(lambda: len(full.relay.asked) == 2)
    pump(seconds=0.02)
    assert not silent[2].ended and full.relay.heard == []


def test_a_closing_connection_goes_when_none_is_silent(full):
    (one, first), (two, second) = full.command("one"), full.command("two")
    ending = [held(full) for _ in range(3)]
    for _peer, closing, _data in ending:
        closing.close("exit", 0)
    pump(seconds=0.02)
    assert len(full.server._wires) == 5
    full.command("three")  # taken, and served
    assert len(full.server._wires) == 5
    got = ending[0][0].rest()  # the longest closing, cut short: no status
    assert len(got) < 200_000
    whole = b"".join(payload for kind, payload in records(ending[1][0].rest()) if kind == 1)
    assert whole == ending[1][2]
    assert full.relay.said("closed") == []  # the streams hear nothing of it
    first.write(b"still")
    second.write(b"here")
    assert one.read(10) == record(1, b"still") and two.read(9) == record(1, b"here")


def test_streams_take_no_room(full):
    """As many as the bound and more, and a newcomer is served all the same:
    how many a pty may have is the relay's to say."""
    streams = [full.command(f"s{n}") for n in range(4)] + [full.dialled()]
    streams.append(full.command("one more"))
    assert len(full.server._wires) == 6
    for peer, end in streams:
        peer.send(record(0, b"in"))
        end.write(b"out")
    for n, (peer, _end) in enumerate(streams):
        assert peer.read(3) == b"out" if n == 4 else peer.read(8) == record(1, b"out")
    pump(lambda: len(full.relay.said("data")) == 6)
    assert full.relay.said("closed") == []


def test_only_the_silent_are_dropped_for_room(full):
    """Not a forwarder, not a stream, not one that is asked for and not
    answered yet, however long each has been there."""
    forwarder = full.ask(FORWARDER)
    assert forwarder.read(len(OK)) == OK
    stream, end = full.command("open")
    full.ask(ASK)
    pump(lambda: len(full.relay.asked) == 2)
    silent = [full.connect() for _ in range(3)]
    pump(seconds=0.02)
    assert not any(peer.take() or peer.ended for peer in silent)  # room for as many as the bound
    for peer in silent:
        full.connect()
        assert peer.rest() == b""  # each in its turn
    assert len(full.server._wires) == 6
    assert full.forwarders == [(PTY, True)] and full.relay.heard == []
    full.forwarder.set_routes(["10.0.0.0/8"])
    assert routes_said(forwarder) == {"routes": ["10.0.0.0/8"]}
    end.write(b"still")
    assert stream.read(10) == record(1, b"still")


# ---- the log ------------------------------------------------------------------


def test_the_log_names_the_command_and_nothing_after_it(world, caplog):
    with caplog.at_level("DEBUG", logger="collins.service.reachserver"):
        peer, end = world.command("deploy\n", "--token", "s3cret")
        peer.send(record(0, b"typed-secret"))
        pump(lambda: world.relay.said("data"))
        end.write(b"printed-secret")
        end.close("exit", 0)
        peer.rest()
        world.owners.clear()
        world.ask({"v": 1, "op": "exec", "argv": ["ls", "s3cret"]}).rest()
        world.ask({"v": 1, "op": "tcp", "host": "s3cret"}).rest()
    lines = [entry.getMessage() for entry in caplog.records]
    assert "secret" not in caplog.text and "s3cret" not in caplog.text
    pid = os.getpid()
    assert lines == [
        f"reach socket: exec 'deploy\\n' from pid {pid}, pty {PTY}: opened",
        f"reach socket: exec 'ls' from pid {pid}: no session's: session",
        f"reach socket: op 'tcp' from pid {pid}: error",
    ]


# ---- the socket ----------------------------------------------------------------


def test_the_socket_is_the_users_alone_and_goes_at_the_stop(world, tmp_path):
    path = tmp_path / "reach.sock"
    world.server.start()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    peers = []
    for line in (b'{"v":1', b'{"v":1,"op":"exec","argv":["cat"]}\n'):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect(str(path))
        peers.append(Peer(sock))
        world.peers.append(peers[-1])
        peers[-1].send(line)
    pump(lambda: world.relay.asked)
    assert world.asked_for == [os.getpid()]
    world.relay.end.accept()
    assert peers[1].read(len(OK)) == OK
    world.server.stop()
    assert not path.exists()
    assert [peer.rest() for peer in peers] == [b"", b""]
    assert world.relay.heard == [("closed",)]
    world.server.stop()  # a second one does nothing
    world.server.start()  # and the path is free for the next service
    assert path.exists()


def test_a_socket_another_service_answers_on_is_left_to_it(world, tmp_path):
    world.server.start()
    other = reachserver.ReachServer(
        str(tmp_path / "reach.sock"), world.relay, world.find, world.holds, world.forwarder_is
    )
    with pytest.raises(OSError):
        other.start()
    other.stop()
    assert (tmp_path / "reach.sock").exists()
