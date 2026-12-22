# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`collins-client` (collins.reachexec): its command line, its records on a
socketpair, and the program itself against a socket this file answers on.
The service's end is tests/test_reachserver.py's."""

import ast
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

import pytest

from collins import reachexec
from collins.api import protocol
from collins.service import reach, reachserver

OK = b'{"ok":true}\n'
PROGRAM = os.path.abspath(reachexec.__file__)

ERROR = (
    "the command could not be started on the user's machine "
    "(the program may not be installed there, or its arguments are too long)"
)
LIMIT = "too many commands are running already (wait for one to end)"


def record(kind, payload=b""):
    return struct.pack(">BI", kind, len(payload)) + payload


# ---- the module ---------------------------------------------------------------------


def test_stdlib_only():
    """A session's shell runs the file by its path, inside a sandbox too:
    nothing of Collins is on `sys.path` there, or what is, is another
    version."""
    with open(PROGRAM, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "no relative imports"
            imported.add(node.module.split(".")[0])
    assert imported <= set(sys.stdlib_module_names)


def test_the_sockets_numbers_are_the_services():
    assert reachexec.VERSION == reachserver.VERSION
    assert reachexec.HEADER.format == reachserver.HEADER.format
    assert reachexec.FRAME_MAX == protocol.REACH_FRAME_MAX
    kinds = ("STDIN", "STDOUT", "STDERR", "STDIN_END", "EXIT")
    assert [getattr(reachexec, k) for k in kinds] == [getattr(reachserver, k) for k in kinds]
    # Slow reading still beats the service's patience with a program that
    # takes nothing: a socket's buffer (208 KiB unless raised) reads as
    # writable again once a quarter of it is left.
    assert reachserver.WRITE_S / reachexec.TRICKLE_S * reachexec.FRAME_MAX > 212992 * 3 / 4


# ---- the command line ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "argv"),
    [
        (["adb", "devices"], ["adb", "devices"]),
        (["ls", "-l", "--", "a b"], ["ls", "-l", "--", "a b"]),
        (["--", "adb", "devices"], ["adb", "devices"]),
        (["--", "-odd", "x"], ["-odd", "x"]),
        (["--", "--ssh", "host", "x"], ["--ssh", "host", "x"]),
        ([], None),
        (["--"], None),
        (["--help"], None),
        (["-x", "ls"], None),
    ],
)
def test_the_plain_form(args, argv):
    assert reachexec.parse_args(args) == argv


@pytest.mark.parametrize(
    ("args", "line"),
    [
        (["host", "ls"], "ls"),
        (["user@host", "rsync", "--server", "-lt", ".", "Down loads/"], "rsync --server -lt . Down loads/"),
        (["-l", "user", "host", "ls", "-l"], "ls -l"),  # rsync's own
        (["-luser", "-p", "22", "-p22", "host", "ls"], "ls"),
        (["-x", "-T", "-q", "host", "ls"], "ls"),
        (["-xTq", "host", "ls"], "ls"),
        (["-xo", "A=b", "host", "ls"], "ls"),  # a cluster that ends in one with a value
        (["-xoA=b", "host", "ls"], "ls"),
        (["-oClearAllForwardings=yes", "-2", "-o", "B=c", "me@host", "/x/sftp-server"], "/x/sftp-server"),
        (["-x", "--", "host", "ls"], "ls"),
        (["-Beth0", "host", "ls"], "ls"),
        (["-B", "eth0", "host", "ls"], "ls"),
        (["host"], None),
        (["-l", "user"], None),
        (["-l"], None),
        ([], None),
    ],
)
def test_the_ssh_form(args, line):
    assert reachexec.parse_args(["--ssh", *args]) == (None if line is None else ["sh", "-c", line])


def test_every_option_of_sshs_that_takes_a_value_is_known():
    for letter in "BbcDEeFIiJLlmOoPpQRSWw":
        args = ["--ssh", f"-{letter}", "value", "host", "ls"]
        assert reachexec.parse_args(args) == ["sh", "-c", "ls"], letter


# ---- the exchange, on a socketpair --------------------------------------------------------


class Rig:
    """An `Exchange` on a thread: its three streams are pipes, the socket's
    other end is the test's."""

    def __init__(self, argv=("cat",)):
        ours, self.sock = socket.socketpair()
        self.sock.settimeout(10)
        stdin, self.stdin = os.pipe()
        self.stdout, stdout = os.pipe()
        self.stderr, stderr = os.pipe()
        self.result = None
        self._theirs = [stdin, stdout, stderr]
        self._open = {self.stdin, self.stdout, self.stderr}
        self.exchange = reachexec.Exchange(ours, stdin, stdout, stderr)
        self.thread = threading.Thread(target=self._run, args=(list(argv),), daemon=True)
        self.thread.start()
        self.file = self.sock.makefile("rb")

    def _run(self, argv):
        try:
            self.result = self.exchange.run(argv)
        except (reachexec.Failed, BrokenPipeError) as err:
            self.result = err
        for fd in self._theirs:
            os.close(fd)

    def request(self):
        return json.loads(self.file.readline())

    def record(self):
        kind, length = struct.unpack(">BI", self.file.read(5))
        return kind, self.file.read(length)

    def close(self, fd):
        self._open.discard(fd)
        os.close(fd)

    def wait(self):
        self.thread.join(15)
        assert not self.thread.is_alive(), "it never ended"
        return self.result

    def all_of(self, fd):
        out = b""
        while piece := os.read(fd, 65536):
            out += piece
        return out

    def done(self):
        self.file.close()
        self.sock.close()
        for fd in self._open:
            os.close(fd)
        self.thread.join(15)


@pytest.fixture
def rig():
    rigs = []

    def make(*args, **kwargs):
        rigs.append(Rig(*args, **kwargs))
        return rigs[-1]

    yield make
    for one in rigs:
        one.done()


def test_the_request_goes_out_at_once(rig):
    r = rig(["sh", "-c", "écho 'a b'"])
    assert r.request() == {"v": 1, "op": "exec", "argv": ["sh", "-c", "écho 'a b'"]}


def test_stdin_is_records_and_ends_with_one(rig):
    r = rig()
    r.request()
    data = os.urandom(200_000)
    threading.Thread(target=lambda: (os.write(r.stdin, data), r.close(r.stdin)), daemon=True).start()
    r.sock.sendall(OK)
    got = b""
    while (item := r.record())[0] == reachexec.STDIN:
        assert 0 < len(item[1]) <= protocol.REACH_FRAME_MAX
        got += item[1]
    assert item == (reachexec.STDIN_END, b"")
    assert got == data
    # No direction of the socket was shut down: there is nothing to read,
    # where a half-close would read as its end, and the answer still comes.
    r.sock.settimeout(0.3)
    with pytest.raises(TimeoutError):
        r.sock.recv(1)
    r.sock.sendall(record(reachexec.EXIT, b"\0"))
    assert r.wait() == 0


def test_stdin_is_left_alone_until_the_command_was_taken(rig):
    """A refused command must not have eaten what the script's next one was
    to read."""
    r = rig()
    r.request()
    os.write(r.stdin, b"for the next one")
    r.sock.settimeout(0.3)
    with pytest.raises(TimeoutError):
        r.sock.recv(1)
    r.sock.sendall(b'{"ok":false,"reason":"disabled"}\n')
    assert str(r.wait()) == reachexec.DISABLED


def test_the_outputs_and_the_status_come_back(rig):
    r = rig()
    r.request()
    outputs = record(1, b"out") + record(2, b"err") + record(1, b"") + record(1, b" more")
    whole = OK + outputs + record(4, b"\x07")
    for at in range(len(whole)):  # however the stream is cut up
        r.sock.sendall(whole[at : at + 1])
    assert r.wait() == 7
    assert r.all_of(r.stdout) == b"out more"
    assert r.all_of(r.stderr) == b"err"


def test_an_end_with_no_status_is_said_and_what_came_stays_written(rig):
    r = rig()
    r.request()
    r.sock.sendall(OK + record(1, b"half") + record(2, b"and half"))
    r.sock.shutdown(socket.SHUT_RDWR)
    assert str(r.wait()) == "the Collins window ended the command"
    assert r.all_of(r.stdout) == b"half"
    assert r.all_of(r.stderr) == b"and half"


def test_a_close_with_no_answer_is_the_services(rig):
    r = rig()
    r.request()
    r.sock.shutdown(socket.SHUT_RDWR)
    assert str(r.wait()) == "the Collins service closed the connection"


@pytest.mark.parametrize("answer", [OK, b'{"ok":false,"reason":"limit"}\n', b""])
def test_an_answer_that_was_there_is_read_after_the_sending_failed(answer):
    """The other end answered and closed without reading: the request's
    send breaks, and what it said is still said."""
    ours, theirs = socket.socketpair()
    theirs.sendall(answer)
    theirs.close()
    with pytest.raises(reachexec.Failed) as caught:
        reachexec.Exchange(ours, 0, 1, 2).run(["true"])
    said = {OK: reachexec.CUT_OFF, b"": reachexec.HUNG_UP}.get(answer, LIMIT)
    assert str(caught.value) == said


@pytest.mark.parametrize(
    "bad",
    [
        b"hello\n",
        b"[]\n",
        b'{"ok":false}\n',
        b'{"ok":false,"reason":7}\n',
        b"x" * 70_000,
        OK + record(0, b"x"),
        OK + record(9),
        OK + record(4, b""),
        OK + record(4, b"ab"),
        OK + struct.pack(">BI", 1, protocol.REACH_FRAME_MAX + 1),
    ],
)
def test_what_can_t_be_read_ends_it(rig, bad):
    r = rig()
    r.request()
    r.sock.sendall(bad)
    assert str(r.wait()) == reachexec.GARBLED


def test_the_socket_is_read_while_nobody_reads_the_output(rig):
    """A pager's user is reading the first page. The service drops a program
    that takes nothing for ten seconds after the command ended, so everything
    up to the exit record is taken meanwhile."""
    r = rig()
    r.request()
    body = os.urandom(65536)
    r.sock.sendall(OK)
    for _ in range(16):
        r.sock.sendall(record(1, body))  # a MiB: many times what the pipe holds
    r.sock.sendall(record(4, b"\x03"))
    assert r.file.read() == b"", "it took the exit record and closed"
    assert r.thread.is_alive(), "and stays until the output is written"
    assert r.all_of(r.stdout) == body * 16
    assert r.wait() == 3


def test_past_its_fill_the_socket_is_read_slowly_and_never_not(rig, monkeypatch):
    monkeypatch.setattr(reachexec, "HOLD_MAX", 128 * 1024)
    monkeypatch.setattr(reachexec, "TRICKLE_S", 0.05)
    r = rig()
    r.request()
    body = os.urandom(65536)
    r.sock.sendall(OK)
    started = time.monotonic()
    for _ in range(24):
        r.sock.sendall(record(1, body))
    r.sock.sendall(record(4, b"\0"))
    assert r.file.read() == b""  # to the end, with nobody reading the output
    # The socket's own buffer and the fill hold some; the rest came at a
    # read per TRICKLE_S.
    assert time.monotonic() - started > 0.3
    assert r.all_of(r.stdout) == body * 24
    assert r.wait() == 0


def test_an_output_nobody_reads_any_more_ends_it(rig):
    r = rig()
    r.request()
    r.close(r.stdout)
    r.sock.sendall(OK + record(1, b"y\n"))
    assert isinstance(r.wait(), BrokenPipeError)
    assert r.file.read() == b"", "the connection was closed: the command ends"


def test_an_error_output_nobody_reads_does_not(rig):
    r = rig()
    r.request()
    r.close(r.stderr)
    r.sock.sendall(OK + record(2, b"noise") + record(1, b"out") + record(4, b"\0"))
    assert r.wait() == 0
    assert r.all_of(r.stdout) == b"out"


def test_a_stream_that_would_block_is_waited_for(rig):
    """An earlier program left the terminal non-blocking: "nothing now" is
    neither a failed write nor the end of the input. And the flag is the open
    file's, the shell's too, so it stays as it was."""
    r = rig()
    stdin, stdout = r._theirs[0], r._theirs[1]
    for fd in (stdin, stdout):
        os.set_blocking(fd, False)
    r.request()
    body = os.urandom(65536)
    r.sock.sendall(OK)
    r.exchange._take_stdin()  # as when somebody else took what select saw
    for _ in range(4):
        r.sock.sendall(record(1, body))  # the pipe holds one of them
    r.sock.settimeout(0.3)
    with pytest.raises(TimeoutError):
        r.sock.recv(1)  # no record 3: its end has not come
    r.sock.settimeout(10)
    os.write(r.stdin, b"typed")
    assert r.record() == (0, b"typed")
    r.close(r.stdin)
    assert r.record() == (3, b"")
    r.sock.sendall(record(4, b"\x05"))
    assert r.thread.is_alive()
    assert [os.get_blocking(fd) for fd in (stdin, stdout)] == [False, False]
    assert r.all_of(r.stdout) == body * 4
    assert r.wait() == 5


# ---- the program ------------------------------------------------------------------------------


class Service:
    """The socket the program asks on, each connection handed to *answer*."""

    def __init__(self, path, answer):
        self.path = str(path)
        self.requests = []
        self._answer = answer
        self._sock = socket.socket(socket.AF_UNIX)
        self._sock.bind(self.path)
        self._sock.listen()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            with conn, conn.makefile("rb") as file:
                self.requests.append(json.loads(file.readline()))
                self._answer(conn, file)

    def close(self):
        self._sock.shutdown(socket.SHUT_RDWR)
        self._sock.close()


@pytest.fixture
def service(tmp_path):
    made = []

    def make(answer):
        if isinstance(answer, bytes):
            said = answer
            answer = lambda conn, _file: conn.sendall(said)  # noqa: E731
        made.append(Service(tmp_path / "reach.sock", answer))
        return made[-1]

    yield make
    for one in made:
        one.close()


def client(*args, path=None, **kwargs):
    env = {k: v for k, v in os.environ.items() if k != reachexec.SOCKET_ENV}
    if path is not None:
        env[reachexec.SOCKET_ENV] = path
    return subprocess.Popen(
        [sys.executable, "-I", PROGRAM, *args],
        env=env,
        stdin=kwargs.pop("stdin", subprocess.DEVNULL),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **kwargs,
    )


def finished(proc):
    out, err = proc.communicate(timeout=20)
    return proc.returncode, out.decode(), err.decode()


NOT_A_SESSION = "collins-client: not in a Collins session\n"


def test_no_command_is_the_usage(service):
    served = service(OK)
    for args in ([], ["--"], ["--ssh", "host"], ["--version"]):
        status, out, err = finished(client(*args, path=served.path))
        assert (status, out) == (255, "")
        assert err == reachexec.USAGE + "\n" and err.count("\n") == 1
    assert served.requests == []


def test_a_socket_that_cannot_be_reached_is_the_services(tmp_path):
    """A kept shell while the service is stopped or restarting is in a
    session still; a shell that names no socket is in none."""
    said = "collins-client: the Collins service can't be reached (it is stopped or restarting)\n"
    assert finished(client("true", path=str(tmp_path / "gone.sock"))) == (255, "", said)
    left = socket.socket(socket.AF_UNIX)
    left.bind(str(tmp_path / "left.sock"))
    left.close()  # the file stays, and nobody listens on it
    assert finished(client("true", path=str(tmp_path / "left.sock"))) == (255, "", said)
    for unnamed in (None, ""):
        assert finished(client("true", path=unnamed)) == (255, "", NOT_A_SESSION)


def refusal(reason):
    return json.dumps({"ok": False, "reason": reason}).encode() + b"\n"


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        (
            "disabled",
            "the Collins window has not allowed commands on its machine "
            "(tick Commands on the session's Client access chip)",
        ),
        ("session", "not in a Collins session"),
        ("error", ERROR),
        ("limit", LIMIT),
        ("timeout", "the Collins window did not answer in time (try again)"),
    ],
)
def test_every_refusal_has_its_sentence(service, reason, said):
    path = service(refusal(reason)).path
    assert finished(client("true", path=path)) == (255, "", f"collins-client: {said}\n")


def test_the_sentences_are_held_to_the_services_reasons():
    """A reason added on the service has a sentence here, or a place in
    *others* with why it needs none."""
    # A TCP connection's: no command is refused with one by this service,
    # and one a client answers all the same is named.
    others = {"policy", "refused", "unreachable"}
    servers = {reachserver.REFUSED_ERROR, reachserver.REFUSED_SESSION, reachserver.REFUSED_LIMIT}
    assert set(reachexec._REFUSALS) == (reach.REFUSALS | servers) - others


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        ("policy", "the command was refused (policy)"),
        ("spawn", "the command was refused (spawn)"),
        ("a_reason-of-32-characters-0123456", None),  # 33
        ("a_reason-of-32-characters-012345", "the command was refused (a_reason-of-32-characters-012345)"),
        ("two words", None),
        ("\x1b[31m", None),
        ("line\n", None),
        ("", None),
    ],
)
def test_a_reason_with_no_sentence_is_named_and_never_bare(service, reason, said):
    path = service(refusal(reason)).path
    assert finished(client("true", path=path)) == (255, "", f"collins-client: {said or reachexec.GARBLED}\n")


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (b"", "collins-client: the Collins service closed the connection\n"),
        (OK, "collins-client: the Collins window ended the command\n"),
    ],
)
def test_what_goes_wrong_is_said_and_is_255(service, answer, said):
    assert finished(client("true", path=service(answer).path)) == (255, "", said)


def test_the_program_stands_in_for_the_command(service):
    def answer(conn, file):
        conn.sendall(OK)
        got = b""
        while (head := struct.unpack(">BI", file.read(5)))[0] == 0:
            got += file.read(head[1])
        conn.sendall(record(1, got.upper()) + record(2, b"noted") + record(4, b"\x04"))

    served = service(answer)
    proc = client("--ssh", "-l", "me", "host", "cat", "-", path=served.path, stdin=subprocess.PIPE)
    out, err = proc.communicate(b"hello", timeout=20)
    assert (proc.returncode, out, err) == (4, b"HELLO", b"noted")
    assert served.requests == [{"v": 1, "op": "exec", "argv": ["sh", "-c", "cat -"]}]


def test_an_argument_that_is_no_text_is_the_services_to_refuse(service):
    served = service(b'{"ok":false,"reason":"error"}\n')
    assert finished(client(b"\xff\xfe", path=served.path))[::2] == (255, f"collins-client: {ERROR}\n")


def test_a_standard_stream_that_is_closed_is_not_the_socket(service):
    served = service(OK + record(1, b"out") + record(2, b"err") + record(4, b"\x05"))
    proc = client("true", path=served.path, preexec_fn=lambda: (os.close(0), os.close(1)))
    assert finished(proc) == (5, "", "err")


@pytest.mark.parametrize(("number", "status"), [(signal.SIGINT, 130), (signal.SIGTERM, 143)])
def test_a_signal_closes_the_connection(service, number, status):
    asked, closed = threading.Event(), threading.Event()

    def answer(conn, file):
        conn.sendall(OK + record(1, b"working\n"))
        assert file.read(5) == record(3)  # stdin is /dev/null
        asked.set()
        assert file.read() == b""  # until it goes
        closed.set()

    proc = client("sleep", "60", path=service(answer).path)
    assert asked.wait(20)
    assert proc.stdout.readline() == b"working\n"
    proc.send_signal(number)
    assert finished(proc) == (status, "", "")
    assert closed.wait(20)


def test_a_reader_that_leaves_ends_it_as_it_does_any_program(service):
    gone = threading.Event()

    def answer(conn, _file):
        conn.sendall(OK)
        try:
            while True:
                conn.sendall(record(1, b"y\n" * 1000))
        except OSError:
            gone.set()

    proc = client("yes", path=service(answer).path)
    assert proc.stdout.readline() == b"y\n"
    proc.stdout.close()
    assert proc.wait(20) == 141
    assert proc.stderr.read() == b""
    proc.stderr.close()
    assert gone.wait(20)
