# SPDX-License-Identifier: MIT
# Copyright (c) 2026 episode6, Inc.
#
# Part of the conformance kit for the Collins service API (conformance/),
# licensed MIT like the specification it tests (see conformance/LICENSE),
# unlike the rest of Collins. Standard library only.
"""Driving the fake's probe from the kit's side of the pty.

The probe runs inside the pty (`fake_claude.py --probe`, or the fake's
``probe`` prompt) with the terminal in raw mode. The kit types it commands
as input frames, one per line, and reads its reports off the pty's output
stream: each is an ``OSC 777 ; <text> ST`` string, which the server
forwards untouched and no terminal draws. ``Q <seq> <hex>`` writes bytes
to the terminal and reports the answer that came back within half a
second as hex, so the kit sees the server's reply as the child saw it;
``B <hex>`` / ``P <seq>`` paint a stream in pieces (a typed line stays
short); ``E <seq>`` reports the environment; ``Z <seq>`` the pty's size. ``S <seq>
<hex>`` starts a program in the pty's process tree, its three streams kept
off the terminal and reported (`Program`), and ``L <seq> <hex>`` looks one
up on the pty's ``PATH``; ``N <seq> <hex>`` opens a TCP connection from
there (`Connection`).

A report is output like any other, and output is not all delivered: a client
too far behind is cut off and redrawn (index.md, Flow control), and what was
held for it then, reports included, is in no redraw. So a program that prints
megabytes is asked for a ``digest`` of them.
"""

from __future__ import annotations

import errno
import hashlib
import json
import re
import time

from . import client as apiclient
from .reporter import CheckFailed

REPORT = re.compile(rb"\x1b\]777;([^\x1b\x07]*)(?:\x1b\\|\x07)")
LINE_HEX = 1024  # hex characters per typed line
REPLY_TIMEOUT_S = 8.0


def parse_reports(output: bytes) -> list[str]:
    """Every probe report in *output*, in order."""
    return [match.group(1).decode("utf-8", "replace") for match in REPORT.finditer(output)]


def parse_hex_report(text: str) -> tuple[str, bytes]:
    """A ``R <seq> <hex>`` report as (seq, bytes); an empty hex is no bytes."""
    parts = text.split(" ", 2)
    if len(parts) < 2 or parts[0] != "R":
        raise ValueError(f"not a reply report: {text!r}")
    seq = parts[1]
    hex_text = parts[2] if len(parts) > 2 else ""
    try:
        return seq, bytes.fromhex(hex_text)
    except ValueError as error:
        raise ValueError(f"bad hex in report {text!r}") from error


def pattern(count: int) -> bytes:
    """The bytes a program is fed with ``feed``: *count* of a pattern whose
    period is no power of two, so that a piece lost or doubled shows."""
    period = bytes(range(251))
    return (period * (count // len(period) + 1))[:count]


class Probe:
    """*typist*, when given, types in *client*'s place: a client that is not
    attached takes no role by typing (terminal.md, The active client)."""

    def __init__(self, client: apiclient.Client, pty: int, typist: apiclient.Client | None = None) -> None:
        self.client = client
        self.typist = typist or client
        self.pty = pty
        self.seq = 0
        self.scanned = 0  # how far into the output the reports were read
        self.reports: list[str] = []

    def _type(self, line: str) -> None:
        self.typist.send_input(self.pty, (line + "\n").encode("ascii"))

    def _scan(self) -> None:
        data = bytes(self.client.output.get(self.pty, b""))
        new = data[self.scanned :]
        # A report cut by a frame boundary: leave the unfinished tail unscanned.
        last_start = new.rfind(b"\x1b]777;")
        end = len(new)
        if last_start >= 0 and REPORT.match(new, last_start) is None:
            end = last_start
        self.reports.extend(parse_reports(new[:end]))
        self.scanned += end

    def wait_report(self, prefix: str, timeout: float = REPLY_TIMEOUT_S) -> str:
        """The first unread report starting with *prefix*."""
        deadline = time.monotonic() + timeout
        consumed = 0
        while True:
            self._scan()
            for index, report in enumerate(self.reports):
                if report.startswith(prefix):
                    del self.reports[index]
                    return report
            consumed = len(self.reports)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CheckFailed(
                    f"no probe report {prefix!r} within {timeout:.0f} s "
                    f"(reports: {self.reports[-3:]}, {consumed} unread)"
                )
            self.client.pump(min(remaining, 0.2))

    def ready(self, timeout: float = 15.0) -> None:
        self.wait_report("READY", timeout)

    def query(self, data: bytes, timeout: float = REPLY_TIMEOUT_S) -> bytes:
        """Write *data* to the terminal; what came back within half a second."""
        self.seq += 1
        seq = str(self.seq)
        self._type(f"Q {seq} {data.hex()}")
        _, answer = parse_hex_report(self.wait_report(f"R {seq} ", timeout))
        return answer

    def query_split(self, first: bytes, second: bytes, timeout: float = REPLY_TIMEOUT_S) -> bytes:
        """Write *first*, then *second* a tenth of a second later, with nothing
        of the probe's in between; what came back within half a second."""
        self.seq += 1
        seq = str(self.seq)
        self._type(f"W {seq} {first.hex()} {second.hex()}")
        _, answer = parse_hex_report(self.wait_report(f"R {seq} ", timeout))
        return answer

    def paint(self, data: bytes, timeout: float = REPLY_TIMEOUT_S) -> None:
        """Write *data* to the terminal in pieces and wait for the probe to
        have done so (and swallowed any answers the bytes drew)."""
        hex_text = data.hex()
        for start in range(0, len(hex_text), LINE_HEX):
            self._type(f"B {hex_text[start : start + LINE_HEX]}")
        self.seq += 1
        seq = str(self.seq)
        self._type(f"P {seq}")
        self.wait_report(f"D {seq}", timeout)

    def environment(self) -> dict[str, str]:
        self.seq += 1
        seq = str(self.seq)
        self._type(f"E {seq}")
        _, data = parse_hex_report(self.wait_report(f"R {seq} "))
        out = {}
        for part in data.decode("utf-8", "replace").split(";"):
            name, _, value = part.partition("=")
            out[name] = value
        return out

    def size(self) -> tuple[int, int]:
        self.seq += 1
        seq = str(self.seq)
        self._type(f"Z {seq}")
        _, data = parse_hex_report(self.wait_report(f"R {seq} "))
        cols, _, rows = data.decode().partition("x")
        return int(cols), int(rows)

    def which(self, name: str) -> str:
        """Where *name* is on the pty's ``PATH``, or ""."""
        self.seq += 1
        seq = str(self.seq)
        self._type(f"L {seq} {name.encode().hex()}")
        _, data = parse_hex_report(self.wait_report(f"R {seq} "))
        return data.decode("utf-8", "replace")

    def start(self, argv: list[str], **options) -> Program:
        """Run *argv* in the pty's process tree. Options: ``fill`` ([count,
        length], that many arguments of that many characters more), ``feed``
        (bytes of `pattern` to its standard input, then its end), ``digest``
        (its output reported as a count and a hash at its end: True, or
        ``"out"`` or ``"err"`` for the one), ``hold`` (its
        output left unread until `Program.release`) and ``detached`` (a
        session of its own, so the pty's hangup does not reach it)."""
        self.seq += 1
        program = Program(self, str(self.seq))
        spec = json.dumps({"argv": argv, **options}).encode()
        self._type(f"S {program.seq} {spec.hex()}")
        return program

    def connect(self, host: str, port: int) -> Connection:
        """Open a TCP connection to *host* in the pty's process tree."""
        self.seq += 1
        connection = Connection(self, str(self.seq))
        self._type(f"N {connection.seq} {json.dumps({'host': host, 'port': port}).encode().hex()}")
        return connection

    def take(self, prefix: str) -> list[str]:
        """Every unread report starting with *prefix*, in order."""
        self._scan()
        found = [report for report in self.reports if report.startswith(prefix)]
        self.reports = [report for report in self.reports if not report.startswith(prefix)]
        return found

    def leave(self) -> None:
        self._type("X")


class Program:
    """A program the probe started: its output as it comes, and its status."""

    def __init__(self, probe: Probe, seq: str) -> None:
        self.probe = probe
        self.seq = seq
        self.stdout = bytearray()
        self.stderr = bytearray()
        self.digests: dict[str, tuple[int, str]] = {}
        self.status: int | None = None  # as a shell says it: 128 plus the signal for a killed one
        self.no_start = ""  # why the system would not start it (`E2BIG`), which is no server's answer
        self.arg_max = 0  # then, that machine's bound on a program's arguments

    def _read(self) -> None:
        for report in self.probe.take(f"p {self.seq} "):
            what, _, rest = report.split(" ", 2)[2].partition(" ")
            self._take(what, rest)

    def _take(self, what: str, rest: str) -> None:
        if what in ("out", "err"):
            (self.stdout if what == "out" else self.stderr).extend(bytes.fromhex(rest))
        elif what in ("sum-out", "sum-err"):
            count, _, digest = rest.partition(" ")
            self.digests[what[4:]] = (int(count), digest)
        elif what == "no-start":
            self.no_start, _, limit = rest.partition(" ")
            self.arg_max = int(limit)
        elif what == "end":
            self.status = int(rest)

    def type(self, data: bytes) -> None:
        """Bytes to its standard input."""
        self.probe._type(f"I {self.seq} {data.hex()}")

    def end_input(self) -> None:
        self.probe._type(f"C {self.seq}")

    def release(self) -> None:
        """Read the output a ``hold`` left waiting."""
        self.probe._type(f"U {self.seq}")

    def kill(self) -> None:
        self.probe._type(f"K {self.seq}")

    def running(self) -> bool:
        self._read()
        return self.status is None

    def wait(self, timeout: float = 15.0) -> int:
        """Its exit status, once it is over and all its output is in."""
        if not self.probe.client.wait_until(lambda: not self.running(), timeout):
            raise CheckFailed(
                f"the program still runs after {timeout:.0f} s (stderr: {bytes(self.stderr)!r})"
            )
        assert self.status is not None
        return self.status

    def wait_stdout(self, data: bytes, timeout: float = 10.0) -> bool:
        def there() -> bool:
            self._read()
            return len(self.stdout) >= len(data)

        return self.probe.client.wait_until(there, timeout) and bytes(self.stdout) == data

    def check_digest(self, which: str, data: bytes) -> None:
        count, digest = self.digests.get(which, (0, ""))
        if count != len(data) or digest != hashlib.sha256(data).hexdigest():
            raise CheckFailed(
                f"the program's std{which} held {count} bytes, not the {len(data)} sent, in order"
            )


class Connection(Program):
    """A TCP connection the probe opened. What came on it is ``stdout``;
    ``end_input`` ends the program's own direction and ``kill`` drops it whole.
    ``status`` is 0 once both directions have ended, else the errno of what
    broke it, or of what kept it from opening."""

    def __init__(self, probe: Probe, seq: str) -> None:
        super().__init__(probe, seq)
        self.up = False
        self.eof = False  # the far end's direction is over

    def _take(self, what: str, rest: str) -> None:
        self.up = self.up or what == "up"
        self.eof = self.eof or what == "eof"
        super()._take(what, rest)

    def wait_eof(self, timeout: float = 10.0) -> bool:
        return self.probe.client.wait_until(lambda: not self.running() or self.eof, timeout) and self.eof

    def broken(self) -> bool:
        """Whether it ended in a reset, which no program takes for the end of
        what it was reading."""
        return self.status in (errno.ECONNRESET, errno.EPIPE)

    def ended(self) -> str:
        """How it ended, for a person to read."""
        if self.running():
            return "still open"
        return errno.errorcode.get(self.status, str(self.status)) if self.status else "a clean end"
