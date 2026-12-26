# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The forwarder of a session that can use a client's network
(collins.reachfwd), on real loopback and Unix sockets, with nftables and
the redirect's own answer faked: no namespace is made here
(scripts/check_reach_launch.py has the real one)."""

import ipaddress
import json
import os
import socket
import struct
import time

import pytest

from collins import reachfwd

NET = ipaddress.IPv4Network


# -- what nft is told ----------------------------------------------------------------


def test_the_table_ends_its_rule_before_the_brace():
    text = reachfwd.table_text(40123)
    assert text == (
        "table ip collins_reach {\n"
        "  set routed { type ipv4_addr; flags interval; }\n"
        "  chain out {\n"
        "    type nat hook output priority -100;\n"
        "    ip daddr @routed meta l4proto tcp redirect to :40123\n"
        "  }\n"
        "}\n"
    )


def test_the_routes_are_replaced_in_one_run():
    assert reachfwd.routes_text([NET("10.1.0.0/16"), NET("192.168.5.7/32")]) == (
        "flush set ip collins_reach routed\n"
        "add element ip collins_reach routed { 10.1.0.0/16, 192.168.5.7/32 }\n"
    )
    assert reachfwd.routes_text([]) == "flush set ip collins_reach routed\n"


def test_overlapping_routes_are_collapsed():
    line = b'{"routes":["10.1.2.0/24","10.1.0.0/16","10.1.3.0/24","192.168.0.0/25","192.168.0.128/25"]}'
    assert reachfwd.read_routes(line) == [NET("10.1.0.0/16"), NET("192.168.0.0/24")]


@pytest.mark.parametrize(
    "line",
    [
        b"",
        b"x",
        b"[]",
        b'{"routes":"10.0.0.0/8"}',
        b'{"routes":[3]}',
        b'{"routes":["10.0.0.0/8","nonsense"]}',
        b'{"routes":["10.0.0.1/8"]}',
        b'{"routes":["fd00::/8"]}',
        b'{"ok":true}',
        b"[" * 100000,
    ],
)
def test_a_line_that_is_no_route_list(line):
    assert reachfwd.read_routes(line) is None


def test_run_nft_says_why(tmp_path):
    nft = tmp_path / "nft"
    nft.write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/args\ncat > {tmp_path}/stdin\n')
    nft.chmod(0o755)
    assert reachfwd.run_nft(str(nft), "text\n") == ""
    assert (tmp_path / "args").read_text() == "-f -\n" and (tmp_path / "stdin").read_text() == "text\n"
    nft.write_text("#!/bin/sh\ncat > /dev/null\necho 'Error: no' >&2\necho '  ^^' >&2\nexit 1\n")
    assert reachfwd.run_nft(str(nft), "text\n") == "Error: no"
    nft.write_text("#!/bin/sh\ncat > /dev/null\nexit 3\n")
    assert reachfwd.run_nft(str(nft), "text\n") == "nft exited 3"
    assert reachfwd.run_nft(str(tmp_path / "gone"), "text\n").startswith("nft: ")


def test_the_original_destination():
    class Conn:
        def getsockopt(self, level, option, size):
            assert (level, option, size) == (socket.SOL_IP, 80, 16)
            return struct.pack("=H", socket.AF_INET) + struct.pack("!H4s8x", 5555, bytes([192, 168, 1, 50]))

    assert reachfwd.original_destination(Conn()) == ("192.168.1.50", 5555)


# -- the loop ------------------------------------------------------------------------


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class Bench:
    """A forwarder with its two sides in the test's hands: the listener's
    port to connect to, and the reach socket's own end."""

    def __init__(self, tmp_path):
        self.path = str(tmp_path / "reach.sock")
        self.service = socket.socket(socket.AF_UNIX)
        self.service.bind(self.path)
        self.service.listen(80)
        self.service.settimeout(5)
        self.clock = Clock()
        self.life_read, self.life = os.pipe()
        self.nft_said = []
        self.nft_refuses = lambda text: ""
        self.dst = ("192.168.1.50", 80)
        self.listener = reachfwd.listen()
        self.address = self.listener.getsockname()
        self.open = []
        self.forwarder = reachfwd.Forwarder(
            self.listener,
            7,
            self._nft,
            lambda: reachfwd.connect_service(self.path),
            self.life_read,
            original_dst=lambda conn: self.dst,
            clock=self.clock,
        )

    def _nft(self, text):
        self.nft_said.append(text)
        return self.nft_refuses(text)

    def spin(self, rounds=12):
        for _ in range(rounds):
            self.forwarder.step(0.002)

    def until(self, done, seconds=5):
        end = time.monotonic() + seconds
        while not done():
            assert time.monotonic() < end, "it never came"
            self.forwarder.step(0.005)

    def accept(self):
        conn, _ = self.service.accept()
        conn.settimeout(5)
        self.open.append(conn)
        return conn

    def control(self, *routes):
        """The control connection answered and told *routes*."""
        self.spin(2)
        conn = self.accept()
        assert json.loads(conn.recv(4096)) == {"v": 1, "op": "forwarder", "pty": 7}
        conn.sendall(b'{"ok":true}\n')
        if routes:
            self.say(conn, routes)
        return conn

    def say(self, conn, routes):
        conn.sendall(json.dumps({"routes": list(routes)}).encode() + b"\n")
        self.spin()

    def program(self):
        """A program of the session connecting (redirected, as *dst* says)."""
        conn = socket.create_connection(self.address, timeout=5)
        self.open.append(conn)
        self.spin()
        return conn

    def joined(self):
        """A program's connection and the service's end of it, answered."""
        app = self.program()
        end = self.accept()
        assert json.loads(end.recv(4096)) == {
            "v": 1, "op": "tcp", "pty": 7, "host": self.dst[0], "port": self.dst[1],
        }  # fmt: skip
        end.sendall(b'{"ok":true}\n')
        self.spin()
        return app, end

    def close(self):
        self.forwarder.close()
        for conn in (*self.open, self.service, self.listener):
            conn.close()
        for fd in (self.life_read, self.life):
            try:
                os.close(fd)
            except OSError:
                pass


@pytest.fixture
def bench(tmp_path):
    bench = Bench(tmp_path)
    yield bench
    bench.close()


def ended(conn):
    """How the peer closed *conn*: "end" or "reset"."""
    try:
        return "end" if conn.recv(100) == b"" else "bytes"
    except ConnectionResetError:
        return "reset"


def test_the_routes_follow_the_control_connection(bench):
    control = bench.control("192.168.1.0/24")
    assert bench.nft_said == [reachfwd.routes_text([NET("192.168.1.0/24")])]
    assert bench.forwarder.routes == [NET("192.168.1.0/24")]
    bench.say(control, ["10.0.0.0/8", "10.1.0.0/16"])
    assert bench.forwarder.routes == [NET("10.0.0.0/8")]
    bench.say(control, [])
    assert bench.forwarder.routes == [] and bench.nft_said[-1] == reachfwd.flush_text()


def test_two_lines_in_one_read_and_one_line_in_two(bench):
    control = bench.control()
    control.sendall(b'{"routes":["10.0.0.0/8"]}\n{"routes":["172.16.0.0/12"]}\n{"rou')
    bench.spin()
    assert bench.forwarder.routes == [NET("172.16.0.0/12")]
    control.sendall(b'tes":[]}\n')
    bench.spin()
    assert bench.forwarder.routes == []


def test_a_run_nft_refuses_leaves_nothing_redirected(bench):
    control = bench.control("192.168.1.0/24")
    bench.nft_refuses = lambda text: "conflicting intervals specified" if "add element" in text else ""
    bench.say(control, ["10.0.0.0/8"])
    assert bench.nft_said[-1] == reachfwd.flush_text()
    assert bench.forwarder.routes == []


@pytest.mark.parametrize("line", [b'{"ok":false,"reason":"error"}\n', b"what\n", b"x" * 70000])
def test_a_control_connection_that_is_not_taken_is_tried_again(bench, line):
    bench.spin(2)
    conn = bench.accept()
    conn.sendall(line)
    bench.spin()
    assert bench.forwarder.control is None
    bench.clock.now += reachfwd.RETRY_S
    bench.control("10.0.0.0/8")
    assert bench.forwarder.routes == [NET("10.0.0.0/8")]


def test_a_route_line_nobody_can_read_is_off(bench):
    control = bench.control("192.168.1.0/24")
    control.sendall(b'{"routes":["192.168.1.0/33"]}\n')
    bench.spin()
    assert bench.forwarder.routes == [] and bench.forwarder.control is None
    assert bench.nft_said[-1] == reachfwd.flush_text()


def test_the_service_going_and_coming_back(bench):
    """A service restart: off while it is gone, tried every two seconds,
    and its routes hold again."""
    control = bench.control("192.168.1.0/24")
    os.unlink(bench.path)
    bench.service.close()
    control.close()
    bench.spin()
    assert bench.forwarder.routes == [] and bench.nft_said[-1] == reachfwd.flush_text()
    bench.clock.now += reachfwd.RETRY_S
    bench.spin()  # nobody listens
    assert bench.forwarder.control is None
    assert bench.forwarder._wait() == pytest.approx(reachfwd.RETRY_S)
    bench.service = socket.socket(socket.AF_UNIX)
    bench.service.bind(bench.path)
    bench.service.listen(8)
    bench.service.settimeout(5)
    bench.clock.now += reachfwd.RETRY_S
    bench.control("192.168.1.0/24")
    assert bench.forwarder.routes == [NET("192.168.1.0/24")]


def test_bytes_both_ways_and_each_half_ended(bench):
    bench.control("192.168.1.0/24")
    app, end = bench.joined()
    app.sendall(b"GET /\n")
    bench.spin()
    assert end.recv(100) == b"GET /\n"
    app.shutdown(socket.SHUT_WR)
    bench.spin()
    assert end.recv(100) == b""  # the end is passed on, and the other way is open
    end.sendall(b"hello")
    bench.spin()
    assert app.recv(100) == b"hello"
    end.shutdown(socket.SHUT_WR)
    bench.spin()
    assert ended(app) == "end" and not bench.forwarder.pairs


def test_the_other_half_first(bench):
    """The device ended its direction alone: an end, and the program goes on
    sending."""
    bench.control("192.168.1.0/24")
    app, end = bench.joined()
    end.sendall(b"banner\n")
    end.shutdown(socket.SHUT_WR)
    bench.spin()
    assert app.recv(100) == b"banner\n" and app.recv(100) == b""
    app.sendall(b"still here")
    bench.spin()
    assert end.recv(100) == b"still here"
    app.close()
    bench.spin()
    assert end.recv(100) == b"" and not bench.forwarder.pairs


def test_bytes_right_behind_the_answer(bench):
    bench.control("192.168.1.0/24")
    app = bench.program()
    end = bench.accept()
    end.recv(4096)
    end.sendall(b'{"ok":true}\nSSH-2.0')
    bench.spin()
    assert app.recv(100) == b"SSH-2.0"


def test_a_great_deal_of_bytes_and_a_slow_reader(bench):
    """What nobody reads is not held without a bound, and none of it is
    lost."""
    bench.control("192.168.1.0/24")
    app, end = bench.joined()
    data = os.urandom(1 << 20) * 4
    end.setblocking(False)
    sent, got = 0, bytearray()

    def push():
        nonlocal sent
        while sent < len(data):
            try:
                sent += end.send(data[sent : sent + 65536])
            except BlockingIOError:
                return

    for _ in range(200):
        push()
        bench.forwarder.step(0)
    (pair,) = bench.forwarder.pairs
    assert len(pair.down.held) <= reachfwd._BUFFER_MAX + reachfwd._CHUNK and sent < len(data)
    app.setblocking(False)

    def pump():
        push()
        try:
            got.extend(app.recv(1 << 20))
        except BlockingIOError:
            pass
        return len(got) == len(data)

    bench.until(pump, 20)
    assert bytes(got) == data


@pytest.mark.parametrize("answer", [b'{"ok":false,"reason":"unreachable"}\n', b"no\n", b""])
def test_a_refused_connection_is_reset(bench, answer):
    bench.control("192.168.1.0/24")
    app = bench.program()
    end = bench.accept()
    end.recv(4096)
    if answer:
        end.sendall(answer)
    else:
        end.close()
    bench.spin()
    assert ended(app) == "reset" and not bench.forwarder.pairs


def test_an_answer_that_never_comes(bench):
    bench.control("192.168.1.0/24")
    app = bench.program()
    bench.clock.now += reachfwd.ANSWER_S
    bench.spin()
    assert ended(app) == "reset"


def test_the_service_dropping_an_open_stream(bench):
    """The offer was taken back: the service closes its end whole, and the
    program's connection is reset, idle or not: no transfer reads as whole
    that was cut."""
    bench.control("192.168.1.0/24")
    app, end = bench.joined()
    end.close()
    bench.spin()
    assert ended(app) == "reset" and not bench.forwarder.pairs


@pytest.mark.parametrize("half_first", [False, True])
def test_a_cut_drops_what_is_held(bench, half_first):
    """...and what the program had not taken yet is not delivered, also when
    the device had ended its direction before the cut."""
    bench.control("192.168.1.0/24")
    app = socket.socket()
    bench.open.append(app)
    app.settimeout(5)
    app.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    app.connect(bench.address)
    bench.spin()
    end = bench.accept()
    end.recv(4096)
    end.sendall(b'{"ok":true}\n')
    bench.spin()
    (pair,) = bench.forwarder.pairs
    pair.app.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    size = 150_000
    end.settimeout(0)
    sent = 0
    while sent < size:
        try:
            sent += end.send(bytes(size - sent))
        except BlockingIOError:
            bench.spin(1)
    bench.spin()
    held = len(pair.down.held)
    assert 0 < held < reachfwd._BUFFER_MAX and pair.up.held == b""
    if half_first:
        end.shutdown(socket.SHUT_WR)
        bench.spin()
        assert pair.down.ended and not pair.down.shut and bench.forwarder.pairs
    end.close()
    got = 0
    if half_first:
        # Nothing is read from the service any more: the cut is noticed as the
        # program takes enough for more to be written.
        while bench.forwarder.pairs:
            got += len(app.recv(1024))
            bench.spin(1)
    else:
        bench.spin()
        assert not bench.forwarder.pairs
    with pytest.raises(ConnectionResetError):
        while data := app.recv(65536):
            got += len(data)
    assert got < size


def test_a_clean_end_is_an_end(bench):
    """The program ended its direction first: the service has both ends, and
    closes whole behind the last bytes."""
    bench.control("192.168.1.0/24")
    app, end = bench.joined()
    app.sendall(b"GET /\n")
    app.shutdown(socket.SHUT_WR)
    bench.spin()
    assert end.recv(100) == b"GET /\n" and end.recv(100) == b""
    end.sendall(b"all of it")
    end.close()
    bench.spin()
    assert app.recv(100) == b"all of it" and ended(app) == "end" and not bench.forwarder.pairs


@pytest.mark.parametrize("read_first", [False, True])
def test_a_cut_after_the_devices_end_resets_a_program_still_open(bench, read_first):
    """The device had ended its direction and the program was still sending: the
    cut takes nothing of the answer it was already sent, read by then or not, and
    its next write fails."""
    bench.control("192.168.1.0/24")
    app, end = bench.joined()
    end.sendall(b"all of it")
    end.shutdown(socket.SHUT_WR)
    bench.spin()
    if read_first:
        assert app.recv(100) == b"all of it" and ended(app) == "end"
    (pair,) = bench.forwarder.pairs
    assert pair.down.shut and not pair.up.shut
    end.close()
    bench.spin()
    bench.clock.now += reachfwd.RETRY_S
    bench.spin()
    assert not bench.forwarder.pairs
    if not read_first:
        assert app.recv(100) == b"all of it" and ended(app) == "end"
    with pytest.raises((ConnectionResetError, BrokenPipeError)):
        app.send(b"more")


def test_a_cut_abandons_what_the_program_was_not_yet_sent(bench):
    """...but what still waits in the forwarder's socket goes with the cut, and
    the device's end with it: the program reads a reset, never an end."""
    bench.control("192.168.1.0/24")
    app = socket.socket()
    bench.open.append(app)
    app.settimeout(5)
    app.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    app.connect(bench.address)
    bench.spin()
    end = bench.accept()
    end.recv(4096)
    end.sendall(b'{"ok":true}\n')
    bench.spin()
    (pair,) = bench.forwarder.pairs
    pair.app.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
    size = 100_000
    end.settimeout(0)
    sent = 0
    while sent < size:
        try:
            sent += end.send(bytes(size - sent))
        except BlockingIOError:
            bench.spin(1)
    end.shutdown(socket.SHUT_WR)
    bench.until(lambda: pair.down.shut)
    assert not pair.down.held  # all of it is the kernel's to deliver
    end.close()
    bench.clock.now += reachfwd.RETRY_S
    bench.spin()
    assert not bench.forwarder.pairs
    got = 0
    with pytest.raises(ConnectionResetError):
        while data := app.recv(65536):
            got += len(data)
    assert 0 < got < size


def test_the_forwarder_going_resets_what_is_open(bench):
    """The supervisor is gone, and with it the forwarder: whatever a program
    still reads is cut, its own direction ended or not."""
    bench.control("192.168.1.0/24")
    going_on, _ = bench.joined()
    only_reading, end = bench.joined()
    only_reading.shutdown(socket.SHUT_WR)
    bench.spin()
    assert end.recv(100) == b"" and len(bench.forwarder.pairs) == 2
    bench.forwarder.close()
    assert ended(going_on) == "reset" and ended(only_reading) == "reset"


def test_the_program_resetting(bench):
    bench.control("192.168.1.0/24")
    app, end = bench.joined()
    app.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    app.close()
    bench.spin()
    assert end.recv(100) == b"" and not bench.forwarder.pairs


# -- it serves only what the redirect sent it


def _to_the_listener(bench):
    """Its original destination is the listener's own address: it came by
    another way than the redirect."""
    bench.control("0.0.0.0/0")
    bench.dst = bench.address


def _outside_the_list(bench):
    bench.control("192.168.1.0/24")
    bench.dst = ("192.168.2.1", 80)


def _one_too_many(bench):
    bench.control("192.168.1.0/24")
    for _ in range(reachfwd.CONNECTIONS_MAX):
        bench.program()
        bench.accept()


def _of_no_known_destination(bench):
    bench.control("192.168.1.0/24")

    def broken(_conn):
        raise OSError(92, "Protocol not available")

    bench.forwarder.original_dst = broken


@pytest.mark.parametrize(
    "arrange", [_to_the_listener, _outside_the_list, _one_too_many, _of_no_known_destination]
)
def test_a_connection_it_will_not_serve_is_reset_not_ended(bench, arrange):
    """The program has sent nothing, so an ordinary close would read as an
    answer that is empty and whole. The service is never asked."""
    arrange(bench)
    pairs = len(bench.forwarder.pairs)
    assert ended(bench.program()) == "reset" and len(bench.forwarder.pairs) == pairs
    bench.service.settimeout(0.05)
    with pytest.raises(TimeoutError):
        bench.service.accept()


def test_the_list_taken_back_is_nothing_served(bench):
    control = bench.control("192.168.1.0/24")
    bench.say(control, [])
    assert ended(bench.program()) == "reset"
    bench.service.settimeout(0.05)
    with pytest.raises(TimeoutError):
        bench.service.accept()


def test_one_connection_too_many(bench):
    bench.control("192.168.1.0/24")
    apps = [bench.program() for _ in range(reachfwd.CONNECTIONS_MAX)]
    assert len(bench.forwarder.pairs) == reachfwd.CONNECTIONS_MAX
    assert ended(bench.program()) == "reset"
    apps[0].close()
    end = bench.accept()
    end.recv(4096)
    end.close()
    bench.spin()
    bench.program()
    assert len(bench.forwarder.pairs) == reachfwd.CONNECTIONS_MAX


def test_a_full_accept_queue_is_tried_again(bench):
    bench.control("192.168.1.0/24")
    real, full = bench.forwarder.connect, [True]

    def connect():
        if full[0]:
            raise BlockingIOError(11, "Resource temporarily unavailable")
        return real()

    bench.forwarder.connect = connect
    app = bench.program()
    assert len(bench.forwarder.pairs) == 1
    full[0] = False
    bench.clock.now += reachfwd.CONNECT_RETRY_S
    bench.spin()
    assert json.loads(bench.accept().recv(4096))["op"] == "tcp"
    full[0] = True
    late = bench.program()
    bench.clock.now += reachfwd.CONNECT_S
    bench.spin()
    assert ended(late) == "reset"
    app.close()


# -- its life


def test_the_end_of_stdin_ends_the_loop(bench):
    bench.control("192.168.1.0/24")
    os.close(bench.life)
    bench.forwarder.run()  # returns


def fake_nft(tmp_path, body="cat >> {log}\necho -- >> {log}\n"):
    nft, said = tmp_path / "nft", tmp_path / "said"
    nft.write_text("#!/bin/sh\n" + body.format(log=said))
    nft.chmod(0o755)
    return str(nft), said


def serve(config):
    """`serve` with its life over from the start: what it said."""
    life, life_write = os.pipe()
    out_read, out = os.pipe()
    os.close(life_write)
    try:
        reachfwd.serve(config, life, out)
        os.close(out)
        with os.fdopen(out_read, "rb") as fh:
            return fh.read()
    finally:
        os.close(life)


def test_serve_loads_the_table_says_so_and_takes_it_away(tmp_path):
    nft, said = fake_nft(tmp_path)
    assert serve({"nft": nft, "pty": 3, "socket": str(tmp_path / "none")}) == b'{"ready":true}\n'
    first, *_rest, last = [text for text in said.read_text().split("--\n") if text]
    assert first.startswith("table ip collins_reach {") and last == "delete table ip collins_reach\n"


def test_serve_says_why_it_cannot(tmp_path):
    nft, _said = fake_nft(tmp_path, "cat > /dev/null\necho 'Operation not permitted' >&2\nexit 1\n")
    line = serve({"nft": nft, "pty": 3, "socket": str(tmp_path / "none")})
    assert json.loads(line) == {"ready": False, "why": "Operation not permitted"}


def test_a_rehearsal_loads_and_deletes(tmp_path):
    nft, said = fake_nft(tmp_path)
    life, life_write = os.pipe()
    out_read, out = os.pipe()
    os.close(life_write)
    reachfwd.rehearse(nft, life, out)
    assert os.read(out_read, 100) == b'{"ready":true}\n'
    assert said.read_text() == reachfwd.table_text(1) + "--\n" + reachfwd.delete_text() + "--\n"
    for fd in (life, out, out_read):
        os.close(fd)
