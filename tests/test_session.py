# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""Session's state machines, driven through fake ports.

These used to live inside TerminalTab and could only be exercised by a real
VTE behind a fake CLI. Here the terminal is `FakeTerminal` — one object that
is both the `PtyPort` and the `ScreenPort`, modelling just enough of Claude
Code's input box (`❯`+NBSP, the framing rules, typed text, backspaces,
bracketed pastes, Enter) for the reads and writes to round-trip — and the
main loop is `FakeScheduler`, whose clock the test advances by hand.
"""

from __future__ import annotations

import json
import os
import uuid

import pytest

from collins.providers import ClaudeProvider
from collins.service import session as session_mod
from collins.service import termstream
from collins.service.session import (
    CUT_SETTLE_MS,
    CUT_SETTLE_TRIES,
    CUT_VERIFY_MS,
    PASTE_END,
    PASTE_START,
    PROMPT_SUBMIT_MS,
    TURN_PERSISTS_MS,
    Session,
    says_at_work,
)

# GLib's priorities (session.py's GLib, so the test needs no gi import of
# its own): a timeout's, and an idle's when none is given.
PRIORITY_DEFAULT = session_mod.GLib.PRIORITY_DEFAULT
PRIORITY_DEFAULT_IDLE = session_mod.GLib.PRIORITY_DEFAULT_IDLE

PROMPT = "❯\xa0"
COLS = 80
SHELL_PID = 4242
AGENT_PGRP = 5151


class FakeScheduler:
    """A main loop with a hand-wound clock: `advance(ms)` runs everything
    due by then, in time order, then by GLib priority (a timeout and a
    PRIORITY_DEFAULT idle ahead of a default-idle one), then in the order
    they were added — with GLib's repeat-while-True contract. Every idle is
    recorded with its priority (`idles`), so a landing that must not be
    starved can be checked for PRIORITY_DEFAULT. Background work runs
    inline."""

    def __init__(self) -> None:
        self.now = 0
        self.wall = 1_000_000.0  # what time() answers: seconds, set by hand
        self._seq = 0
        # (due, priority, seq, interval, fn, args)
        self._queue: list[tuple[int, int, int, int, object, tuple]] = []
        self.idles: list[tuple[str, int]] = []  # (callback name, priority)
        self.monitors: dict[str, object] = {}

    def _add(self, ms, priority, fn, args):
        self._seq += 1
        self._queue.append((self.now + ms, priority, self._seq, ms, fn, args))
        return self._seq

    def timeout_add(self, ms, fn, *args):
        return self._add(ms, PRIORITY_DEFAULT, fn, args)

    def idle_add(self, fn, *args, priority=PRIORITY_DEFAULT_IDLE):
        self.idles.append((getattr(fn, "__name__", repr(fn)), priority))
        return self._add(0, priority, fn, args)

    def idle_priority(self, name: str) -> int:
        """The priority the last idle named *name* was added at."""
        return next(p for n, p in reversed(self.idles) if n == name)

    def background(self, fn, *args):
        fn(*args)

    def time(self):
        return self.wall

    def monitor_file(self, path, on_changed):
        scheduler = self

        class Monitor:
            cancelled = False

            def cancel(self):
                self.cancelled = True
                scheduler.monitors.pop(path, None)

        self.monitors[path] = on_changed
        return Monitor()

    def pending(self) -> int:
        return len(self._queue)

    def advance(self, ms: int) -> None:
        until = self.now + ms
        while True:
            due = [item for item in self._queue if item[0] <= until]
            if not due:
                break
            item = min(due, key=lambda it: (it[0], it[1], it[2]))
            self._queue.remove(item)
            when, priority, _seq, interval, fn, args = item
            self.now = when
            if fn(*args):
                self._add(interval, priority, fn, args)
        self.now = until

    def run_all(self, limit_ms: int = 60_000) -> None:
        self.advance(limit_ms)


class FakeTerminal:
    """The pty and the screen of a terminal running Claude Code's box.

    `box` is what is typed in the input box (one row of it — plenty for the
    state machines here). Writes are interpreted the way the CLI would:
    printable text types, DEL erases one character, a bracketed paste types
    its body (or folds into a stand-in when `fold_pastes` says so), a lone
    CR submits. `echo_lag` holds typed text back from the screen for that
    many reads, the way the CLI's repaint trails the keyboard.
    """

    def __init__(self) -> None:
        self.pid: int | None = SHELL_PID
        self.foreground: int | None = AGENT_PGRP
        self.box = ""
        self.shown = ""  # what the screen shows (box, after any echo lag)
        self.lag_reads = 0
        self.writes: list[str] = []
        self.submitted: list[str] = []
        self.faint_tail = False
        self.fold_pastes = False
        self.drop_backspaces = 0  # erase keystrokes the "CLI" loses
        self._paste_no = 0
        self.screen_text_extra = ""
        self.input_seen = False
        self.unread: int | None = 0  # what the shell was typed and has not read

    # -- PtyPort --

    def had_input(self) -> bool:
        return self.input_seen

    def input_count(self) -> int:
        return len(self.writes)

    def unread_input(self) -> int | None:
        return self.unread

    def write(self, data: bytes, launch: bool = False) -> None:
        self.input_seen = self.input_seen or not launch
        text = data.decode()
        self.writes.append(text)
        i = 0
        while i < len(text):
            if text.startswith(PASTE_START, i):
                end = text.index(PASTE_END, i)
                body = text[i + len(PASTE_START) : end]
                if self.fold_pastes:
                    self._paste_no += 1
                    self.box += f"[Pasted text #{self._paste_no} +{body.count(chr(10))} lines]"
                else:
                    self.box += body
                i = end + len(PASTE_END)
                continue
            if text.startswith("\x1b[B", i):
                i += 3
                continue
            char = text[i]
            if char == "\x7f":
                if self.drop_backspaces:
                    self.drop_backspaces -= 1
                else:
                    self.box = self.box[:-1]
            elif char == "\r":
                self.submitted.append(self.box)
                self.box = ""
            elif char == "\x05":
                pass
            else:
                self.box += char
            i += 1
        if not self.lag_reads:
            self.shown = self.box

    def resize(self, cols, rows):
        pass

    def child_pid(self):
        return self.pid

    def foreground_pgrp(self):
        return self.foreground

    # -- ScreenPort --

    def _settle(self) -> None:
        if self.lag_reads:
            self.lag_reads -= 1
            if not self.lag_reads:
                self.shown = self.box

    def rows(self) -> list[str]:
        self._settle()
        return [
            " ▐▛███▜▌   Claude Code v2.1.226",
            "",
            "─" * COLS,
            PROMPT + self.shown,
            "─" * COLS,
            "  ⏵⏵ auto mode on (shift+tab to cycle)",
        ]

    def cursor(self):
        return len(PROMPT) + len(self.shown), 3

    def columns(self):
        return COLS

    def row_count(self):
        return 6

    def row_text(self, row, end_column):
        return self.rows()[row][:end_column]

    def tail_is_faint(self, row, column):
        return self.faint_tail

    def first_column(self):
        return tuple(r[:1] for r in self.rows())

    def visible_text(self):
        return "\n".join(self.rows()[:4]) + self.screen_text_extra

    def capture_contents(self):
        return "\n".join(self.rows())


class FakeHost:
    def __init__(self) -> None:
        self.events: list[tuple] = []
        self.is_alive = True
        self.composer_is_open = False
        self.stashed: list[str] = []
        self.is_mapped = True
        self.chips: list = []
        self.landed: list[tuple] = []
        self.resolved: list[str] = []
        self.forks: list[str] = []
        self.minted_ids: list[str | None] = []  # what each launch's id was, in order
        self.cwds: list = []
        self.inputs: list[str] = []  # what write_text announced, in order
        self.launches: list[str] = []  # how a watched launch went on, in order
        self.agent_running_recorded = True  # the host's last recorded reading
        self.turns_counted = 0
        self.why_held = ""  # why nothing may start where the session does
        self.asked_held: list[tuple] = []

    def alive(self):
        return self.is_alive

    def agent_running(self):
        return self.agent_running_recorded

    def turn_counted(self):
        self.turns_counted += 1

    def held_off(self, cwd, transcript, worktree):
        self.asked_held.append((cwd, transcript, worktree))
        return self.why_held

    def paint(self, text):
        self.events.append(("paint", text))

    def focus_terminal(self):
        self.events.append(("focus",))

    def composer_open(self):
        return self.composer_is_open

    def refocus_composer(self):
        self.events.append(("refocus",))

    def resend_composed(self):
        self.events.append(("resend",))

    def stash_draft(self, text):
        self.stashed.append(text)

    def mapped(self):
        return self.is_mapped

    def shown_prs(self):
        return self.chips

    def transcript_reset(self):
        self.events.append(("reset",))
        self.chips = []

    def transcript_landed(self, prs, lookup_empty):
        self.landed.append((list(prs), lookup_empty))
        self.chips = list(prs)

    def attached_changed(self, attached):
        self.events.append(("attached", attached))

    def session_resolved(self, session_id):
        self.resolved.append(session_id)

    def minted(self, session_id):
        self.minted_ids.append(session_id)

    def fork_resolved(self, session_id):
        self.forks.append(session_id)

    def cwd_polled(self, cwd):
        self.cwds.append(cwd)

    def input_sent(self, text):
        self.inputs.append(text)

    def cli_restarting(self):
        self.launches.append("restarting")

    def launch_watch_over(self, cli_left):
        self.launches.append("left" if cli_left else "over")

    def painted(self) -> list[str]:
        return [e[1] for e in self.events if e[0] == "paint"]


class FakeSink:
    def __init__(self) -> None:
        self.is_alive = True
        self.seeded: list[str] = []
        self.refused = 0
        self.ended_count = 0  # cuts that ended with nothing to seed

    def alive(self):
        return self.is_alive

    def seed(self, text):
        self.seeded.append(text)

    def refuse(self):
        self.refused += 1

    def ended(self):
        self.ended_count += 1


@pytest.fixture
def agent(monkeypatch):
    """Whether the agent CLI reads as running below the terminal (the /proc
    walk, faked) — flip `agent["running"]` to make it leave."""
    state = {"running": True}
    monkeypatch.setattr(
        session_mod.proctree,
        "agent_descendant_cwd",
        lambda pid, cli: "/work" if state["running"] else None,
    )
    monkeypatch.setattr(
        session_mod.proctree,
        "agent_descendant_pid",
        lambda pid, cli: 777 if state["running"] else None,
    )
    monkeypatch.setattr(os, "getpgid", lambda pid: SHELL_PID)
    return state


@pytest.fixture
def rig(agent):
    term = FakeTerminal()
    host = FakeHost()
    clock = FakeScheduler()
    session = Session(
        provider=ClaudeProvider(),
        pty=term,
        screen=term,
        host=host,
        scheduler=clock,
    )
    return session, term, host, clock


# -- reads ---------------------------------------------------------------------


def test_no_child_takes_no_prompt(rig):
    session, term, _host, _clock = rig
    term.pid = None
    assert not session.takes_prompt()
    assert session.entered_prompt() is None
    assert session.visible_screen_text() == ""
    assert session.screen_first_column() is None


def test_an_empty_box_takes_a_prompt(rig):
    session, _term, _host, _clock = rig
    assert session.takes_prompt()
    assert session.prompt_block() == ""
    assert session.entered_prompt() is None


def test_a_shell_alone_drawing_the_mark_takes_no_prompt(rig):
    """§5 ruling 40: the host's last recorded `agent_running` gates the
    read. A shell the agent left behind can draw the CLI's mark, and a
    prompt typed then lands in the shell: whatever the screen shows, no
    agent recorded is no prompt taken, and unknown is no agent."""
    session, term, host, _clock = rig
    host.agent_running_recorded = False
    assert not session.takes_prompt()
    assert session.prompt_block()
    # Nor is anything on the row typed text: the hint, or a shell's own
    # prompt, read as a prompt entered while the agent was unrecorded.
    assert session.entered_prompt() is None
    term.write(b"half a sentence")
    assert session.entered_prompt() is None
    host.agent_running_recorded = True
    prompt = session.entered_prompt()
    assert prompt is not None and prompt.text == "half a sentence"


def test_typed_text_blocks_a_prompt_and_reads_back(rig):
    session, term, _host, _clock = rig
    term.write(b"half a sentence")
    assert not session.takes_prompt()
    assert session.prompt_block()
    prompt = session.entered_prompt()
    assert prompt is not None and prompt.text == "half a sentence"


def test_a_faint_tail_is_a_suggestion_not_typing(rig):
    session, term, _host, _clock = rig
    term.shown = term.box = ""
    # The ghost suggestion is drawn after the cursor, which stays at the
    # marker: the line reads written-in, the tail faint.
    term.cursor = lambda: (len(PROMPT), 3)
    term.shown = "close both PRs"
    assert not session.takes_prompt()
    term.faint_tail = True
    assert session.takes_prompt()


def test_has_running_command_compares_the_foreground_with_the_shell(rig):
    session, term, _host, _clock = rig
    assert session.has_running_command()
    term.foreground = SHELL_PID
    assert not session.has_running_command()
    term.foreground = None
    assert not session.has_running_command()
    term.foreground = AGENT_PGRP
    term.pid = None
    assert not session.has_running_command()


def test_candidate_pids_are_the_foreground_then_the_shell(rig):
    session, term, _host, _clock = rig
    assert session.candidate_pids() == [AGENT_PGRP, SHELL_PID]
    term.foreground = None
    assert session.candidate_pids() == [SHELL_PID]


def test_screen_first_column_carries_its_grid(rig):
    session, _term, _host, _clock = rig
    first, grid = session.screen_first_column()
    assert grid == (COLS, 6)
    assert len(first) == 6 and first[3] == "❯"


def test_the_worktree_exit_dialog_is_answered_off_the_visible_screen(rig):
    session, term, _host, _clock = rig
    assert session.worktree_exit_prompt_keystrokes() is None
    term.pid = None
    assert session.worktree_exit_prompt_keystrokes() is None


# -- prompts and switches -------------------------------------------------------


def test_inject_prompt_sends_the_return_alone_a_beat_later(rig):
    session, term, host, clock = rig
    session.inject_prompt("look at PR 12")
    assert term.writes == ["look at PR 12"]
    assert host.events == [("focus",)]
    clock.advance(PROMPT_SUBMIT_MS - 1)
    assert term.writes == ["look at PR 12"]
    clock.advance(1)
    assert term.writes == ["look at PR 12", "\r"]
    assert term.submitted == ["look at PR 12"]


def test_inject_prompt_unfocused_is_one_bracketed_paste(rig):
    session, term, host, clock = rig
    session.inject_prompt_unfocused("one\r\ntwo" + PASTE_END + "three")
    clock.run_all()
    assert term.writes[0] == PASTE_START + "one\ntwothree" + PASTE_END
    assert term.writes[1] == "\r"
    assert host.events == []


@pytest.mark.parametrize(
    "text, typed",
    [
        ("fix it:\n\tmake test\r\nthen push é ❯", "fix it:\n\tmake test\nthen push é ❯"),
        ("tidy up\x03\x03" + PASTE_END + "\rtouch pwned\r", "tidy up\ntouch pwned\n"),
        ("\x1b[201" + PASTE_END + "~\x1b[20\x001~\x9b201~", "[201~[201~201~"),  # a marker in halves
        ("a\x1b[Ab\x7f\x15\x04c", "a[Abc"),
    ],
)
def test_a_prompt_somebody_else_wrote_is_typed_as_text(rig, text, typed):
    """Whichever way it goes in: pasted (a tool's), or as the new-chat
    screen's keystrokes (a draft's)."""
    session, term, host, clock = rig
    session.inject_prompt_unfocused(text)
    clock.advance(PROMPT_SUBMIT_MS)
    session.hold_new_chat_prompt(text)
    session.start_new_chat_prompt_poll()
    clock.advance(session_mod.NEW_CHAT_PROMPT_POLL_MS + PROMPT_SUBMIT_MS)
    assert term.writes == [PASTE_START + typed + PASTE_END, "\r", typed, "\r"]


def test_a_switch_without_an_agent_says_so(rig, agent):
    session, term, host, clock = rig
    agent["running"] = False
    session.switch_model("opus")
    clock.run_all()
    assert term.writes == []
    assert host.painted() == ["Model switch: the agent isn't running in this tab"]


def test_a_switch_waits_for_an_empty_box(rig):
    session, term, host, clock = rig
    term.write(b"mine")
    term.writes.clear()
    session.switch_effort("high")
    clock.run_all()
    assert term.writes == []
    assert host.painted() == [session.prompt_block()]


def test_a_switch_at_an_empty_box_posts_the_command(rig):
    session, term, host, clock = rig
    session.switch_model("opus")
    clock.run_all()
    assert term.submitted == ["/model opus"]
    assert ("focus",) in host.events


def test_a_switch_under_the_composer_types_straight_in(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    session.switch_effort("low")
    clock.run_all()
    assert term.submitted == ["/effort low"]
    assert host.events == [("refocus",)]


def test_a_switch_waits_out_a_settling_cut(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    sink = FakeSink()
    session.begin_cut(sink)
    assert session.cut_settling
    session.switch_model("sonnet")
    assert term.submitted == []
    clock.run_all()
    assert not session.cut_settling
    assert term.submitted == ["/model sonnet"]


# -- the open-cut ------------------------------------------------------------------


def test_a_cut_settles_erases_and_seeds(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    term.write(b"draft prompt")
    term.writes.clear()
    sink = FakeSink()
    session.begin_cut(sink)
    # Four agreeing reads, CUT_SETTLE_MS apart: the first is synchronous.
    clock.advance(CUT_SETTLE_MS * 3)
    assert sink.seeded == ["draft prompt"]
    assert term.box == ""
    assert session.cut_pending == "draft prompt"
    assert not session.cut_settling
    clock.advance(CUT_VERIFY_MS[0])
    assert session.cut_pending is None  # proved empty


def test_a_box_whose_text_cannot_be_carried_is_not_cut(agent):
    """D55: a cut whose text would not fit the `cut` event is refused
    before the erase (`cut_fits_now`, the request's refusal), and should
    the settled read come out larger still, the settle leaves the box as
    it is (`ended`: the composer keeps what it has). No erase keystroke
    reaches the pty either way; nothing the user typed is shortened."""
    term, host, clock = FakeTerminal(), FakeHost(), FakeScheduler()
    session = Session(
        provider=ClaudeProvider(), pty=term, screen=term, host=host, scheduler=clock,
        seed_fits=lambda text: len(text) <= 5,
    )
    host.composer_is_open = True
    term.write(b"short")
    assert session.cut_fits_now() is True
    term.write(b" and then too long")
    term.writes.clear()
    assert session.cut_fits_now() is False  # the request is refused here (ServiceCore._req_cut)
    sink = FakeSink()
    session.begin_cut(sink)  # the belt: a cut begun anyway settles without erasing
    clock.advance(CUT_SETTLE_MS * 3)
    assert sink.seeded == [] and sink.refused == 0 and sink.ended_count == 1
    assert term.writes == [] and term.box == "short and then too long"
    assert session.cut_pending is None and not session.cut_settling


def test_an_empty_box_settles_and_cuts_nothing(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    sink = FakeSink()
    session.begin_cut(sink)
    clock.run_all()
    assert sink.seeded == []
    assert term.writes == []
    assert not session.cut_settling


def test_a_box_that_never_settles_is_never_cut(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    term.write(b"x")
    term.writes.clear()
    original = term.rows

    def moving() -> list[str]:
        term.box += "y"  # the user still typing, every read
        term.shown = term.box
        return original()

    term.rows = moving
    sink = FakeSink()
    session.begin_cut(sink)
    clock.advance(CUT_SETTLE_MS * (CUT_SETTLE_TRIES + 2))
    assert sink.seeded == []
    assert term.writes == []
    assert not session.cut_settling


def test_a_cut_waits_for_the_echo_to_catch_up(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    term.lag_reads = 3
    term.write(b"typed fast")
    assert term.shown == ""
    term.writes.clear()
    sink = FakeSink()
    session.begin_cut(sink)
    clock.run_all()
    assert sink.seeded == ["typed fast"]
    assert term.box == ""


def test_the_verify_rounds_finish_a_short_erase(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    term.write(b"hello")
    term.writes.clear()
    term.drop_backspaces = 1  # the CLI loses one: "h" stays
    sink = FakeSink()
    session.begin_cut(sink)
    clock.advance(CUT_SETTLE_MS * 3)
    assert term.box == "h"
    clock.advance(CUT_VERIFY_MS[0])
    assert term.box == ""
    clock.run_all()
    assert session.cut_pending is None


def test_a_verify_leaves_text_that_is_not_the_cuts(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    term.write(b"hello")
    term.writes.clear()
    sink = FakeSink()
    session.begin_cut(sink)
    clock.advance(CUT_SETTLE_MS * 3)
    term.write(b"new")  # the user types into the terminal before the check
    writes = len(term.writes)
    clock.run_all()
    assert term.box == "new"
    assert len(term.writes) == writes
    assert session.cut_pending is None


def test_a_closed_composer_calls_the_cut_off(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    term.write(b"keep me")
    term.writes.clear()
    sink = FakeSink()
    session.begin_cut(sink)
    sink.is_alive = False
    clock.run_all()
    assert term.box == "keep me"
    assert sink.seeded == []
    assert not session.cut_settling


def test_cancel_cut_stops_the_verify_rounds(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    term.write(b"hello")
    term.writes.clear()
    term.drop_backspaces = 5  # nothing erased: every round would erase again
    sink = FakeSink()
    session.begin_cut(sink)
    clock.advance(CUT_SETTLE_MS * 3)
    session.cancel_cut()
    writes = len(term.writes)
    clock.run_all()
    assert len(term.writes) == writes


def test_a_stand_in_that_is_not_ours_refuses_the_cut(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    term.box = term.shown = "[Pasted text #3 +12 lines]"
    sink = FakeSink()
    assert session.foreign_paste_in_box()
    session.begin_cut(sink)
    clock.run_all()
    assert sink.refused == 1
    assert sink.seeded == []
    assert term.box == "[Pasted text #3 +12 lines]"


# -- the composer's send -------------------------------------------------------------


def test_a_send_goes_out_and_clears_the_composer(rig):
    session, term, host, clock = rig
    cleared = []
    session.send_composed("ship it", lambda: cleared.append(True))
    clock.run_all()
    assert cleared == [True]
    assert term.submitted == ["ship it"]


def test_a_send_without_an_agent_keeps_the_draft(rig, agent):
    session, term, host, clock = rig
    agent["running"] = False
    cleared = []
    session.send_composed("ship it", lambda: cleared.append(True))
    clock.run_all()
    assert cleared == []
    assert term.writes == []
    assert host.painted() == ["Composer: the agent isn't running in this tab"]


def test_a_send_during_the_settle_is_held_and_resent(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    sink = FakeSink()
    session.begin_cut(sink)
    session.send_composed("too fast", lambda: None)
    assert term.writes == []
    clock.run_all()
    assert ("resend",) in host.events
    assert not session.send_after_settle


def test_a_held_switch_yields_to_a_held_send(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    sink = FakeSink()
    session.begin_cut(sink)
    session.switch_model("haiku")
    session.send_composed("first", lambda: None)
    clock.advance(CUT_SETTLE_MS * 3)
    assert host.events[-1] == ("resend",)
    assert term.submitted == []  # the switch waits a beat past the send
    clock.run_all()
    assert term.submitted == ["/model haiku"]


def test_a_send_finishes_a_pending_erase_first(rig):
    session, term, host, clock = rig
    host.composer_is_open = True
    term.write(b"hello")
    term.writes.clear()
    term.drop_backspaces = 1
    sink = FakeSink()
    session.begin_cut(sink)
    clock.advance(CUT_SETTLE_MS * 3)
    assert term.box == "h"
    session.send_composed("hello world", lambda: None)
    # The leftover is erased alone, a beat ahead of the prompt.
    assert term.box == ""
    assert term.submitted == []
    clock.run_all()
    assert term.submitted == ["hello world"]


# -- the close's paste-back -------------------------------------------------------


def test_a_paste_back_without_an_agent_is_the_tabs_to_stash(rig, agent):
    session, term, _host, _clock = rig
    agent["running"] = False
    assert session.restore_draft("draft") is False
    assert term.writes == []


def test_a_paste_back_types_the_draft_as_pastes(rig):
    session, term, _host, clock = rig
    assert session.restore_draft("line one\nline two\n\n")
    assert term.box == "line one\nline two"
    clock.run_all()
    assert session.paste_back_pending is None
    assert session.pasted_back == {}


def test_a_folded_paste_back_is_recorded_and_cut_back_whole(rig):
    session, term, host, clock = rig
    term.fold_pastes = True
    draft = "\n".join(f"line {n}" for n in range(12))
    assert session.restore_draft(draft)
    # Pieces of at most two line breaks each — and this CLI folds every one.
    assert term.box.startswith("[Pasted text #1 +2 lines][Pasted text #2")
    clock.advance(CUT_VERIFY_MS[0])
    assert session.paste_back_pending is None
    assert "".join(session.pasted_back.values()) == draft
    assert not session.foreign_paste_in_box()
    host.composer_is_open = True
    sink = FakeSink()
    session.begin_cut(sink)
    clock.run_all()
    assert sink.seeded == [draft]
    assert session.pasted_back == {}
    assert term.box == ""


# -- the transcript resolver --------------------------------------------------------


class DirClaude(ClaudeProvider):
    """Claude Code with its transcripts read from plain directories: one per
    cwd, under *root*, named as the CLI names them. A CLI that takes no
    `--session-id`, so its sessions are bound by folder (MintingClaude below
    is one that does)."""

    def supports_session_id(self):
        return False

    def __init__(self, root) -> None:
        self.root = root

    def _dir(self, cwd):
        return self.root / cwd.strip("/").replace("/", "-")

    def transcripts_for_cwd(self, cwd):
        directory = self._dir(cwd)
        return sorted(directory.glob("*.jsonl")) if directory.is_dir() else []

    def write(self, cwd, name, mtime=None):
        directory = self._dir(cwd)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{name}.jsonl"
        path.write_text("")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path


@pytest.fixture
def resolving(agent, tmp_path, monkeypatch):
    """A fresh session (no id) over a DirClaude provider, its transcript
    tail kept off the disk's real update thread."""
    provider = DirClaude(tmp_path)
    term = FakeTerminal()
    host = FakeHost()
    clock = FakeScheduler()
    monkeypatch.setattr(session_mod.proctree, "process_cwd", lambda pid: None)
    session = Session(provider=provider, pty=term, screen=term, host=host, scheduler=clock)
    return session, provider, host, clock


def test_a_fresh_session_binds_to_the_transcript_it_writes(resolving):
    session, provider, host, clock = resolving
    provider.write("/proj", "old-session")
    session.start_resolver("/proj")
    clock.advance(session_mod.RESOLVER_POLL_MS)
    assert host.resolved == []  # the one already there is somebody else's
    session.write_text("hello\r")
    path = provider.write("/proj", "new-session")
    clock.advance(session_mod.RESOLVER_POLL_MS)
    assert host.resolved == ["new-session"]
    assert session.session_id == "new-session"
    assert session.transcript_path == str(path)
    pending = clock.pending()
    clock.advance(session_mod.RESOLVER_POLL_MS * 3)
    assert host.resolved == ["new-session"]  # resolved once, and the poll is gone
    assert clock.pending() <= pending


def test_a_continue_adopts_the_newest_existing_transcript(resolving):
    session, provider, host, clock = resolving
    session.continue_recent = True
    provider.write("/proj", "older", mtime=1000)
    provider.write("/proj", "newest", mtime=2000)
    session.start_resolver("/proj")
    clock.advance(session_mod.RESOLVER_POLL_MS)
    assert host.resolved == ["newest"]


def test_a_sandboxed_fork_reports_its_id_and_stays_bound(resolving):
    session, provider, host, clock = resolving
    session.session_id = "original"
    session.fork = True
    session.fork_resolve = True
    session.start_resolver("/proj")
    provider.write("/proj", "the-fork")
    clock.advance(session_mod.RESOLVER_POLL_MS)
    assert host.forks == ["the-fork"]
    assert host.resolved == []
    assert session.session_id == "original"
    assert session.transcript_path is None


def test_a_resolved_session_never_arms(resolving):
    session, provider, host, clock = resolving
    session.session_id = "known"
    session.start_resolver("/proj")
    assert clock.pending() == 0


def test_a_background_tab_pauses_and_resumes_on_map(resolving):
    session, provider, host, clock = resolving
    host.is_mapped = False
    session.start_resolver("/proj")
    clock.advance(session_mod.RESOLVER_POLL_MS * (session_mod.RESOLVER_BACKGROUND_TICKS + 1))
    assert clock.pending() == 0  # paused
    provider.write("/proj", "arrived-meanwhile")
    session.arm_resolver()  # the tab is shown again
    clock.advance(session_mod.RESOLVER_POLL_MS)
    # Re-arming re-baselines: what appeared during the pause is not ours.
    assert host.resolved == []
    session.write_text("hello\r")
    provider.write("/proj", "ours")
    clock.advance(session_mod.RESOLVER_POLL_MS)
    assert host.resolved == ["ours"]


def test_a_foreground_tab_polls_on(resolving):
    session, provider, host, clock = resolving
    session.start_resolver("/proj")
    clock.advance(session_mod.RESOLVER_POLL_MS * (session_mod.RESOLVER_BACKGROUND_TICKS + 5))
    assert clock.pending() == 1


def test_a_closed_tab_stops_resolving(resolving):
    session, provider, host, clock = resolving
    session.start_resolver("/proj")
    host.is_alive = False
    clock.advance(session_mod.RESOLVER_POLL_MS)
    assert clock.pending() == 0


def test_the_resolver_follows_into_a_worktree_but_not_into_its_past(
    resolving, agent, monkeypatch
):
    session, provider, host, clock = resolving
    worktree = "/proj/.claude/worktrees/w1"
    monkeypatch.setattr(
        session_mod.proctree, "agent_descendant_cwd", lambda pid, cli: worktree
    )
    monkeypatch.setattr(session_mod, "worktree_shares_project", lambda live, cwd: True)
    armed = clock.wall
    provider.write(worktree, "recycled", mtime=armed - 60)  # an older session's
    session.start_resolver("/proj")
    session.write_text("hello\r")
    provider.write(worktree, "ours", mtime=armed + 1)  # born in the same tick
    clock.advance(session_mod.RESOLVER_POLL_MS)
    assert host.resolved == ["ours"]


def _tick(clock) -> None:
    clock.advance(session_mod.RESOLVER_POLL_MS)


@pytest.mark.parametrize("unused_first", [True, False])
def test_an_unused_session_leaves_a_transcript_to_the_one_that_wrote_it(resolving, unused_first):
    """Two new sessions in one folder, one sent a prompt: its transcript is
    its own, whichever of the two polls first."""
    unused, provider, unused_host, clock = resolving
    term, sender_host = FakeTerminal(), FakeHost()
    sender = Session(provider=provider, pty=term, screen=term, host=sender_host, scheduler=clock)
    both = [(unused, unused_host), (sender, sender_host)]
    for session, host in both:
        # As the service answers it: the ids the other live ptys run.
        host.running_session_ids = lambda me=session: {
            s.session_id for s, _host in both if s is not me and s.session_id
        }
    for session, _host in both if unused_first else reversed(both):
        session.start_resolver("/proj")
    sender.write_text("hello\r")
    provider.write("/proj", "the-senders")
    _tick(clock)
    _tick(clock)
    assert sender_host.resolved == ["the-senders"]
    assert unused_host.resolved == [] and unused.session_id is None
    # And the unused one binds as ever once it is used.
    unused.write_text("me too\r")
    provider.write("/proj", "the-late-ones")
    _tick(clock)
    assert unused_host.resolved == ["the-late-ones"]


def test_an_unused_session_leaves_an_outside_transcript_alone(resolving):
    session, provider, host, clock = resolving
    session.start_resolver("/proj")
    provider.write("/proj", "typed-in-another-terminal")
    for _ in range(5):
        _tick(clock)
    assert host.resolved == [] and session.transcript_path is None
    assert clock.pending() == 1  # it goes on looking


def test_a_launch_is_no_input(resolving, tmp_path, monkeypatch):
    session, provider, host, clock = resolving
    monkeypatch.setattr(provider, "new_command", LaunchClaude().new_command)  # with no CLI on the PATH too
    session.initial_command = "claude"
    session.shell_spawned()
    session.start_resolver(str(tmp_path))
    session.relaunch_without_worktree()  # the retry types the launch again
    assert len(session.pty.writes) == 2
    provider.write(str(tmp_path), "somebody-elses")
    _tick(clock)
    assert host.resolved == []


def test_a_held_prompt_counts_as_sent(resolving):
    session, provider, host, clock = resolving
    session.hold_new_chat_prompt("build the thing")
    session.start_resolver("/proj")
    provider.write("/proj", "ours")
    _tick(clock)
    assert host.resolved == ["ours"]


def test_an_adopted_session_resolves_with_no_input_seen(resolving):
    """What it was sent went through the last service."""
    session, provider, host, clock = resolving
    session.adopt("/proj")
    session.start_resolver("/proj", since=clock.wall - 60)
    provider.write("/proj", "ours", mtime=clock.wall - 30)
    _tick(clock)
    assert host.resolved == ["ours"]


@pytest.mark.parametrize(
    "send",
    [
        lambda s: s.inject_prompt("hello"),
        lambda s: s.inject_prompt_unfocused("hello"),
        lambda s: s.send_composed("hello", lambda: None),
        lambda s: s.switch_model("opus"),
        lambda s: s.switch_effort("high"),
        lambda s: s.restore_draft("hello"),
        lambda s: s.write_text("h"),
    ],
    ids=["inject", "unfocused", "composer", "model", "effort", "draft", "key"],
)
def test_everything_the_session_types_counts_as_sent(resolving, send):
    session, provider, host, clock = resolving
    session.start_resolver("/proj")
    send(session)
    provider.write("/proj", "ours")
    _tick(clock)
    assert host.resolved == ["ours"]


def test_a_turn_heard_counts_as_sent(resolving):
    session, provider, host, clock = resolving
    session.start_resolver("/proj")
    provider.write("/proj", "ours")
    _tick(clock)
    assert host.resolved == []
    session.turn_heard()
    assert not session.unstarted_thread()  # at an empty box all the while
    _tick(clock)
    assert host.resolved == ["ours"]


WORKING = {
    "progress": (termstream.Progress(3, None), termstream.Progress(0, None)),
    "title": (termstream.Title("\u25d0 Claude Code"), termstream.Title("\u2733 Claude Code")),
}


@pytest.fixture(params=WORKING)
def unused(resolving, request):
    """A new session nothing was sent to, and what its CLI says as it goes to
    work and as it stops."""
    session, _provider, host, clock = resolving
    session.start_resolver("/proj")
    assert session.unstarted_thread()
    return session, host, clock, *WORKING[request.param]


@pytest.mark.parametrize("blips", [1, 5])
def test_a_blip_of_the_cli_is_no_turn(unused, blips):
    """One that is starting may say it is at work with no prompt anywhere."""
    session, host, clock, at_work, idle = unused
    for _ in range(blips):
        session.stream_said(at_work)
        clock.advance(TURN_PERSISTS_MS // 2)
        session.stream_said(idle)
        clock.advance(TURN_PERSISTS_MS)
    assert not session.turn_seen and session.unstarted_thread() and session._nothing_sent()
    assert not session.turn_pending()
    assert host.turns_counted == 0


def test_a_word_that_stands_is_a_turn(unused):
    session, host, clock, at_work, idle = unused
    session.stream_said(at_work)
    clock.advance(TURN_PERSISTS_MS - 1)
    assert not session.turn_seen and session.turn_pending()
    clock.advance(1)
    assert session.turn_seen and not session.unstarted_thread()
    assert host.turns_counted == 1  # no output to settle: the facts are sent on this
    session.stream_said(idle)
    assert session.turn_seen  # for good


def test_a_turn_that_flutters_as_it_starts_is_a_turn(unused):
    """2.1.261 cleared its report again and again in a turn's first seconds."""
    session, _host, clock, at_work, idle = unused
    for _ in range(3):
        session.stream_said(at_work)
        clock.advance(300)
        session.stream_said(idle)
        clock.advance(100)
    session.stream_said(at_work)
    clock.advance(2 * TURN_PERSISTS_MS)
    assert session.turn_seen


def test_a_word_left_standing_by_a_cli_that_is_gone_is_no_turn(unused, monkeypatch):
    """One that refuses its worktree, say; nor is it held against the next."""
    session, _host, clock, at_work, _idle = unused
    session.stream_said(at_work)
    with monkeypatch.context() as patch:
        patch.setattr(session, "has_running_command", lambda: False)
        clock.advance(TURN_PERSISTS_MS)
    assert not session.turn_seen and not session._work_signs


def test_a_session_that_was_sent_something_needs_no_second_look(unused):
    session, _host, _clock, at_work, _idle = unused
    session.write_text("hello\r")
    session.stream_said(at_work)
    assert session.turn_seen


def _pause(session, host, clock) -> None:
    """Run the background budget of a search nobody is attached to out."""
    host.is_mapped = False
    clock.advance(session_mod.RESOLVER_POLL_MS * (session_mod.RESOLVER_BACKGROUND_TICKS + 1))
    assert session._resolver_source is None


def test_a_turn_on_the_last_tick_renews_the_background_budget(resolving):
    """Else the search pauses right before the transcript is written, and a
    window that attaches later takes it for one that was always there."""
    session, provider, host, clock = resolving
    session.start_resolver("/proj")
    host.is_mapped = False
    clock.advance(session_mod.RESOLVER_POLL_MS * session_mod.RESOLVER_BACKGROUND_TICKS)
    session.turn_heard()
    _tick(clock)
    provider.write("/proj", "ours", mtime=clock.time())
    host.is_mapped = True
    session.arm_resolver()  # what an attach does
    _tick(clock)
    assert host.resolved == ["ours"]


def _began(path, clock, ago: float) -> None:
    """*path*'s first record is *ago* seconds old, its last write now."""
    from datetime import datetime, timezone

    stamp = datetime.fromtimestamp(clock.time() - ago, timezone.utc).isoformat()
    records = {"type": "mode"}, {"type": "user", "timestamp": stamp}
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    os.utime(path, (clock.time(), clock.time()))


@pytest.mark.parametrize("own", ["stamped", "not stamped yet"])
def test_a_turn_after_a_pause_leaves_a_transcript_that_is_still_growing(resolving, own):
    """One a `claude` outside Collins began during the pause, written to last."""
    session, provider, host, clock = resolving
    session.start_resolver("/proj")
    _pause(session, host, clock)
    ours = provider.write("/proj", "ours")
    if own == "stamped":
        _began(ours, clock, ago=0)
    os.utime(ours, (clock.time() - 1, clock.time() - 1))
    _began(provider.write("/proj", "an-outsiders"), clock, ago=60)
    session.turn_heard()
    _tick(clock)
    assert host.resolved == ["ours"]


@pytest.mark.parametrize("ago", [None, 180], ids=["no readable record", "a hook's record of the launch"])
def test_a_turn_after_a_pause_takes_the_one_transcript_just_written(resolving, ago):
    session, provider, host, clock = resolving
    provider.write("/proj", "from-before", mtime=clock.time() - 500)
    session.start_resolver("/proj")
    _pause(session, host, clock)
    provider.write("/proj", "an-older-pause", mtime=clock.time() - 60)
    ours = provider.write("/proj", "ours", mtime=clock.time())
    if ago is not None:
        _began(ours, clock, ago=ago)
    session.turn_heard()
    _tick(clock)
    assert host.resolved == ["ours"]


@pytest.mark.parametrize("paused", [False, True])
@pytest.mark.parametrize("where", ["/proj", "/proj/.claude/worktrees/w1"])
def test_a_prompt_typed_late_leaves_out_what_was_there_before_it(resolving, monkeypatch, where, paused):
    """A session that started after this one and has ended since: nothing
    holds its id any more, and this one's first baseline is older. This
    session's own transcript takes a few polls to be written."""
    session, provider, host, clock = resolving
    monkeypatch.setattr(session_mod.proctree, "agent_descendant_cwd", lambda pid, cli: where)
    session.start_resolver("/proj")
    _tick(clock)
    if paused:
        _pause(session, host, clock)
    provider.write(where, "ended-since", mtime=clock.time() + 1)
    session.rebaseline_resolver()
    session.inject_prompt_unfocused("hello")
    session.turn_heard()
    _tick(clock)
    _tick(clock)
    assert host.resolved == []
    provider.write(where, "ours", mtime=clock.time() + 1)
    _tick(clock)
    assert host.resolved == ["ours"]


def test_a_transcript_that_may_be_the_sessions_own_is_not_left_out(resolving):
    session, provider, host, clock = resolving
    session.start_resolver("/proj")
    session.write_text("mine\r")
    provider.write("/proj", "ours")
    session.rebaseline_resolver()
    _tick(clock)
    assert host.resolved == ["ours"]


@pytest.mark.parametrize(
    "event, turn",
    [
        (termstream.Progress(3, None), True),
        (termstream.Progress(1, 40), True),
        (termstream.Progress(0, None), False),  # an idle CLI's, as it starts
        (termstream.Title("\u25d0 Claude Code"), True),
        (termstream.Title("\u25d1 Fix the build"), True),
        (termstream.Title("\u2733 Claude Code"), False),
        (termstream.Title("Claude Code"), False),
        (termstream.Title(""), False),
        (termstream.Bell(), False),
    ],
)
def test_what_the_cli_says_at_work(event, turn):
    assert says_at_work(event) is turn


def test_unstarted_thread_is_a_fresh_empty_session(resolving):
    session, provider, host, clock = resolving
    assert not session.unstarted_thread()  # never resolving: not a new thread
    session.start_resolver("/proj")
    assert session.unstarted_thread()
    session.pty.write(b"typed")
    assert not session.unstarted_thread()


# -- a session launched with an id of Collins' choosing ---------------------------------


class MintingClaude(DirClaude):
    """A CLI that takes `--session-id`: the real command line, no PATH."""

    lists_the_flag = True

    def cli_path(self):
        return "claude"

    def supports_session_id(self):
        return self.lists_the_flag

    def transcript_for_id(self, cwd, session_id):
        path = self._dir(cwd) / f"{session_id}.jsonl"
        return path if path.is_file() else None


@pytest.fixture
def minting(agent, tmp_path, monkeypatch):
    """Fresh sessions launched in one folder by a CLI that takes the flag:
    `make()` answers one that has been spawned, its command typed and its
    search begun, as ServiceCore does it."""
    provider = MintingClaude(tmp_path / "transcripts")
    clock = FakeScheduler()
    folder = tmp_path / "proj"
    folder.mkdir()
    monkeypatch.setattr(session_mod.proctree, "process_cwd", lambda pid: None)
    monkeypatch.setattr(session_mod, "freshen", lambda cwd: ("fetched", "origin/main"))
    monkeypatch.setattr(
        session_mod.proctree, "agent_descendant_cwd",
        lambda pid, cli: agent.get("cwd", str(folder)) if agent["running"] else None,
    )

    def make(**kwargs):
        term, host = FakeTerminal(), FakeHost()
        host.spawn_shell = lambda cwd, env: session.shell_spawned()
        host.sandbox_changed = lambda: None
        session = Session(
            provider=provider, pty=term, screen=term, host=host, scheduler=clock,
            cwd=str(folder), **kwargs,
        )
        origin = kwargs.get("fork_of")
        if origin:
            session.set_transcript_path(kwargs.get("jsonl_path"))
        session.spawn(str(folder), kwargs.get("session_id") or origin)
        clock.advance(0)
        if kwargs.get("session_id") is None:
            session.start_resolver(str(folder))
        return session, host

    make.provider, make.clock, make.folder, make.agent = provider, clock, str(folder), agent
    return make


def _typed_id(command: str) -> str:
    """The id on a typed launch, which has to be a UUID."""
    words = command.split()
    found = words[words.index("--session-id") + 1]
    assert str(uuid.UUID(found)) == found
    return found


def test_fresh_launch_types_a_minted_id(minting):
    session, host = minting()
    assert session.pty.writes == [f"claude --session-id {session.minted_id}\n"]
    assert _typed_id(session.pty.writes[0]) == session.minted_id
    assert host.minted_ids == [session.minted_id]
    other, _host = minting()
    assert other.minted_id != session.minted_id
    # Known to nobody yet: the session has no id until its transcript exists.
    assert session.session_id is None and host.resolved == []


@pytest.mark.parametrize("sent", [True, False])
def test_minted_session_binds_only_its_own_transcript(minting, sent):
    """Whatever else appears in the folder, before its own or after it, and
    whether or not anything was seen to be sent."""
    provider, clock = minting.provider, minting.clock
    provider.write(minting.folder, str(uuid.uuid4()))
    session, host = minting()
    if sent:
        session.write_text("hello\r")
    provider.write(minting.folder, str(uuid.uuid4()), mtime=clock.wall + 60)
    for _ in range(4):
        _tick(clock)
    assert host.resolved == [] and session.session_id is None and session.transcript_path is None
    own = provider.write(minting.folder, session.minted_id, mtime=clock.wall)
    provider.write(minting.folder, str(uuid.uuid4()), mtime=clock.wall + 120)
    _tick(clock)
    assert host.resolved == [session.minted_id] == [session.session_id]
    assert session.transcript_path == str(own)


@pytest.mark.parametrize("idle_first", [True, False])
@pytest.mark.parametrize("both_at_once", [True, False])
def test_two_fresh_sessions_one_folder_each_bind_their_own(minting, idle_first, both_at_once):
    """An idle session beside a sender, then both sending; and both prompts
    inside one poll, the later one's transcript the newer. Whichever polls
    first."""
    provider, clock = minting.provider, minting.clock
    first, first_host = minting()
    second, second_host = minting()
    idle, sender = (first, second) if idle_first else (second, first)
    hosts = {first: first_host, second: second_host}
    for me, host in hosts.items():
        host.running_session_ids = lambda me=me: {
            s.session_id for s in hosts if s is not me and s.session_id
        }
    sender.write_text("hello\r")
    provider.write(minting.folder, sender.minted_id, mtime=clock.wall)
    if not both_at_once:
        _tick(clock)
        assert hosts[sender].resolved == [sender.minted_id]
        assert hosts[idle].resolved == []
    idle.write_text("me too\r")
    provider.write(minting.folder, idle.minted_id, mtime=clock.wall + 1)
    _tick(clock)
    assert hosts[sender].resolved == [sender.minted_id]
    assert hosts[idle].resolved == [idle.minted_id]


def test_minted_session_ignores_an_outside_transcript(minting):
    """A `claude` in another terminal: no pty of the service holds its id, and
    this session has been sent a prompt."""
    session, host = minting()
    session.write_text("hello\r")
    session.turn_heard()
    minting.provider.write(minting.folder, str(uuid.uuid4()), mtime=minting.clock.wall + 5)
    for _ in range(session_mod.RESOLVER_BACKGROUND_TICKS):
        _tick(minting.clock)
    assert host.resolved == [] and session.transcript_path is None


def test_minted_worktree_launch_binds_in_the_worktree_dir(minting):
    from collins.providers import SessionOptions

    provider, clock = minting.provider, minting.clock
    worktree = f"{minting.folder}/.claude/worktrees/w1"
    provider.write(worktree, str(uuid.uuid4()), mtime=clock.wall + 600)  # recycled, and newer
    session, host = minting(options=SessionOptions(worktree=True))
    words = session.pty.writes[0].split()
    assert words[words.index("-w") + 1] == "--session-id"  # not taken for the worktree's name
    minting.agent["cwd"] = worktree
    session.write_text("hello\r")
    _tick(clock)
    assert host.resolved == []
    own = provider.write(worktree, session.minted_id, mtime=clock.wall)
    _tick(clock)
    assert host.resolved == [session.minted_id]
    assert session.transcript_path == str(own)


def test_a_transcript_the_cli_moved_out_of_its_worktree_is_still_found(minting):
    """The CLI removes an unchanged worktree as it exits and files the
    transcript under the launch directory, by the same name."""
    from collins.providers import SessionOptions

    session, host = minting(options=SessionOptions(worktree=True))
    minting.agent["cwd"] = f"{minting.folder}/.claude/worktrees/w1"
    session.write_text("hello\r")
    minting.provider.write(minting.folder, session.minted_id)
    _tick(minting.clock)
    assert host.resolved == [session.minted_id]


def _refuse_worktree(minting, session) -> None:
    minting.agent["running"] = False
    session.screen.screen_text_extra = "\nError creating worktree: not trusted"
    minting.clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS)
    minting.agent["running"] = True


def test_retype_mints_a_new_id(minting):
    """The CLI refuses an id whose session it has begun, and a launch that
    failed may have begun one."""
    from collins.providers import SessionOptions

    provider, clock = minting.provider, minting.clock
    session, host = minting(options=SessionOptions(worktree=True))
    first = session.minted_id
    _refuse_worktree(minting, session)
    second = _typed_id(session.pty.writes[-1])
    assert "-w" not in session.pty.writes[-1].split()
    assert second != first and session.minted_id == second
    assert host.minted_ids == [first, second]
    session.write_text("hello\r")
    provider.write(minting.folder, first)
    _tick(clock)
    assert host.resolved == []
    provider.write(minting.folder, second)
    _tick(clock)
    assert host.resolved == [second]


@pytest.mark.parametrize("flag", [True, False])
def test_a_retype_tells_the_host_before_it_types(minting, flag):
    """The pty's row is written as the host hears it: a service that stops
    between the two leaves a row that names what was typed, or more."""
    from collins.providers import SessionOptions

    session, host = minting(options=SessionOptions(worktree=True))
    first = session.minted_id
    order: list = []
    write = session.pty.write
    session.pty.write = lambda data, **kw: (order.append(("typed", data.decode())), write(data, **kw))
    host.minted = lambda sid: order.append(("minted", sid))
    minting.provider.lists_the_flag = flag
    _refuse_worktree(minting, session)
    command = session.pty.writes[-1]
    assert order == [("minted", session.minted_id), ("typed", command)]
    if flag:
        assert session.minted_id == _typed_id(command) != first
    else:
        assert session.minted_id is None and "--session-id" not in command


def test_a_retype_without_the_flag_goes_back_to_the_folder(minting):
    """The CLI was replaced between the two launches. What the folder held by
    then is another session's: the search was armed leaving nothing out."""
    from collins.providers import SessionOptions

    provider, clock = minting.provider, minting.clock
    provider.write(minting.folder, "an-old-one", mtime=clock.wall + 600)
    session, host = minting(options=SessionOptions(worktree=True))
    provider.lists_the_flag = False
    _refuse_worktree(minting, session)
    assert session.pty.writes[-1] == "claude\n"
    assert session.minted_id is None and host.minted_ids[-1] is None
    session.write_text("hello\r")
    _tick(clock)
    assert host.resolved == []
    provider.write(minting.folder, "ours", mtime=clock.wall)
    _tick(clock)
    assert host.resolved == ["ours"]


def test_cli_without_the_flag_uses_the_folder_rule(minting):
    minting.provider.lists_the_flag = False
    session, host = minting()
    assert session.pty.writes == ["claude\n"]
    assert session.minted_id is None and host.minted_ids == []
    session.write_text("hello\r")
    minting.provider.write(minting.folder, "ours")
    _tick(minting.clock)
    assert host.resolved == ["ours"]


def test_a_launch_with_no_cli_has_no_id(minting, monkeypatch):
    monkeypatch.setattr(MintingClaude, "cli_path", lambda self: None)
    session, host = minting()
    assert session.pty.writes == [] and session.minted_id is None and host.minted_ids == []


def test_continue_types_no_id(minting):
    session, _host = minting(continue_recent=True)
    assert session.pty.writes == ["claude --continue\n"]
    assert session.minted_id is None


@pytest.mark.parametrize("fork", [False, True])
def test_a_resume_types_no_id(minting, monkeypatch, fork):
    monkeypatch.setattr(ClaudeProvider, "background_agents", lambda self, include_finished=False: [])
    session, _host = minting(session_id="abc", fork=fork)
    assert session.pty.writes == ["claude --resume abc" + " --fork-session" * fork + "\n"]
    assert session.minted_id is None


# A fork, with a CLI that takes its id: a new session whose command forks.

ORIGIN = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"


def test_a_fork_types_the_id_it_will_have(minting):
    session, host = minting(fork_of=ORIGIN)
    assert session.pty.writes == [
        f"claude --resume {ORIGIN} --fork-session --session-id {session.minted_id}\n"
    ]
    assert _typed_id(session.pty.writes[0]) == session.minted_id != ORIGIN
    assert host.minted_ids == [session.minted_id]
    assert session.session_id is None and session.fork is False and host.resolved == []
    other, _host = minting(fork_of=ORIGIN)
    assert other.minted_id != session.minted_id  # never one the CLI may have begun


def test_a_fork_binds_its_own_transcript_and_no_other(minting):
    """Its origin's, which is the newest and still written to, another fork's
    and one from outside are left alone, whatever was sent."""
    provider, clock = minting.provider, minting.clock
    origins = provider.write(minting.folder, ORIGIN, mtime=clock.wall + 600)
    session, host = minting(fork_of=ORIGIN, jsonl_path=str(origins))
    assert session.transcript_path == str(origins)  # the footer's facts, from the start
    session.write_text("go on\r")
    provider.write(minting.folder, str(uuid.uuid4()), mtime=clock.wall + 60)
    _cleared(minting, str(uuid.uuid4()), ORIGIN, mtime=clock.wall + 90)  # the origin's own successor
    for _ in range(4):
        os.utime(origins, (clock.wall + 900,) * 2)
        _tick(clock)
    assert host.resolved == [] and session.session_id is None
    assert session.transcript_path == str(origins)
    own = provider.write(minting.folder, session.minted_id, mtime=clock.wall - 60)
    _tick(clock)
    assert host.resolved == [session.minted_id] == [session.session_id]
    assert session.transcript_path == str(own)
    assert host.forks == []


def test_a_fork_cleared_before_its_first_prompt_binds_its_successor(minting):
    session, host = minting(fork_of=ORIGIN)
    session.write_text("/clear\r")
    after = str(uuid.uuid4())
    _cleared(minting, after, session.minted_id, ORIGIN)
    _tick(minting.clock)
    assert host.resolved == [after]


def test_a_fork_is_restarted_as_the_session_it_became(minting):
    """Never before its transcript exists: there is nothing to resume, and
    its origin is not to be forked a second time."""
    session, host = minting(fork_of=ORIGIN)
    session.write_text("go on\r")
    assert not session.can_restart()
    minting.provider.write(minting.folder, session.minted_id)
    _tick(minting.clock)
    own = session.session_id
    assert session.can_restart() and session.restart_reach(False)
    session.pty.foreground = SHELL_PID  # the CLI exits
    minting.clock.advance(session_mod.RESTART_POLL_MS)
    assert session.pty.writes[-1] == f"claude --resume {own}\n"
    assert session.minted_id is None


def test_an_option_a_fork_carries_cuts_no_worktree(minting):
    from collins.providers import SessionOptions

    session, _host = minting(fork_of=ORIGIN, options=SessionOptions(worktree=True, permission_mode="plan"))
    words = session.pty.writes[0].split()
    assert "-w" not in words and words[-2:] == ["--permission-mode", "plan"]
    assert session.worktree_launch is False


@pytest.mark.parametrize("why", ["no cli", "no flag"])
def test_a_fork_with_no_id_is_not_launched_and_binds_nothing(minting, monkeypatch, why):
    """The CLI went, or was replaced, between the spawn's look and the line."""
    if why == "no cli":
        monkeypatch.setattr(MintingClaude, "cli_path", lambda self: None)
    else:
        minting.provider.lists_the_flag = False
    session, host = minting(fork_of=ORIGIN)
    assert session.pty.writes == [] and session.minted_id is None and host.minted_ids == []
    (said,) = [line for line in host.painted() if "warning" in line]
    assert ("not found in PATH" in said) == (why == "no cli")
    assert ("no longer takes an id for a fork; fork the session again" in said) == (why == "no flag")


@pytest.mark.parametrize("outcome", ["back", "lost", "no flag"])
def test_a_fork_whose_worktree_is_put_back_first(minting, monkeypatch, outcome):
    """The pty is up and searched for before there is a command, or an id:
    nothing is bound by its folder meanwhile, nor when none is ever typed."""
    provider, clock = minting.provider, minting.clock
    worktree = f"{minting.folder}/.claude/worktrees/w1"
    monkeypatch.setattr(session_mod, "recreatable_worktree", lambda path, where: {"worktreePath": worktree})
    monkeypatch.setattr(session_mod, "recreate_worktree", lambda state: outcome != "lost")
    held: list = []
    monkeypatch.setattr(clock, "background", held.append)
    session, host = minting(fork_of=ORIGIN, jsonl_path=f"{minting.folder}/origin.jsonl")
    assert session.launch_pending and session.pty.writes == [] and session.minted_id is None
    session.write_text("typed ahead")
    provider.write(minting.folder, str(uuid.uuid4()), mtime=clock.wall + 60)
    _tick(clock)
    assert host.resolved == []
    provider.lists_the_flag = outcome != "no flag"
    held.pop()()
    clock.advance(0)
    provider.write(minting.folder, str(uuid.uuid4()), mtime=clock.wall + 90)
    _tick(clock)
    assert host.resolved == [] and session.session_id is None
    if outcome == "no flag":
        assert not any("--resume" in line for line in session.pty.writes)
        return
    line = session.pty.writes[-1]
    assert line == f"claude --resume {ORIGIN} --fork-session --session-id {session.minted_id}\n"
    assert host.minted_ids == [session.minted_id]
    provider.write(minting.folder, session.minted_id)
    _tick(clock)
    assert host.resolved == [session.minted_id]


def test_a_fork_is_held_off_by_its_origins_transcript(minting):
    """Resumed, the origin's transcript goes back into the worktree it was
    in: asked of that file, right before the line is typed."""
    path = f"{minting.folder}/origin.jsonl"
    session, host = minting(fork_of=ORIGIN, jsonl_path=path)
    assert [(cwd, str(asked), new) for cwd, asked, new in host.asked_held] == [(minting.folder, path, False)]
    host.why_held = "held"
    session.shell_spawned()  # the line is asked about again each time
    assert len(session.pty.writes) == 1 and "held" in host.painted()


@pytest.mark.parametrize("wake", ["shown", "prompt", "turn"])
def test_a_minted_search_that_paused_takes_what_came_meanwhile(minting, wake):
    """Nothing new in the folder is left out by the pause: the name decides."""
    session, host = minting()
    _pause(session, host, minting.clock)
    minting.provider.write(minting.folder, session.minted_id)
    {
        "shown": session.arm_resolver, "prompt": session.rebaseline_resolver, "turn": session.turn_heard,
    }[wake]()
    _tick(minting.clock)
    assert host.resolved == [session.minted_id]


def _cleared(minting, name, *origins, lines=2, mtime=None):
    """The transcript a `/clear` begins, as 2.1.358 writes it: the record of
    what it was cleared from, the latest first, is the third line."""
    path = minting.provider.write(minting.folder, name)
    records = [{"type": "mode"}, {"type": "session-owner"}]
    if origins:
        links = [{"type": "claude_code_session", "id": o, "via": "clear"} for o in origins]
        records.append({"type": "derived-from", "v": 1, "sessionId": name, "sessions": links})
    records += [{"type": "user"}] * lines
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    os.utime(path, (mtime or minting.clock.wall,) * 2)
    return path


def test_a_session_cleared_before_its_first_prompt_binds_its_successor(minting):
    session, host = minting()
    session.write_text("/clear\r")
    after = str(uuid.uuid4())
    path = _cleared(minting, after, session.minted_id)
    _cleared(minting, str(uuid.uuid4()), mtime=minting.clock.wall + 60)
    _cleared(minting, str(uuid.uuid4()), str(uuid.uuid4()), mtime=minting.clock.wall + 90)
    _tick(minting.clock)
    assert host.resolved == [after] == [session.session_id]
    assert session.transcript_path == str(path)


@pytest.mark.parametrize("first_newer", [True, False])
def test_the_later_of_two_clears_wins(minting, first_newer):
    session, host = minting()
    session.write_text("/clear\r/clear\r")
    one, two = str(uuid.uuid4()), str(uuid.uuid4())
    _cleared(minting, one, session.minted_id, mtime=minting.clock.wall + 60 * first_newer)
    _cleared(minting, two, one, session.minted_id)
    _tick(minting.clock)
    assert host.resolved == [two]


def test_the_minted_file_wins_over_a_successor(minting):
    session, host = minting()
    session.write_text("hello\r")
    _cleared(minting, str(uuid.uuid4()), session.minted_id, mtime=minting.clock.wall + 60)
    minting.provider.write(minting.folder, session.minted_id)
    _tick(minting.clock)
    assert host.resolved == [session.minted_id]


def test_no_successor_is_looked_for_while_nothing_was_sent(minting, monkeypatch):
    read = []
    origins = MintingClaude.transcript_origins
    monkeypatch.setattr(
        MintingClaude, "transcript_origins", lambda self, path: read.append(path) or origins(self, path)
    )
    session, host = minting()
    after = str(uuid.uuid4())
    _cleared(minting, after, session.minted_id)
    _tick(minting.clock)
    assert host.resolved == [] and read == []
    session.write_text("x")
    _tick(minting.clock)
    assert host.resolved == [after]


def test_a_successor_held_by_another_pty_is_not_bound(minting):
    session, host = minting()
    session.write_text("/clear\r")
    after = str(uuid.uuid4())
    held = {after}
    host.running_session_ids = lambda: held
    _cleared(minting, after, session.minted_id)
    _tick(minting.clock)
    assert host.resolved == []
    held.clear()  # that pty is gone
    _tick(minting.clock)
    assert host.resolved == [after]


def test_two_successors_of_one_rank_bind_neither(minting, caplog):
    session, host = minting()
    session.write_text("/clear\r")
    one, two = str(uuid.uuid4()), str(uuid.uuid4())
    for name in (one, two):
        _cleared(minting, name, session.minted_id)
    _tick(minting.clock)
    _tick(minting.clock)
    assert host.resolved == [] and session.transcript_path is None
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
        f"session {session.handle}: 2 transcripts say they go on from {session.minted_id}; none is bound"
    ]
    three = str(uuid.uuid4())
    _cleared(minting, three, two, session.minted_id)  # cleared once more: that says which
    _tick(minting.clock)
    assert host.resolved == [three]


def test_a_file_is_read_for_its_origins_once(minting, monkeypatch):
    """Once the lines its record would be among are there; until then the CLI
    may still be writing it."""
    read = []
    origins = MintingClaude.transcript_origins
    monkeypatch.setattr(
        MintingClaude, "transcript_origins", lambda self, path: read.append(path.stem) or origins(self, path)
    )
    session, host = minting()
    whole, begun = str(uuid.uuid4()), str(uuid.uuid4())
    _cleared(minting, whole)
    _cleared(minting, begun, lines=0)
    session.write_text("/clear\r")
    for _ in range(3):
        _tick(minting.clock)
    assert read.count(whole) == 1 and read.count(begun) == 3
    _cleared(minting, begun, session.minted_id)
    _tick(minting.clock)
    assert host.resolved == [begun] and read.count(whole) == 1


def test_the_wait_warning_counts_a_turn_seen(minting, caplog):
    """A prompt that came by Remote Control: nothing went through the pty."""
    session, _host = minting()
    session.turn_heard()
    assert not session.echo_gate.armed
    for _ in range(int(session_mod.MINTED_WAIT_WARN_S * 1000 / session_mod.RESOLVER_POLL_MS) + 2):
        minting.clock.wall += session_mod.RESOLVER_POLL_MS / 1000
        _tick(minting.clock)
    told = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(told) == 1 and session.minted_id in told[0]


def test_a_minted_session_that_never_sees_its_file_says_so_once(minting, caplog):
    session, host = minting()
    ticks = int(session_mod.MINTED_WAIT_WARN_S * 1000 / session_mod.RESOLVER_POLL_MS)

    def told() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]

    def wait(polls: int) -> None:
        for _ in range(polls):
            minting.clock.wall += session_mod.RESOLVER_POLL_MS / 1000
            _tick(minting.clock)

    wait(ticks * 2)
    assert told() == []  # nothing was submitted: there is nothing to wait for
    session.write_text("hello\r")
    wait(ticks)
    assert told() == []
    wait(ticks * 2)
    assert len(told()) == 1 and session.minted_id in told()[0]
    # Late is not lost: it goes on looking.
    minting.provider.write(minting.folder, session.minted_id)
    _tick(minting.clock)
    assert host.resolved == [session.minted_id]


# -- the transcript tail --------------------------------------------------------------


def _transcript(tmp_path, *entries):
    path = tmp_path / "t.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in entries))
    return path


def _reply(model="claude-opus-4-8", text="done"):
    return {
        "type": "assistant",
        "cwd": "/proj",
        "timestamp": "2026-06-01T10:00:05.000Z",
        "message": {"role": "assistant", "model": model, "content": [{"type": "text", "text": text}]},
    }


def test_a_transcript_read_lands_and_arms_the_ledger(rig, tmp_path):
    session, _term, host, clock = rig
    path = _transcript(tmp_path, _reply())
    session.set_transcript_path(path)
    assert host.events[0] == ("reset",)
    assert str(path) in clock.monitors
    clock.advance(0)  # the landing (background work runs inline here)
    assert host.landed == [([], False)]
    assert session.finish_ledger.armed
    assert session.current_model() == "claude-opus-4-8"


def test_the_monitor_debounces_into_one_read(rig, tmp_path):
    session, _term, host, clock = rig
    path = _transcript(tmp_path, _reply())
    session.set_transcript_path(path)
    clock.advance(0)
    on_changed = clock.monitors[str(path)]
    for _ in range(5):
        on_changed()
    clock.advance(session_mod.TRANSCRIPT_DEBOUNCE_MS)
    assert len(host.landed) == 2


def test_the_poll_stops_with_the_tab(rig, tmp_path):
    session, _term, host, clock = rig
    session.set_transcript_path(_transcript(tmp_path, _reply()))
    clock.advance(session_mod.PROMPT_POLL_MS)
    landed = len(host.landed)
    assert landed >= 2
    host.is_alive = False
    clock.advance(session_mod.PROMPT_POLL_MS * 3)
    assert len(host.landed) == landed


def test_a_read_in_flight_carries_a_discover_to_the_next(rig, tmp_path, monkeypatch):
    session, _term, host, clock = rig
    looked = []
    monkeypatch.setattr(session, "_look_up_branch_pr", lambda: looked.append(1))
    session.set_transcript_path(_transcript(tmp_path, _reply()))
    # The read the path started hasn't landed: the click waits for it.
    session.request_update(discover=True)
    assert looked == []
    clock.advance(0)
    session.request_update()
    assert looked == [1]
    clock.advance(0)
    assert host.landed[-1] == ([], True)  # looked, and found nothing


def test_attached_and_restored_prs_join_the_tracked_list(rig, tmp_path, monkeypatch):
    from collins.prstatus import PullRequest, to_records

    monkeypatch.setattr(session_mod, "enrich", lambda pr: pr)
    session, _term, host, clock = rig
    session.set_transcript_path(_transcript(tmp_path, _reply()))
    clock.advance(0)
    attached = PullRequest(url="https://github.com/o/r/pull/2", number=2)
    assert session.attach_pr(attached)
    assert not session.attach_pr(attached)
    clock.advance(0)
    assert [pr.url for pr in host.landed[-1][0]] == [attached.url]
    restored = PullRequest(url="https://github.com/o/r/pull/1", number=1)
    session.restore_prs(to_records([restored]))
    clock.advance(0)
    # The saved order puts the restored one first.
    assert [pr.url for pr in host.landed[-1][0]] == [restored.url, attached.url]
    session.set_transcript_path(None)
    assert session.tracked_prs == {} and session.restored_prs == []


def test_a_restore_during_a_read_is_in_what_that_read_lands(rig, tmp_path, monkeypatch):
    """The host saves what it is handed: a read that began before the restore
    must not land a list without the restored PRs."""
    from collins.prstatus import PullRequest, to_records

    monkeypatch.setattr(session_mod, "enrich", lambda pr: pr)
    session, _term, host, clock = rig
    link = {"type": "pr-link", "prNumber": 2, "prUrl": "https://github.com/o/r/pull/2"}
    session.set_transcript_path(_transcript(tmp_path, _reply(), link))
    session.restore_prs(to_records([PullRequest(url="https://github.com/o/r/pull/1", number=1)]))
    assert host.landed == []  # the read that began at the path is still out
    clock.advance(0)
    assert [pr.number for pr in host.landed[0][0]] == [1, 2]


def test_a_bare_link_does_not_blank_the_pr_saved_for_it(rig, tmp_path, monkeypatch):
    """A session that gets its id after its first read has the transcript's
    links tracked by the time its saved PRs come back: a link with no title
    keeps its place and nothing else, one `gh` has answered for wins."""
    from collins.prstatus import PullRequest, to_records

    def pull(number: int, **known) -> PullRequest:
        url = f"https://github.com/o/r/pull/{number}"
        return PullRequest(url=url, number=number, repository="o/r", **known)

    answers = {}  # what `gh` said, by number
    monkeypatch.setattr(session_mod, "enrich", lambda pr: answers.get(pr.number, pr))
    session, _term, host, clock = rig
    links = [
        {"type": "pr-link", "prNumber": n, "prUrl": pull(n).url, "prRepository": "o/r"} for n in (1, 2, 3)
    ]
    answers[2] = pull(2, title="Renamed", state="MERGED", passed=4)
    session.set_transcript_path(_transcript(tmp_path, _reply(), *links))
    clock.advance(0)
    assert [(pr.number, pr.title) for pr in host.landed[-1][0]] == [(1, None), (2, "Renamed"), (3, None)]

    by_hand = pull(9, title="By hand")
    merged = pull(1, title="One", state="MERGED")
    session.restore_prs(to_records([by_hand, merged, pull(2, title="Two", state="OPEN")]))
    landed = [by_hand, merged, answers[2], pull(3)]
    assert list(session.tracked_prs.values()) == landed
    clock.advance(0)
    assert host.landed[-1][0] == landed

    # What `gh` says of the restored one later is the newer word.
    answers[9] = pull(9, title="By hand", state="CLOSED")
    session.request_update()
    clock.advance(0)
    assert host.landed[-1][0] == [answers[9], *landed[1:]]


def test_a_restored_pr_with_no_title_yields_to_the_live_link(rig, tmp_path, monkeypatch):
    from collins.prstatus import PullRequest, to_records

    monkeypatch.setattr(session_mod, "enrich", lambda pr: pr)
    session, _term, host, clock = rig
    url = "https://github.com/o/r/pull/1"
    link = {"type": "pr-link", "prNumber": 1, "prUrl": url, "prRepository": "o/r"}
    session.set_transcript_path(_transcript(tmp_path, _reply(), link))
    clock.advance(0)
    session.restore_prs(to_records([PullRequest(url=url, number=1)]))
    clock.advance(0)
    assert [pr.repository for pr in host.landed[-1][0]] == ["o/r"]


# -- activity -------------------------------------------------------------------------


def test_redraws_count_only_once_a_turn_was_asked_for(rig):
    session, _term, _host, _clock = rig
    assert not session.redraw_counts(startup_held=False)
    session.echo_gate.arm()
    assert session.redraw_counts(startup_held=False)


def test_the_sessions_own_writes_reach_the_echo_gate(rig):
    """A prompt the app types (new chat, composer, start_session) takes the
    service's road, never the VTE's commit: the session pokes and arms its
    own gate, and tells the host before the bytes land, while the pty is
    still pristine (the baseline's last snapshot)."""
    session, term, host, _clock = rig
    boxes: list[str] = []
    host.input_sent = lambda text: boxes.append(term.box)  # the box as the host hears it
    assert not session.echo_gate.armed
    session.write_text("hello")
    assert term.box == "hello" and not session.echo_gate.armed
    session.write_text("\r")
    assert term.box == ""  # submitted
    assert session.echo_gate.armed
    # Told before each write landed: the "\r" was announced with "hello"
    # still in the box.
    assert boxes == ["", "hello"]


def test_a_progress_quiet_overrules_the_redraw(rig):
    session, _term, _host, _clock = rig
    session.echo_gate.arm()
    assert session.progress.reading(1) == "mark"
    assert session.progress.reading(0) == "finish"
    assert not session.redraw_counts(startup_held=False)


def test_a_session_without_termprops_has_no_progress_watch(agent):
    term = FakeTerminal()
    session = Session(
        provider=ClaudeProvider(), pty=term, screen=term, host=FakeHost(),
        scheduler=FakeScheduler(), progress=False,
    )
    assert session.progress is None


# -- the cwd poll and follow ------------------------------------------------------------


def test_the_cwd_poll_ticks_while_the_session_lives(rig, agent):
    """The poll runs for as long as the host is alive — mapped or not: on
    the service the host has no screen, and `agent_cwd` is a fact every
    client reads (PR-1.12a) — and stops once the host is gone."""
    session, _term, host, clock = rig
    session.start_cwd_poll()
    assert host.cwds == ["/work"]
    clock.advance(session_mod.CWD_POLL_MS * 2)
    assert host.cwds == ["/work"] * 3
    host.is_mapped = False
    clock.advance(session_mod.CWD_POLL_MS * 2)
    assert len(host.cwds) == 5  # an unmapped host still hears it
    host.is_alive = False
    clock.advance(session_mod.CWD_POLL_MS * 3)
    assert len(host.cwds) == 5
    host.is_alive = True
    session.start_cwd_poll()  # a new life: polls again
    clock.advance(session_mod.CWD_POLL_MS)
    assert len(host.cwds) == 7


def test_a_move_settles_once(rig, tmp_path):
    session, _term, _host, _clock = rig
    root = tmp_path / "repo"
    worktree = root / ".claude" / "worktrees" / "w1"
    worktree.mkdir(parents=True)
    assert session.settle_cwd(str(worktree), str(root)) is None  # first sight
    scope = session.settle_cwd(str(worktree), str(root))
    assert scope is not None
    assert session.settle_cwd(str(worktree), str(root)) is None  # acted on already
    assert session.settle_cwd(str(root), str(root)) is None
    assert session.settle_cwd(str(root), str(root)) is None  # back home: no move
    assert session.settle_cwd(str(worktree), str(root)) is None
    assert session.settle_cwd(str(worktree), str(root)) == scope  # a new move


# -- launching -------------------------------------------------------------------------


class LaunchClaude(ClaudeProvider):
    """Claude Code with commands that don't depend on PATH, and no
    `--session-id`."""

    def supports_session_id(self):
        return False

    def new_command(self, options=None, session_id=None):
        flags = " -w" if options is not None and options.worktree else ""
        return "claude" + flags

    def resume_command(self, session_id, fork=False, options=None):
        return f"claude --resume {session_id}"

    def continue_command(self, options=None):
        return "claude --continue"


class FakeSandboxHost:
    """sandboxplan.SandboxHost's launch half: boxes minted, plans written to
    *root*, leases and forgets recorded."""

    def __init__(self, root) -> None:
        self.root = root
        self.calls: list[tuple] = []
        self.plans = 0

    def mint_box(self, workspace, seed=True):
        self.calls.append(("mint", workspace, seed))
        return "box-1"

    def prepare_launch(self, cwd, box, worktree=""):
        self.plans += 1
        path = self.root / f"plan-{self.plans}.json"
        path.write_text("{}")
        self.calls.append(("prepare", cwd, box, worktree))
        return str(path)

    def release(self, box):
        self.calls.append(("release", box))

    def forget_box(self, box):
        self.calls.append(("forget", box))


@pytest.fixture
def freshens(monkeypatch):
    """The fetch a `-w` launch runs before it types (worktreebase.freshen),
    recorded and answered as `freshens.outcome` says."""
    calls: list[str] = []

    def fake(cwd):
        calls.append(cwd)
        return fake.outcome

    fake.outcome = ("fetched", "origin/main")
    fake.calls = calls
    monkeypatch.setattr(session_mod, "freshen", fake)
    return fake


@pytest.fixture
def launch(agent, tmp_path, freshens):
    def make(**kwargs):
        term = FakeTerminal()
        term.pid = None  # nothing spawned yet
        host = FakeHost()
        host.spawns = []
        host.spawn_shell = lambda cwd, env: host.spawns.append((cwd, env))
        host.sandbox_changed = lambda: host.events.append(("sandbox",))
        host.mark_stale_shells = lambda: host.events.append(("stale",))
        host.process_exited = lambda status: host.events.append(("exited", status))
        clock = FakeScheduler()
        session = Session(
            provider=LaunchClaude(), pty=term, screen=term, host=host, scheduler=clock, **kwargs
        )
        return session, term, host, clock

    return make


def _spawned(session, term) -> None:
    """What the tab does once VTE says the shell is up."""
    term.pid = SHELL_PID
    session.shell_spawned()


def test_a_fresh_launch_spawns_the_shell_and_types_the_command(launch, tmp_path):
    session, term, host, clock = launch(cwd=str(tmp_path))
    session.spawn(str(tmp_path), None)
    assert len(host.spawns) == 1
    cwd, env = host.spawns[0]
    assert cwd == str(tmp_path)
    assert "ConEmuANSI=ON" in env and "TERM_PROGRAM=kitty" in env
    assert term.writes == []
    _spawned(session, term)
    assert term.writes == ["claude\n"]
    assert session.initial_command == "claude"


def test_a_continue_is_assembled_on_the_service(launch, tmp_path):
    """PR-3.0 item 1: a --continue is the session's own command (no client
    sends one), with the flags an existing conversation takes from the
    options behind it."""
    from collins.providers import SessionOptions

    session, term, _host, _clock = launch(
        cwd=str(tmp_path), continue_recent=True, options=SessionOptions(permission_mode="plan")
    )
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    assert term.writes == ["claude --continue --permission-mode plan\n"]
    assert session.initial_command == "claude --continue --permission-mode plan"
    assert session.worktree_launch is False


def test_a_continue_with_no_cli_starts_a_plain_shell(launch, tmp_path, monkeypatch):
    session, term, host, _clock = launch(cwd=str(tmp_path), continue_recent=True)
    monkeypatch.setattr(LaunchClaude, "continue_command", lambda self, options=None: None)
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    assert term.writes == [] and session.initial_command is None


def test_the_progress_spoof_can_be_off(launch, tmp_path):
    session, _term, host, _clock = launch(progress_env=False)
    session.spawn(str(tmp_path), None)
    assert host.spawns[0][1] is None


def test_a_missing_directory_falls_back_home_and_says_so(launch, tmp_path):
    session, _term, host, _clock = launch()
    gone = str(tmp_path / "gone")
    session.spawn(gone, None)
    assert host.spawns[0][0] == str(session_mod.Path.home())
    assert any("no longer exists" in line for line in host.painted())
    assert session.cwd == str(session_mod.Path.home())


def test_a_gone_resume_directory_falls_back_to_where_the_session_started(launch, tmp_path):
    """The Fable review of PR 622, N2: a resume directory gone since the
    scan (a folder the agent `cd`ed into, no worktree) falls back to the
    directory the store's row says the session started in, not home."""
    session, _term, host, _clock = launch(session_id="abc")
    started = tmp_path / "project"
    started.mkdir()
    host.recorded_cwd = lambda: str(started)
    gone = str(tmp_path / "project" / "sub-gone")
    session.spawn(gone, "abc")
    assert host.spawns[0][0] == str(started) and session.cwd == str(started)
    assert any("no longer exists" in line and str(started) in line for line in host.painted())
    # A row whose own directory is gone too: home, as before.
    session2, _t, host2, _c = launch(session_id="abc")
    host2.recorded_cwd = lambda: str(tmp_path / "also-gone")
    session2.spawn(gone, "abc")
    assert session2.cwd == str(session_mod.Path.home())


def test_a_resume_types_the_resume(launch, tmp_path):
    session, term, host, _clock = launch(session_id="abc", cwd=str(tmp_path))
    session.spawn(str(tmp_path), "abc")
    _spawned(session, term)
    assert term.writes == ["claude --resume abc\n"]
    assert not session.worktree_launch


def test_a_failed_worktree_launch_is_retyped_without_it(launch, tmp_path, agent):
    from collins.providers import SessionOptions

    session, term, host, clock = launch(options=SessionOptions(worktree=True))
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    clock.advance(0)  # the default branch fetched first
    assert term.writes == ["claude -w\n"]
    assert session.worktree_launch
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS)
    assert len(term.writes) == 1  # nothing on screen yet
    agent["running"] = False
    term.screen_text_extra = "\nError creating worktree: not trusted"
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS)
    assert term.writes[-1] == "claude\n"
    assert not session.options.worktree
    assert not session.worktree_launch
    assert any("couldn't create a worktree" in line for line in host.painted())
    assert host.launches == ["restarting"]  # the shell is starting a CLI again


def _watched(launch, tmp_path):
    """A `-w` launch, typed and watched."""
    from collins.providers import SessionOptions

    session, term, host, clock = launch(options=SessionOptions(worktree=True))
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    clock.advance(0)  # the default branch fetched first
    assert term.writes == ["claude -w\n"] and session.worktree_launch
    return session, term, host, clock


def test_a_worktree_launch_whose_cli_leaves_for_another_reason_is_watched_no_longer(
    launch, tmp_path, agent
):
    """A crash, a quit, a bad login: no refusal to retry, so the watch says
    the CLI has left and ends, long before its budget."""
    session, term, host, clock = _watched(launch, tmp_path)
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS)  # seen running
    agent["running"] = False
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS)
    assert session.worktree_launch and host.launches == []  # one look is no verdict
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS)
    assert not session.worktree_launch and host.launches == ["left"]
    assert term.writes == ["claude -w\n"]  # nothing retyped


def test_a_cli_missed_by_one_look_is_still_watched(launch, tmp_path, agent):
    session, _term, host, clock = _watched(launch, tmp_path)
    for running in (True, False, True, False):
        agent["running"] = running
        clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS)
    assert session.worktree_launch and host.launches == []


def _seen_and_gone_between_looks(session, clock, agent):
    """The CLI starts and dies between two looks of the watch; the host's
    own reading (a foreground flip, a /proc poll) is what saw it."""
    agent["running"] = False
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS // 5)
    agent["running"] = True
    assert session.agent_is_running()
    agent["running"] = False


def test_a_cli_only_the_host_saw_has_left_too(launch, tmp_path, agent):
    """A crash 250 ms into the launch, by the real 500 ms looks: the watch
    never saw that CLI, and ran its whole budget while the caller was told
    the session is still running."""
    session, term, host, clock = _watched(launch, tmp_path)
    _seen_and_gone_between_looks(session, clock, agent)
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS)
    assert session.worktree_launch and host.launches == []  # one look is no verdict
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS)
    assert not session.worktree_launch and host.launches == ["left"]
    assert term.writes == ["claude -w\n"]


@pytest.mark.parametrize("late", [False, True])
def test_a_refusal_as_quick_is_still_retried(launch, tmp_path, agent, late):
    """The same quick exit, for a refusal: on the screen by the first look,
    or only after it. The retry wins over "the CLI has left"."""
    session, term, host, clock = _watched(launch, tmp_path)
    _seen_and_gone_between_looks(session, clock, agent)
    if late:
        clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS)
        assert host.launches == []
    term.screen_text_extra = "\nError creating worktree: not trusted"
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS)
    assert term.writes[-1] == "claude\n" and host.launches == ["restarting"]


def test_a_cli_seen_before_the_launch_was_typed_is_not_this_launchs(launch, tmp_path, agent):
    """A `claude` of the shell's startup file, read while the default branch
    is fetched: the launch typed after it is not up yet, and has not left."""
    from collins.providers import SessionOptions

    session, term, host, clock = launch(options=SessionOptions(worktree=True))
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    assert session.agent_is_running() and term.writes == []
    agent["running"] = False
    clock.advance(0)
    assert term.writes == ["claude -w\n"]
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS * 4)
    assert session.worktree_launch and host.launches == []


def test_a_cli_not_up_yet_has_not_left(launch, tmp_path, agent):
    """The shell still runs its rc: nothing has been seen running, so
    nothing has gone, and the watch keeps its whole budget."""
    agent["running"] = False
    session, _term, host, clock = _watched(launch, tmp_path)
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS * session_mod.WORKTREE_LAUNCH_POLL_TICKS)
    assert session.worktree_launch and host.launches == []
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS)
    assert not session.worktree_launch and host.launches == ["over"]


def test_a_sandboxed_fallback_says_it_restarts_again_when_it_types(launch, tmp_path, agent):
    """Between the refusal and the retry the box is unmounted and built
    again: the startup starts over when the command is typed."""
    from collins.providers import SessionOptions

    box_host = FakeSandboxHost(tmp_path)
    session, term, host, clock = launch(
        options=SessionOptions(sandbox=True), sandbox_host=lambda: box_host
    )
    session.reserved_worktree = str(tmp_path / "wt")
    session.relaunch_without_worktree()
    assert host.launches == ["restarting"] and term.writes == []
    clock.advance(0)
    assert host.launches == ["restarting", "restarting"] and term.writes


def test_an_error_quoted_by_a_running_agent_is_never_typed_over(launch, tmp_path):
    from collins.providers import SessionOptions

    session, term, host, clock = launch(options=SessionOptions(worktree=True))
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    clock.advance(0)
    term.screen_text_extra = "\nError creating worktree: as quoted in a reply"
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS * (session_mod.WORKTREE_LAUNCH_POLL_TICKS + 2))
    assert term.writes == ["claude -w\n"]
    assert not session.worktree_launch  # the watch ran out: the launch worked
    assert host.launches == ["over"]


def test_a_worktree_launch_fetches_the_default_branch_before_it_types(
    launch, tmp_path, freshens
):
    """A new worktree branches from the remote's default branch as it is
    now: the service fetches it on the host, off the main loop, and types
    the `-w` launch once the fetch has landed (at PRIORITY_DEFAULT)."""
    from collins.providers import SessionOptions

    session, term, host, clock = launch(options=SessionOptions(worktree=True))
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    assert freshens.calls == [str(tmp_path)]
    assert term.writes == []  # not before the fetch lands
    assert clock.idle_priority("_freshened") == session_mod.GLib.PRIORITY_DEFAULT
    session.shell_spawned()  # a second call while it is in flight types nothing
    clock.advance(0)
    assert term.writes == ["claude -w\n"]
    assert any("fetching the default branch" in line for line in host.painted())
    assert not any(line.startswith("warning") for line in host.painted())


def test_a_failed_fetch_warns_and_launches_anyway(launch, tmp_path, freshens):
    from collins.providers import SessionOptions

    freshens.outcome = ("failed", "Could not resolve host: github.com")
    session, term, host, clock = launch(options=SessionOptions(worktree=True))
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    clock.advance(0)
    assert term.writes == ["claude -w\n"]
    assert any(
        "couldn't fetch the default branch" in line and "Could not resolve host" in line
        for line in host.painted()
    )


def test_a_fetch_that_raises_is_a_failed_fetch(launch, tmp_path, monkeypatch, caplog):
    """The launch is typed and watched all the same: with nothing landed the
    shell stayed bare, and `worktree_launch` on for its life."""
    from collins.providers import SessionOptions

    def broken(cwd):
        raise ValueError("bytes nobody expected")

    monkeypatch.setattr(session_mod, "freshen", broken)
    session, term, host, clock = launch(options=SessionOptions(worktree=True))
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    assert clock.idle_priority("_freshened") == session_mod.GLib.PRIORITY_DEFAULT
    clock.advance(0)
    assert term.writes == ["claude -w\n"]
    assert any("couldn't fetch the default branch (ValueError)" in line for line in host.painted())
    assert "bytes nobody expected" in caplog.text  # the log has the whole of it
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS * (session_mod.WORKTREE_LAUNCH_POLL_TICKS + 1))
    assert not session.worktree_launch and host.launches == ["over"]


def test_a_worktree_launch_is_not_typed_into_a_stop_that_began_meanwhile(launch, tmp_path, freshens):
    """The shell was up, and the default branch being fetched, as it began."""
    from collins.providers import SessionOptions

    session, term, host, clock = launch(options=SessionOptions(worktree=True))
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    host.why_held = "being stopped"
    clock.advance(0)
    assert term.writes == [] and host.painted()[-1] == "being stopped"
    assert host.asked_held == [(str(tmp_path), None, True)]
    # The watch is over, so nothing keeps the shell alone from being ended.
    assert not session.worktree_launch and host.launches == ["over"]
    clock.advance(session_mod.WORKTREE_LAUNCH_POLL_MS * 3)
    assert term.writes == []


def test_the_launch_typed_again_without_its_worktree_asks_too(launch, tmp_path):
    from collins.providers import SessionOptions

    session, term, host, clock = launch(options=SessionOptions(worktree=True))
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    clock.advance(0)
    written = list(term.writes)
    host.why_held = "being stopped"
    session.relaunch_without_worktree()
    assert term.writes == written and host.painted()[-1] == "being stopped"
    assert host.asked_held[-1] == (str(tmp_path), None, False)


def test_only_a_worktree_launch_fetches(launch, tmp_path, freshens):
    from collins.providers import SessionOptions

    for kwargs, sid in (
        ({}, None),
        ({"session_id": "abc", "options": SessionOptions(worktree=True)}, "abc"),
        ({"continue_recent": True, "options": SessionOptions(worktree=True)}, None),
    ):
        session, term, _host, _clock = launch(**kwargs)
        session.spawn(str(tmp_path), sid)
        _spawned(session, term)
        assert term.writes, kwargs  # typed at once
    assert freshens.calls == []


def test_the_new_chat_prompt_goes_in_at_the_empty_box(launch, tmp_path):
    session, term, host, clock = launch()
    session.hold_new_chat_prompt("hello there")
    session.spawn(str(tmp_path), None)
    session.start_new_chat_prompt_poll()
    clock.advance(session_mod.NEW_CHAT_PROMPT_POLL_MS)
    assert term.submitted == []  # no shell yet: no box
    _spawned(session, term)
    term.box = term.shown = ""  # the CLI is up, at its empty box
    term.writes.clear()
    clock.advance(session_mod.NEW_CHAT_PROMPT_POLL_MS + PROMPT_SUBMIT_MS)
    assert term.submitted == ["hello there"]
    assert session.new_chat_prompt is None
    assert ("focus",) in host.events


def test_a_new_chat_prompt_the_agent_never_took_is_stashed(launch, tmp_path, agent):
    session, term, host, clock = launch()
    session.hold_new_chat_prompt("keep me")
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    term.box = term.shown = "x"  # never an empty box
    agent["running"] = False
    term.foreground = SHELL_PID  # the shell owns the terminal: the CLI left
    session.start_new_chat_prompt_poll()
    clock.advance(session_mod.NEW_CHAT_PROMPT_POLL_MS * session_mod.NEW_CHAT_IDLE_SHELL_TICKS)
    assert host.stashed == ["keep me"]
    assert any("didn't start" in line for line in host.painted())


@pytest.mark.parametrize("sign", ["unread", "fetching", "a program"])
def test_a_new_chat_prompt_waits_for_a_shell_still_starting(launch, tmp_path, agent, sign):
    """A startup file longer than the idle cutoff: bash runs its programs in
    the shell's own group, so what tells it from a shell at its prompt is
    the launch line it has not read. The prompt still goes in."""
    session, term, host, clock = launch()
    session.hold_new_chat_prompt("keep me")
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    term.box = term.shown = "x"
    agent["running"] = False
    term.foreground = AGENT_PGRP if sign == "a program" else SHELL_PID
    term.unread = 30 if sign == "unread" else 0
    session._freshening = sign == "fetching"
    session.start_new_chat_prompt_poll()
    wait = session_mod.NEW_CHAT_PROMPT_POLL_MS * session_mod.NEW_CHAT_IDLE_SHELL_TICKS
    clock.advance(3 * wait)
    assert host.stashed == [] and session.new_chat_prompt == "keep me"
    # Idle for a while, but not for good: only looks in a row count.
    starting = (term.foreground, term.unread, session._freshening)
    for state in ((SHELL_PID, 0, False), starting, (SHELL_PID, 0, False)):
        term.foreground, term.unread, session._freshening = state
        clock.advance(session_mod.NEW_CHAT_PROMPT_POLL_MS * (1 if state == starting else 15))
    assert host.stashed == []
    agent["running"], term.foreground = True, AGENT_PGRP
    term.box = term.shown = ""
    clock.advance(session_mod.NEW_CHAT_PROMPT_POLL_MS + PROMPT_SUBMIT_MS)
    assert term.submitted == ["keep me"] and host.stashed == []


def test_a_shell_that_cannot_be_asked_is_not_taken_for_an_idle_one(launch, tmp_path, agent):
    """As the rule for a shell alone decides it. The prompt's own limit
    still ends the wait."""
    session, term, host, clock = launch()
    session.hold_new_chat_prompt("keep me")
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    term.box = term.shown = "x"
    agent["running"], term.foreground, term.unread = False, SHELL_PID, None
    session.start_new_chat_prompt_poll()
    limit = session_mod.NEW_CHAT_PROMPT_POLL_MS * session_mod.NEW_CHAT_PROMPT_TICKS
    clock.advance(limit - session_mod.NEW_CHAT_PROMPT_POLL_MS)
    assert host.stashed == []
    clock.advance(session_mod.NEW_CHAT_PROMPT_POLL_MS)
    assert host.stashed == ["keep me"] and session.new_chat_prompt is None


# -- the sandbox -------------------------------------------------------------------------


def test_a_sandboxed_launch_writes_its_plan_and_registers(launch, tmp_path):
    from collins.providers import SessionOptions

    box_host = FakeSandboxHost(tmp_path)
    session, term, host, clock = launch(
        options=SessionOptions(sandbox=True), sandbox_host=lambda: box_host
    )
    session.spawn(str(tmp_path), None)
    assert session.sandboxed
    assert session.sandbox_box == "box-1"
    assert session.sandbox_plan_path and os.path.isfile(session.sandbox_plan_path)
    assert session.options.sandbox_plan == session.sandbox_plan_path
    assert ("mint", str(tmp_path), True) in box_host.calls
    assert ("sandbox",) in host.events


def test_no_box_means_an_unsandboxed_launch_without_bypass(launch, tmp_path):
    from collins.providers import SessionOptions

    session, _term, host, _clock = launch(
        options=SessionOptions(sandbox=True, permission_mode="bypassPermissions")
    )
    session.spawn(str(tmp_path), None)
    assert not session.sandboxed
    assert session.options.permission_mode == ""
    assert any("no sandbox could be built" in line for line in host.painted())


def test_the_restart_resumes_in_a_rebuilt_box(launch, tmp_path, agent):
    from collins.providers import SessionOptions

    box_host = FakeSandboxHost(tmp_path)
    session, term, host, clock = launch(
        options=SessionOptions(sandbox=True),
        sandbox_host=lambda: box_host,
        session_id="sid",
    )
    session.spawn(str(tmp_path), "sid")
    _spawned(session, term)
    first_plan = session.sandbox_plan_path
    assert session.can_restart_sandboxed()
    assert session.restart_sandboxed()
    assert not session.can_restart_sandboxed()  # one at a time
    assert term.writes[-1] == "\x03\x03"
    clock.advance(session_mod.RESTART_POLL_MS)
    term.foreground = SHELL_PID  # the CLI exits
    clock.advance(session_mod.RESTART_POLL_MS)
    assert term.writes[-1] == "claude --resume sid\n"
    assert ("stale",) in host.events
    assert session.sandbox_plan_path != first_plan
    assert not os.path.exists(first_plan)
    assert session.restart_ticks is None


def test_a_restart_that_never_exits_gives_up(launch, tmp_path):
    from collins.providers import SessionOptions

    box_host = FakeSandboxHost(tmp_path)
    session, term, host, clock = launch(
        options=SessionOptions(sandbox=True), sandbox_host=lambda: box_host, session_id="s"
    )
    session.spawn(str(tmp_path), "s")
    _spawned(session, term)
    session.restart_sandboxed()
    clock.advance(session_mod.RESTART_POLL_MS * session_mod.RESTART_GIVE_UP_TICKS)
    nudges = [w for w in term.writes if w == "\x03\x03"]
    assert len(nudges) == 1 + len(session_mod.RESTART_NUDGE_TICKS)
    assert any("wasn't restarted" in line for line in host.painted())
    assert session.can_restart_sandboxed()


def test_the_shells_exit_releases_the_box(launch, tmp_path):
    from collins.providers import SessionOptions

    box_host = FakeSandboxHost(tmp_path)
    session, term, host, clock = launch(
        options=SessionOptions(sandbox=True), sandbox_host=lambda: box_host
    )
    session.spawn(str(tmp_path), None)
    plan = session.sandbox_plan_path
    session.shell_exited(0)
    assert not os.path.exists(plan)
    assert host.events[-1] == ("exited", 0)
    clock.advance(0)
    assert ("release", "box-1") in box_host.calls and ("forget", "box-1") in box_host.calls


# -- a launch able to route to a client's network ------------------------------------------


class RealLines(ClaudeProvider):
    """Claude Code with the lines it really types, for a `claude` that isn't
    looked for and an agent list that isn't asked for."""

    jobs: tuple = ()

    def cli_path(self):
        return "/opt/my claude/claude"

    def background_agents(self, include_finished=False):
        return list(self.jobs)


@pytest.fixture
def network(launch, tmp_path, monkeypatch):
    """`launch`, on a machine that can make a launch able to route while
    `make.available`: `make.configs` are the configs it named."""
    from collins import providers

    monkeypatch.setattr(providers, "MCP_CONFIG_PATH", "/run/collins/mcp.json")

    def make(asked=True, **kwargs):
        session, term, host, clock = launch(**kwargs)
        session.provider = RealLines()
        session.reach_asked = asked

        def config():
            if not make.available:
                return None
            path = tmp_path / f"config {len(make.configs)}.json"
            path.write_text("{}")
            make.configs.append(str(path))
            return str(path)

        if asked is not None:
            host.reach_config = config
            host.reach_settled = lambda: host.events.append(("reach", session.reach_refused))
        else:
            session.reach_asked = False
        return session, term, host, clock

    make.available, make.configs = True, []
    return make


def typed(session, term, cwd, session_id=None) -> str:
    session.spawn(str(cwd), session_id)
    _spawned(session, term)
    (line,) = term.writes
    return line


CLAUDE = "'/opt/my claude/claude'"
MCP = " --mcp-config /run/collins/mcp.json"
WORKTREE = """ --settings '{"worktree":{"baseRef":"fresh"}}' -w"""


def launcher(config: str) -> str:
    import sys

    return f"{sys.executable} {os.path.dirname(session_mod.__file__)[:-8]}/reachrun.py '{config}' -- "


def test_a_plain_sessions_line_is_what_it_was(network, tmp_path):
    """To the byte, for every kind of launch: the host of these has nothing
    of client reach to be asked (I-default)."""
    from collins.providers import SessionOptions

    def line(sid=None, **kwargs):
        session, term, _host, clock = network(asked=None, **kwargs)
        session.spawn(str(tmp_path), sid)
        _spawned(session, term)
        clock.advance(0)
        return term.writes

    assert line() == [f"{CLAUDE}{MCP}\n"]
    assert line(options=SessionOptions(model="opus", effort="high", add_dirs=("/x y",))) == [
        f"{CLAUDE} --model opus --effort high --add-dir '/x y'{MCP}\n"
    ]
    assert line(options=SessionOptions(worktree=True)) == [f"{CLAUDE}{WORKTREE}{MCP}\n"]
    assert line("sid", session_id="sid") == [f"{CLAUDE} --resume sid{MCP}\n"]
    assert line("sid", session_id="sid", fork=True) == [f"{CLAUDE} --resume sid --fork-session{MCP}\n"]
    assert line(continue_recent=True) == [f"{CLAUDE} --continue{MCP}\n"]
    assert network.configs == []


def test_a_session_able_to_route_starts_behind_the_launcher(network, tmp_path):
    session, term, host, _clock = network()
    line = typed(session, term, tmp_path)
    assert line == f"{launcher(network.configs[0])}{CLAUDE}{MCP}\n"
    assert session.options.reach and session.options.reach_config == network.configs[0]
    assert host.events == [("reach", False), ("sandbox",)]  # the facts sent name it


@pytest.mark.parametrize(
    "kwargs, sid, command",
    [
        ({"session_id": "sid"}, "sid", f"{CLAUDE} --resume sid{MCP}"),
        ({"session_id": "sid", "fork": True}, "sid", f"{CLAUDE} --resume sid --fork-session{MCP}"),
        ({"continue_recent": True}, None, f"{CLAUDE} --continue{MCP}"),
    ],
)
def test_a_resume_able_to_route_starts_behind_it_too(network, tmp_path, kwargs, sid, command):
    session, term, _host, _clock = network(**kwargs)
    assert typed(session, term, tmp_path, sid) == f"{launcher(network.configs[0])}{command}\n"


@pytest.mark.parametrize("continued", [False, True])
def test_the_network_goes_around_the_box(network, tmp_path, continued):
    """`reachrun.py … -- sandboxrun.py … -- claude`: the box is built in the
    namespace."""
    from collins.providers import SessionOptions

    session, term, _host, _clock = network(
        options=SessionOptions(sandbox=True), sandbox_host=lambda: FakeSandboxHost(tmp_path),
        continue_recent=continued,
    )
    line = typed(session, term, tmp_path)
    boxed = session.provider.sandbox_prefix(session.options)
    assert "sandboxrun.py" in boxed
    flag = " --continue" if continued else ""
    assert line == f"{launcher(network.configs[0])}{boxed}{CLAUDE}{flag}{MCP}\n"


def test_where_it_cannot_be_the_session_is_launched_plainly(network, tmp_path):
    network.available = False
    session, term, host, _clock = network()
    assert typed(session, term, tmp_path) == f"{CLAUDE}{MCP}\n"
    assert session.reach_asked and session.reach_refused
    assert session.options is None and ("reach", True) in host.events


def test_a_config_that_could_not_be_written_is_no_launch_able_to_route(network, tmp_path):
    """Found once the pty is there, with the line composed: the line stands,
    the launcher in it starts the session plainly, and what the session says
    of itself is that it could not be."""
    session, term, _host, _clock = network()
    session.spawn(str(tmp_path), None)
    line = session.initial_command
    session.reach_config_failed()
    assert session.reach_asked and session.reach_refused
    assert not session.options.reach and session.options.reach_config == ""
    assert not os.path.exists(network.configs[0])
    _spawned(session, term)
    assert term.writes == [f"{line}\n"] and line.startswith(launcher(network.configs[0]))


def test_a_job_the_cli_runs_already_is_attached_to_plainly(network, tmp_path):
    from types import SimpleNamespace

    session, term, host, _clock = network(session_id="sid")
    session.provider.jobs = (SimpleNamespace(session_id="sid", job_id="ab12"),)
    assert typed(session, term, tmp_path, "sid") == f"{CLAUDE} attach ab12\n"
    assert not session.options.reach and not session.reach_refused
    assert not os.path.exists(network.configs[0])


def test_the_shells_exit_removes_the_config(network, tmp_path):
    session, term, _host, _clock = network()
    typed(session, term, tmp_path)
    errors = network.configs[0] + ".err"
    open(errors, "w").close()
    session.shell_exited(0)
    assert not os.path.exists(network.configs[0]) and not os.path.exists(errors)


def test_a_worktree_that_is_refused_is_retried_on_the_same_config(network, tmp_path, agent):
    from collins.providers import SessionOptions

    session, term, _host, clock = network(options=SessionOptions(worktree=True))
    session.spawn(str(tmp_path), None)
    _spawned(session, term)
    clock.advance(0)
    assert term.writes == [f"{launcher(network.configs[0])}{CLAUDE}{WORKTREE}{MCP}\n"]
    session.relaunch_without_worktree()
    assert term.writes[-1] == f"{launcher(network.configs[0])}{CLAUDE}{MCP}\n"
    assert os.path.exists(network.configs[0]) and len(network.configs) == 1


def restarted(session, term, clock, ready: bool) -> str:
    """The line a restart types, once the CLI has gone."""
    assert session.restart_reach(ready)
    assert term.writes[-1] == "\x03\x03"
    clock.advance(session_mod.RESTART_POLL_MS)
    assert term.writes[-1] == "\x03\x03"
    term.foreground = SHELL_PID
    clock.advance(session_mod.RESTART_POLL_MS)
    term.foreground = AGENT_PGRP
    return term.writes[-1]


def test_a_plain_session_is_restarted_able_to_route_and_back(network, tmp_path):
    session, term, host, clock = network(asked=False, session_id="sid")
    assert typed(session, term, tmp_path, "sid") == f"{CLAUDE} --resume sid{MCP}\n"
    assert not session.can_restart_sandboxed() and session.can_restart()
    line = restarted(session, term, clock, True)
    assert line == f"{launcher(network.configs[0])}{CLAUDE} --resume sid{MCP}\n"
    assert "able to use a client's network" in host.painted()[-1]
    # Again: a config of its own, the last one gone.
    line = restarted(session, term, clock, True)
    assert line == f"{launcher(network.configs[1])}{CLAUDE} --resume sid{MCP}\n"
    assert not os.path.exists(network.configs[0])
    line = restarted(session, term, clock, False)
    assert line == f"{CLAUDE} --resume sid{MCP}\n"
    assert not os.path.exists(network.configs[1]) and not session.options.reach
    assert ("stale",) not in host.events  # no box, so no shells in one


def test_a_restart_where_it_cannot_be_ends_in_a_plain_session(network, tmp_path):
    network.available = False
    session, term, host, clock = network(asked=False, session_id="sid")
    typed(session, term, tmp_path, "sid")
    assert restarted(session, term, clock, True) == f"{CLAUDE} --resume sid{MCP}\n"
    assert session.reach_refused
    # Asked for no longer, it is refused no longer.
    restarted(session, term, clock, False)
    assert not session.reach_refused and host.events.count(("reach", False)) == 1


def test_a_restart_for_the_network_rebuilds_the_box(network, tmp_path):
    from collins.providers import SessionOptions

    session, term, host, clock = network(
        asked=False, session_id="sid", options=SessionOptions(sandbox=True),
        sandbox_host=lambda: FakeSandboxHost(tmp_path),
    )
    typed(session, term, tmp_path, "sid")
    line = restarted(session, term, clock, True)
    assert line.startswith(launcher(network.configs[0])) and "sandboxrun.py" in line
    assert ("stale",) in host.events


def test_what_cannot_be_restarted(network, tmp_path):
    from types import SimpleNamespace

    from collins.providers import SessionOptions

    def able(sid="sid", **kwargs):
        session, term, _host, _clock = network(asked=False, session_id=sid, **kwargs)
        typed(session, term, tmp_path, sid)
        return session.can_restart(), session.restart_reach(True)

    assert able() == (True, True)
    assert able(None, continue_recent=True) == (True, True)
    assert able(None) == (False, False)  # no id yet
    assert able(fork=True) == (False, False)
    # A sandboxed session on the plan of the one that started it: the
    # rebuilt box would be another.
    plan = tmp_path / "parents.json"
    plan.write_text("{}")
    adopted = {
        "options": SessionOptions(sandbox=True, sandbox_plan=str(plan), sandbox_box="b"),
        "sandbox_host": lambda: FakeSandboxHost(tmp_path),
    }
    assert able(**adopted) == (False, False)
    # One attached to an agent the CLI's daemon runs: it would be attached to
    # again, on the daemon's network.
    session, term, _host, _clock = network(asked=False, session_id="sid")
    session.provider.jobs = (SimpleNamespace(session_id="sid", job_id="ab12"),)
    assert typed(session, term, tmp_path, "sid") == f"{CLAUDE} attach ab12\n"
    written = list(term.writes)
    assert not session.can_restart() and not session.restart_reach(True) and not session.restart_reach(False)
    assert term.writes == written and not session.reach_asked
    # ...by the next service too, which types nothing and settles no launch.
    for attached in (True, False):
        session, term, host, _clock = network(asked=False, session_id="sid")
        _spawned(session, term)
        term.writes.clear()
        session.adopt(str(tmp_path), attached=attached)
        assert session.attached_background is attached and session.can_restart() is not attached
        assert session.restart_reach(True) is not attached
        assert not [line for line in term.writes if "claude" in line] and session.initial_command is None
        assert ("attached", attached) not in host.events
    session, term, _host, _clock = network(asked=False, session_id="sid")
    typed(session, term, tmp_path, "sid")
    assert session.restart_reach(True) and not session.restart_reach(False)  # one at a time
    assert session.reach_asked


def test_the_host_hears_when_a_launch_attaches_and_when_the_next_does_not(network, tmp_path):
    from types import SimpleNamespace

    session, term, host, _clock = network(asked=False, session_id="sid")

    def told(jobs):
        host.events.clear()
        session.provider.jobs = jobs
        session._settle_launch(str(tmp_path), "sid")
        return [event[1] for event in host.events if event[0] == "attached"]

    job = SimpleNamespace(session_id="sid", job_id="ab12")
    assert [told(()), told((job,)), told((job,)), told(()), told(())] == [[], [True], [], [False], []]


def test_a_restart_the_cli_ignores_gives_up_and_says_so(network, tmp_path):
    session, term, host, clock = network(asked=False, session_id="sid")
    typed(session, term, tmp_path, "sid")
    session.restart_reach(True)
    clock.advance(session_mod.RESTART_POLL_MS * session_mod.RESTART_GIVE_UP_TICKS)
    assert "it wasn't restarted" in host.painted()[-1] and "sandbox" not in host.painted()[-1]
    assert session.can_restart() and network.configs == []


@pytest.mark.parametrize("launched_in", ["checkout", "worktree"])
@pytest.mark.parametrize("back", [True, False])
def test_a_restart_puts_back_the_worktree_the_cli_reaped(
    network, tmp_path, monkeypatch, launched_in, back
):
    """The CLI removes an untouched worktree as it exits, and the resume
    would leave the session in the checkout."""
    worktree = tmp_path / ".claude" / "worktrees" / "wt"
    worktree.mkdir(parents=True)
    cwd = tmp_path if launched_in == "checkout" else worktree
    session, term, host, clock = network(asked=False, session_id="sid")
    typed(session, term, cwd, "sid")
    worktree.rmdir()
    monkeypatch.setattr(
        session_mod, "recreatable_worktree", lambda path, where: {"worktreePath": str(worktree)}
    )
    monkeypatch.setattr(
        session_mod, "recreate_worktree", lambda state: worktree.mkdir() is None if back else False
    )
    line = restarted(session, term, clock, True)
    assert line.endswith(f"-- {CLAUDE} --resume sid{MCP}\n")
    entered = [w for w in term.writes if "cd " in w]
    if launched_in == "checkout":
        assert entered == []
    else:
        # The shell's own directory went; the new one has its name.
        assert len(entered) == 1 and entered[0].endswith(f"cd {worktree if back else tmp_path}\n")
    assert any("couldn't be recreated" in line for line in host.painted()) is not back


@pytest.mark.parametrize("when", ["before", "while the worktree is put back"])
def test_a_restart_types_nothing_where_an_agent_is_being_stopped(network, tmp_path, monkeypatch, when):
    worktree = tmp_path / ".claude" / "worktrees" / "wt"
    session, term, host, clock = network(asked=False, session_id="sid")
    typed(session, term, tmp_path, "sid")
    monkeypatch.setattr(
        session_mod, "recreatable_worktree", lambda path, where: {"worktreePath": str(worktree)}
    )
    made = []

    def recreate(state):
        made.append(state)
        host.why_held = "being stopped"
        return True

    monkeypatch.setattr(session_mod, "recreate_worktree", recreate)
    if when == "before":
        host.why_held = "being stopped"
    written = list(term.writes)
    assert session.restart_reach(True)
    term.foreground = SHELL_PID
    clock.advance(session_mod.RESTART_POLL_MS)
    assert not any("--resume" in line for line in term.writes[len(written):])
    assert "being stopped" in host.painted()[-1] and bool(made) is (when != "before")
    assert host.asked_held[-1] == (str(tmp_path), session.transcript.path, False)
    assert session.restart_ticks is None and session.can_restart()


# -- closing -----------------------------------------------------------------------------


@pytest.fixture
def closing(rig):
    session, term, host, clock = rig
    forced = []
    return session, term, host, clock, forced


def test_a_close_exits_and_nudges_on_budget(closing):
    session, term, host, clock, forced = closing
    session.begin_close("\x03\x03", False, lambda: forced.append(True))
    assert term.writes == ["\x03\x03"]
    clock.advance(session_mod.CLOSE_POLL_MS * session_mod.EXIT_NUDGE_TICKS[0])
    assert term.writes == ["\x03\x03", "\x03\x03"]  # the nudge
    clock.advance(session_mod.CLOSE_POLL_MS * session_mod.EXIT_FORCE_TICKS)
    assert forced == [True]
    pending = clock.pending()
    clock.advance(session_mod.CLOSE_POLL_MS * 5)
    assert forced == [True] and clock.pending() == pending


def test_a_typed_close_command_submits_a_beat_later_and_the_pair_goes_whole(closing):
    """§5 ruling 57: a /bg and its Return in one chunk could read as a
    paste past the CLI's threshold, so the text goes first and the Return
    a beat later, as a prompt does; the Ctrl+C pair stays one write."""
    session, term, host, clock, forced = closing
    session.begin_close("/bg\r", True, lambda: forced.append(True))
    assert term.writes == ["/bg"]
    clock.advance(session_mod.PROMPT_SUBMIT_MS)
    assert term.writes == ["/bg", "\r"]
    session.end_close()
    term.writes.clear()
    session.begin_close("\x03\x03", False, lambda: forced.append(True))
    clock.advance(session_mod.PROMPT_SUBMIT_MS)
    assert term.writes == ["\x03\x03"]


def test_a_handoff_gets_the_longer_budget(closing):
    session, term, host, clock, forced = closing
    session.begin_close("/bg\r", True, lambda: forced.append(True))
    clock.advance(session_mod.CLOSE_POLL_MS * session_mod.EXIT_FORCE_TICKS)
    assert forced == []
    clock.advance(session_mod.CLOSE_POLL_MS * session_mod.BG_FORCE_TICKS)
    assert forced == [True]
    nudges = [w for w in term.writes if w == "\x03\x03"]
    assert len(nudges) == len(session_mod.BG_NUDGE_TICKS)


def test_the_worktree_dialog_is_answered_keep(closing):
    session, term, host, clock, forced = closing
    term.screen_text_extra = "\n ❯ Keep worktree\n   Remove worktree"
    session.begin_close("\x03\x03", False, lambda: forced.append(True))
    clock.advance(session_mod.CLOSE_POLL_MS)
    assert term.writes[-1] == "\r"


def test_the_shell_is_told_to_exit_once_then_forced(closing):
    from collins.shellinput import shell_command

    session, term, host, clock, forced = closing
    session.begin_close("\x03\x03", False, lambda: forced.append(True))
    term.foreground = SHELL_PID  # the CLI is gone
    clock.advance(session_mod.CLOSE_POLL_MS)
    assert term.writes[-1] == shell_command("exit\r")
    term.foreground = AGENT_PGRP  # even if something takes the terminal again
    clock.advance(session_mod.CLOSE_POLL_MS * (session_mod.SHELL_EXIT_TICKS - 1))
    assert forced == []
    clock.advance(session_mod.CLOSE_POLL_MS)
    assert term.writes.count(shell_command("exit\r")) == 1
    assert "\x03\x03" not in term.writes[1:]  # never a CLI's exit at the shell
    assert forced == [True]


def test_end_close_stops_the_poll(closing):
    session, term, host, clock, forced = closing
    session.begin_close("\x03\x03", False, lambda: forced.append(True))
    session.end_close()
    clock.advance(session_mod.CLOSE_POLL_MS * 50)
    assert forced == [] and term.writes == ["\x03\x03"]


def test_a_nudge_skips_a_closed_tab_and_an_exited_cli(rig):
    session, term, host, _clock = rig
    host.is_alive = False
    session.nudge_exit()
    assert term.writes == []
    host.is_alive = True
    term.foreground = SHELL_PID
    session.nudge_exit()
    assert term.writes == []
    term.foreground = AGENT_PGRP
    session.nudge_exit()
    assert term.writes == ["\x03\x03"]


# -- landing priorities ------------------------------------------------------------------


def test_the_fake_runs_default_priority_idles_first():
    clock = FakeScheduler()
    order = []
    clock.idle_add(lambda: order.append("idle"))
    clock.idle_add(lambda: order.append("default"), priority=PRIORITY_DEFAULT)
    clock.advance(0)
    assert order == ["default", "idle"]


def test_gate_resetting_landings_are_never_starvable(launch, tmp_path, monkeypatch):
    """CLAUDE.md's main-loop rule: a landing that resets a gate or advances
    a pipeline runs at PRIORITY_DEFAULT (CI's Xvfb starves default-idle
    forever). These are the ones the session marks so."""
    from collins.providers import SessionOptions

    box_host = FakeSandboxHost(tmp_path)
    session, term, host, clock = launch(
        options=SessionOptions(sandbox=True), sandbox_host=lambda: box_host, session_id="sid"
    )

    # The transcript read's landing, which resets the update gate.
    session.request_update()
    assert clock.idle_priority("_apply_update") == PRIORITY_DEFAULT

    # A sandboxed fallback without its worktree, once the box is unmounted.
    session.reserved_worktree = str(tmp_path / "wt")
    session.relaunch_without_worktree()
    assert clock.idle_priority("_type_without_worktree") == PRIORITY_DEFAULT

    # The restart: the relaunch once the box is unmounted, and the resume
    # once a reaped worktree has been put back.
    session.spawn(str(tmp_path), "sid")
    _spawned(session, term)
    session.restart_sandboxed()
    term.foreground = SHELL_PID
    clock.advance(session_mod.RESTART_POLL_MS)
    assert clock.idle_priority("_relaunch_sandboxed") == PRIORITY_DEFAULT
    session.reserved_worktree = str(tmp_path / "wt")
    monkeypatch.setattr(
        session_mod, "recreatable_worktree",
        lambda path, wt: {"worktreePath": session.reserved_worktree},
    )
    monkeypatch.setattr(session_mod, "recreate_worktree", lambda state: True)
    session.restart_ticks = 1
    session._relaunch_sandboxed()
    assert clock.idle_priority("_type_restart") == PRIORITY_DEFAULT

    # The shell's exit: the box released and forgotten.
    session.shell_exited(0)
    assert clock.idle_priority("gone") == PRIORITY_DEFAULT


def test_the_recreated_worktree_spawn_lands_at_default_priority(launch, tmp_path, monkeypatch):
    """The recreated-worktree landing advances the pipeline, so it lands at
    PRIORITY_DEFAULT like every other gate-resetting landing (it was the
    one default-idle landing until PR-1.7). The shell is spawned in the
    reaped worktree's directory at once, made empty (PR-1.12a: the spawn
    answers with its pty), and the command waits for the checkout."""
    session, term, host, clock = launch(session_id="sid")
    worktree = tmp_path / "wt"
    monkeypatch.setattr(
        session_mod, "recreatable_worktree",
        lambda path, cwd: {"worktreePath": str(worktree)},
    )
    monkeypatch.setattr(session_mod, "recreate_worktree", lambda state: True)
    session.spawn(str(tmp_path), "sid")
    assert worktree.is_dir() and host.spawns and host.spawns[0][0] == str(worktree)
    assert session.cwd == str(worktree) and session.initial_command is None
    _spawned(session, term)
    assert term.writes == []  # nothing typed before the checkout is back
    assert clock.idle_priority("_recreated") == PRIORITY_DEFAULT
    clock.advance(0)
    assert term.writes == ["claude --resume sid\n"]
    assert session.initial_command == "claude --resume sid"
    assert host.launches == ["restarting"]  # the startup hold counts from here


def test_a_worktree_that_cannot_be_put_back_falls_back_with_a_warning(
    launch, tmp_path, monkeypatch
):
    """The checkout never came back: the shell, already up in the emptied
    directory, is moved to where _finish_spawn's fallback would have
    started it, and the command typed there."""
    session, term, host, clock = launch(session_id="sid")
    worktree = tmp_path / "wt"
    monkeypatch.setattr(
        session_mod, "recreatable_worktree",
        lambda path, cwd: {"worktreePath": str(worktree)},
    )
    monkeypatch.setattr(session_mod, "recreate_worktree", lambda state: False)
    released = []
    monkeypatch.setattr(session_mod.sandboxplan, "release_worktree", lambda p: released.append(p))
    monkeypatch.setattr(session_mod, "worktree_project_root", lambda p: str(tmp_path))
    session.spawn(str(tmp_path), "sid")
    _spawned(session, term)
    clock.advance(0)
    assert released == [str(worktree)]
    assert session.cwd == str(tmp_path)
    assert any("no longer exists" in line for line in host.painted())
    assert term.writes[0].endswith(f"cd {tmp_path}\n") and term.writes[-1] == "claude --resume sid\n"


def test_a_handle_is_never_another_sessions_in_this_service_or_the_next():
    """Two of one process differ, and each carries the process's own part,
    so one a client kept across a restart names nobody."""
    import re

    from collins.api import protocol

    provider = ClaudeProvider()
    handles = []
    for _ in range(2):
        term = FakeTerminal()
        session = Session(
            provider=provider, pty=term, screen=term, host=FakeHost(), scheduler=FakeScheduler()
        )
        handles.append(session.handle)
    parts = [re.fullmatch(r"s-([0-9a-f]{8})-([0-9]+)", handle) for handle in handles]
    assert all(parts) and handles[0] != handles[1]
    assert parts[0][1] == parts[1][1] == session_mod._handle_life
    assert all(protocol._ID_RE.fullmatch(handle) for handle in handles)
