# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`collins-client`: run a command on the machine of the person looking at
this session.

    collins-client [--] COMMAND [ARG...]
    collins-client --ssh [ssh options] HOST COMMAND...

The second form is for a program that takes a remote shell to run
(`rsync -e 'collins-client --ssh' ./out/ client:Downloads/out/`): ssh's own
options and the host are read and dropped, and the rest is joined with
spaces for the client's `sh -c`, as ssh does it.

It asks on the service's socket for a program's reach
(`service/reachserver.py`, named by `COLLINS_REACH_SOCKET` in every shell
the service starts), which has the serving window run the command, and
then stands in for it: standard input goes out, standard output and
standard error come back, and it exits with the command's status. What
cannot be done is said on standard error with exit status 255, ssh's word
for a transport that failed.

The process that connects is the one that waits: the service holds the
connection to it by a pidfd, so there is no forking here.

Standard library only, and nothing imported from the collins package: a
session's shell runs it by its path (`mcptools.reach_script`), where a
checkout's package is on no path and an installed one is another version.
So the socket's numbers are written out here and held to the service's by
tests/test_reachexec.py.
"""

from __future__ import annotations

import errno
import json
import os
import re
import select
import signal
import socket
import struct
import sys
import threading
import time
from collections import deque

SOCKET_ENV = "COLLINS_REACH_SOCKET"

VERSION = 1
# A record is its type, its payload's length and the payload.
HEADER = struct.Struct(">BI")
FRAME_MAX = 64 * 1024
STDIN, STDOUT, STDERR, STDIN_END, EXIT = range(5)
# The answer to the first line is a short JSON object.
_ANSWER_MAX = 64 * 1024

FAILED = 255

# How much output waits here for a standard output that takes none (a pager,
# a stopped terminal) before the socket is read slowly instead of at once.
# Slowly and never not at all: once a command has ended, the service gives
# up on a program that takes nothing for ten seconds, and the end of the
# output with it. One read in TRICKLE_S keeps it waiting; what is held then
# grows by at most FRAME_MAX in that time.
HOLD_MAX = 4 * 1024 * 1024
TRICKLE_S = 2.0

USAGE = "usage: collins-client [--] COMMAND [ARG...] | collins-client --ssh [ssh options] HOST COMMAND..."
NOT_A_SESSION = "not in a Collins session"
UNREACHABLE = "the Collins service can't be reached (it is stopped or restarting)"
DISABLED = (
    "the Collins window has not allowed commands on its machine "
    "(tick Commands on the session's Client access chip)"
)
HUNG_UP = "the Collins service closed the connection"
CUT_OFF = "the Collins window ended the command"
GARBLED = "the Collins service sent something this program can't read"
# What the service or the window can refuse a command with. "error" is their
# catch-all, so its words claim neither cause.
_REFUSALS = {
    "session": NOT_A_SESSION,
    "disabled": DISABLED,
    "error": (
        "the command could not be started on the user's machine "
        "(the program may not be installed there, or its arguments are too long)"
    ),
    "limit": "too many commands are running already (wait for one to end)",
    "timeout": "the Collins window did not answer in time (try again)",
}
# Any other reason (a later service's) is named, when it looks like one.
_REASON = re.compile(r"[a-z0-9_-]{1,32}")

# ssh's options that take a value, as the rest of their word or as the next.
_SSH_VALUED = frozenset("BbcDEeFIiJLlmOoPpQRSWw")


class Failed(Exception):
    """The command can't be run, or can't be followed to its end; the text
    is for the person."""


# ---- the command line ----------------------------------------------------------


def parse_args(args: list[str]) -> list[str] | None:
    """The argv to ask for, or None when *args* names no command."""
    if args[:1] == ["--ssh"]:
        return _parse_ssh(args[1:])
    if args[:1] == ["--"]:
        args = args[1:]
    elif args and args[0].startswith("-"):
        return None  # an option, and there are no others
    return list(args) or None


def _parse_ssh(args: list[str]) -> list[str] | None:
    """`[options] HOST COMMAND...` as ssh reads it: a word may hold several
    flags, and an option's value is what is left of its word, else the next
    word."""
    at = 0
    while at < len(args) and args[at].startswith("-") and args[at] != "-":
        word = args[at]
        at += 1
        if word == "--":
            break
        for place, letter in enumerate(word[1:], start=2):
            if letter in _SSH_VALUED:
                if place == len(word):
                    at += 1
                break
    command = args[at + 1 :]  # args[at] is the host
    return ["sh", "-c", " ".join(command)] if command else None


# ---- the connection --------------------------------------------------------------


class _Writer(threading.Thread):
    """Writes the command's output, in the order it came, on a thread of its
    own: a write to a pipe or a terminal nobody reads blocks, and the socket
    is to be read meanwhile."""

    def __init__(self, stdout: int, stderr: int, wake: int) -> None:
        super().__init__(name="output", daemon=True)
        self._fds = {STDOUT: stdout, STDERR: stderr}
        self._wake = wake  # written to when `held` falls under HOLD_MAX, and on a failure
        self._queue: deque[tuple[int, bytes]] = deque()
        self._changed = threading.Condition()
        self._over = False
        self.held = 0
        self.failed: OSError | None = None  # what became of standard output

    def put(self, kind: int, data: bytes) -> None:
        with self._changed:
            self._queue.append((kind, data))
            self.held += len(data)
            self._changed.notify()

    def finish(self) -> None:
        """Return once everything has been written, however long that takes."""
        with self._changed:
            self._over = True
            self._changed.notify()
        self.join()

    def run(self) -> None:
        while True:
            with self._changed:
                while not self._queue and not self._over:
                    self._changed.wait()
                if not self._queue:
                    return
                kind, data = self._queue.popleft()
            try:
                _write_all(self._fds[kind], data)
            except OSError as err:
                if kind == STDOUT:
                    self.failed = err
                    self._nudge()
                    return
                # A standard error nobody reads is no reason to stop.
            with self._changed:
                full = self.held >= HOLD_MAX
                self.held -= len(data)
                drained = full and self.held < HOLD_MAX
            if drained:
                self._nudge()

    def _nudge(self) -> None:
        try:
            os.write(self._wake, b"\0")
        except OSError:
            pass  # full, so it is going to be read; or closed, and nobody waits


def _write_all(fd: int, data: bytes) -> None:
    """All of *data*, waiting for a reader however the stream is set: an
    earlier program may have left it non-blocking. That is never changed
    here, being the open file's and so the shell's too."""
    view = memoryview(data)
    while view:
        try:
            view = view[os.write(fd, view) :]
        except BlockingIOError:
            select.select([], [fd], [])


def _refusal(line: bytes) -> str | None:
    """What the answer line refuses the command with, as a sentence; "" when
    the command was taken, None for a line that is no answer."""
    try:
        answer = json.loads(line)
    except ValueError:
        return None
    if not isinstance(answer, dict):
        return None
    if answer.get("ok") is True:
        return ""
    reason = answer.get("reason")
    if not isinstance(reason, str):
        return None
    if reason in _REFUSALS:
        return _REFUSALS[reason]
    return f"the command was refused ({reason})" if _REASON.fullmatch(reason) else None


class Exchange:
    """One command over one connection. `run` asks for it, relays the three
    streams and returns the command's exit status; it raises `Failed` for
    everything else, and `BrokenPipeError` when nobody reads the output any
    more. What came before a failure is written by then."""

    def __init__(self, sock: socket.socket, stdin: int = 0, stdout: int = 1, stderr: int = 2) -> None:
        self._sock = sock
        self._sock.setblocking(False)
        self._stdin = stdin
        self._out = bytearray()  # to the service
        self._in = bytearray()  # from it, not taken apart yet
        self._answered = False
        self._reads_stdin = False  # from the answer to the end of it
        self._sends = True
        self._status: int | None = None
        self._woken, wake = os.pipe()
        os.set_blocking(self._woken, False)
        os.set_blocking(wake, False)
        self._writer = _Writer(stdout, stderr, wake)

    def run(self, argv: list[str]) -> int:
        request = {"v": VERSION, "op": "exec", "argv": argv}
        self._out += json.dumps(request, separators=(",", ":")).encode("ascii") + b"\n"
        self._writer.start()
        try:
            return self._relay()
        finally:
            self._sock.close()
            self._writer.finish()
            self._check_output()

    def _relay(self) -> int:
        """Until the exit record is in, or nothing more can come."""
        slow_until = 0.0
        while self._status is None:
            self._check_output()
            wait = None
            read = [self._woken]
            if self._writer.held < HOLD_MAX:
                slow_until = 0.0
                read.append(self._sock)
            else:
                now = time.monotonic()
                slow_until = slow_until or now + TRICKLE_S
                wait = max(0.0, slow_until - now)
                if not wait:
                    slow_until = 0.0
                    read.append(self._sock)
            if self._reads_stdin and self._sends and not self._out:
                read.append(self._stdin)
            write = [self._sock] if self._out and self._sends else []
            readable, writable, _ = select.select(read, write, [], wait)
            if self._woken in readable:
                os.read(self._woken, 4096)
            if self._sock in writable:
                self._send()
            if self._stdin in readable:
                self._take_stdin()
            if self._sock in readable:
                self._receive()
        return self._status

    def _check_output(self) -> None:
        err = self._writer.failed
        if err is None:
            return
        if err.errno == errno.EPIPE:
            raise BrokenPipeError
        raise Failed(f"can't write the command's output: {os.strerror(err.errno or 0)}")

    def _send(self) -> None:
        try:
            sent = self._sock.send(self._out, socket.MSG_NOSIGNAL)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            # Closed at the other end, which may have said why first: what
            # it said is still to be read.
            self._sends = False
            self._out.clear()
            return
        del self._out[:sent]

    def _take_stdin(self) -> None:
        try:
            data = os.read(self._stdin, FRAME_MAX)
        except (BlockingIOError, InterruptedError):
            return  # left non-blocking, and somebody else took what was there
        except OSError:
            data = b""  # a terminal that is gone, or none to begin with
        if data:
            self._out += HEADER.pack(STDIN, len(data)) + data
        else:
            self._reads_stdin = False
            self._out += HEADER.pack(STDIN_END, 0)

    def _receive(self) -> None:
        try:
            data = self._sock.recv(FRAME_MAX)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if not data:
            raise Failed(CUT_OFF if self._answered else HUNG_UP)
        self._in += data
        if not self._answered and not self._take_answer():
            return
        while self._status is None and self._take_record():
            pass

    def _take_answer(self) -> bool:
        end = self._in.find(b"\n")
        if end < 0:
            if len(self._in) > _ANSWER_MAX:
                raise Failed(GARBLED)
            return False
        refused = _refusal(bytes(self._in[:end]))
        if refused is None:
            raise Failed(GARBLED)
        if refused:
            raise Failed(refused)
        del self._in[: end + 1]
        self._answered = self._reads_stdin = True
        return True

    def _take_record(self) -> bool:
        if len(self._in) < HEADER.size:
            return False
        kind, length = HEADER.unpack_from(self._in)
        if kind not in (STDOUT, STDERR, EXIT) or length > FRAME_MAX or (kind == EXIT and length != 1):
            raise Failed(GARBLED)
        end = HEADER.size + length
        if len(self._in) < end:
            return False
        payload = bytes(self._in[HEADER.size : end])
        del self._in[:end]
        if kind == EXIT:
            self._status = payload[0]
        elif payload:
            self._writer.put(kind, payload)
        return True


def connect() -> socket.socket:
    path = os.environ.get(SOCKET_ENV)
    if not path:
        raise Failed(NOT_A_SESSION)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(path)
    except OSError:
        sock.close()
        raise Failed(UNREACHABLE) from None
    return sock


# ---- the program -------------------------------------------------------------------


def _interrupted(number: int, _frame) -> None:
    """Exit at once. The connection closes with the process, and the service
    has the command ended for it."""
    os._exit(128 + number)


def _fill_standard_streams() -> None:
    """Give a standard stream this program was started without one to
    nowhere, before the socket takes its number."""
    for fd in range(3):
        try:
            os.fstat(fd)
        except OSError:
            os.open(os.devnull, os.O_RDWR)  # the lowest free number: this one


def _say(text: str) -> None:
    try:
        _write_all(2, f"{text}\n".encode("utf-8", "replace"))
    except OSError:
        pass


def main() -> int:
    if signal.getsignal(signal.SIGINT) is not signal.SIG_IGN:  # a shell's background job ignores it
        signal.signal(signal.SIGINT, _interrupted)
    signal.signal(signal.SIGTERM, _interrupted)
    _fill_standard_streams()
    argv = parse_args(sys.argv[1:])
    if argv is None:
        _say(USAGE)
        return FAILED
    try:
        return Exchange(connect()).run(argv)
    except BrokenPipeError:
        # Nobody reads the output (`collins-client … | head`): over, as a
        # program that writes to such a pipe is.
        return 128 + signal.SIGPIPE
    except Failed as err:
        _say(f"collins-client: {err}")
        return FAILED


if __name__ == "__main__":
    sys.exit(main())
