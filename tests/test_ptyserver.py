# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""`collins.service.ptyserver` against real ptys (split-service spec
PR-1.5). GTK-free: the server needs GLib only, and the tests drive the
default main context by hand (`pump`), so the whole suite runs without a
display. The children are `cat` in raw mode, `printf` and `sh -c`."""

from __future__ import annotations

import ctypes
import fcntl
import json
import os
import shlex
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
import tty

import pytest
from gi.repository import GLib
from openfds import open_fds, opened_since

from collins import proctree
from collins.api.protocol import FLAG_REDRAW, FLAG_REDRAW_END, QUEUE_BYTES
from collins.service import keeper, ptyserver, termscreen, termstream

CAT = ["cat"]


def pump(condition, timeout: float = 5.0, what: str = "condition"):
    """Iterate the default main context until `condition()` holds."""
    context = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        if not context.iteration(False):
            time.sleep(0.002)


def settle(seconds: float = 0.05):
    """Run the loop for a short while (for things that must NOT happen)."""
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not context.iteration(False):
            time.sleep(0.002)


class Sink:
    def __init__(self, device: str = ""):
        self.frames: list[tuple[bytes, int]] = []
        self.events: list[dict] = []
        self.drops = 0
        self.device = device

    def send_output(self, data: bytes, flags: int) -> None:
        self.frames.append((data, flags))

    def send_event(self, event: dict) -> None:
        self.events.append(event)

    def drop_queued(self) -> None:
        self.drops += 1

    def live(self) -> bytes:
        return b"".join(data for data, flags in self.frames if not flags & FLAG_REDRAW)

    def redraws(self) -> list[bytes]:
        """Each complete redraw, REDRAW through REDRAW_END, as one bytes."""
        out, current = [], []
        for data, flags in self.frames:
            if flags & FLAG_REDRAW:
                current.append(data)
                if flags & FLAG_REDRAW_END:
                    out.append(b"".join(current))
                    current = []
        return out

    def exited(self):
        return [e for e in self.events if e.get("t") == "pty-exited"]


class Recorder:
    def __init__(self):
        self.rows: dict[int, dict | None] = {}
        self.calls: list[tuple[int, dict | None]] = []

    def __call__(self, pty_id: int, row: dict | None) -> None:
        self.calls.append((pty_id, row))
        self.rows[pty_id] = row


@pytest.fixture
def server(tmp_path):
    recorder = Recorder()
    events: list = []
    srv = ptyserver.PtyServer(
        state_dir=tmp_path / "pty", record=recorder, on_event=lambda i, e: events.append((i, e))
    )
    srv.recorder = recorder  # type: ignore[attr-defined]
    srv.events = events  # type: ignore[attr-defined]
    yield srv
    srv.shutdown()
    pump(lambda: not srv.ptys, timeout=5, what="every pty to end")


def winsize(fd: int) -> tuple[int, int]:
    rows, cols, _, _ = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
    return cols, rows


def raw(server, pty: int) -> int:
    """Put the pty in raw mode from the master side (the line discipline
    is shared), so cat echoes bytes and not the tty's ``^[`` rendering.
    Race-free: cat never touches termios itself. Now, and not `setraw`'s own
    TCSAFLUSH: that waits for the tty's write lock, which a child that has
    filled the pty holds until somebody reads, and the reader is this thread."""
    tty.setraw(server.get(pty).master, termios.TCSANOW)
    return pty


def spawn_cat(server, cols=120, rows=40, **kw) -> int:
    return raw(server, server.spawn("shell", CAT, os.getcwd(), cols=cols, rows=rows, **kw))


def spawn_sh(server, script: str, **kw) -> int:
    return raw(server, server.spawn("shell", ["sh", "-c", script], os.getcwd(), **kw))


def wait_live(sink: Sink, needle: bytes, timeout=5.0):
    pump(lambda: needle in sink.live(), timeout, f"{needle[:20]!r} on the sink")


# -- spawn and the stream


def test_output_reaches_two_attached_sinks(server):
    pty = spawn_cat(server)
    a, b = Sink(), Sink()
    server.attach(pty, a, 120, 40)
    server.attach(pty, b, 120, 40)
    server.write(pty, b"hello", sink=a)
    wait_live(a, b"hello")
    wait_live(b, b"hello")
    assert a.live() == b.live() == b"hello"
    # The model saw it too.
    assert server.get(pty).screen.rows()[0] == "hello"


def test_input_from_two_sinks_reaches_the_child_in_order(server):
    pty = spawn_cat(server)
    a, b = Sink(), Sink()
    server.attach(pty, a, 120, 40)
    server.attach(pty, b, 120, 40)
    server.write(pty, b"1", sink=a)
    server.write(pty, b"2", sink=b)
    server.write(pty, b"3", sink=a)
    server.write(pty, b"4", sink=b)
    wait_live(a, b"1234")
    assert a.live() == b"1234"


def test_the_filter_answers_queries_and_strips_them(server):
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 100, 30)
    # cat echoes the query back out of the pty; the responder answers it
    # into the pty, and cat echoes the answer: the client never sees the
    # query, and sees the answer only because cat repeats it.
    server.write(pty, b"\x1b[6n", sink=sink)
    wait_live(sink, b"\x1b[1;1R")
    assert b"\x1b[6n" not in sink.live()


def test_the_spawn_environment_carries_the_spoofs(server):
    pty = spawn_sh(
        server,
        'printf "%s|%s|%s|%s|%s" "$TERM" "$COLORTERM" "$VTE_VERSION" "$ConEmuANSI" "$TERM_PROGRAM"; exec cat',
        env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/")},
    )
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    wait_live(sink, b"kitty")
    assert sink.live() == b"xterm-256color|truecolor|8400|ON|kitty"


def test_the_child_starts_with_default_signals_and_no_mask(server):
    pty = spawn_sh(server, "grep -E 'SigIgn|SigBlk' /proc/self/status")
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    pump(lambda: sink.exited(), what="exit")
    text = sink.live().decode()
    sigign = [line for line in text.splitlines() if line.startswith("SigIgn")][0].split()[1]
    sigblk = [line for line in text.splitlines() if line.startswith("SigBlk")][0].split()[1]
    assert int(sigign, 16) & (1 << 12) == 0  # SIGPIPE (13) not ignored
    assert int(sigign, 16) & (1 << 24) == 0  # SIGXFSZ (25) not ignored
    assert int(sigblk, 16) == 0


def test_a_bad_argv_or_cwd_is_a_spawn_error_with_no_leak(server):
    spawn_cat(server)
    pump(lambda: True)
    before = open_fds()
    with pytest.raises(ptyserver.SpawnError) as info:
        server.spawn("shell", ["/nonexistent/binary"], os.getcwd())
    assert info.value.errno == 2 and info.value.filename == "/nonexistent/binary"
    with pytest.raises(ptyserver.SpawnError) as info:
        server.spawn("shell", ["cat"], "/nonexistent/dir")
    assert info.value.errno == 2 and info.value.filename == "/nonexistent/dir"
    assert opened_since(before) == {}
    assert len(server.ptys) == 1  # neither made it into the table
    assert server.recorder.calls[-1][1] is not None


def test_the_row_and_the_record(server):
    pty = spawn_cat(
        server, cols=80, rows=24, session="abc", box="box1", plan="/tmp/p.json", options={"model": "x"}
    )
    row = server.get(pty).row()
    assert row["kind"] == "shell"
    assert (row["cols"], row["rows"]) == (80, 24)
    assert row["session"] == "abc" and row["box"] == "box1" and row["plan"] == "/tmp/p.json"
    assert row["options"] == {"model": "x"}
    assert row["pid"] == server.get(pty).pid
    assert server.recorder.rows[pty] == row
    assert server.rows() == {pty: row}


def test_stream_events_reach_the_listener(server):
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    server.write(pty, b"\x1b]9;4;1;50\x07\x07", sink=sink)
    pump(lambda: any(isinstance(e, termstream.Bell) for _, e in server.events), what="the bell")
    kinds = [type(e).__name__ for _, e in server.events]
    assert "Progress" in kinds and "Bell" in kinds
    # Forwarded too (one stream): the client's VTE rings and shows progress.
    assert b"\x1b]9;4;1;50\x07" in sink.live()


# -- attach, the redraw, the active client


def feed_to_fresh(redraw: bytes, cols: int, rows: int) -> termscreen.Screen:
    screen = termscreen.Screen(cols, rows)
    termstream.StreamFilter(screen=screen).feed(redraw)
    return screen


def test_a_fresh_attach_gets_a_redraw_a_fresh_model_reproduces(server):
    pty = spawn_cat(server, cols=40, rows=5)
    first = Sink()
    server.attach(pty, first, 40, 5)
    lines = b"".join(b"\x1b[3%dmline %d \x1b[1mbold\x1b[0m\r\n" % (i % 8, i) for i in range(12))
    server.write(pty, lines + b"\x1b[33mprompt> ", sink=first)
    wait_live(first, b"prompt> ")
    model = server.get(pty).screen
    assert len(model.scrollback) == 8  # 12 rows through a 5-row screen

    late = Sink()
    reply = server.attach(pty, late, 40, 5)
    assert reply == {"cols": 40, "rows": 5, "active": False, "sized_for": "", "modes": []}
    redraws = late.redraws()
    assert len(redraws) == 1
    assert late.frames[-1][1] & FLAG_REDRAW_END
    fresh = feed_to_fresh(redraws[0], 40, 5)
    assert fresh.rows() == model.rows()
    assert fresh.cursor() == model.cursor()
    assert fresh.grid.pen == model.grid.pen
    # The scrollback, with its pens: colour survives the redraw.
    assert list(fresh.scrollback) == list(model.scrollback)
    assert any(pen[1] is not None for runs in fresh.scrollback for _, _, pen in runs)
    # Live output after the redraw reaches the late sink too.
    server.write(pty, b"X", sink=first)
    wait_live(late, b"X")


def test_the_first_sink_is_active_and_sizes_the_pty(server):
    pty = spawn_cat(server)  # 120x40
    a = Sink(device="laptop")
    reply = server.attach(pty, a, 80, 24)
    assert reply == {"cols": 80, "rows": 24, "active": True, "sized_for": "laptop", "modes": []}
    assert winsize(server.get(pty).master) == (80, 24)
    assert server.get(pty).screen.columns() == 80


def test_a_resize_from_a_non_active_sink_waits_until_it_sends_input(server):
    pty = spawn_cat(server)
    a, b = Sink(device="laptop"), Sink(device="desk")
    server.attach(pty, a, 80, 24)
    reply = server.attach(pty, b, 100, 30)
    assert reply == {"cols": 80, "rows": 24, "active": False, "sized_for": "laptop", "modes": []}
    assert winsize(server.get(pty).master) == (80, 24)
    server.resize(pty, 90, 28, sink=b)
    settle()
    assert winsize(server.get(pty).master) == (80, 24)
    # b types: it is the active client now, and its last size applies.
    server.write(pty, b"z", sink=b)
    assert winsize(server.get(pty).master) == (90, 28)
    assert server.get(pty).screen.columns() == 90
    assert server.get(pty).sized_for == "desk"
    # a is no longer active: its resize waits; its focus takes the size back.
    server.resize(pty, 70, 20, sink=a)
    assert winsize(server.get(pty).master) == (90, 28)
    server.focus(pty, a, True)
    assert winsize(server.get(pty).master) == (70, 20)


@pytest.mark.parametrize(
    "frame",
    [
        b"\x1b[O",  # focus out (?1004h): the pinned user looked away
        b"\x1b[I",  # focus in: the client's `focus` event is what takes the role
        b"\x1b[O\x1b[I",  # the pair VTE commits on a button press (F11)
        b"\x1b[<35;5;5M",  # any-motion, no button (?1003h)
        b"\x1b[<64;5;5M",  # a wheel step
        b"\x1b[<0;5;5M\x1b[<0;5;5m",  # a press and its release
        b"\x1b[M #!",  # an X10 report
        b"",
    ],
)
def test_focus_and_mouse_reports_take_no_role(server, frame):
    """The Fable review of PR 627, M1: a frame of nothing but what a VTE
    commits on its own leaves the size where it is; typing takes it."""
    pty = spawn_cat(server)
    a, b = Sink(device="laptop"), Sink(device="desk")
    server.attach(pty, a, 80, 24)
    server.attach(pty, b, 100, 30)
    server.write(pty, frame, sink=b)
    settle()
    assert server.get(pty).active == id(a)
    assert winsize(server.get(pty).master) == (80, 24)
    # A key in the same frame as a report is typing.
    server.write(pty, frame + b"k", sink=b)
    assert server.get(pty).active == id(b)
    assert winsize(server.get(pty).master) == (100, 30)


def test_takes_role_reads_only_whole_frames_of_reports_as_passive():
    from collins.service.ptyserver import takes_role

    for typing in (b"a", b"\r", b"\x1b[A", b"\x1b", b"\x1b[200~paste\x1b[201~", b"\x1b[Ix", b"\x1b[<0;5;5"):
        assert takes_role(typing), typing
    passives = (b"", b"\x1b[I", b"\x1b[O\x1b[I", b"\x1b[<35;120;40M", b"\x1b[<65;1;1m", b"\x1b[M\xff\xff\xff")
    for passive in passives:
        assert not takes_role(passive), passive
    # The URXVT (?1015h) and UTF-8 (?1005h) mouse encodings: passive too
    # (the Fable verification of PR 627, V2).
    for passive in (b"\x1b[35;120;40M", b"\x1b[96;1;1M", b"\x1b[M \xc2\x80!", b"\x1b[M#\xc4\x80\xc3\xbf"):
        assert not takes_role(passive), passive
    for typing in (b"\x1b[35;120;40Mx", b"\x1b[35;120M", b"\x1b[M \xc2"):
        assert takes_role(typing), typing


def test_sinks_are_told_of_size_and_active_changes(server):
    pty = spawn_cat(server)
    a, b = Sink(device="laptop"), Sink(device="desk")
    server.attach(pty, a, 80, 24)
    server.attach(pty, b, 100, 30)

    def last(sink):
        return [e for e in sink.events if e["t"] == "pty"][-1]

    assert last(a)["active"] is True and last(a)["sized_for"] == "laptop" and last(a)["cols"] == 80
    assert last(b)["active"] is False and last(b)["sized_for"] == "laptop"
    server.write(pty, b"z", sink=b)  # b takes over and its size applies
    event = last(a)
    assert event["pid"] == server.get(pty).pid and event["cwd"] == server.get(pty).cwd
    assert {k: v for k, v in event.items() if k not in ("pid", "cwd")} == {
        "t": "pty", "pty": pty, "kind": "shell", "cols": 100, "rows": 30,
        "active": False, "sized_for": "desk",
    }
    assert last(b)["active"] is True
    server.resize(pty, 90, 28, sink=b)
    assert last(a)["cols"] == 90 and last(b)["cols"] == 90
    # b leaves: the role passes to a at once (§3.3, the review of PR 627).
    server.detach(pty, b)
    assert last(a)["active"] is True and last(a)["sized_for"] == "laptop"


@pytest.mark.parametrize("grid", [(120, 40), (80, 24)])
def test_a_new_attacher_gets_its_pty_event_exactly_once(server, grid):
    pty = spawn_cat(server)  # 120x40
    a = Sink(device="laptop")
    server.attach(pty, a, *grid)
    events = [e for e in a.events if e["t"] == "pty"]
    assert len(events) == 1
    assert (events[0]["cols"], events[0]["rows"]) == grid and events[0]["active"] is True
    # And it came after the redraw.
    assert a.frames[-1][1] & FLAG_REDRAW_END
    # A second sink, not active, with either grid: one event too.
    b = Sink(device="desk")
    server.attach(pty, b, *grid)
    assert len([e for e in b.events if e["t"] == "pty"]) == 1
    assert len([e for e in a.events if e["t"] == "pty"]) == 1  # nothing changed for a


def test_a_resize_from_the_active_sink_is_applied_at_once(server):
    pty = spawn_cat(server)
    a = Sink()
    server.attach(pty, a, 80, 24)
    server.resize(pty, 132, 50, sink=a)
    assert winsize(server.get(pty).master) == (132, 50)
    assert server.get(pty).state.cols == 132
    # The table is written once a second for size changes, at once for
    # spawn and exit.
    assert server.recorder.rows[pty]["cols"] == 120
    pump(lambda: server.recorder.rows[pty]["cols"] == 132, timeout=5, what="the debounced record")


def test_a_resize_with_no_sink_is_the_services_own(server):
    pty = spawn_cat(server)
    server.resize(pty, 60, 20)
    assert winsize(server.get(pty).master) == (60, 20)


def test_detaching_the_active_sink_hands_the_role_on_with_its_size(server):
    """§3.3 (ruled on the Fable review of PR 627, S2): when the active sink
    detaches while others are attached, the role passes at once and the
    heir's remembered size applies; a lone remaining sink is never left
    pinned under nobody."""
    pty = spawn_cat(server)
    a, b = Sink(device="laptop"), Sink(device="desk")
    server.attach(pty, a, 80, 24)
    server.attach(pty, b, 100, 30)
    server.detach(pty, a)
    assert server.get(pty).active == id(b)
    assert winsize(server.get(pty).master) == (100, 30)
    event = [e for e in b.events if e["t"] == "pty"][-1]
    assert event["active"] is True and event["sized_for"] == "desk" and event["cols"] == 100
    # The last one leaving leaves nobody, and the size alone.
    server.detach(pty, b)
    assert server.get(pty).active is None
    assert winsize(server.get(pty).master) == (100, 30)
    # The next to attach takes it, as before.
    c = Sink(device="phone")
    assert server.attach(pty, c, 70, 20)["active"] is True


def test_the_heir_is_the_sink_that_most_recently_typed_or_reported_focus(server):
    pty = spawn_cat(server)
    a, b, c, d = Sink("a"), Sink("b"), Sink("c"), Sink("d")
    server.attach(pty, a, 80, 24)  # active, the first to attach
    server.attach(pty, b, 90, 25)
    server.attach(pty, c, 100, 26)
    server.attach(pty, d, 110, 27)
    server.write(pty, b"x", sink=c)  # c typed (and took the role)
    server.focus(pty, b, True)  # then b reported focus (and took it)
    server.write(pty, b"\x1b[<35;1;1M", sink=d)  # d only moved its mouse: no act
    server.write(pty, b"y", sink=a)  # a takes it back by typing, the latest act
    server.detach(pty, a)
    assert server.get(pty).active == id(b)  # b's focus is newer than c's key
    assert winsize(server.get(pty).master) == (90, 25)
    # c's grid moved while it was not active: remembered, applied when it
    # inherits (its attach grid was spent when it typed).
    server.resize(pty, 101, 29, sink=c)
    assert winsize(server.get(pty).master) == (90, 25)
    server.detach(pty, b)
    assert server.get(pty).active == id(c)  # c typed; d never acted
    assert winsize(server.get(pty).master) == (101, 29)


def test_with_no_act_the_heir_is_the_most_recently_attached(server):
    pty = spawn_cat(server)
    a, b, c = Sink("a"), Sink("b"), Sink("c")
    server.attach(pty, a, 80, 24)
    server.attach(pty, b, 90, 25)
    server.attach(pty, c, 100, 26)
    server.focus(pty, b, False)  # a focus *out* is no act
    server.write(pty, b"\x1b[O\x1b[<64;2;2M", sink=b)  # nor a focus-out report and a wheel
    server.attach(pty, b, 95, 25)  # b attaches again: the most recent attach now
    server.detach(pty, a)
    assert server.get(pty).active == id(b)
    assert winsize(server.get(pty).master) == (95, 25)


def test_a_focus_event_takes_the_role_and_a_focus_report_frame_does_not(server):
    """§3.3: "report focus on it" is the client's `focus {focused: true}`
    event; a focus report the VTE commits as input (ESC [ I, ESC [ O) is
    one of the things it commits on its own, which takes nothing."""
    pty = spawn_cat(server)
    a, b = Sink("a"), Sink("b")
    server.attach(pty, a, 80, 24)
    server.attach(pty, b, 100, 30)
    server.write(pty, b"\x1b[I", sink=b)
    assert server.get(pty).active == id(a)
    server.focus(pty, b, False)
    assert server.get(pty).active == id(a)
    server.focus(pty, b, True)
    assert server.get(pty).active == id(b)
    assert winsize(server.get(pty).master) == (100, 30)


def test_a_sink_that_stops_consuming_is_cut_off_and_redrawn(server):
    size = QUEUE_BYTES + 512 * 1024
    pty = spawn_sh(server, f"head -c {size} /dev/zero | tr '\\0' x; exec cat")
    sink = Sink()  # never reports draining
    server.attach(pty, sink, 120, 40)
    pump(lambda: sink.drops >= 1, timeout=20, what="the overflow redraw")
    pump(lambda: len(sink.redraws()) >= 2, timeout=20, what="the fresh redraw")
    attachment = server.get(pty).attachments[id(sink)]
    assert attachment.queued <= QUEUE_BYTES
    # The redraw that followed the cut shows the screen as it is: 40 rows of x.
    fresh = feed_to_fresh(sink.redraws()[-1], 120, 40)
    assert fresh.rows()[0] == "x" * 120


def test_a_draining_sink_is_never_cut_off(server):
    size = QUEUE_BYTES + 512 * 1024
    pty = spawn_sh(server, f"head -c {size} /dev/zero | tr '\\0' y; exec cat")

    class Draining(Sink):
        def send_output(self, data, flags):
            super().send_output(data, flags)
            if not flags & FLAG_REDRAW:  # live bytes only
                server.drained(pty, self, len(data))

    sink = Draining()
    server.attach(pty, sink, 120, 40)
    pump(lambda: len(sink.live()) >= size, timeout=20, what="all the output")
    assert sink.drops == 0
    assert len(sink.redraws()) == 1


def test_a_redraw_is_never_counted_against_the_bound_and_is_capped(server):
    pty = spawn_cat(server, cols=120, rows=40)
    screen = server.get(pty).screen
    tokenizer = termstream.Tokenizer()
    line = b"".join(
        b"\x1b[38;2;%d;%d;%dm\x1b[48;2;%d;1;2m%s" % (i, i * 3, i * 5, i * 9, b"abcde") for i in range(20)
    ) + b"\x1b[0m\r\n"
    screen.feed(tokenizer.feed(line * 10_040))
    full = screen.snapshot(b"")
    assert len(full) > ptyserver.REDRAW_MAX  # the model's redraw is over the cap

    class Async(Sink):
        """Drains a little later, as a real transport does."""

        def send_output(self, data, flags):
            super().send_output(data, flags)
            if flags & FLAG_REDRAW:
                return  # live bytes only
            n = len(data)
            GLib.timeout_add(20, lambda: (server.drained(pty, self, n), False)[1])

    sink = Async()
    server.attach(pty, sink, 120, 40)
    attachment = server.get(pty).attachments[id(sink)]
    assert attachment.queued == 0  # the redraw is not counted
    redraw = sink.redraws()[0]
    assert len(redraw) <= ptyserver.REDRAW_MAX
    # The newest rows, and the whole screen, are in it.
    fresh = feed_to_fresh(redraw, 120, 40)
    assert fresh.rows() == screen.rows()
    assert list(fresh.scrollback) == list(screen.scrollback)[-len(fresh.scrollback):]
    assert 1000 < len(fresh.scrollback) < len(screen.scrollback)
    for _ in range(10):
        server.write(pty, b"k", sink=sink)
        settle(0.002)
    settle(0.3)
    assert len(sink.redraws()) == 1  # no storm
    assert sink.drops == 0
    assert sink.live() == b"k" * 10


def test_paint_lands_in_the_model_and_on_every_sink(server):
    pty = spawn_cat(server)
    a, b = Sink(), Sink()
    server.attach(pty, a, 120, 40)
    server.attach(pty, b, 120, 40)
    server.paint(pty, "[session manager] hello\r\n")
    assert a.live() == b.live() == b"[session manager] hello\r\n"
    assert server.get(pty).screen.rows()[0] == "[session manager] hello"


# -- the write queue


def test_replies_go_out_in_stream_order_ahead_of_typing_even_when_blocked(server):
    pty = spawn_sh(server, "sleep 0.3; printf '\\033[6n\\033[18t\\033[c'; exec cat")
    sink = Sink()
    server.attach(pty, sink, 100, 30)
    server.write(pty, b"a" * 200_000, sink=sink)  # blocks the master: nobody reads yet
    p = server.get(pty)
    pump(lambda: len(p._replies) + (p._current is not None) >= 3 or len(sink.live()) > 0, timeout=5,
         what="the three replies to queue up")
    # cat starts reading: the answers come out in the order asked, before
    # the rest of the paste, then the paste.
    wait_live(sink, b"\x1b[1;1R\x1b[8;30;100t\x1b[?61;1;21;22;28c", timeout=10)
    assert b"\x1b[1;1R\x1b[8;30;100t\x1b[?61;1;21;22;28c" in sink.live()
    pump(lambda: sink.live().count(b"a") >= 200_000, timeout=10, what="the paste")


def test_replies_are_never_dropped_by_the_input_bound(server):
    pty = spawn_sh(server, "sleep 30")  # reads nothing
    p = server.get(pty)
    server.write(pty, b"k" * (ptyserver.INPUT_QUEUE_BYTES - 100))  # accepted, blocked
    # The kernel took a few KB of it; a megabyte more is over the bound
    # whatever it took: dropped, and the latch set.
    server.write(pty, b"k" * 2**20)
    assert p._dropping and p.dropped_input == 2**20
    server._enqueue_reply(p, b"\x1b[0n")
    assert list(p._replies) == [b"\x1b[0n"]  # queued behind the blocked entry, not dropped


def test_a_single_write_over_the_bound_does_not_latch_an_empty_queue(server):
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    server.write(pty, b"k" * (ptyserver.INPUT_QUEUE_BYTES + 1), sink=sink)
    p = server.get(pty)
    assert p.dropped_input == ptyserver.INPUT_QUEUE_BYTES + 1 and not p._dropping
    server.write(pty, b"after", sink=sink)
    wait_live(sink, b"after")


def test_a_100kb_write_against_an_echoing_child_does_not_block_the_loop(server):
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    payload = bytes((i % 26) + 97 for i in range(100 * 1024))
    ticks = []
    GLib.timeout_add(5, lambda: ticks.append(1) or True)
    started = time.monotonic()
    server.write(pty, payload, sink=sink)
    # write() itself returned without the whole payload gone: the rest is
    # queued behind the writability watch, and the loop keeps turning.
    assert time.monotonic() - started < 0.5
    pump(lambda: len(sink.live()) >= len(payload), timeout=10, what="the echo")
    assert sink.live() == payload
    assert len(ticks) >= 2


def test_the_input_queue_is_bounded_and_drops_whole_until_it_drains(server):
    pty = spawn_sh(server, "sleep 0.5; exec cat")  # reads nothing for a while
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    p = server.get(pty)
    big = b"\x1b[200~" + b"k" * (ptyserver.INPUT_QUEUE_BYTES - 100) + b"\x1b[201~"
    server.write(pty, big, sink=sink)
    second = b"\x1b[200~" + b"s" * 2**20 + b"\x1b[201~"
    server.write(pty, second, sink=sink)  # over the bound: dropped whole
    assert p._dropping
    assert p.dropped_input == len(second)
    server.write(pty, b"third", sink=sink)  # still draining: dropped too
    assert p.dropped_input == len(second) + 5
    assert p._queued <= ptyserver.INPUT_QUEUE_BYTES
    pump(lambda: not p._dropping, timeout=20, what="the queue to drain")
    server.write(pty, b"fourth", sink=sink)  # accepted again
    wait_live(sink, b"fourth", timeout=20)
    live = sink.live()
    assert live.startswith(big) and b"s" not in live and b"third" not in live


# -- exit


def test_the_child_exiting_produces_pty_exited_with_its_status(server):
    pty = spawn_sh(server, "printf bye; exit 3")
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    pump(lambda: sink.exited(), what="pty-exited")
    assert sink.exited() == [{"t": "pty-exited", "pty": pty, "status": 3}]
    assert sink.live() == b"bye"  # what it wrote last was drained first
    assert pty not in server.ptys
    assert server.recorder.rows[pty] is None


def test_a_job_holding_the_slave_does_not_hold_the_tab(server):
    """The shell exits leaving a background job on the pty: VTE's
    child-exited fires at the reap, and so does pty-exited, after at most
    EOF_AFTER_REAP_MS without EOF; the master closed then hangs the job up."""
    pty = spawn_sh(server, "set -m; sleep 30 & printf gone; exit 5")
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    start = time.monotonic()
    pump(lambda: sink.exited(), timeout=10.0, what="pty-exited with the job alive")
    assert time.monotonic() - start < ptyserver.EOF_AFTER_REAP_MS / 1000 + 4
    assert sink.exited()[0]["status"] == 5
    assert sink.live() == b"gone"
    assert pty not in server.ptys


def test_the_model_file_goes_with_the_pty_row(server, tmp_path):
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    server.write(pty, b"saved", sink=sink)
    wait_live(sink, b"saved")
    path = server.save_model(pty)
    pump(lambda: server.get(pty)._save_thread is None, what="the save to land")
    assert path.exists()
    server.close(pty)
    pump(lambda: sink.exited(), what="pty-exited")
    assert not path.exists()  # removed with the row
    assert server.recorder.rows[pty] is None
    # A file of a pty no longer in the table is pruned at start.
    stale = server.state_dir / "999.model"
    stale.write_text("{}")
    other = server.state_dir / "notes.txt"
    other.write_text("keep")
    live = spawn_cat(server)
    live_path = server.get(live).model_path()
    live_path.write_text("{}")
    assert server.prune_models() == 1
    assert not stale.exists() and other.exists() and live_path.exists()


def test_close_ends_the_child_by_sighup(server):
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    server.write(pty, b"ping", sink=sink)
    wait_live(sink, b"ping")  # the child is up and running
    server.close(pty)
    pump(lambda: sink.exited(), what="pty-exited after close")
    assert sink.exited()[0]["status"] == -1  # SIGHUP
    assert pty not in server.ptys


def test_close_right_after_spawn_still_ends_the_child(server):
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    server.close(pty)  # before the child has exec'd, most likely
    pump(lambda: sink.exited(), what="pty-exited after an early close")
    assert pty not in server.ptys


def test_close_kills_a_child_that_ignores_sighup(server, monkeypatch):
    monkeypatch.setattr(ptyserver, "CLOSE_GRACE_MS", 300)
    pty = spawn_sh(server, "trap '' HUP; echo up; sleep 30; echo done")
    sink = Sink()
    server.attach(pty, sink, 80, 24)
    wait_live(sink, b"up")
    started = time.monotonic()
    server.close(pty)
    settle(0.1)
    assert pty in server.ptys  # SIGHUP was ignored
    pump(lambda: sink.exited(), timeout=5, what="the kill")
    assert 0.25 < time.monotonic() - started < 3
    assert sink.exited()[0]["status"] == -9


def _agent_with_job(server, script: str) -> tuple[int, int]:
    """A shell with *script* in the foreground in a group of its own, as a
    CLI is: the pty and the job's group."""
    argv = ["bash", "--norc", "-i", "-c", f"set -m; bash -c {shlex.quote(script)}; exit"]
    return _up_with_job(server, argv)


# A session leader with a job in the foreground, in a group of its own, that
# never waits for it: a hang-up ends it where it stands.
NEVER_WAITS = """
import os, signal, sys
ready, go = os.pipe()
job = os.fork()
if not job:
    os.close(go)
    os.read(ready, 1)  # until the group is made and has the terminal
    os.execvp("bash", ["bash", "-c", sys.argv[1]])
os.setpgid(job, job)
os.tcsetpgrp(0, job)
os.close(go)
while True:
    signal.pause()
"""


def _agent_that_never_reaps(server, script: str) -> tuple[int, int]:
    """`_agent_with_job` with a shell that leaves the job's zombie to whoever
    gets its orphans. A bash is in wait() for the job, and one that is slow to
    its own hang-up reaps the job first: then the group is gone, unless the
    job had a child at that moment."""
    return _up_with_job(server, [sys.executable, "-c", NEVER_WAITS, script])


def _up_with_job(server, argv: list[str]) -> tuple[int, int]:
    pty = server.spawn("agent", argv, os.getcwd())
    held = server.get(pty)
    pump(lambda: "UP" in held.screen.capture_contents(), what="the job")
    job = held.foreground_pgrp()
    assert job and job != held.pid
    return pty, job


def test_a_job_that_ignores_sighup_is_stopping_until_it_is_killed(server, monkeypatch):
    """The shell dies at the hang-up and its pty leaves the table; the job
    lives until the grace is over, and `stopping` says so."""
    monkeypatch.setattr(ptyserver, "CLOSE_GRACE_MS", 800)
    pty, job = _agent_with_job(server, "trap '' HUP; echo UP; while :; do sleep 0.1; done")
    assert server.stopping() == []
    server.close(pty)
    pump(lambda: pty not in server.ptys, what="the pty to leave the table")
    (entry,) = server.stopping()
    assert entry.pty_id == pty and entry.cwd == os.getcwd()
    assert proctree.group_lives(job)
    pump(lambda: server.stopping() == [], timeout=4, what="the job's end")
    assert not proctree.group_lives(job)


def test_a_job_that_died_of_the_hang_up_is_not_stopping(server):
    pty, _job = _agent_with_job(server, "echo UP; while :; do sleep 0.1; done")
    server.close(pty)
    pump(lambda: pty not in server.ptys, what="the pty to leave the table")
    pump(lambda: server.stopping() == [], timeout=1, what="the job's end")


@pytest.fixture
def unreaped():
    """This process as the one its orphans go to, and which reaps none of them
    while the test runs: what a container without an init does."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        pytest.fail(f"no subreaper: {os.strerror(ctypes.get_errno())}")
    jobs: list[int] = []
    yield jobs
    libc.prctl(36, 0, 0, 0, 0)
    for job in jobs:
        try:
            os.killpg(job, signal.SIGKILL)
            while True:
                os.waitpid(-job, 0)
        except (ProcessLookupError, ChildProcessError):
            pass


@pytest.mark.parametrize("ignores", [False, True], ids=["hung-up", "killed"])
def test_a_job_nobody_reaps_is_over_when_it_is_dead(server, monkeypatch, unreaped, ignores):
    """Its zombies hold the group's number for good, and write nothing: over
    once it is dead, and never while it lives. The entry's own time is put
    out of reach, so nothing but the look can drop it."""
    monkeypatch.setattr(ptyserver, "CLOSE_GRACE_MS", 600)
    trap = "trap '' HUP; " if ignores else ""
    pty, job = _agent_that_never_reaps(server, f"{trap}echo UP; while :; do sleep 0.1; done")
    unreaped.append(job)
    server.close(pty)
    server._stopping[job] = ptyserver.Stopping(pty, os.getcwd(), time.monotonic() + 3600)
    pump(lambda: pty not in server.ptys, what="the pty to leave the table")
    if ignores:
        assert [entry.pty_id for entry in server.stopping()] == [pty]
    pump(lambda: server.stopping() == [], what="the job's end")
    os.killpg(job, 0)  # the number still answers: zombies, not a group gone
    assert not proctree.group_lives(job)


def test_a_stopping_job_is_given_up_on_past_its_time(server):
    """The number still answers, but the group was killed a second ago: it is
    somebody else's now."""
    own = os.getpgrp()
    server._stopping[own] = ptyserver.Stopping(7, "/", time.monotonic() + 30)
    assert [entry.pty_id for entry in server.stopping()] == [7]
    server._stopping[own] = ptyserver.Stopping(7, "/", time.monotonic() - 0.01)
    assert server.stopping() == [] and server._stopping == {}


def test_a_pty_knows_when_it_was_started(server):
    before = time.time()
    pty = spawn_cat(server)
    assert before <= server.get(pty).started <= time.time()


def test_signal_reaches_the_child(server):
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    server.signal(pty, 9)
    pump(lambda: sink.exited(), what="pty-exited after SIGKILL")
    assert sink.exited()[0]["status"] == -9


def test_no_fd_leaks_after_200_spawns(server):
    spawn_cat(server)  # warm the loop's own sources up
    pump(lambda: True)
    baseline = open_fds()
    done = []
    for batch in range(10):
        ids = [server.spawn("shell", ["true"], os.getcwd()) for _ in range(20)]
        pump(lambda ids=ids: all(i not in server.ptys for i in ids), timeout=10, what=f"batch {batch}")
        done.extend(ids)
    assert len(done) == 200
    assert opened_since(baseline) == {}


# -- the saved model


def test_the_model_is_saved_and_loads_back(server, tmp_path):
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 60, 10)
    server.write(pty, b"\x1b[32mgreen\x1b[0m\r\nplain", sink=sink)
    wait_live(sink, b"plain")
    path = server.save_model(pty)
    assert path == tmp_path / "pty" / f"{pty}.model"
    server.wait_for_saves()
    pump(lambda: server.get(pty)._save_thread is None, what="the save to land")
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert oct(path.parent.stat().st_mode & 0o777) == "0o700"
    loaded = server.load_model(path)
    assert loaded is not None
    assert loaded.dump() == server.get(pty).screen.dump()
    assert loaded.rows()[:2] == ["green", "plain"]


def test_a_live_models_file_loads_back_and_a_damaged_file_loads_as_none(server, tmp_path):
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    server.write(pty, b"farewell", sink=sink)
    wait_live(sink, b"farewell")
    path = server.save_model(pty)
    pump(lambda: server.get(pty)._save_thread is None, what="the save to land")
    assert path == tmp_path / "pty" / f"{pty}.model" and path.exists()
    assert server.load_model(path).rows()[0] == "farewell"
    server.close(pty)
    pump(lambda: sink.exited(), what="exit")
    assert not path.exists()  # the file lives as long as the row
    path.write_text("{not json", encoding="utf-8")
    assert server.load_model(path) is None
    path.write_text(json.dumps({"format": 99}), encoding="utf-8")
    assert server.load_model(path) is None
    assert server.load_model(tmp_path / "missing.model") is None
    big = tmp_path / "big.model"
    with open(big, "wb") as f:
        f.truncate(ptyserver.MODEL_FILE_MAX + 1)
    assert server.load_model(big) is None


def test_a_save_asked_for_while_one_is_in_flight_follows_it(server, tmp_path, monkeypatch):
    pty = spawn_cat(server)
    p = server.get(pty)
    started = threading.Event()
    release = threading.Event()
    real = ptyserver.write_model_file

    def slow(path, data):
        started.set()
        release.wait(5)
        real(path, data)

    monkeypatch.setattr(ptyserver, "write_model_file", slow)
    server.paint(pty, "one")
    server.save_model(pty)
    assert started.wait(2)
    server.paint(pty, "two")
    server.save_model(pty)  # in flight: noted, not started
    assert p._save_again and p._save_thread is not None
    release.set()
    pump(lambda: p._save_thread is None and not p._save_again, timeout=5, what="both saves")
    assert server.load_model(p.model_path()).rows()[0] == "onetwo"


def test_the_model_is_written_on_a_timer_while_output_arrives(server, tmp_path, monkeypatch):
    monkeypatch.setattr(ptyserver, "SAVE_INTERVAL_MS", 30)
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 120, 40)
    server.write(pty, b"tick", sink=sink)
    path = tmp_path / "pty" / f"{pty}.model"
    pump(path.exists, timeout=5, what="the timed save")


def test_shutdown_finishes_every_pty_and_removes_its_model_file(tmp_path, monkeypatch):
    """A save in flight at shutdown is waited for, then the file goes with
    the row (nothing is resurrected by the straggler) and the row is
    recorded gone without a loop iteration."""
    real = ptyserver.write_model_file

    def slow(path, data):
        time.sleep(0.3)
        real(path, data)

    monkeypatch.setattr(ptyserver, "write_model_file", slow)
    srv = ptyserver.PtyServer(state_dir=tmp_path / "pty")
    pty = spawn_cat(srv)
    sink = Sink()
    srv.attach(pty, sink, 80, 24)
    srv.write(pty, b"FIRST\r\n", sink=sink)
    wait_live(sink, b"FIRST")
    srv.save_model(pty)  # a periodic save in flight, holding FIRST
    settle(0.05)
    srv.write(pty, b"SECOND\r\n", sink=sink)
    wait_live(sink, b"SECOND")
    srv.shutdown()
    # No loop iteration after this: what a process that exits now leaves.
    assert not (tmp_path / "pty" / f"{pty}.model").exists()
    assert not any(t.is_alive() for t in srv._in_flight.values())
    assert not srv.ptys and sink.exited()[0]["status"] is None
    assert ptyserver.PtyServer(state_dir=tmp_path / "pty").prune_models() == 0


def test_a_failed_save_is_retried(server, tmp_path, monkeypatch):
    calls = []
    real = ptyserver.write_model_file

    def flaky(path, data):
        calls.append(path)
        if len(calls) == 1:
            raise OSError(5, "disk on fire")
        real(path, data)

    monkeypatch.setattr(ptyserver, "write_model_file", flaky)
    monkeypatch.setattr(ptyserver, "SAVE_INTERVAL_MS", 30)
    pty = spawn_cat(server)
    p = server.get(pty)
    server.paint(pty, "keep me")
    server.save_model(pty)
    pump(lambda: p._save_thread is None, what="the failed save to land")
    assert p._dirty  # still owed
    pump(lambda: len(calls) >= 2 and p._save_thread is None, timeout=5, what="the retry")
    assert not p._dirty
    assert server.load_model(p.model_path()).rows()[0] == "keep me"


def test_the_next_pty_id_is_persisted_and_never_reused(tmp_path):
    seen = []
    srv = ptyserver.PtyServer(state_dir=tmp_path / "pty", next_id=7, record_next_id=seen.append)
    first = spawn_cat(srv)
    second = spawn_cat(srv)
    assert (first, second) == (7, 8)
    assert seen == [8, 9]
    srv.shutdown()
    pump(lambda: not srv.ptys, what="every pty to end")
    again = ptyserver.PtyServer(state_dir=tmp_path / "pty", next_id=seen[-1])
    assert spawn_cat(again) == 9
    again.shutdown()
    pump(lambda: not again.ptys, what="every pty to end")


def test_shutdown_saves_and_closes_everything(tmp_path):
    srv = ptyserver.PtyServer(state_dir=tmp_path / "pty")
    ids = [spawn_cat(srv) for _ in range(3)]
    sinks = [Sink() for _ in ids]
    for i, s in zip(ids, sinks, strict=True):
        srv.attach(i, s, 120, 40)
        srv.write(i, b"w", sink=s)
    for s in sinks:
        wait_live(s, b"w")
    srv.shutdown()
    assert not srv.ptys  # finished on the spot: the reap does not land on a stopping service
    for i, s in zip(ids, sinks, strict=True):
        assert not (tmp_path / "pty" / f"{i}.model").exists()  # the file goes with the row
        assert s.exited() and s.exited()[0]["status"] is None


def test_the_default_state_dir_honours_the_override(monkeypatch, tmp_path):
    monkeypatch.setenv("COLLINS_PTY_STATE_DIR", str(tmp_path / "x"))
    assert ptyserver.default_state_dir() == tmp_path / "x"
    monkeypatch.delenv("COLLINS_PTY_STATE_DIR")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "s"))
    assert ptyserver.default_state_dir() == tmp_path / "s" / "collins" / "pty"


# -- the ten-thousand-row redraw, measured


def test_the_redraw_of_ten_thousand_scrollback_rows_is_measured(server, capsys):
    pty = spawn_cat(server, cols=120, rows=40)
    screen = server.get(pty).screen
    tokenizer = termstream.Tokenizer()
    line = (
        b"\x1b[31merror\x1b[0m in \x1b[1;34mmodule.py\x1b[0m:42 "
        b"\x1b[2mthe faint tail of the message here\x1b[0m\r\n"
    )
    screen.feed(tokenizer.feed(line * 10_040))
    assert len(screen.scrollback) == 10_000
    sink = Sink()
    started = time.perf_counter()
    server.attach(pty, sink, 120, 40)
    elapsed_ms = (time.perf_counter() - started) * 1000
    size = sum(len(data) for data, flags in sink.frames if flags & FLAG_REDRAW)
    print(f"redraw of 10 000 coloured rows: {size / 1048576:.2f} MiB in {elapsed_ms:.1f} ms")
    assert 500_000 < size < 4 * 1024 * 1024
    assert elapsed_ms < 2000
    assert sink.frames[-1][1] & FLAG_REDRAW_END
    assert all(len(data) <= 1024 * 1024 for data, _ in sink.frames)


def test_the_server_loads_no_gtk():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import sys; import collins.service.ptyserver; "
        "print(sorted(m for m in sys.modules if m.startswith('gi.repository.') "
        "and m.split('.')[-1] in ('Gtk', 'Adw', 'Gdk', 'Gsk', 'Vte', 'GtkSource')))"
    )
    env = dict(os.environ, PYTHONPATH=root)
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]"


# -- the active client's colours, and attaching again (PR-1.8 review)


def test_a_ptys_colour_queries_follow_its_active_client(server):
    """§3.3: the term a pty's queries are answered from is its active
    sink's, the last one any client sent standing in while the active one
    has said nothing;
    one client's theme never answers another's pty. (A pty per question:
    cat echoes each answer back, which the stream reads as the program
    setting the colour itself.)"""
    a, b = Sink("a"), Sink("b")
    a.term, b.term = {"bg": "#102030"}, {"bg": "#405060"}
    query = b"\x1b]11;?\x07"

    def two_sinks() -> int:
        pty = spawn_cat(server)
        server.attach(pty, a, 100, 30)  # the first to attach: active
        server.attach(pty, b, 100, 30)
        return pty

    first = two_sinks()
    server.set_term(b.term)  # b's theme arrives last: the fallback, not a's answer
    server.write(first, query, sink=a)
    wait_live(a, b"\x1b]11;rgb:1010/2020/3030\x07")

    second = two_sinks()
    server.focus(second, b, True)  # b is active on this one
    server.write(second, query, sink=b)
    wait_live(b, b"\x1b]11;rgb:4040/5050/6060\x07")
    assert server.get(first).state.background == (0x1010, 0x2020, 0x3030)  # a's still

    third = two_sinks()
    server.detach(third, a)  # the active one leaves: b takes the role (§3.3)
    server.set_term({"bg": "#708090"})
    server.write(third, query)
    wait_live(b, b"\x1b]11;rgb:4040/5050/6060\x07")

    # An active sink that has said nothing about its theme: the last term
    # any client sent stands in.
    quiet = Sink("quiet")
    fourth = spawn_cat(server)
    server.attach(fourth, a, 100, 30)
    server.attach(fourth, quiet, 100, 30)
    server.detach(fourth, a)  # quiet takes the role, with no term of its own
    server.write(fourth, query)
    wait_live(quiet, b"\x1b]11;rgb:7070/8080/9090\x07")


def test_attaching_an_attached_sink_again_is_idempotent(server):
    """A panel shell's Clear re-attaches its own sink: one attachment
    still, one more redraw, one more `pty` event, and it stays active."""
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 100, 30)
    redraws = len(sink.redraws())
    events = len([e for e in sink.events if e.get("t") == "pty"])
    reply = server.attach(pty, sink, 100, 30)
    assert len(server.get(pty).attachments) == 1
    assert len(sink.redraws()) == redraws + 1
    assert len([e for e in sink.events if e.get("t") == "pty"]) == events + 1
    assert reply["active"] is True and server.get(pty).active == id(sink)


def test_a_re_attach_drops_what_the_sink_still_holds_before_its_redraw(server):
    """The review of PR 604, should-fix 4: `attach` zeroed `queued` on a
    re-attach without the sink's `drop_queued()`, and `_redraw` drops only
    when `queued` is non-zero, so a socket sink's pending frames were
    released after the redraw. The count stands until the redraw drops."""
    pty = spawn_cat(server)
    sink = Sink()
    server.attach(pty, sink, 100, 30)
    server.write(pty, b"hello\r")
    wait_live(sink, b"hello")
    attachment = server.get(pty).attachments[id(sink)]
    assert attachment.queued > 0 and sink.drops == 0  # the fake never reports drained
    server.attach(pty, sink, 100, 30)
    assert sink.drops == 1 and attachment.queued == 0
    # A fresh attach has nothing to drop.
    other = Sink()
    server.attach(pty, other, 100, 30)
    assert other.drops == 0


# -- the role's listener -----------------------------------------------------------


def test_the_role_listener_hears_every_change_of_the_active_client(tmp_path):
    """`on_role` is called at each assignment of `pty.active`, after the
    role's own work: the first attach, a focus that takes the role, the
    detach that passes it on, the last detach, and the pty's end. A
    listener that raises changes nothing."""
    heard: list[tuple[int, int | None, bool]] = []
    srv = ptyserver.PtyServer(state_dir=tmp_path / "pty")

    def on_role(pty):
        heard.append((pty.id, pty.active, pty.id in srv.ptys))
        raise RuntimeError("a listener's failure is its own")

    srv._on_role = on_role
    try:
        pty = spawn_cat(srv)
        a, b = Sink("a"), Sink("b")
        srv.attach(pty, a, 80, 24)
        assert heard == [(pty, id(a), True)]
        srv.attach(pty, b, 100, 30)  # the role is held: nothing moves
        srv.attach(pty, a, 80, 24)  # a re-attach of the holder neither
        assert len(heard) == 1
        srv.focus(pty, b, True)
        assert heard[-1] == (pty, id(b), True) and len(heard) == 2
        srv.focus(pty, b, True)  # already its: nothing
        assert len(heard) == 2
        srv.detach(pty, b)  # passes to a
        assert heard[-1] == (pty, id(a), True) and len(heard) == 3
        srv.detach(pty, a)  # nobody left
        assert heard[-1] == (pty, None, True) and len(heard) == 4
        assert winsize(srv.get(pty).master) == (100, 30)  # the role's own work was done first
        srv.attach(pty, a, 80, 24)
        assert len(heard) == 5
        srv.close(pty)
        pump(lambda: pty not in srv.ptys, timeout=5, what="the pty to end")
        # The end clears the role too, with the pty already out of the table.
        assert heard[-1] == (pty, None, False) and len(heard) == 6
    finally:
        srv.shutdown()
        pump(lambda: not srv.ptys, timeout=5, what="every pty to end")


def test_a_suspend_tells_the_role_listener_of_each_pty_it_lets_go(tmp_path):
    heard: list[tuple[int, int | None, bool]] = []
    srv = ptyserver.PtyServer(
        state_dir=tmp_path / "pty", on_role=lambda pty: heard.append((pty.id, pty.active, pty.id in srv.ptys))
    )
    pty = spawn_cat(srv)
    child = srv.get(pty).pid
    try:
        srv.attach(pty, Sink("a"), 80, 24)
        srv.suspend()
        assert heard[-1] == (pty, None, False) and len(heard) == 2
    finally:
        try:
            os.kill(child, 9)
        except OSError:
            pass
        srv.shutdown()


# -- the detach's listener ---------------------------------------------------------


def test_the_detach_listener_hears_every_detach_the_failed_sinks_included(tmp_path):
    """`on_detach` is called with the pty and the sink at each detach,
    before the role passes on: a client's own, and the one this server
    makes by itself of a sink that raised. A pty's end detaches nobody
    (`on_exit` is its word), and a listener that raises changes nothing."""
    heard: list[tuple[int, str, bool, bool]] = []
    srv = ptyserver.PtyServer(state_dir=tmp_path / "pty")

    def on_detach(pty, sink):
        # (still the active one when it was: the role has not passed yet)
        heard.append((pty.id, sink.device, id(sink) in pty.attachments, pty.active == id(sink)))
        raise RuntimeError("a listener's failure is its own")

    srv._on_detach = on_detach
    try:
        pty = spawn_cat(srv)
        a, b, c = Sink("a"), Sink("b"), Sink("c")
        for sink in (a, b, c):
            srv.attach(pty, sink, 80, 24)
        srv.detach(pty, b)
        assert heard == [(pty, "b", False, False)]
        srv.detach(pty, b)  # not attached: nothing
        assert len(heard) == 1

        def broken(*_args):
            raise RuntimeError("the sink is broken")

        a.send_output = broken  # the active client's sink fails on the next output
        srv.write(pty, b"hello\r")
        wait_live(c, b"hello")
        assert heard == [(pty, "b", False, False), (pty, "a", False, True)]
        assert srv.get(pty).active == id(c)  # the role passed on all the same
        srv.close(pty)
        pump(lambda: pty not in srv.ptys, timeout=5, what="the pty to end")
        assert len(heard) == 2
    finally:
        srv.shutdown()
        pump(lambda: not srv.ptys, timeout=5, what="every pty to end")


# ---- a shell's owner (client-reach §3.5.4, "The caller") --------------------------


def test_an_owner_is_in_a_shells_row_when_set_and_never_in_an_agents(server):
    owned = server.spawn("shell", CAT, "/tmp", None, 80, 24, owner=3)
    plain = server.spawn("shell", CAT, "/tmp", None, 80, 24)
    agent = server.spawn("agent", CAT, "/tmp", None, 80, 24, owner=3)
    # The first row written carries it: a crash right after loses nothing.
    assert next(row for pty_id, row in server.recorder.calls if pty_id == owned)["owner"] == 3
    assert "owner" not in server.recorder.rows[plain] and "owner" not in server.recorder.rows[agent]
    assert server.get(agent).owner is None
    written = len(server.recorder.calls)
    server.set_owner(server.get(owned), 3)
    assert len(server.recorder.calls) == written  # nothing moved
    server.set_owner(server.get(owned), None)
    server.set_owner(server.get(plain), 4)
    assert "owner" not in server.recorder.rows[owned] and server.recorder.rows[plain]["owner"] == 4


# ---- a shell in its session's network ---------------------------------------------


def test_the_network_a_shell_is_in_is_in_its_row_and_says_once_that_it_is_over(server):
    launch = {"pty": 3, "pid": 4242, "start": 77}
    shell = server.get(server.spawn("shell", CAT, "/tmp", None, 80, 24, owner=3, reach=launch))
    plain = server.get(server.spawn("shell", CAT, "/tmp", None, 80, 24, owner=3))
    agent = server.get(server.spawn("agent", CAT, "/tmp", None, 80, 24, reach=launch))
    rows, calls = server.recorder.rows, server.recorder.calls
    # The first row written carries it: a crash right after loses nothing.
    assert next(row for pty_id, row in calls if pty_id == shell.id)["reach"] == launch
    assert (shell.reach_fact, plain.reach_fact, agent.reach_fact) == ("joined", None, None)
    assert "reach" not in rows[plain.id] and "reach" not in rows[agent.id]
    server.set_owner(shell, 9)  # whom it acts for is another matter
    assert shell.reach == rows[shell.id]["reach"] == launch
    sink = Sink()
    assert server.attach(shell.id, sink, 80, 24)["reach"] == "joined"
    assert "reach" not in server.attach(plain.id, plainly := Sink(), 80, 24)
    server.set_reach_ended(shell)
    assert (shell.reach, shell.reach_fact) == (launch, "ended")
    assert rows[shell.id]["reach"] == {**launch, "ended": True} and rows[shell.id]["owner"] == 9
    assert [event["reach"] for event in sink.events if event["t"] == "pty"] == ["joined", "ended"]
    written, told = len(calls), len(sink.events)
    for pty in (shell, plain, agent):
        server.set_reach_ended(pty)
    assert (len(calls), len(sink.events)) == (written, told)
    assert (plain.reach_fact, agent.reach_fact) == (None, None)
    assert all("reach" not in event for event in plainly.events)


@pytest.mark.parametrize("over", [False, True])
def test_the_next_service_reads_the_network_of_a_shell_as_the_last_one_wrote_it(server, over):
    launch = {"pty": 3, "pid": 4242, "start": 77}
    shell = server.get(server.spawn("shell", CAT, "/tmp", None, 80, 24, reach=launch))
    if over:
        server.set_reach_ended(shell)
    row = json.loads(json.dumps(server.recorder.rows[shell.id]))
    child, master = keeper.spawn_on_pty(CAT, "/tmp", dict(os.environ), 80, 24)
    try:
        adopted = server.adopt(40, master, child, row)
        assert (adopted.reach, adopted.reach_ended) == (launch, over)
        assert adopted.row()["reach"] == row["reach"]
        assert adopted.reach_fact == ("ended" if over else "joined")
    finally:
        os.kill(child, signal.SIGKILL)
        os.waitpid(child, 0)
    child, master = keeper.spawn_on_pty(CAT, "/tmp", dict(os.environ), 80, 24)
    try:
        # An agent has none, whatever its row says.
        assert server.adopt(41, master, child, {**row, "kind": "agent"}).reach_fact is None
    finally:
        os.kill(child, signal.SIGKILL)
        os.waitpid(child, 0)


def test_an_agents_row_says_attached_only_while_it_is(server):
    agent = server.get(server.spawn("agent", CAT, "/tmp", None, 80, 24))
    assert "attached" not in server.recorder.rows[agent.id]
    server.set_attached(agent, True)
    assert server.recorder.rows[agent.id]["attached"] is True
    written = len(server.recorder.calls)
    server.set_attached(agent, True)
    assert len(server.recorder.calls) == written  # nothing moved
    server.set_attached(agent, False)
    assert "attached" not in server.recorder.rows[agent.id]


def test_only_an_agents_row_that_says_true_is_adopted_as_attached(server):
    rows = [{"attached": value} for value in (True, 1, "true", None, False)]
    rows += [{}, {"kind": "shell", "attached": True}]
    said = []
    for number, row in enumerate(rows, 40):
        child, master = keeper.spawn_on_pty(CAT, "/tmp", dict(os.environ), 80, 24)
        try:
            pty = server.adopt(number, master, child, {"kind": "agent", "cwd": "/tmp", **row})
            said.append(pty.attached)
            assert pty.row().get("attached", False) is pty.attached
        finally:
            os.kill(child, signal.SIGKILL)
            os.waitpid(child, 0)
    assert said == [True] + [False] * 6


def test_an_agents_row_says_cli_only_while_its_cli_is_up(server):
    agent = server.get(server.spawn("agent", CAT, "/tmp", None, 80, 24))
    assert "cli" not in server.recorder.rows[agent.id]
    server.set_cli(agent, True)
    assert server.recorder.rows[agent.id]["cli"] is True
    written = len(server.recorder.calls)
    server.set_cli(agent, True)
    assert len(server.recorder.calls) == written  # nothing moved
    server.set_cli(agent, False)
    assert "cli" not in server.recorder.rows[agent.id]
    written = len(server.recorder.calls)
    server.set_cli(agent, False)
    shell = server.get(server.spawn("shell", CAT, "/tmp", None, 80, 24))
    server.set_cli(shell, True)
    assert "cli" not in shell.row() and len(server.recorder.calls) == written + 1  # the spawn's


def test_a_fork_under_its_origins_id_says_so_and_never_cli(server):
    """Its `session` is the origin's: a `cli` beside it would say that the
    origin ran."""
    fork = server.get(server.spawn("agent", CAT, "/tmp", None, 80, 24, session="origin", fork=True))
    assert [row["fork"] for pty, row in server.recorder.calls if pty == fork.id] == [True]
    written = len(server.recorder.calls)
    server.set_cli(fork, True)
    assert fork.cli_runs is False and len(server.recorder.calls) == written
    fork.cli_runs = True  # whatever set it
    assert "cli" not in fork.row()
    other = server.get(server.spawn("agent", CAT, "/tmp", None, 80, 24, session="origin"))
    shell = server.get(server.spawn("shell", CAT, "/tmp", None, 80, 24, fork=True))
    assert "fork" not in other.row() and "fork" not in shell.row()


def test_an_adopted_agent_has_the_cli_and_the_fork_of_its_row(server):
    rows = [
        {"cli": True}, {"cli": 1}, {}, {"kind": "shell", "cli": True, "fork": True},
        {"fork": True}, {"fork": True, "cli": True}, {"fork": 1, "cli": True},
    ]
    said = []
    for number, row in enumerate(rows, 40):
        child, master = keeper.spawn_on_pty(CAT, "/tmp", dict(os.environ), 80, 24)
        try:
            pty = server.adopt(number, master, child, {"kind": "agent", "cwd": "/tmp", **row})
            written = server.recorder.rows[number]
            assert written == pty.row()
            assert (pty.cli_runs, pty.fork) == ("cli" in written, "fork" in written)
            said.append((pty.cli_runs, pty.fork))
        finally:
            os.kill(child, signal.SIGKILL)
            os.waitpid(child, 0)
    no = (False, False)
    assert said == [(True, False), no, no, no, (False, True), (False, True), (True, False)]


def test_a_new_pty_never_takes_an_id_an_exited_or_an_adopted_one_had(server):
    """What an owner rests on: one whose pty is gone names nobody."""
    first = server.spawn("agent", ["true"], "/tmp", None, 80, 24)
    pump(lambda: first not in server.ptys, what="the exit")
    assert server.spawn("shell", CAT, "/tmp", None, 80, 24) > first
    child, master = keeper.spawn_on_pty(CAT, "/tmp", dict(os.environ), 80, 24)
    try:
        server.adopt(40, master, child, {"kind": "agent", "cwd": "/tmp"})
        assert server.spawn("shell", CAT, "/tmp", None, 80, 24) == 41
    finally:
        os.kill(child, signal.SIGKILL)
        os.waitpid(child, 0)
