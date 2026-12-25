# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""A session tab's logic, out of the widget: `Session`.

`terminal.TerminalTab` used to be both the widget and everything the widget's
terminal was *for* — launching the agent, reading its input box, typing into
it, cutting a prompt out of it for the composer, finding its transcript,
telling a working agent from an idle one, closing it. Those state machines
could only be tested by driving a real VTE behind a fake CLI. `Session`
holds them now, GTK-free, and reaches its terminal through two ports
(`ports.PtyPort` to write, `ports.ScreenPort` to read; spec §3.5).
`TerminalTab` builds one per tab over adapters on the service's pty and
screen (`ptyclient.ServicePtyPort`, `ptyclient.ServiceScreenPort`) and keeps every public
name it had as a forwarder, so nothing that talks to a tab had to change.

What lives here:

- the session's identity as launched: id, fork, provider, options,
  whether it continues the newest conversation, the directory it was
  handed;
- launching: the command typed into the shell (resume, fresh, continue),
  assembled here from the service's own claude (no client sends one),
  the environment the shell spawns with, a reaped worktree put back first,
  the sandbox plan settled at the last moment (adopted, minted, narrowed to
  a reserved worktree, or dropped with a warning), the live grants told,
  a `-w` launch watched for the CLI's own failure and retyped without it,
  the new-chat screen's prompt typed once the CLI is at its box, the
  sandbox chip's restart, and the clean-up when the shell exits;
- reading the agent's input box: `takes_prompt`, `entered_prompt`,
  `prompt_block`, `unstarted_thread`, the visible screen, the
  worktree-exit dialog, the screen's first column;
- writing to it: `inject_prompt` (and its unfocused, bracketed-paste
  sibling), the model and effort switches, the composer's open-cut with its
  settle and verify rounds, the composer's send, and the close's paste-back;
- the process questions those writes are gated on: whether the agent is
  running, its pid, whether something other than the shell owns the
  terminal — and the rest of the /proc walks: the agent's cwd, what runs
  below it, whose ancestry an MCP caller is;
- the transcript and its tail: the file monitor, the poll, the off-thread
  parse and its landing, the PRs collected from it (tracked, restored,
  attached), the model, effort and permission mode it names;
- the transcript resolver that binds a fresh session to the id it was
  launched with (`minted_id`: the transcript of that name and no other), or,
  with a CLI that takes no id, to the one new in its folder (and reports a
  sandboxed fork's);
- activity: the echo gate, the spinner watch, the progress watch and the
  finish ledger the window's ActivityTracker is fed through, and the
  redraw verdict they give;
- the cwd poll and the settling of a move the editor follows;
- the close flows' keystrokes and polls: the exit (or /bg) fed, the nudges,
  the worktree dialog answered "keep", the shell's own exit, the
  force-close budgets — the window decides when and how to close, and is
  called back when a budget runs out.

What stays in the tab: every widget, overlay, dialog and the footer, the
composer itself (the cut reaches it through a `CutSink`), the dock, and the
spawning of the shell on its own terminal (`SessionHost.spawn_shell`). What
stays in the window: the ActivityTracker the watches feed, and every
decision about a close.

The host. A Session tells its tab what happened, and asks it the few things
only a widget knows, through a `SessionHost` — a plain listener object
(`typing.Protocol`), chosen over GObject signals so a test can hand in a
recorder and read back exactly what was asked and painted, in order, with no
main loop. The service implements it with the session's record
(`hosting.SessionRecord`, PR-1.12a), which turns the session's reports into
`session`, `cut`, `composer`, `focus.terminal`, `shells` and `close` events
to the pty's attached clients; a tab's mirror (`clientsession.ClientSession`)
raises them as the tab's existing GObject signals ("session-resolved",
"fork-resolved", "process-exited", ...).

The scheduler. Every timer, idle, thread and file monitor goes through a
`Scheduler` (`GLibScheduler` by default: `GLib.timeout_add`,
`GLib.idle_add`, a daemon thread, a `Gio.FileMonitor`; `time()` for the
wall clock the resolver compares mtimes with). A test passes a fake whose
clock it advances by hand, so a state machine whose steps are 50 ms to
1.5 s apart runs in microseconds and in a fixed order (tests/test_session.py
has the fake). The delays and the priorities are the ones the tab always
used — the PRIORITY_DEFAULT landings included, which CI's Xvfb would
otherwise starve.
"""

from __future__ import annotations

import itertools
import logging
import os
import re
import secrets
import shlex
import threading
import time
import uuid
from collections.abc import Callable, Collection
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

from gi.repository import Gio, GLib

from .. import activity, composerkeys, dropimages, proctree, projectfiles, sandboxplan
from ..formatting import display_path
from ..gitinfo import current_branch
from ..i18n import N_, _
from ..providers import EnteredPrompt, Provider, SessionOptions
from ..prstatus import (
    PullRequest,
    discover_pr,
    enrich,
    from_records,
    invalidate,
    merge_ordered,
)
from ..sessions import (
    _scan_transcript,
    recreatable_worktree,
    recreate_worktree,
    worktree_dir,
    worktree_project_root,
    worktree_shares_project,
)
from ..shellinput import shell_command
from ..transcript import TranscriptModel
from ..worktreebase import freshen
from . import reach, termstream
from .ports import PtyPort, ScreenPort

log = logging.getLogger(__name__)

# Every Session's handle: the service's name for a session before (and
# after) its id resolves -- what a `tool` event names its caller by
# (PR-1.11). The service mints them, and never one an earlier service of
# this machine did: a client keeps a handle across a service restart, and a
# stale one must name nobody (client-reach §3.5.4).
_handle_life = secrets.token_hex(4)
_handles = itertools.count(1)

# The transcript tail: how long a burst of file-change events is let settle
# before the read, and the backstop poll for a monitor that missed one.
TRANSCRIPT_DEBOUNCE_MS = 400
PROMPT_POLL_MS = 1000
# A session links every PR that passes through its tool output, including ones
# it only read, so the row is bounded: it tracks (and saves, and refreshes)
# the newest this many, and a session that busy has stopped caring about its
# first. How many of them are on screen is a question of width, not of this
# (see terminal.PrChipRow).
MAX_PR_CHIPS = 20
# The transcript resolver's poll, and how many unmapped ticks it spends
# before pausing until the tab is shown again (~3 min).
RESOLVER_POLL_MS = 1500
RESOLVER_BACKGROUND_TICKS = 120
# How long before the CLI said it was at work its prompt's transcript may have
# been written last (`turn_heard`). The CLI does both as it takes the prompt.
TURN_WRITTEN_S = 10.0
# How long after its first submit a session launched with an id of Collins'
# choosing may wait for its transcript before the log says so
# (`Session._minted_wait`).
MINTED_WAIT_WARN_S = 60.0
# How much of a transcript has to be there for a file that names no session it
# was cleared from to be one that never will (`Session._head_written`).
ORIGINS_HEAD_LINES = 4
ORIGINS_HEAD_BYTES = 64 * 1024
# How long the CLI must go on saying that it is at work before a session nothing
# was sent to counts as prompted (`Session.stream_said`): longer than the blip
# of a CLI that is only starting, shorter than any turn worth the name.
TURN_PERSISTS_MS = 1000
# What the CLI's title starts with while it works, turning; an idle one's
# starts with none of them.
TITLE_SPINNER = frozenset("◐◓◑◒")
# The cwd poll that feeds the footer; it only ticks while the tab is mapped.
CWD_POLL_MS = 2000
# How many consecutive cwd polls a new working directory has to survive before
# the editor follows it (see settle_cwd). Two is enough to ride out the flap
# around a CLI starting, exiting or being forked, and still lands inside the
# pause after a worktree is entered.
EDITOR_FOLLOW_TICKS = 2
# The new-chat screen's Send: how often the session asks whether the CLI it
# just spawned is at an empty input box yet, for how long before the prompt is
# stashed as a composer draft instead (a `-w` launch cuts a worktree first,
# and a cold start on a slow disk takes a while), and after how many ticks of a
# shell sitting idle at its prompt — the command exited at once — it is read as
# "the agent isn't coming" rather than waited out (see _new_chat_prompt_tick).
NEW_CHAT_PROMPT_POLL_MS = 300
NEW_CHAT_PROMPT_TICKS = 300  # ~90s
NEW_CHAT_IDLE_SHELL_TICKS = 20  # ~6s
# How a worktree launch that never started is caught (see
# _check_worktree_launch): poll the screen for the CLI's own error line, from
# the moment the command is typed until the agent has plainly come up. The
# failure is printed within a second — the budget only has to outlast a slow
# machine's shell startup, and a launch still on its feet at the end of it is
# one that worked.
WORKTREE_LAUNCH_POLL_MS = 500
WORKTREE_LAUNCH_POLL_TICKS = 30  # ~15s
# How long a typed `claude -w` counts as on its way into its worktree
# (`Session.entering_worktree`): a CLI that is in none by then has stopped short
# of making one (its trust question, a login) and may never.
WORKTREE_ENTER_S = 120.0
WORKTREE_LAUNCH_GONE_TICKS = 2  # looks in a row that miss a CLI seen before: it has left
# The restart the footer chip's "Restart to apply" runs: the CLI is asked
# to exit (its Ctrl+C Ctrl+C), nudged again when it hasn't gone, and the
# session is resumed in the same shell once it has — same rhythm as the
# graceful close, minus the shell exit at the end.
RESTART_POLL_MS = 300
RESTART_NUDGE_TICKS = (5, 15)
RESTART_GIVE_UP_TICKS = 40
# Graceful-close poll: how often to check whether the CLI has released the
# terminal, when to re-ask it to leave (see _poll_close), and how many
# ticks to allow before the force-close safety net. A plain exit gets a short
# budget — the user already said to end the session, so a CLI that hasn't
# gone by then gets terminated rather than holding the tab (or a quit)
# hostage. A /bg handoff keeps a much longer one: forking the background
# agent takes real time, and force-closing mid-handoff risks stranding it.
CLOSE_POLL_MS = 300
EXIT_NUDGE_TICKS = (5,)  # ~1.5s
EXIT_FORCE_TICKS = 10  # ~3s
BG_NUDGE_TICKS = (8, 24)  # ~2.4s / ~7.2s
BG_FORCE_TICKS = 40  # ~12s
# ...and the budget the shell gets to act on the exit that follows the CLI's
# own, counted from when it was fed. A shell has nothing to wind down, so this
# is short: it is a safety net for an exit that never ran, not a wait.
SHELL_EXIT_TICKS = 6  # ~1.8s

# How long an injected prompt is left sitting in the input before the Return
# that sends it (see inject_prompt). Long enough that the CLI has stopped
# reading the text as a paste, short enough that nobody watching sees a pause.
PROMPT_SUBMIT_MS = 250
# The bracketed-paste control sequences (ESC[200~ … ESC[201~) that tell a
# terminal app the text between them was pasted, not typed — so its newlines
# stay literal instead of each submitting. See inject_prompt_unfocused.
PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"
# The control characters that are keys to a CLI and no text (`plain_text`): all
# but the tab and the newline.
_CONTROL_KEYS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
# The composer's open-cut, which is a run of screen reads either side of an
# erase (see Session.begin_cut). The read is taken once CUT_SETTLE_READS of
# them CUT_SETTLE_MS apart agree — 150ms of a still input box, measured
# against the CLI (2.1.226), which finishes echoing a burst of typing 30-100ms
# after the last key. A box still moving after CUT_SETTLE_TRIES of them is
# not cut at all: erasing a read that is still catching up would take the
# characters it hasn't shown yet with it. The erase is then checked again
# CUT_VERIFY_MS apart — each gap measured from the check before it, so the
# last one lands about a second and a half after the cut — widening because a
# busy CLI can take a while to work through a line of backspaces.
CUT_SETTLE_MS = 50
CUT_SETTLE_READS = 4
CUT_SETTLE_TRIES = 12
CUT_VERIFY_MS = (150, 400, 900)
# Why a prompt sent to a session wouldn't land (see Session.prompt_block):
# the one sentence, as a msgid, so the service can hand it to a client to
# translate (§3.14).
PROMPT_BLOCK_MSGID = N_("This session isn't at an empty prompt.")
# Why a composer's cut was refused before the erase (D55): the box's text,
# stand-ins expanded, would not fit the `cut` event's byte budget. The box
# keeps its text and the composer opens empty over it; nothing is shortened.
CUT_TOO_LARGE_MSGID = N_("The input box holds more than the composer can carry; it stays in the box")


def _within(root: str, path: str) -> bool:
    """Whether *path* is *root* itself or something under it. Purely lexical."""
    root, path = os.path.normpath(root), os.path.normpath(path)
    return path == root or path.startswith(root + os.sep)


def says_at_work(event: object) -> bool:
    """Whether a stream event is the CLI saying it is at work: an OSC 9;4
    state other than the clear, or a title that starts with its spinner, which
    it sets with no progress asked of it too (`progress_termprop` off).
    An idle CLI sends neither (2.1.357: a clear, and a title of its own, once)."""
    if isinstance(event, termstream.Progress):
        return event.state != 0
    return isinstance(event, termstream.Title) and event.text[:1] in TITLE_SPINNER


def agent_environment() -> list[str]:
    """The environment an agent's shell spawns with: the app's own, plus
    what makes Claude Code announce its progress to a VTE terminal.

    The CLI (verified on 2.1.220 by reading the bundle) only emits its OSC 9;4
    progress sequences for terminals it recognizes — ConEmu env vars, ghostty,
    iTerm2 — and VTE announces itself through none of those, so a stock tab
    gets no progress at all. Worse, it terminates the sequence with BEL for
    every terminal but kitty, and VTE deliberately parses only ST-terminated
    OSC 9;4. Two declarations bridge that:

    - ``ConEmuANSI=ON`` — the announcement ConEmu's own docs define for "this
      terminal speaks ConEmu's OSC extensions", which OSC 9;4 is. The CLI's
      terminal-name detection checks VTE_VERSION first, so it still knows it
      is in a VTE terminal; this flips only the emission gate.
    - ``TERM_PROGRAM=kitty`` — the sole thing the CLI conditions on kitty is
      the OSC terminator (ST, the one VTE accepts). TERM is untouched, so
      terminfo, shell integration, and the tools that probe for real kitty
      (KITTY_WINDOW_ID, TERM=xterm-kitty) all see an ordinary xterm.

    Both are spoofs of terminal *detection*, not of behaviour, and they fail
    soft: a CLI update that stops honoring them just stops emitting progress,
    and the inferred activity sources carry the pole exactly as before.
    See specs/collins/progress-termprop-activity.md for the full findings.
    """
    env = dict(os.environ)
    env.update(ConEmuANSI="ON", TERM_PROGRAM="kitty")
    return [f"{k}={v}" for k, v in env.items()]


def plain_text(text: str) -> str:
    """*text* with nothing in it that a CLI would read as a key: what a
    prompt somebody else wrote (an agent, a draft in `state.json`) may be
    typed as.

    Carriage returns are normalized to newlines (a bare CR reads as Enter —
    a submit mid-prompt), paste-end markers are dropped, and so is every
    other control character but the tab and the newline (a Ctrl+C, an ESC,
    which also leaves no way to put a marker together out of two halves).
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(PASTE_END, "")
    return _CONTROL_KEYS.sub("", text)


def bracketed_paste(text: str) -> str:
    """*text* wrapped as one bracketed paste, safe to feed to a CLI's input:
    `plain_text`, so that it can't close the wrapper early and leave its tail
    arriving as live keystrokes.
    """
    return f"{PASTE_START}{plain_text(text)}{PASTE_END}"


def _prompt_read(prompt: EnteredPrompt | None) -> tuple[str, int] | None:
    """What two settle reads of the CLI's input box compare, so that "the
    box is still empty" counts as agreement too (see Session._settle_cut)."""
    return None if prompt is None else (prompt.text, prompt.rows_below)


class Scheduler(Protocol):
    """Timers, idles and threads, as a Session asks for them."""

    def timeout_add(self, ms: int, fn: Callable[..., bool], *args: Any) -> int:
        """Call ``fn(*args)`` in *ms* milliseconds, and again every *ms*
        for as long as it returns True (GLib.timeout_add's contract)."""
        ...

    def idle_add(self, fn: Callable[..., bool], *args: Any, priority: int = ...) -> int:
        """Call ``fn(*args)`` from the main loop at *priority* (default:
        GLib.PRIORITY_DEFAULT_IDLE); safe to call from any thread."""
        ...

    def background(self, fn: Callable[..., None], *args: Any) -> None:
        """Run ``fn(*args)`` off the main loop, on a daemon thread."""
        ...

    def time(self) -> float:
        """The wall clock, in seconds (what file mtimes are compared with)."""
        ...

    def monitor_file(self, path: str, on_changed: Callable[[], None]) -> Any:
        """Call *on_changed* whenever the file at *path* changes; returns a
        handle with a ``cancel()``, or None when nothing can watch it."""
        ...


class GLibScheduler:
    """The real `Scheduler`: GLib's main loop, a daemon thread, and a
    `Gio.FileMonitor` (Gio, like the store's monitors: no GTK)."""

    def timeout_add(self, ms: int, fn: Callable[..., bool], *args: Any) -> int:
        return GLib.timeout_add(ms, fn, *args)

    def idle_add(
        self, fn: Callable[..., bool], *args: Any, priority: int = GLib.PRIORITY_DEFAULT_IDLE
    ) -> int:
        return GLib.idle_add(fn, *args, priority=priority)

    def background(self, fn: Callable[..., None], *args: Any) -> None:
        threading.Thread(target=fn, args=args, daemon=True).start()

    def time(self) -> float:
        return time.time()

    def monitor_file(self, path: str, on_changed: Callable[[], None]) -> Any:
        try:
            monitor = Gio.File.new_for_path(path).monitor_file(Gio.FileMonitorFlags.NONE, None)
        except GLib.Error:
            return None
        monitor.connect("changed", lambda *_args: on_changed())
        return monitor


class SessionHost(Protocol):
    """What a Session tells its tab, and the few things it asks of it.

    The surface sorts into three kinds, which is how it splits when the
    session moves into the service (spec §3.5 swaps 2 and 3, PR-1.7 and
    PR-1.10):

    - Facts about the client, which the service will need handed in as
      request fields: `composer_open` (read in `_post_switch` to pick the
      "type straight in" path; it will ride the `switch` request) and
      `mapped` (gates the cwd poll and the resolver's background budget;
      headless, every pty counts as mapped, per §3.6). `alive` is the
      session's own lifetime there, not a client fact.
    - Reactions that become events to the active client: `refocus_composer`,
      `resend_composed`, `stash_draft`, `focus_terminal`, `paint`,
      `transcript_landed`, `session_resolved`, `fork_resolved`,
      `cwd_polled`, `sandbox_changed`, `mark_stale_shells`,
      `process_exited`, `input_sent` (and `transcript_reset`,
      `transcript_landed`'s twin).
    - Things the service itself will do: `spawn_shell` (becomes
      `PtyServer.spawn`) and `shown_prs` (service state: the PRs shown are
      the ones the service last handed out), and what it judges a shell
      alone by: `cli_restarting` and `launch_watch_over`.
    """

    def alive(self) -> bool:
        """Whether the tab is still in a window — False once it has been
        closed (or detached on its way out); the polls stop then."""
        ...

    def paint(self, text: str) -> None:
        """Put a "[session manager]" line on the terminal for the user (not
        into the pty: nothing reaches the agent)."""
        ...

    def focus_terminal(self) -> None:
        """Put the keyboard in the agent's terminal."""
        ...

    def composer_open(self) -> bool:
        """Whether the composer is up over (or docked beside) the terminal:
        the CLI's box is then the composer's to manage."""
        ...

    def refocus_composer(self) -> None:
        """Give the keyboard back to the open composer once the popover that
        asked for a switch has closed (the tab defers it to an idle)."""
        ...

    def resend_composed(self) -> None:
        """A composer send that waited out a cut's settle: send what the
        composer holds now, if it is still open."""
        ...

    def stash_draft(self, text: str) -> None:
        """Keep *text* as the tab's composer draft — a draft the terminal
        wouldn't take."""
        ...

    def mapped(self) -> bool:
        """Whether the tab is on screen: the cwd poll ticks only while it
        is, and the resolver spends its background budget while it isn't."""
        ...

    def shown_prs(self) -> list[PullRequest]:
        """The PRs the footer's chips show right now — what a branch
        lookup marks due first. Read on the update thread, as the tab's
        own list always was (it is replaced wholesale, never mutated)."""
        ...

    def transcript_reset(self) -> None:
        """The session was pointed at another transcript: what the tab
        showed from the old one (its chips, its model and effort, the
        attachments restored for it) goes."""
        ...

    def transcript_landed(self, prs: list[PullRequest], lookup_empty: bool) -> None:
        """A transcript read landed on the main loop. *prs* is what the
        chips show (the newest MAX_PR_CHIPS, with status); *lookup_empty* is
        a branch lookup that found nothing."""
        ...

    def turn_counted(self) -> None:
        """A session nothing was sent to turned out to be at work on a turn,
        some time after the output that said so: its facts have moved with no
        output to settle."""
        ...

    def session_resolved(self, session_id: str) -> None:
        """The resolver bound a fresh session to its transcript's id."""
        ...

    def minted(self, session_id: str | None) -> None:
        """The command about to be typed starts the CLI with *session_id*
        (`Session.minted_id`); None when it carries none and the one typed
        before it in this shell did. Said before the shell is spawned for a
        first launch: there may be no pty yet."""
        ...

    def fork_resolved(self, session_id: str) -> None:
        """A sandboxed fork's resolver found the forked conversation's id."""
        ...

    def running_session_ids(self) -> set[str]:
        """The session ids other live agent ptys on this service run (the
        resolver never binds one of them: the verification of PR 629,
        N-M2). Optional: a host without it holds none."""
        ...

    def cwd_polled(self, cwd: str | None) -> None:
        """One tick of the cwd poll: where the agent is working now."""
        ...

    def held_off(self, cwd: str | None, transcript: str | Path | None, worktree: bool) -> str:
        """Why the CLI can't be started in *cwd*, or in the worktree
        *transcript* goes back into, or asked for a *worktree* there, right
        now; "" when it can."""
        ...

    def spawn_shell(self, cwd: str, env: list[str] | None) -> None:
        """Spawn the user's shell on the pty in *cwd* (*env* the whole
        environment, or None to inherit), and call `Session.shell_spawned`
        once it is up — or paint why it isn't. The pty is the host's: it
        spawns, the session types."""
        ...

    def sandbox_changed(self) -> None:
        """The launch settled (or dropped) its sandbox plan: what shows it
        follows."""
        ...

    def reach_config(self) -> str | None:
        """The config of a launch able to route to a client's network
        (`reach.write_config`), a file of its own, or None when this machine
        can't make one. Asked, as the two below, only of a session that was
        to launch so."""
        ...

    def reach_settled(self) -> None:
        """How this launch is typed is settled, as far as the network goes:
        its options say it, and `reach_refused`."""
        ...

    def attached_changed(self, attached: bool) -> None:
        """The command this launch types attaches to a background agent, or
        no longer does (`Session.attached_background` moved)."""
        ...

    def recorded_cwd(self) -> str | None:
        """The directory the session's transcript says it started in (the
        store's row), None when there is no row: a fallback for a launch
        whose directory is gone. Optional: a host without it has none."""
        ...

    def mark_stale_shells(self) -> None:
        """A sandbox restart is typing its resume: say so in every sandboxed
        panel shell still running in the box the session had before."""
        ...

    def process_exited(self, status: int) -> None:
        """The shell on the pty exited with *status* (what closes the tab)."""
        ...

    def input_sent(self, text: str) -> None:
        """The session is about to type *text* into the pty (`write_text`):
        an injected prompt, a switch, a close flow's keystrokes. Told
        before the write lands, so a "\\r" in it is still the last pristine
        instant of a fresh spawn (the window's process baseline snapshots
        there, as it does on a VTE `commit` carrying one)."""
        ...

    def cli_restarting(self) -> None:
        """The CLI is about to be started in this shell, which has been up a
        while (a worktree launch it refused, retried without one; a resume
        that waited for its worktree): until it is up, a shell with no CLI
        is a startup and not one the CLI left."""
        ...

    def launch_watch_over(self, cli_left: bool) -> None:
        """The watch on a worktree launch ended with nothing to retry;
        *cli_left*: its CLI was up and has gone."""
        ...

    def agent_running(self) -> bool:
        """The host's last recorded reading of `agent_running`, the one its
        clients were last sent; False before the first reading. What
        `takes_prompt` consults, so that any disagreement between the two
        facts lasts one poll at most and no settle walks /proc (§5 ruling
        40)."""
        ...


class CutSink(Protocol):
    """Where an open-cut lands: the composer that asked for it."""

    def alive(self) -> bool:
        """Whether this composer is still the tab's, and still open."""
        ...

    def seed(self, text: str) -> None:
        """Put the cut text in the composer (appended, cursor at the end)."""
        ...

    def ended(self) -> None:
        """The cut ended with nothing seeded and nothing refused: an empty
        box, or one that never settled. The composer keeps what it has."""
        ...

    def refuse(self) -> None:
        """The box holds a paste no read can recover: put back whatever the
        composer gathered meanwhile, lower it without restoring, and say
        why."""
        ...


class Session:
    """One agent session's logic, behind a pty and a screen (see the module
    docstring for what lives here and what stays in the tab)."""

    def __init__(
        self,
        *,
        provider: Provider,
        pty: PtyPort,
        screen: ScreenPort,
        host: SessionHost,
        session_id: str | None = None,
        fork: bool = False,
        fork_of: str | None = None,
        options=None,
        continue_recent: bool = False,
        cwd: str | None = None,
        jsonl_path: str | Path | None = None,
        progress: bool = True,
        progress_env: bool = True,
        sandbox_host: Callable[[], sandboxplan.SandboxHost | None] = lambda: None,
        sandbox_grants: Callable[[], Any] = lambda: None,
        scheduler: Scheduler | None = None,
        seed_fits: Callable[[str], bool] | None = None,
    ) -> None:
        """*progress* says whether the terminal parses the agent's own
        progress announcements (VTE's termprop; a VTE too old has none), so
        whether there is a `ProgressWatch` to feed; *progress_env* whether
        the shell spawns with the declarations that coax them out of the CLI
        (`agent_environment`) — decided at spawn time, so a toggle
        mid-session can't half-apply to a shell that inherited the other
        choice. *sandbox_host* and *sandbox_grants* answer the app's
        sandboxplan.SandboxHost and sandboxgrants.GrantMounts, read at each
        use (None: every sandboxed decision degrades to an unsandboxed
        launch that says so, and grants apply at the next restart).
        *seed_fits* says whether a cut's text can reach the composer whole
        (the host's: the `cut` event's byte budget); a box whose text
        can't is never cut (D55: `cut_fits_now`, and the settle's own
        check before the erase). None: every text fits."""
        self.provider = provider
        self.seed_fits = seed_fits
        self.handle = f"s-{_handle_life}-{next(_handles)}"
        self.pty = pty
        self.screen = screen
        self.host = host
        self.session_id = session_id
        self.fork = fork
        # The session this one is launched as a fork of, with a CLI that takes
        # the fork's id (`minted_id`): a new session in every other respect,
        # so only its launch reads this. `fork` is the CLI's that takes none,
        # whose session wears its origin's id.
        self.fork_of = fork_of
        # The SessionOptions the session was launched with (a start_session
        # caller's model and permission mode, the sandbox decision), or None.
        self.options = options
        # A --continue of the newest conversation in the cwd (the window's
        # "Continue last session"), assembled here like every other launch
        # (PR-3.0 item 1: no client sends a command).
        self.continue_recent = bool(continue_recent)
        # The directory the tab was handed, until the spawn settles on where
        # the shell actually runs: what cwd readers (the dock's shells, the
        # composer's file picker) answer with while nothing is spawned — the
        # new-chat screen's whole life.
        self.cwd: str | None = cwd
        self.scheduler: Scheduler = scheduler or GLibScheduler()
        # The text an open-cut took out of the CLI's box and hasn't proved
        # gone yet — what a leftover has to match before anything erases it
        # (see _verify_cut) — and the number of the cut that took it, which
        # anything writing to that box on its own account bumps to call the
        # rounds still in flight off.
        self.cut_pending: str | None = None
        self.cut_seq = 0
        # Whether a cut is still deciding what the box holds, and a send that
        # arrived while it was (see send_composed).
        self.cut_settling = False
        self.send_after_settle = False
        # A /model or /effort switch (the command, and the chat's line for
        # an agent that isn't running) held back by a cut still settling.
        self.switch_after_settle: tuple[str, str] | None = None
        # What the last close's paste-back turned into on the CLI's screen:
        # every "[Pasted text #N +M lines]" stand-in the CLI folded a piece
        # of it into, mapped to that piece's text, so the next open can put
        # the draft itself in the composer rather than the stand-in (see
        # restore_draft). `paste_back_pending` holds the pieces from the
        # moment they are fed until a screen read has said how they landed;
        # `paste_back_agent` is the CLI process the stand-ins belong to —
        # their numbers start over with a new one.
        self.pasted_back: dict[str, str] = {}
        self.paste_back_pending: list[str] | None = None
        self.paste_back_agent: int | None = None

        # The transcript, and its tail: the file monitor, the backstop poll,
        # the debounce, and whether an off-thread parse is in flight.
        self.transcript = TranscriptModel(jsonl_path)
        self._transcript_monitor = None
        self._transcript_refresh_source: int | None = None
        self._poll_source: int | None = None
        self._updating = False
        self._pr_discover = False  # a click's search, waiting for a free tick
        # Every PR this session has opened, oldest first: url -> PR with the
        # last status known for it (see _collect_prs). Replaced wholesale,
        # never mutated in place — the update thread reads it while the main
        # loop writes it.
        self.tracked_prs: dict[str, PullRequest] = {}
        self.restored_prs: list[PullRequest] = []  # this session's, from a previous run
        # PRs the session named itself, via the attach_pr tool. Folded into
        # every collection rather than written into tracked_prs, which an
        # in-flight update replaces wholesale when it lands (see attach_pr).
        # Replaced wholesale too, for the same thread-safety reason.
        self.attached_prs: dict[str, PullRequest] = {}

        # The transcript resolver: a fresh session has no id until the CLI
        # writes its transcript, which this polls for. `minted_id` is the id
        # this service put on the command line of the CLI the pty runs
        # (`claude --session-id`), so the name its transcript will have: with
        # one, the resolver binds that file, or the one a `/clear` made in its
        # place (`_minted_successor`), and no other. None with a CLI that
        # takes no id, and for a resume and a --continue, which are given
        # none.
        self.minted_id: str | None = None
        self._not_successors: set[Path] = set()  # transcripts read, and not made from minted_id
        self._minted_wait_since: float | None = None  # its first submit or turn, as the poll saw it
        self._minted_wait_told = False  # the log has it (_minted_wait)
        self._minted_tie_told = False  # and that two files claim to follow it
        self._resolver_source: int | None = None
        self._resolver_attempts = 0
        self.resolver_cwd: str | None = None  # set iff this session resolves its own transcript
        self._baselined_dirs: set[str] = set()  # dirs whose pre-existing transcripts are excluded
        self._known_transcripts: set[Path] = set()  # transcripts predating this session
        self._resolver_armed_at = 0.0  # wall-clock time polling (re)started
        self._baseline_by_created = False  # an adopted session: judge by the first record (N-M2)
        self.fork_resolve = False  # a sandboxed fork: report the new id, don't bind to it
        self._adopted = False  # taken over from the keeper: may have had input before
        self.turn_seen = False  # the CLI announced a turn, whoever prompted it (turn_heard)
        self._work_signs: set[type] = set()  # what stands of its words for one (stream_said)
        self._turn_check: int | None = None  # the look at whether they still do, while one is due

        # Activity: the per-terminal watches the window's ActivityTracker is
        # fed through (see activity.py) — the echo gate, the spinner, the
        # agent's own progress word — and the finish ledger, armed by the
        # first transcript read that lands (_apply_update) and asked by the
        # window at each finish edge.
        self.echo_gate = activity.EchoGate()
        self.spinner = activity.SpinnerWatch()
        self.progress: activity.ProgressWatch | None = (
            activity.ProgressWatch() if progress else None
        )
        self.finish_ledger = activity.FinishLedger()

        # The cwd poll, and following the agent's working directory (see
        # settle_cwd): the cwd it has to hold still at, how many polls it has
        # held it for, and the last one already acted on — offered and
        # declined counts as acted on, so a banner ignored doesn't come back
        # every two seconds.
        self._cwd_source: int | None = None
        self._follow_pending: str | None = None
        self._follow_ticks = 0
        self._follow_settled: str | None = None
        # Whether the shells open beside a new-chat screen are owed the offer
        # to follow the session into its worktree (the tab's
        # _maybe_offer_shells_follow); a launch that drops its worktree
        # disarms it.
        self.shells_follow_armed = False

        # Launching. The command typed into the shell (None for a plain
        # shell); a `-w` launch still watched for an early failure, and how
        # many times it has looked (see _check_worktree_launch); the
        # new-chat screen's prompt waiting for the CLI to take it (see
        # _new_chat_prompt_tick).
        self.progress_env = progress_env
        self.initial_command: str | None = None
        self.worktree_launch = False
        self.worktree_launch_ticks = 0
        # Looks in a row that missed the CLI since anything saw it
        # (agent_is_running); None until then, and again at each launch.
        self._worktree_cli_missed: int | None = None
        self._worktree_asked: float | None = None  # when a -w was typed (entering_worktree)
        self.new_chat_prompt: str | None = None
        self.new_chat_ticks = 0
        self.new_chat_idle_ticks = 0  # how many looks in a row found the shell idle
        # Whether the launch attached to a running background agent (the
        # provider's `claude attach`) rather than resuming a transcript: its
        # turns are announced by nothing on screen, so the agent list's word
        # is polled for it (service.tracking's background-busy poll).
        self.attached_background = False
        # A resume whose reaped worktree is being put back off the main loop
        # (see spawn): the shell is already up in the directory, the command
        # waits for the checkout.
        self._recreating: tuple[str | None, str | None, str] | None = None
        # A `-w` launch fetches the remote's default branch on the host
        # before its command is typed (worktreebase.freshen), so the new
        # worktree branches from it as it is now: owed from the settle,
        # in flight until it lands (_freshened).
        self._freshen_owed = False
        self._freshening = False

        # The sandbox: where the host and the live grants are read from; the
        # plan file a sandboxed launch typed (sandboxplan.prepare_launch),
        # unlinked when the shell exits — the box is gone by then; whether
        # that plan came from another session (a start_session sibling
        # adopts its parent's, derived for its own directory): a box this
        # session cannot rebuild by itself, so it never offers the chip's
        # restart (see can_restart_sandboxed); the box that plan was built
        # for (sandboxplan.box_dir — the session's own $HOME): the one the
        # options named, else minted at the first launch and kept across
        # restarts; whether that box was minted with no grants because the
        # session could not know whose it would be (a --continue launch):
        # the window settles what it starts with when the session resolves;
        # the worktree directory made on the host for a sandboxed `-w`
        # launch (sandboxplan.reserve_worktree), which its box is narrowed
        # to — kept across restarts, tidied when the shell exits; and the
        # chip's restart in flight: its poll's tick count, None while none is.
        self._sandbox_host = sandbox_host
        self._sandbox_grants = sandbox_grants
        self.sandbox_plan_path: str | None = None
        self.sandbox_plan_adopted = False
        self.sandbox_box = ""
        self.sandbox_defaults_owed = False
        self.reserved_worktree = ""
        self.restart_ticks: int | None = None
        # What a restart under way says: when the CLI wouldn't exit, and as
        # it types the resume.
        self._restart_words = ("", "")
        # Whether this session is to launch able to route to a client's
        # network, as it was asked (`ServiceCore`, `restart_reach`); its
        # options' `reach` is whether the line it typed says so. *refused*:
        # the last launch asked, and this machine can't.
        self.reach_asked = False
        self.reach_refused = False
        # The free port its variables call `{port}` (sessionenv; the core's
        # `_session_env` picks it), 0 until one of them asks. The agent
        # pty's row keeps it, so it is the session's for as long as the pty.
        self.env_port = 0

        # The graceful close in flight (see begin_close): whether one is,
        # its poll's tick count, whether it is a /bg handoff, what forces
        # the tab shut when a budget runs out, and the ticks since the shell
        # was told to exit (None until it has been).
        self.closing = False
        self._close_ticks = 0
        self._close_backgrounding = False
        self._force_close: Callable[[], Any] = lambda: None
        self._shell_exit_ticks: int | None = None

    # -- writing to the pty ---------------------------------------------------

    def write_text(self, text: str, launch: bool = False) -> None:
        """Type *text* into the terminal's child, as keystrokes; *launch* is
        the command that starts the CLI (`PtyPort.had_input`).

        Every write the app makes goes through here, so this is where the
        echo gate hears about it (`EchoGate.poked`: the redraw answering
        these keystrokes is not the agent working, and a carriage return
        among them is the submit that arms the gate). Through PR-1.8 the
        write was VTE's `feed_child`, whose `commit` signal told the window
        the same thing; on the service's pty the bytes never pass the
        client's VTE, so the session says it itself — and tells the host
        first, while the pty is still pristine (`SessionHost.input_sent`:
        the window's process baseline takes its last snapshot there).
        """
        self.host.input_sent(text)
        self.echo_gate.poked(text)
        self.pty.write(text.encode(), launch=launch)

    # -- the processes behind the terminal -----------------------------------

    def child_pid(self) -> int | None:
        """The shell spawned on the pty, or None while there is none."""
        return self.pty.child_pid()

    def candidate_pids(self) -> list[int]:
        """Pids worth searching for the agent process: the terminal's
        foreground process group leader, then the child originally spawned.

        The group leader is not always the process that moves — a
        daemon-hosted session leaves a wrapper at its head and runs the agent
        as its child — so both ends are worth trying.
        """
        pids = []
        foreground = self.pty.foreground_pgrp()
        if foreground is not None:
            pids.append(foreground)
        child = self.pty.child_pid()
        if child is not None:
            pids.append(child)
        return pids

    @property
    def launch_pending(self) -> bool:
        """The shell is up and the agent command is still to be typed into
        it: a reaped worktree is being checked out again (`_recreated`), or
        the default branch fetched for a new one (`_freshened`)."""
        return self._recreating is not None or self._freshening

    def shell_is_idle(self) -> bool:
        """The shell sits at its prompt and no launch is on its way: nothing
        owns the terminal, no worktree launch is watched for a retry, no
        command is still to be typed, and the shell has read all it was. One
        still in its startup file has not, however long that takes, and one
        that can't be asked is not idle, as in `_not_alone_yet`. Good for
        a shell that has just read its launch and is yet to run it too, so a
        caller that gives up on the agent wants it to stay so for a while."""
        return (
            self.pty.child_pid() is not None
            and not self.worktree_launch
            and not self.launch_pending
            and not self.has_running_command()
            and self.pty.unread_input() == 0
        )

    def has_running_command(self) -> bool:
        """True when something other than the spawned shell owns the
        terminal's foreground — the cue terminal emulators use for
        close-confirmation (e.g. claude, here)."""
        child = self.pty.child_pid()
        if child is None:
            return False
        foreground = self.pty.foreground_pgrp()
        if foreground is None:
            return False
        try:
            return foreground not in (-1, os.getpgid(child))
        except OSError:
            return False

    def agent_is_running(self) -> bool:
        """Whether the provider's CLI is alive in this terminal right now —
        the same descendant search current_agent_cwd runs, minus its
        shell-cwd fallbacks. False means whatever is at the prompt is not
        the agent (a plain shell, or something the user launched).

        A CLI found here has been up since the launch was typed, whoever
        asked: the watch on a worktree launch counts from it
        (`_check_worktree_launch`), so one that the host's own reading
        caught between two looks (a foreground flip, the /proc poll) is
        known to have come and gone."""
        cli = getattr(self.provider, "cli", "") or ""
        running = any(
            proctree.agent_descendant_cwd(pid, cli) is not None for pid in self.candidate_pids()
        )
        if running:
            self._worktree_cli_missed = 0
        return running

    def agent_pid(self) -> int | None:
        """The agent CLI's own process, found below either candidate pid."""
        cli = getattr(self.provider, "cli", "") or ""
        for pid in self.candidate_pids():
            agent = proctree.agent_descendant_pid(pid, cli)
            if agent is not None:
                return agent
        return None

    # -- reading the agent's input box --------------------------------------

    def takes_prompt(self) -> bool:
        """Whether a prompt sent right now would land in an empty input box.

        The provider reads that off the screen (see Provider.takes_prompt); all
        this does is find what it reads — the line the cursor is on, how far
        into it the cursor sits, and whether the rest of that line is the
        agent's own dim ghost text — and rule out a terminal with no agent
        in it: the shell that outlives an exited agent draws its own prompt,
        and whatever that looks like a prompt typed now goes to the shell,
        so the host's last recorded `agent_running` gates the read (§5
        ruling 40; the facts page's first required property of
        `takes_prompt`).
        """
        if self.pty.child_pid() is None:
            return False
        if not self.host.agent_running():
            return False
        column, row = self.screen.cursor()
        text = self.screen.row_text(row, self.screen.columns())
        # What the line says is enough to say yes to an empty input, and that
        # is the answer nearly every time this is asked; only a line that reads
        # as written-in is worth a second look at how it was drawn.
        if self.provider.takes_prompt(text, column):
            return True
        return self.provider.takes_prompt(text, column, self.screen.tail_is_faint(row, column))

    def mention_leading_space(self) -> str:
        """A space to put in front of a mention about to be typed, when the
        input box has a sentence in it already (dropimages.leading_space
        decides; this finds what it reads).

        That is the line the cursor is on, up to the cursor — the same
        screen `takes_prompt` reads, but read differently: this question is
        asked mid-sentence, where the prompt marker is no longer the last
        thing on the line, so what counts is the character immediately
        before the cursor rather than where the marker sits. A cursor at
        column 0 has nothing before it to read.
        """
        column, row = self.screen.cursor()
        if column <= 0:
            return ""
        return dropimages.leading_space(self.screen.row_text(row, column), column)

    def prompt_block(self) -> str:
        """Why a prompt sent to this session wouldn't land, or "" when it would.

        The sentence a PR menu greys its prompt actions out with (see
        prmenu.ActionHost). One line covers every no: an agent that has exited,
        one mid-turn, one at a permission dialog and one with half a sentence
        already typed are all "not at an empty input", and the fix for all four
        is to look at the terminal.
        """
        return "" if self.takes_prompt() else _(PROMPT_BLOCK_MSGID)

    def entered_prompt(self) -> EnteredPrompt | None:
        """The prompt typed into the agent's input box and not yet sent, or
        None with no agent, an empty box (takes_prompt — which also rules
        out the box's dim ghost suggestion, indistinguishable from typed
        text in a plain-text read), or no box on screen at all.

        The screen is read the way the other readers do — one cursor-anchored
        snapshot, never adjustment-derived grid rows (see
        terminal._resolve_wrapped_at for why), split back into screen rows
        (ScreenPort.rows) — but reaching *past* the cursor too: continuation
        rows sit below it whenever the cursor was arrowed back up into the box.
        """
        if self.pty.child_pid() is None or self.takes_prompt():
            return None
        if not self.host.agent_running():
            # No agent recorded, no box: what the screen shows is a shell's,
            # or the CLI's hint before the poll that finds the agent, and
            # neither is typed text (the verification of PR 648, V3).
            return None
        _column, cursor_row = self.screen.cursor()
        rows = self.screen.rows()
        return self.provider.entered_prompt(rows, cursor_row, self.screen.columns())

    def side_panel(self) -> tuple[int, int] | None:
        """The columns the CLI's own side panel takes and the screen's they
        are out of; (0, columns) with none up or no agent, None when the
        screen doesn't say (Provider.side_panel_columns)."""
        columns = self.screen.columns()
        if self.pty.child_pid() is None or not self.host.agent_running():
            return 0, columns
        taken = self.provider.side_panel_columns(self.screen.rows(), columns)
        return None if taken is None else (taken, columns)

    def visible_screen_text(self) -> str:
        """Everything on the terminal's visible screen, as plain text.

        Anchored to the cursor rather than to the scroll position, like the
        other screen readers here: what the user has scrolled back to never
        changes what the provider is shown. "" with no child running.
        """
        if self.pty.child_pid() is None:
            return ""
        return self.screen.visible_text()

    def worktree_exit_prompt_keystrokes(self) -> str | None:
        """Keystrokes that accept the agent's "leaving a worktree" dialog if
        it's showing right now, or None if it isn't (see
        Provider.worktree_exit_prompt). The whole visible screen, not just
        the cursor's line — this dialog is a multi-line menu, not something
        drawn at the input prompt."""
        if self.pty.child_pid() is None:
            return None
        return self.provider.worktree_exit_prompt(self.visible_screen_text())

    def screen_first_column(self) -> tuple[tuple[str, ...], tuple[int, int]] | None:
        """The first character of each visible screen row ("" for a blank
        one), with the (columns, rows) grid it was read at — what the
        window's SpinnerWatch compares between samples — or None with no
        child to be busy. Anchored to the cursor like the other screen
        readers, so the user scrolling back never changes what is read."""
        if self.pty.child_pid() is None:
            return None
        return self.screen.first_column(), (self.screen.columns(), self.screen.row_count())

    # -- typing prompts and switches -----------------------------------------

    def inject_prompt(self, text: str) -> None:
        """Type *text* into the agent, send it, and put the tab in front.

        What the PR menu's prompt actions do. Only offered while
        `takes_prompt` says the input is empty, so nothing of the user's is
        ever sent along with it.

        The Return goes in a second write, a beat later, rather than on the
        end of the first: an agent CLI reads a chunk arriving all at once as a
        paste, and a Return inside a paste is a newline in the box — it left
        the prompt typed out and waiting for someone to press enter. Arriving
        on its own, after the input has settled, it submits.
        """
        self.post_prompt(text)
        self.host.focus_terminal()

    def inject_prompt_unfocused(self, text: str) -> None:
        """Submit *text* to the agent without taking focus or the view — what
        a background spawn does with the prompt the start_session tool handed
        it (`startsession._Spawn`). inject_prompt's sibling, minus the
        grab: a session no one is looking at must not pull the keyboard over.

        Where inject_prompt only ever carried the PR menu's one-liners, a tool
        prompt is arbitrary user text and often multi-line. It is wrapped in an
        explicit bracketed paste so its newlines stay literal in the box
        however the write is chunked — the CLI keeps bracketed paste on — and
        whatever in it is a key and no text (a stray submit mid-prompt, a
        Ctrl+C, an early close of the wrapper) is stripped first
        (`plain_text`). The submitting Return still travels on its own a beat
        later (post_prompt), after the paste has closed, so the whole thing
        lands as one turn.
        """
        self.post_prompt(bracketed_paste(text))

    def post_prompt(self, text: str) -> None:
        """Type *text* into the agent and submit it a beat later (see
        inject_prompt for why the Return travels alone) — without touching
        focus, for the callers that shouldn't move it (a switch, while the
        composer holds the keyboard)."""
        self.write_text(text)
        self.scheduler.timeout_add(PROMPT_SUBMIT_MS, self._submit_prompt)

    def _submit_prompt(self) -> bool:
        self.write_text("\r")
        return GLib.SOURCE_REMOVE

    def switch_model(self, model_id: str) -> None:
        """Post the provider's model-switch command to the chat — what a
        pick in either model menu (the footer label's, the composer's)
        means. The command is a prompt like any other to the terminal; the
        CLI answers it in the transcript, and the footer label follows
        within a poll. See _post_switch for how it reaches the box."""
        command = self.provider.model_switch_command(model_id)
        if command is None:
            return
        self._post_switch(command, _("Model switch: the agent isn't running in this tab"))

    def switch_effort(self, effort: str) -> None:
        """Post the provider's effort-switch command to the chat — what a
        pick in either effort menu (the footer chip's, the composer's)
        means, on the same terms as switch_model: the CLI answers in the
        transcript, and the chip follows within a poll."""
        command = self.provider.effort_switch_command(effort)
        if command is None:
            return
        self._post_switch(command, _("Effort switch: the agent isn't running in this tab"))

    def _post_switch(self, command: str, not_running: str) -> None:
        """Type a switch *command* into the CLI's box — the road both
        switch_model and switch_effort take. *not_running* is the chat's
        line when there is no agent to type it to.

        With the composer up, the CLI's box is the composer's to manage —
        emptied by the open-cut — so the command types straight in and the
        composer stays exactly as it was, draft and all: switching models
        mid-draft is the point of putting a picker there. The two cut races
        the composer's own send can hit apply unchanged (send_composed tells
        them in full): a cut still settling holds the command back and
        _end_settling lets it go, and one still proving the box empty gets
        finished first, a beat ahead of the command.

        Without a composer the box is the user's, so the command is only
        posted at an empty prompt — inject_prompt's own bargain — and the
        chat says why when it isn't.
        """
        if not self.agent_is_running():
            self.host.paint(not_running)
            return
        if self.host.composer_open():
            if self.cut_settling:
                self.switch_after_settle = (command, not_running)
                return
            leftover = self._take_cut_leftover()
            if leftover:
                self.write_text(leftover)
                self.scheduler.timeout_add(CUT_VERIFY_MS[0], self._post_after_cut, command)
            else:
                self.post_prompt(command)
            # The keyboard goes back to the draft: the popover's close is
            # about to hand focus to the button that opened it, so the
            # re-grab waits out that close (popovers undo a grab made during
            # their own action).
            self.host.refocus_composer()
            return
        block = self.prompt_block()
        if block:
            self.host.paint(block)
            return
        self.inject_prompt(command)

    def _post_after_cut(self, text: str) -> bool:
        self.post_prompt(text)
        return GLib.SOURCE_REMOVE

    # -- the composer's send -------------------------------------------------

    def send_composed(self, text: str, clear: Callable[[], None]) -> None:
        """Submit *text*, the composer's draft, to the agent — the composer's
        Send once the tab has dealt with an empty draft. *clear* empties
        the composer (and lowers it, unless it is docked) the moment the
        send is sure to go ahead.

        Not re-gated on takes_prompt: the box was emptied at open, and
        anything typed into the terminal since submits along with this,
        same as if the user had pressed Enter there. It IS re-gated on the
        agent still being in the terminal — the text-then-Return of a submit
        aimed at a shell would *execute* the draft — and an undeliverable
        send keeps the panel up with the draft in it, losing nothing.

        A send can outrun the open-cut, which is a chain of screen reads
        and takes a beat (see begin_cut). Two beats to outrun, and one each:

        * A cut still deciding what the box holds is *waited* for, never
          worked around — the box would otherwise keep the prompt that was
          about to be taken out of it, and typing this one after it sends
          the two jammed together. `_end_settling` sends for us the moment
          it knows (`SessionHost.resend_composed`).

        * A cut that has erased but not yet proved the box empty carries
          its last check here: whatever it still can't account for is
          erased first, a beat ahead of the prompt rather than in front of
          it in the same write — a chunk opening with backspaces is a
          chunk the CLI could read as pasted text.
        """
        if self.cut_settling:
            self.send_after_settle = True
            return
        if not self.agent_is_running():
            self.host.paint(_("Composer: the agent isn't running in this tab"))
            return
        leftover = self._take_cut_leftover()
        clear()
        if leftover:
            self.write_text(leftover)
            self.scheduler.timeout_add(CUT_VERIFY_MS[0], self._inject_after_cut, text)
            return
        self.inject_prompt(text)

    def _inject_after_cut(self, text: str) -> bool:
        self.inject_prompt(text)
        return GLib.SOURCE_REMOVE

    def _take_cut_leftover(self) -> str | None:
        """What a cut still pending left in the box, as the keys that erase
        it — and the cut called off: the text about to be typed is not a
        cut's to erase."""
        leftover = (
            self._leftover_cut_keys(self.cut_pending) if self.cut_pending is not None else None
        )
        self.cut_pending = None
        self.cut_seq += 1
        return leftover

    def cancel_cut(self) -> None:
        """Call off any cut in flight: the box is about to hold the
        composer's text again (a close's paste-back), and no round of an
        older cut may erase that."""
        self.cut_pending = None
        self.cut_seq += 1

    # -- the composer's open-cut ---------------------------------------------

    def _seed_fits(self, text: str) -> bool:
        return self.seed_fits is None or bool(self.seed_fits(text))

    def cut_fits_now(self) -> bool:
        """Whether the box's text as the screen shows it now, stand-ins
        expanded, could reach a composer whole (*seed_fits*). False is the
        `cut` request's refusal (D55): the box is left as it is and the
        composer opens empty over it, nothing the user typed shortened. A
        box that can't be read, or holds a stand-in that isn't ours, fits
        here: the settle decides those (`_apply_cut`)."""
        prompt = self.entered_prompt()
        if prompt is None or not prompt.text.strip():
            return True
        text = self._expand_box_read(prompt.text)
        return text is None or self._seed_fits(text)

    def begin_cut(self, sink: CutSink) -> None:
        """Take the typed-but-unsent prompt out of the CLI's input box and
        into the composer behind *sink* — the open-cut, run as a chain of
        screen reads.

        Both halves of it need a beat, which is why this isn't an inline
        read at open:

        * The **read** is only worth trusting once the screen has stopped
          moving. The CLI echoes what was typed a repaint later, so a
          composer opened from the keyboard the instant a prompt was typed
          reads a line still catching up — and erasing that read would eat
          the characters it hadn't shown yet, which no later round can get
          back. A run of identical reads is the settle test, and a box
          that never settles is left alone.

        * The **erase** is checked afterwards, because a read can fall
          short of the buffer it renders even settled: an invisible
          trailing space is dropped, and so is the space a wrap ate
          between two long words. The erase is one backspace per character
          read, running backwards from the end, so a read one character
          short leaves the box holding the *first* character of the prompt
          — which the composer's copy starts with too, so the send that
          follows types it twice.

        Nothing is cut when there is nothing to take or the provider can't
        clear its box safely: no half-cut that leaves the text behind for
        a send to duplicate.
        """
        self.cut_pending = None
        self.cut_seq += 1
        self.cut_settling = True
        self._settle_cut(sink, self.cut_seq, None, 0, 0)

    def _settle_cut(
        self,
        sink: CutSink,
        seq: int,
        previous: EnteredPrompt | None,
        agreed: int,
        attempt: int,
    ) -> bool:
        """One settle read, cutting once *agreed* of them in a row match.

        An empty box answers None to every read, which agrees with itself
        like any other answer: the ordinary open settles on the fourth read
        and cuts nothing.

        Every way out of here ends the settling, because a send held back
        for it (`send_after_settle`) has to be let go of on all of them.
        """
        if not self._cut_alive(sink, seq):
            self._end_settling()
            return GLib.SOURCE_REMOVE
        prompt = self.entered_prompt()
        agreed = agreed + 1 if _prompt_read(prompt) == _prompt_read(previous) else 1
        if agreed >= CUT_SETTLE_READS:
            self._apply_cut(sink, seq, prompt)
            self._end_settling()
            return GLib.SOURCE_REMOVE
        if attempt >= CUT_SETTLE_TRIES:
            sink.ended()
            self._end_settling()  # never still: the box keeps its text
            return GLib.SOURCE_REMOVE
        self.scheduler.timeout_add(
            CUT_SETTLE_MS, self._settle_cut, sink, seq, prompt, agreed, attempt + 1
        )
        return GLib.SOURCE_REMOVE

    def _end_settling(self) -> None:
        """The cut has decided; send whatever was waiting on it.

        The waiting send is re-taken from the composer rather than replayed
        from the text it carried, because a cut that landed has just seeded
        that box: what goes out is the CLI's text and the draft written
        under it, in the order they were written, which is what the send
        would have carried had it come a moment later.

        A model or effort switch held the same way goes first — it was asked
        of the session the prompt is about to be sent to — unless a send is
        waiting too, in which case the switch yields the box and re-posts
        itself once the send has typed and submitted (a beat past the
        send's slowest path), through the ordinary "no composer over the
        box" road."""
        self.cut_settling = False
        held = self.switch_after_settle
        self.switch_after_settle = None
        if held is not None and not self.send_after_settle:
            self._post_switch(*held)
        elif held is not None:
            self.scheduler.timeout_add(
                CUT_VERIFY_MS[0] + 2 * PROMPT_SUBMIT_MS, self._switch_after_send, held
            )
        if not self.send_after_settle:
            return
        self.send_after_settle = False
        self.host.resend_composed()

    def _switch_after_send(self, held: tuple[str, str]) -> bool:
        self._post_switch(*held)
        return GLib.SOURCE_REMOVE

    def _apply_cut(self, sink: CutSink, seq: int, prompt: EnteredPrompt | None) -> None:
        """Erase the settled read from the box, seed it into the composer,
        and start checking that the box really emptied.

        What is seeded is the read with any stand-in of ours expanded back
        into the draft it folded (see `restore_draft`); the erase still
        works from the read as drawn, which is what the verify rounds
        compare against — a stand-in goes on the first backspace that
        reaches it, and the ones budgeted for its characters land on an
        empty box. A stand-in that isn't ours lowers the composer instead
        (`CutSink.refuse`): the box holds a paste no read can recover, and
        an empty box is the one thing a cut must never make of it."""
        if prompt is None or not prompt.text.strip():
            self.pasted_back = {}  # nothing folded is left on screen
            sink.ended()
            return
        text = self._expand_box_read(prompt.text)
        if text is None:
            sink.refuse()
            return
        if not self._seed_fits(text):
            # D55's belt: the request was refused on the live read already
            # (`cut_fits_now`); should the settled read come out larger,
            # the box is still not erased. The composer keeps what it has.
            log.info("session %s: a cut whose text can't be carried is left in the box", self.handle)
            sink.ended()
            return
        keys = self.provider.clear_prompt_keys(prompt)
        if not keys:
            sink.ended()
            return
        self.write_text(keys)
        self.cut_pending = prompt.text
        self.pasted_back = {}  # spent: the stand-ins are being erased
        sink.seed(text)
        self.scheduler.timeout_add(CUT_VERIFY_MS[0], self._verify_cut, sink, seq, 0)

    def _verify_cut(self, sink: CutSink, seq: int, index: int) -> bool:
        """Re-read the box after an erase and finish the job if it fell
        short (see begin_cut for how it can).

        Only a leftover the cut can account for is touched: the erase runs
        backwards from the end, so whatever it failed to reach is a prefix
        of what was read. Anything else on that line got there some other
        way — the user typing into the terminal, the agent redrawing — and
        is left alone, which also ends the checking.
        """
        if not self._cut_alive(sink, seq) or self.cut_pending is None:
            return GLib.SOURCE_REMOVE
        keys = self._leftover_cut_keys(self.cut_pending)
        if keys is None:
            self.cut_pending = None  # emptied, or not ours to erase
            return GLib.SOURCE_REMOVE
        self.write_text(keys)
        if index + 1 < len(CUT_VERIFY_MS):
            self.scheduler.timeout_add(
                CUT_VERIFY_MS[index + 1], self._verify_cut, sink, seq, index + 1
            )
        return GLib.SOURCE_REMOVE

    def _leftover_cut_keys(self, cut: str) -> str | None:
        """Keystrokes erasing what a cut of *cut* left in the input box, or
        None when the box is empty or holds something that cut can't
        account for (see _verify_cut).

        An erase still queued reads as the whole prompt, which is a prefix
        of itself: the answer is another full line of backspaces, and the
        two lines of them meet an emptied box between them — where the
        spare ones are no-ops."""
        left = self.entered_prompt()
        if left is None or not left.text or not cut.startswith(left.text):
            return None
        return self.provider.clear_prompt_keys(left)

    def _cut_alive(self, sink: CutSink, seq: int) -> bool:
        """Whether cut *seq* still has a composer to cut into and an agent
        to cut from.

        A composer closed mid-chain has already typed its text back into
        the box (a close), and a send has just typed a prompt into it — no
        later round of a chain may erase *those*, and bumping `cut_seq` is
        how each of them says so."""
        return seq == self.cut_seq and sink.alive() and self.agent_is_running()

    # -- the close's paste-back ----------------------------------------------

    def restore_draft(self, text: str) -> bool:
        """A closing composer's draft goes back into the CLI's input box —
        or, when there is no agent there to take it, nowhere: False, and
        the tab stashes it.

        Into the box it goes as pieces, each a bracketed paste small enough
        that the CLI shows it in full (`composerkeys.paste_pieces`) rather
        than folding it into a "[Pasted text #N +M lines]" stand-in, which
        the next open's cut would take at face value — the draft behind it
        unreadable and, once the stand-in was erased, gone. Should a piece
        be folded anyway (a CLI with other limits), a read of the box a beat
        later writes down which stand-in holds which piece, and the next
        open puts the piece back in the composer in the stand-in's place
        (see `_verify_paste_back`, `_apply_cut`).
        """
        if not self.agent_is_running():
            return False
        restored = composerkeys.restore_text(text)
        if restored:
            pieces = composerkeys.paste_pieces(restored)
            self.write_text("".join(bracketed_paste(piece) for piece in pieces))
            self.pasted_back = {}
            self.paste_back_pending = pieces
            self.paste_back_agent = self.agent_pid()
            self.scheduler.timeout_add(CUT_VERIFY_MS[0], self._verify_paste_back, pieces, 0)
        return True

    def _verify_paste_back(self, pieces: list[str], index: int) -> bool:
        """Read how a close's paste-back landed, on the cut's own verify
        schedule: the first read that finds the box holding the pieces
        settles it, and a beat that finds no box (the agent mid-redraw) or
        a box that doesn't align yet (a repaint caught halfway) leaves them
        pending for the next. Pieces still unsettled after the last beat —
        an open's cut has emptied the box already, say — are given up on:
        nothing is recorded, and a stand-in seen later reads as somebody
        else's."""
        if self.paste_back_pending is not pieces:
            return GLib.SOURCE_REMOVE  # a later close, or an open got there first
        prompt = self.entered_prompt()
        if prompt is not None:
            self._settle_paste_back(prompt.text)
        if self.paste_back_pending is pieces:
            if index + 1 < len(CUT_VERIFY_MS):
                self.scheduler.timeout_add(
                    CUT_VERIFY_MS[index + 1], self._verify_paste_back, pieces, index + 1
                )
            else:
                self.paste_back_pending = None
        return GLib.SOURCE_REMOVE

    def _settle_paste_back(self, screen: str) -> None:
        """Align the pending pieces with *screen* and, if they fit, record
        the stand-ins among them. Pieces that don't fit stay pending — the
        read may have caught the box mid-draw — for the next read to try."""
        pieces = self.paste_back_pending
        if pieces is None:
            return
        record = composerkeys.pasted_back(screen, pieces)
        if record is None:
            return
        self.pasted_back = record
        self.paste_back_pending = None

    def _expand_box_read(self, screen: str) -> str | None:
        """*screen* (an `entered_prompt` read) with the stand-ins the last
        paste-back left replaced by the text they hold, or None when it
        holds a stand-in that isn't ours — what an open must not cut. A
        record from another CLI process doesn't count: stand-in numbers
        start over with each one."""
        if self.paste_back_pending is not None:
            self._settle_paste_back(screen)
        record = self.pasted_back
        if record and self.paste_back_agent != self.agent_pid():
            record = {}  # the /proc walk is only paid while there is a record to scope
        return composerkeys.expand_pasted_back(screen, record)

    def foreign_paste_in_box(self) -> bool:
        """Whether the CLI's box holds a paste Collins can't read (see
        `_expand_box_read`) — asked before a composer is raised over it.
        Pieces still unaligned after this glance are given the benefit of
        the doubt: the cut's settled read is the one that decides."""
        prompt = self.entered_prompt()
        if prompt is None:
            return False
        expanded = self._expand_box_read(prompt.text)
        if expanded is None and self.paste_back_pending is not None:
            return False
        return expanded is None

    # -- where the agent is, and what runs below it --------------------------

    def current_agent_cwd(self) -> str | None:
        """Best-effort cwd of what's running in the agent terminal: the
        foreground process if any (the agent may have cd'd into a worktree),
        else the shell, else the directory the session started in.

        Each candidate's agent descendants are searched before falling back
        to the candidate itself; see `candidate_pids`.
        """
        cli = getattr(self.provider, "cli", "") or ""
        for pid in self.candidate_pids():
            cwd = proctree.agent_descendant_cwd(pid, cli)
            if cwd is not None:
                return cwd
            cwd = proctree.process_cwd(pid)
            if cwd is not None:
                return cwd
        return self.cwd

    def owns_pid_ancestors(self, ancestors: set[int]) -> bool:
        """Whether one of *ancestors* is a process this session's terminal runs.

        *ancestors* is a pid plus its whole parent chain (proctree.
        ancestor_pids) — how a session MCP tool call is traced back to the
        tab whose shell spawned its `claude`: the shim that sent it is a
        child of that CLI, so the tab's own processes sit in its ancestry.
        Both candidate ends are tested (see `candidate_pids`); a daemon-
        hosted process descends from systemd instead, matches no tab
        anywhere, and gets the dispatcher's clean identity error.
        """
        return any(pid in ancestors for pid in self.candidate_pids())

    def has_background_descendant(self, ignore: Collection[str] = frozenset()) -> bool:
        """Whether the agent has something still running below it right now —
        a tool call in flight, or a background job (a dev server, a long
        build) it started and left running. An extra "still working" signal
        for a session whose terminal has otherwise gone quiet; see
        `ActivityTracker` in activity.py.

        *ignore* is the session's plumbing baseline — cmdlines of the MCP
        servers the CLI keeps alive for its whole life, which are children of
        the agent but never work (see proctree.has_live_descendant)."""
        cli = getattr(self.provider, "cli", "") or ""
        return any(proctree.has_live_descendant(pid, cli, ignore) for pid in self.candidate_pids())

    def background_descendant_cmdlines(self) -> set[str]:
        """The cmdlines of everything running directly below this session's
        agent right now. Sampled while nothing has ever been submitted to a
        freshly spawned tab, this is the agent's own plumbing — the baseline
        `has_background_descendant` is later told to ignore."""
        cli = getattr(self.provider, "cli", "") or ""
        cmdlines: set[str] = set()
        for pid in self.candidate_pids():
            cmdlines |= proctree.descendant_cmdlines(pid, cli)
        return cmdlines

    def current_permission_mode(self) -> str:
        """Best-effort permission mode of the agent right now: the last mode
        its transcript recorded (the CLI stamps every user turn, and every
        shift+tab change, with one), else the mode the session was launched
        with, else "" — the CLI's default. What start_session inherits into
        a spawned sibling."""
        mode = self.transcript.permission_mode()
        if mode:
            return mode
        return self.options.permission_mode if self.options else ""

    def current_model(self) -> str:
        """Best-effort model of the agent right now: the one its transcript
        recorded on the last reply (a full id; ``/model`` and fast-mode
        switches included), else the --model the session was launched with,
        else "" — the CLI's configured default. What start_session inherits
        into a spawned sibling."""
        model = self.transcript.model()
        if model:
            return model
        return self.options.model if self.options else ""

    def current_effort(self) -> str:
        """Best-effort effort level of the agent right now: the one its
        transcript stamped on the last reply (``/effort`` switches
        included), else the --effort the session was launched with, else ""
        — the CLI's configured default. What start_session inherits into a
        spawned sibling."""
        effort = self.transcript.effort()
        if effort:
            return effort
        return self.options.effort if self.options else ""

    # -- activity ---------------------------------------------------------------

    def redraw_counts(self, startup_held: bool) -> bool:
        """Whether a redraw of the terminal reads as the agent working — the
        verdict the tracker marks the session busy on (`ServiceActivity.
        on_settled`, once per output settle). *startup_held* is the
        tracker's word that a fresh spawn's ungated sources are still held
        (`ServiceActivity.startup_held`).

        It counts unless the terminal is merely answering the app — see
        EchoGate. Second opinion, gate or no gate: motion in the screen's
        first column is the agent's own spinner (or its output scrolling
        through), however the redraw showing it was caused — see
        SpinnerWatch. Sampled even when the gate already said yes, so the
        watch always has a fresh baseline to compare the next redraw against
        — and even while the startup hold discounts the verdict: a spawning
        CLI's welcome paint animates too, and it is no turn. Unless the
        agent itself just called the turn over: these redraws are its
        trailing repaints (the prompt box returning, the indicator fading),
        and starting a pole on them would blip the instant-down the termprop
        finish just delivered. See ProgressWatch.quiet.
        """
        agent_output = self.echo_gate.counts((self.screen.columns(), self.screen.row_count()))
        if self.spinner.due() and (reading := self.screen_first_column()) is not None:
            spinning = self.spinner.sample(*reading) and not startup_held
            agent_output = spinning or agent_output
        if self.progress is not None and self.progress.quiet():
            agent_output = False
        return agent_output

    # -- the transcript ------------------------------------------------------

    def set_transcript_path(self, jsonl_path: str | Path | None) -> None:
        """Tail a transcript for what the session reads out of it (touched
        files, pull requests, model, effort, attachments). Used on resume,
        and again once a brand-new session's file appears on disk."""
        self.transcript.set_path(jsonl_path)
        # Another session's PRs (and another session's model); re-read from the
        # new transcript below, and the PRs restored again by the window once
        # this session is known.
        self.tracked_prs = {}
        self.restored_prs = []
        self.host.transcript_reset()
        self._watch_transcript(jsonl_path)

    @property
    def transcript_path(self) -> str | None:
        """The transcript this session is tailing, or None."""
        path = self.transcript.path
        return str(path) if path else None

    def finish_witness(self) -> tuple[tuple[int, int], int | None]:
        """What the transcript says right now, for the finish ledger: its
        stamp (turn ends and replies parsed so far) and the file's size on
        disk (None without a file) — the second witness the ledger's final
        verdict weighs. A `stat` on the main thread: cheap, and read at the
        edge itself rather than off the last landing, so growth the parser
        hasn't seen yet still shows."""
        size = None
        path = self.transcript.path
        if path is not None:
            try:
                size = path.stat().st_size
            except OSError:
                size = None
        return self.transcript.stamp, size

    def relocate_transcript(self, jsonl_path: str | Path) -> None:
        """Follow this session's transcript to a new path.

        Entering a worktree makes the CLI re-key the session's transcript
        under a project directory named for the new working directory, which
        moves the file out from under the monitor watching it. Nothing about
        the session changed, so unlike `set_transcript_path` this keeps the
        chips and everything already parsed — it only re-aims the tail and the
        monitor at where the file lives now.
        """
        self.transcript.relocate(jsonl_path)
        self._watch_transcript(jsonl_path)

    def _watch_transcript(self, jsonl_path: str | Path | None) -> None:
        """Point the file monitor at *jsonl_path* and kick off a read."""
        if self._transcript_monitor is not None:
            self._transcript_monitor.cancel()
            self._transcript_monitor = None
        if jsonl_path:
            self._transcript_monitor = self.scheduler.monitor_file(
                str(jsonl_path), self._on_transcript_event
            )
            self._ensure_poll()
            self.request_update()

    def _ensure_poll(self) -> None:
        if self._poll_source is None:
            self._poll_source = self.scheduler.timeout_add(PROMPT_POLL_MS, self._poll)

    def _poll(self) -> bool:
        if not self.host.alive():  # tab closed/detached → stop ticking
            self._poll_source = None
            return GLib.SOURCE_REMOVE
        self.request_update()
        return GLib.SOURCE_CONTINUE

    def _on_transcript_event(self) -> None:
        if self._transcript_refresh_source is not None:
            return
        self._transcript_refresh_source = self.scheduler.timeout_add(
            TRANSCRIPT_DEBOUNCE_MS, self._debounced_update
        )

    def _debounced_update(self) -> bool:
        self._transcript_refresh_source = None
        self.request_update()
        return GLib.SOURCE_REMOVE

    def request_update(self, discover: bool = False) -> None:
        """Parse newly-appended transcript bytes off the main thread (big
        tool-result lines would otherwise freeze the UI), then land the
        result on the main loop (`_apply_update`).

        `discover` asks the branch which PR it has. It is only ever set by the
        footer's refresh button; a request that arrives while one is running is
        carried to the next poll rather than dropped, so the click always gets
        its lookup.
        """
        if self._updating:
            self._pr_discover = self._pr_discover or discover
            return
        self._updating = True
        looking = discover or self._pr_discover
        self._pr_discover = False

        def work() -> None:
            try:
                self.transcript.update()
            except Exception:
                pass
            found = self._look_up_branch_pr() if looking else None
            try:
                tracked = self._collect_prs(found)
                # reads the gh status cache, so it belongs on this thread too;
                # a session with no linked PR touches no files at all
                prs = [self._enriched(pr) for pr in tracked[-MAX_PR_CHIPS:]]
            except Exception:
                tracked, prs = None, self.host.shown_prs()  # leave the chips as they are
            # PRIORITY_DEFAULT, not the idle default: this landing is what
            # resets _updating, and a default-idle callback can be starved
            # indefinitely by a busy frame clock (GTK's layout/paint phases
            # outrank it) — under CI's Xvfb it never ran at all, wedging the
            # gate and dropping every later update. A timeout-priority landing
            # cannot be starved by redraw.
            self.scheduler.idle_add(
                self._apply_update,
                prs,
                looking and found is None,
                tracked,
                priority=GLib.PRIORITY_DEFAULT,
            )

        self.scheduler.background(work)

    def _collect_prs(self, found: PullRequest | None) -> list[PullRequest]:
        """Every PR this session knows about, oldest first. On the update thread.

        Four sources, in the order a PR can first be known from them: the list
        restored from a previous run, the transcript's pr-links, the PRs the
        session attached itself (the attach_pr tool), and whatever the refresh
        button just found on the branch. A URL is only ever added — a PR the
        session opened stays on the row once the branch has moved on, which is
        the whole point of showing all of them.

        Uncapped, and it must stay that way even though the row isn't: cap the
        list here and the PRs trimmed off the front would come back from the
        transcript on the next poll — as the *newest* entries — and the row
        would spin.
        """
        try:
            links = self.transcript.pull_requests()
        except Exception:
            links = []
        collected = merge_ordered(self.tracked_prs.values(), links)
        for attached in self.attached_prs.values():
            if all(pr.url != attached.url for pr in collected):
                collected.append(attached)
        if found is not None and all(pr.url != found.url for pr in collected):
            collected.append(found)  # a PR nothing else knows about: it is the newest
        return collected

    def _enriched(self, pr: PullRequest) -> PullRequest:
        """*pr* with its title and CI status, fetching them when due.

        A merged PR that already has a title is left alone: it has no checks
        left to run and shows no badge anyway, so an old chip on a long-lived
        session never costs another `gh` call. One with no title still asks
        once — the PR menu has a line to fill, and a list saved before
        Collins knew about titles has nothing in it.
        """
        return pr if pr.merged and pr.title else (enrich(pr) or pr)

    def _look_up_branch_pr(self) -> PullRequest | None:
        """The refresh button's own path to a PR: whatever branch is checked out
        right now, then gh. Runs on the update thread.

        cwd and branch are re-read here rather than taken from the footer's 2s
        poll, so a click straight after a checkout asks about the branch the user
        is actually on instead of the one the last tick happened to see.

        Every chip already on the row is marked due first, so one click
        refreshes the lot — status is the other half of what the button is for,
        and a branch that turns up nothing still leaves the row up to date.
        """
        for pr in self.host.shown_prs():
            if not pr.merged:
                invalidate(pr.url)
        cwd = self.current_agent_cwd()
        try:
            return discover_pr(cwd, current_branch(cwd))
        except Exception:
            return None

    def _apply_update(
        self,
        prs: list[PullRequest] | None = None,
        lookup_empty: bool = False,
        tracked: list[PullRequest] | None = None,
    ) -> bool:
        """Land an update's results on the main loop.

        *prs* is what the row shows (the newest MAX_PR_CHIPS, with status);
        *tracked* is everything the session knows about, which is what the
        next collection starts from — None when the update failed and the
        row is being left alone. What goes on to the host is read back off
        the merged list: a restore that arrived while this read was running
        is in that one and not in *prs*, and the host saves what it is
        handed, so *prs* itself would drop the restored PRs from the list
        they were just restored from.
        """
        self._updating = False
        if not self.finish_ledger.armed and self.transcript.loaded:
            # The first full read: where finishes are measured from. A tab
            # whose file never appears (a CLI with transcript saving off, a
            # fresh spawn before its resolver binds) stays unarmed, and its
            # edges pass as they always have.
            self.finish_ledger.arm(*self.finish_witness())
        if tracked is not None:
            # The shown ones come back with status, and they keep it: it is
            # what the chips fall back to when a poll brings nothing new (a
            # failed fetch, or no fetch at all), and what gets saved for the
            # next run. A fetch that does land replaces it wholesale.
            shown = {pr.url: pr for pr in prs or []}
            self.tracked_prs = {pr.url: shown.get(pr.url, pr) for pr in tracked}
            self._merge_restored()
            prs = list(self.tracked_prs.values())[-MAX_PR_CHIPS:]
        self.host.transcript_landed(prs or [], lookup_empty)
        return GLib.SOURCE_REMOVE

    def restore_prs(self, records: object) -> None:
        """Re-adopt the PRs saved for this session.

        The service calls this before the first read of a session that has
        an id, and when one gets its id (`ServiceCore.restore_saved_prs`);
        the window does too (through the tab) once the session is known. The
        hub's session-changed calls it again for every list somebody else
        writes: from the tab while there is one, from the service while
        there is none. The transcript's own pr-links come
        back on the next poll anyway, but a PR a branch lookup found is
        written down nowhere else, and a PR that was already merged shows its
        mark before any `gh` call goes out.
        """
        restored = from_records(records)
        if not restored:
            return
        self.restored_prs = restored
        self._merge_restored()
        self.request_update()

    def attach_pr(self, pr: PullRequest) -> bool:
        """Adopt a PR named from outside the transcript — the attach_pr
        session tool. False when the session already tracks it.

        Kept in a dict of its own rather than written into tracked_prs: an
        update already in flight when the call lands replaces that wholesale,
        so a direct write could be lost. _collect_prs folds these in on every
        pass instead, and the update requested here gets the new chip its
        title and status.
        """
        if pr.url in self.tracked_prs or pr.url in self.attached_prs:
            return False
        self.attached_prs = {**self.attached_prs, pr.url: pr}
        self.request_update()
        return True

    def _merge_restored(self) -> None:
        """Put this session's restored PRs back at the head of the tracked list.

        Replayed after every update lands, not just once: an update that was
        already in flight when the window restored (opening a tab starts one
        immediately) would otherwise finish and overwrite the restore with the
        list it had snapshotted before it. The saved order decides where a PR
        the transcript never mentions belongs; the live copy of one it does
        mention wins on everything except its place in the row, unless it is
        a bare link: a session that gets its id after its first read has
        tracked the transcript's links by then, and one of those, with no
        title, does not blank the title and state saved for its PR.
        """
        if not self.restored_prs:
            return
        live = list(self.tracked_prs.values())
        merged = {pr.url: pr for pr in merge_ordered(self.restored_prs, live)}
        saved = {pr.url: pr.title for pr in self.restored_prs}
        # Positions keep, values don't.
        merged.update({pr.url: pr for pr in live if pr.title or not saved.get(pr.url)})
        self.tracked_prs = merged

    # -- the transcript resolver ------------------------------------------------

    def start_resolver(self, cwd: str, since: float | None = None) -> None:
        """Find the transcript of the session this terminal is about to
        start in *cwd*. The transcript only appears once the first prompt is
        sent, which can be arbitrarily long after the tab opens: poll for as
        long as the tab is in the foreground; in the background allow ~3 min
        before pausing, and resume whenever the tab is brought back
        (`arm_resolver`, which the tab calls on every map). *since* is a
        session adopted from the keeper (PR-3.6) whose shell started then
        (wall-clock seconds): the baseline is that moment, not now, so a
        transcript its CLI wrote before the restart is its own to bind, not
        another session's to leave out."""
        self.resolver_cwd = cwd
        self.arm_resolver(since)

    def arm_resolver(self, since: float | None = None) -> None:
        if self.resolver_cwd is None or (self.session_id is not None and not self.fork_resolve):
            return  # never started for this session, or already resolved
        self._resolver_attempts = 0
        if self._resolver_source is not None:
            return  # already polling; just refresh the background budget
        if since is not None and not self._resolver_armed_at:
            self._resolver_armed_at = since
            # An adopted session judges a transcript by when its session
            # began (its first record's timestamp), not by its last write:
            # an active sibling in the same cwd writes after the adopted
            # shell started yet began long before it (the verification of
            # PR 629, N-M2).
            self._baseline_by_created = True
        # A brand-new session must attach to a transcript that appeared while
        # polling: the newest one *existing* at (re)start belongs to some other
        # session — a submitted prompt creates the file well within the ~3 min
        # background budget, so anything from a pause can't be ours either.
        # `--continue` (continue_recent) reuses the newest existing
        # transcript, which is exactly the session it resumes. An adopted
        # session's baseline (*since*) is its shell's start: only what
        # predates that is another session's (S6 of the review of PR 629).
        # With an id of Collins' choosing the name decides, and there is
        # nothing to leave out.
        if self.continue_recent or self.minted_id is not None:
            self._known_transcripts = set()
        elif since is not None:
            self._known_transcripts = {
                p for p in self.provider.transcripts_for_cwd(self.resolver_cwd) if self._predates_resolver(p)
            }
        else:
            self._known_transcripts = set(self.provider.transcripts_for_cwd(self.resolver_cwd))
        self._baselined_dirs = {self.resolver_cwd}
        # Stamp the instant polling *first* starts, before any prompt has
        # created a transcript. A worktree we later follow into may hold
        # transcripts from an older, recycled session, but those predate this
        # moment; a transcript stamped after it is our own (see
        # _resolve_transcript). Anchor it to the first arm only: a backgrounded
        # tab that pauses unresolved (~3 min) and resumes on re-map re-runs
        # this and re-baselines its worktree — pushing arm time forward here
        # would let that re-baseline exclude our own transcript if the agent
        # had since gone quiet (mtime now behind a later arm time), the very
        # failure this gate exists to prevent.
        if not self._resolver_armed_at:
            self._resolver_armed_at = self.scheduler.time()
        self._resolver_source = self.scheduler.timeout_add(
            RESOLVER_POLL_MS, self._resolve_transcript
        )

    def rebaseline_resolver(self) -> None:
        """A prompt is about to be typed into this session: every transcript
        in its folder, and in the worktree it is in, is another's. With
        nothing sent it has none of its own (`_nothing_sent`), and from the
        prompt on it takes what is new there. One that began after this
        session did and has ended since is in no other list: the first
        baseline is older, and only a running session holds its id
        (`_held_elsewhere`).

        Asked before the write, which ends "nothing sent". Once somebody has
        typed here a transcript may be this session's, and none is left out.
        A paused search starts again first: the submit would do it
        (`arm_resolver`), with a baseline that knows of no worktree. A session
        launched with an id (`minted_id`) leaves nothing out."""
        if self.resolver_cwd is None or not self._nothing_sent():
            return
        self.arm_resolver()
        if self.minted_id is not None:
            return
        live = self.current_agent_cwd()
        for cwd in {self.resolver_cwd, live or self.resolver_cwd}:
            if cwd == self.resolver_cwd or worktree_shares_project(cwd, self.resolver_cwd):
                self._known_transcripts |= set(self.provider.transcripts_for_cwd(cwd))
                self._baselined_dirs.add(cwd)

    def _predates_resolver(self, path: Path) -> bool:
        """Whether `path` was last written before this resolver armed — i.e.
        belongs to an older session, not one this tab is waiting on. A file we
        can't stat is treated as *not* predating, so a transient error never
        baselines out (and thus loses) a transcript that might be ours. An
        adopted session (`_baseline_by_created`) asks when the transcript's
        session *began* instead: its first record's timestamp, the mtime
        only when no record carries one."""
        if self._baseline_by_created:
            created = _scan_transcript(path)[2]
            if created is not None:
                return created < self._resolver_armed_at
        return self._written_before(path, self._resolver_armed_at)

    def _held_elsewhere(self, path: Path) -> bool:
        """Whether another live agent pty on this service already runs the
        session *path* belongs to: never bound here, whatever its age (an
        active sibling in the same cwd)."""
        asker = getattr(self.host, "running_session_ids", None)
        if asker is None:
            return False
        try:
            return self.provider.session_id_for_transcript(path) in asker()
        except Exception:  # noqa: BLE001 - a host that cannot answer holds nothing
            return False

    def stream_said(self, event: object) -> None:
        """An event of the pty's stream. The CLI's word that it is at work
        (`says_at_work`) is a turn, at once in a session that was sent
        something. In one nothing was sent to (`_nothing_sent`) it is one only
        if it still stands TURN_PERSISTS_MS later: a CLI that is starting may
        say so for a moment with no prompt at all, where a turn holds its
        progress state and its spinner for as long as it lasts. A word taken
        back by then is forgotten, and one after that gets a look of its own;
        one that comes while a look is due is judged by that look, so that a
        report that flutters as a turn starts is still found standing."""
        if not isinstance(event, (termstream.Progress, termstream.Title)):
            return
        if not says_at_work(event):
            self._work_signs.discard(type(event))
            return
        self._work_signs.add(type(event))
        if not self._nothing_sent():
            self.turn_heard()
        elif self._turn_check is None:
            self._turn_check = self.scheduler.timeout_add(TURN_PERSISTS_MS, self._check_turn)

    def turn_pending(self) -> bool:
        """Whether the CLI says it is at work and it is not known yet if that is
        a turn (`stream_said`): TURN_PERSISTS_MS at most."""
        return self._turn_check is not None and bool(self._work_signs)

    def _check_turn(self) -> bool:
        self._turn_check = None
        if not self.host.alive() or not self.has_running_command():
            self._work_signs.clear()  # left standing by a CLI that is gone: no turn
        elif self._work_signs:
            self.turn_heard()
            self.host.turn_counted()
        return GLib.SOURCE_REMOVE

    def turn_heard(self) -> None:
        """The CLI is at work on a turn (`stream_said`), which an unused one
        never is: somebody prompted it, maybe by a road the pty never sees
        (Claude Code's Remote Control, from claude.ai or a phone). For good:
        the session is no unused one any more, to the resolver and to a
        window (`unstarted_thread`).

        A search paused for want of a client resumes here, as it does on a
        submit typed here (`arm_resolver`). That one is told before the write;
        this comes after the prompt, so a transcript already there and just
        written may be this session's and stays in the running. One that began
        before the turn is another's, still at work, if any other is left; by
        itself it stays, since a `SessionStart` hook's record at the top of
        this session's own is as old as its launch."""
        self.turn_seen = True
        self._resolver_attempts = 0  # the transcript is due: no pause right before it
        if self._resolver_source is not None:
            return
        known = self._known_transcripts
        self.arm_resolver()
        if self._resolver_source is None or self.continue_recent or self.minted_id is not None:
            return
        since = self.scheduler.time() - TURN_WRITTEN_S
        recent = {p for p in self._known_transcripts - known if not self._written_before(p, since)}
        # No timestamp yet is one just begun, its first lines carrying none.
        began = {p for p in recent if (_scan_transcript(p)[2] or since) >= since}
        self._known_transcripts -= began or recent

    @staticmethod
    def _written_before(path: Path, moment: float) -> bool:
        """Whether *path* was last written before *moment*; one that can't be
        read was not, so an error never leaves out a transcript for good."""
        try:
            return path.stat().st_mtime < moment
        except OSError:
            return False

    def _nothing_sent(self) -> bool:
        """Whether this is a new session nobody has sent anything to, which
        has no transcript: the CLI writes one at the first prompt. So one
        that appears in its folder is another session's, or that of a
        `claude` started outside Collins, and taking it would keep its writer
        from ever getting its id (`_held_elsewhere`).

        A prompt still held counts as sent, and so do a turn the CLI
        announced (`turn_heard`) and a session adopted from the keeper, whose
        input the last service saw. In doubt the
        answer is False: the session then resolves by its folder alone, where
        a wrong True leaves it with no id."""
        return (
            self.session_id is None
            and not self.continue_recent
            and not self._adopted
            and self.new_chat_prompt is None
            and not self.turn_seen
            and not self.pty.had_input()
        )

    def _resolve_transcript(self) -> bool:
        if not self.host.alive() or self.resolver_cwd is None:
            self._resolver_source = None
            return GLib.SOURCE_REMOVE
        if self._recreating is not None and not self.fork_resolve:
            return self._resolver_wait()  # its command, and the id in it, is still to be built
        if self.minted_id is not None and not self.fork_resolve:
            # Collins chose this session's id, so its transcript is known by
            # name, or names it (a CLI cleared before its first prompt):
            # whatever else appears in the folder is another's, however long
            # this one waits.
            path = self._minted_transcript() or self._minted_successor()
            if path is not None and self._adopted and self._held_elsewhere(path):
                path = None  # the id was read out of state.json, not made here
            if path is None:
                self._minted_wait()
                return self._resolver_wait()
            self.set_transcript_path(str(path))
            self.session_id = self.provider.session_id_for_transcript(path)
            self.host.session_resolved(self.session_id)
            self._resolver_source = None
            return GLib.SOURCE_REMOVE
        cands = [
            p
            for p in self.provider.transcripts_for_cwd(self.resolver_cwd)
            if p not in self._known_transcripts
            and not self._held_elsewhere(p)
            and not (self._baseline_by_created and self._predates_resolver(p))
        ]
        # A worktree launch (claude -w) moves the agent into a worktree under
        # the launch dir before the first prompt, and its transcript is keyed
        # by the *worktree's* cwd — the launch dir's key never sees it. Follow
        # the agent into any worktree of this tab's own project, with the same
        # baseline discipline as the launch dir: the CLI recycles unchanged
        # worktrees, so a transcript from an older, recycled session may sit
        # in a worktree we follow into, and we must not attach to that.
        #
        # But baseline out only transcripts that predate this resolver: a fast
        # `claude -w` writes its first transcript line within ~1s of creating
        # the worktree, tighter than our 1.5s poll, so the tick that first
        # sees the moved cwd can *also* see our own just-born transcript
        # already present. Excluding everything present at that moment (the
        # old behavior) would swallow it and the tab would never bind. An
        # older session's transcript predates _resolver_armed_at; our own is
        # stamped after it.
        #
        # worktree_shares_project matches on the *project root*, not the launch
        # dir: when this tab was itself launched from inside a worktree (a
        # background session spawned by an agent already in one), the new
        # worktree is rooted at the main repo, so live's root is that repo
        # while the launch dir is the caller's worktree — both collapse to the
        # same root.
        live = self.current_agent_cwd()
        if live and live != self.resolver_cwd and worktree_shares_project(
            live, self.resolver_cwd
        ):
            if live not in self._baselined_dirs:
                self._baselined_dirs.add(live)
                if not self.continue_recent:
                    self._known_transcripts |= {
                        p
                        for p in self.provider.transcripts_for_cwd(live)
                        if self._predates_resolver(p)
                    }
            cands += [
                p
                for p in self.provider.transcripts_for_cwd(live)
                if p not in self._known_transcripts
            ]
        try:
            path = max(cands, key=lambda p: p.stat().st_mtime, default=None)
        except OSError:
            path = None
        if path is not None and self._nothing_sent():
            path = None  # not ours: keep looking until something is sent
        if path is not None:
            if self.fork_resolve:
                # A sandboxed fork: the new conversation's id, reported and
                # nothing more — the tab stays bound to the original.
                self.fork_resolve = False
                forked = self.provider.session_id_for_transcript(path)
                if forked and forked != self.session_id:
                    self.host.fork_resolved(forked)
                self._resolver_source = None
                return GLib.SOURCE_REMOVE
            self.set_transcript_path(str(path))
            if self.session_id is None:
                self.session_id = self.provider.session_id_for_transcript(path)
                self.host.session_resolved(self.session_id)
            self._resolver_source = None
            return GLib.SOURCE_REMOVE
        return self._resolver_wait()

    def _minted_dirs(self) -> list[str]:
        """Where a session launched with `minted_id` may be filed: under the
        launch directory, else under the agent's own, where a `claude -w`
        writes it."""
        return [cwd for cwd in dict.fromkeys((self.resolver_cwd, self.current_agent_cwd())) if cwd]

    def _minted_transcript(self) -> Path | None:
        """The transcript named by `minted_id`."""
        for cwd in self._minted_dirs():
            path = self.provider.transcript_for_id(cwd, self.minted_id)
            if path is not None:
                return path
        return None

    def _minted_successor(self) -> Path | None:
        """The transcript of a session that was cleared before its first
        prompt: the CLI then goes on under an id of its own, never writes the
        file named by `minted_id`, and the new file's `derived-from` record
        names it (`Provider.transcript_origins`). Of several clears the last
        one's, whose record names `minted_id` furthest back. Each other
        transcript is read once."""
        if self._nothing_sent():
            return None  # nobody has typed a /clear
        ranked: dict[int, list[Path]] = {}
        for cwd in self._minted_dirs():
            for path in self.provider.transcripts_for_cwd(cwd):
                if path in self._not_successors:
                    continue
                # Asked ahead of the read: the record is there once four
                # lines are, and may arrive between the two.
                complete = self._head_written(path)
                origins = self.provider.transcript_origins(path)
                if self.minted_id in origins:
                    if not self._held_elsewhere(path):
                        ranked.setdefault(origins.index(self.minted_id), []).append(path)
                elif complete:
                    self._not_successors.add(path)
        if not ranked:
            return None
        best = ranked[max(ranked)]
        if len(best) == 1:
            return best[0]
        if not self._minted_tie_told:
            self._minted_tie_told = True
            log.warning(
                "session %s: %d transcripts say they go on from %s; none is bound",
                self.handle, len(best), self.minted_id,
            )
        return None

    @staticmethod
    def _head_written(path: Path) -> bool:
        """Whether *path* holds the lines its `derived-from` record, the
        third, would be among."""
        try:
            if not path.is_file():
                return False
            with path.open("rb") as handle:
                head = handle.read(ORIGINS_HEAD_BYTES)
        except OSError:
            return False
        return head.count(b"\n") >= ORIGINS_HEAD_LINES or len(head) == ORIGINS_HEAD_BYTES

    def _minted_wait(self) -> None:
        """Say once in the log that a prompt was submitted, or a turn heard,
        MINTED_WAIT_WARN_S ago and no transcript has the session's name or
        says it goes on from it. Nothing else is done about it: binding by
        the folder instead is the mistake the id is there to prevent."""
        if self._minted_wait_told or not (self.echo_gate.armed or self.turn_seen):
            return
        now = self.scheduler.time()
        if self._minted_wait_since is None:
            self._minted_wait_since = now
        elif now - self._minted_wait_since >= MINTED_WAIT_WARN_S:
            self._minted_wait_told = True
            log.warning(
                "session %s: launched with --session-id %s, but %d s after its first prompt no "
                "transcript has that name and none says it was cleared from it; it stays "
                "without an id",
                self.handle, self.minted_id, MINTED_WAIT_WARN_S,
            )

    def _resolver_wait(self) -> bool:
        """Nothing to bind yet: poll again, unless the tab has been in the
        background for long enough."""
        if self.host.mapped():
            self._resolver_attempts = 0  # foreground tab: keep polling indefinitely
        else:
            self._resolver_attempts += 1
            if self._resolver_attempts > RESOLVER_BACKGROUND_TICKS:
                self._resolver_source = None  # pause until the next map
                return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def unstarted_thread(self) -> bool:
        """Whether this is still a New Thread with nothing in it: a
        brand-new session — not resumed, forked or continued, and its first
        prompt never sent, so no transcript has appeared to resolve a
        session id — sitting at an empty input box right now. Closing one
        loses nothing. Anything typed into the box (takes_prompt says no)
        makes it a thread worth asking about, and so does a turn, whose
        prompt may never have been typed here (`turn_heard`)."""
        return (
            self.resolver_cwd is not None
            and self.session_id is None
            and not self.continue_recent
            and not self.turn_seen
            and self.takes_prompt()
        )

    # -- the cwd poll ----------------------------------------------------------

    def start_cwd_poll(self) -> None:
        """Read the agent's cwd now, and every CWD_POLL_MS for as long as
        the tab stays mapped (`SessionHost.cwd_polled` gets each reading).
        The tab calls this on every map: a tab switch refreshes at once."""
        self.host.cwd_polled(self.current_agent_cwd())
        if self._cwd_source is None:
            self._cwd_source = self.scheduler.timeout_add(CWD_POLL_MS, self._cwd_tick)

    def _cwd_tick(self) -> bool:
        if not self.host.alive():  # the session is gone: nothing to read
            self._cwd_source = None
            return GLib.SOURCE_REMOVE
        self.host.cwd_polled(self.current_agent_cwd())
        return GLib.SOURCE_CONTINUE

    def settle_cwd(self, cwd: str | None, root: str) -> projectfiles.FollowScope | None:
        """Whether the agent has *moved* to *cwd*, as the editor rooted at
        *root* should see it: the move's scope once it has settled, None
        while it hasn't (or when it is no move at all).

        Rides the cwd poll rather than adding one of its own — the value is
        already in hand — but acts on far less of it: the agent's cwd is read
        from a live process tree, and it flaps. A worktree launch moves it
        before the first prompt; a restarted background job forks a fresh
        process at the old directory; between the CLI exiting and the shell
        being read the fallback answer is the directory the tab started in.
        So a new directory has to hold still across consecutive polls before
        it counts as a move, and each settled answer is given exactly once —
        an offer the user ignored must not come back every two seconds.

        Where the agent went decides the scope: still inside the same
        project (a worktree, most often) and the editor simply follows;
        anywhere else and it only offers. See `projectfiles.follow_scope`."""
        if cwd != self._follow_pending:
            self._follow_pending = cwd
            self._follow_ticks = 1
            return None
        self._follow_ticks += 1
        if self._follow_ticks < EDITOR_FOLLOW_TICKS or cwd == self._follow_settled:
            return None
        scope = projectfiles.follow_scope(root, cwd)
        if scope is projectfiles.FollowScope.NONE:
            # Back where it already was — including the fallback the tab
            # started at, which is how leaving a worktree usually reads.
            self._follow_settled = None
            return None
        self._follow_settled = cwd
        return scope

    def judge_cwd(self, cwd: str | None, root: str) -> projectfiles.FollowScope | None:
        """`settle_cwd`'s scope of *cwd* from *root* now, with none of its
        settling: the editor's queued move (`cwd.settle` with `judge`),
        judged again from wherever the pane ended up (PR-2.4). None for no
        move at all."""
        scope = projectfiles.follow_scope(root, cwd)
        return None if scope is projectfiles.FollowScope.NONE else scope

    # -- launching ---------------------------------------------------------------

    @property
    def sandboxed(self) -> bool:
        """Whether this session's agent runs inside a sandbox — as launched,
        not as the settings now say. What the /bg and attach guards ask."""
        return bool(self.options and self.options.sandbox)

    def take_sandbox_defaults_owed(self) -> bool:
        """Whether this session's box is still owed its first grants — it was
        minted for a --continue launch, with none — and no longer after
        this call: the window asks once, when the session resolves."""
        owed, self.sandbox_defaults_owed = self.sandbox_defaults_owed, False
        return owed

    def hold_new_chat_prompt(self, prompt: str) -> None:
        """The new-chat screen's Send handed over *prompt* (or "" for an
        Empty Session): typed once the CLI is at its input box
        (`start_new_chat_prompt_poll`). As keystrokes, so only what is text
        in it: the screen may have been opened on a draft an agent wrote."""
        self.new_chat_prompt = plain_text(prompt) or None
        self.new_chat_ticks = self.new_chat_idle_ticks = 0

    def start_new_chat_prompt_poll(self) -> None:
        self.scheduler.timeout_add(NEW_CHAT_PROMPT_POLL_MS, self._new_chat_prompt_tick)

    def _new_chat_prompt_tick(self) -> bool:
        """Wait out the agent's start, then send the screen's prompt.

        Three ways to stop, and only the first sends: the CLI is at an
        empty input box (`takes_prompt`); the shell has been sitting idle at
        its own prompt for a while (`shell_is_idle`) — the agent command
        exited at once (not installed, refused to start), as told from a
        startup file still running;
        or the wait ran out. The two failures stash the prompt as the tab's
        composer draft (`SessionHost.stash_draft`), where the next composer
        to open there — or the next visit to this session — gets it back:
        the text was the user's, and the screen it was typed on is gone.
        """
        prompt = self.new_chat_prompt
        if prompt is None or not self.host.alive():
            return GLib.SOURCE_REMOVE
        self.new_chat_ticks += 1
        if self.takes_prompt():
            self.new_chat_prompt = None
            self.inject_prompt(prompt)
            return GLib.SOURCE_REMOVE
        self.new_chat_idle_ticks = self.new_chat_idle_ticks + 1 if self.shell_is_idle() else 0
        idle_shell = self.new_chat_idle_ticks >= NEW_CHAT_IDLE_SHELL_TICKS
        if not idle_shell and self.new_chat_ticks < NEW_CHAT_PROMPT_TICKS:
            return GLib.SOURCE_CONTINUE
        self.new_chat_prompt = None
        self.host.paint(_("the agent didn't start — your prompt is kept in the composer"))
        self.host.stash_draft(prompt)
        return GLib.SOURCE_REMOVE

    def spawn(self, cwd: str | None, session_id: str | None) -> None:
        """Start the user's shell in *cwd* with the agent command typed in:
        the resume of *session_id*, or a fresh session.

        A resumed session whose worktree the CLI reaped when it last exited
        (it deletes untouched ones) gets the worktree back first: resuming
        without it would relocate the session out of the worktree for good —
        it re-enters one it can still find, wherever the shell starts."""
        if session_id is not None:
            state = recreatable_worktree(self.transcript.path, cwd or "")
            if state is not None and self._reserve_recreate(str(state["worktreePath"])):
                # Recreate it first — same path, branch, base commit — so the
                # resume lands back where the session left off. The shell
                # starts in the directory now, made empty (git takes an empty
                # directory for a new worktree, as the CLI's reserved one),
                # so the spawn answers at once with its pty; the checkout
                # lands under it off the main loop — `worktree add` checks
                # out a whole working tree — and the command is typed once it
                # has (_recreated). Until then readers see the worktree cwd
                # and no initial command.
                worktree = str(state["worktreePath"])
                self.cwd = worktree
                self.initial_command = None
                self._recreating = (cwd, session_id, worktree)
                self.host.paint(_("recreating removed worktree {path}").format(path=worktree))
                self.host.spawn_shell(worktree, agent_environment() if self.progress_env else None)

                def recreate() -> None:
                    ok = recreate_worktree(state)
                    if not ok:
                        # An emptied directory a box left behind reads as
                        # reaped too, and is still there: gone, so that the
                        # fallback sees a worktree that isn't.
                        sandboxplan.release_worktree(worktree)
                    # It advances the spawn, so it lands at PRIORITY_DEFAULT:
                    # a default-idle callback starves under CI's Xvfb.
                    self.scheduler.idle_add(self._recreated, ok, priority=GLib.PRIORITY_DEFAULT)

                self.scheduler.background(recreate)
                return
        self._finish_spawn(cwd, session_id)

    @staticmethod
    def _reserve_recreate(worktree: str) -> bool:
        """Make the reaped worktree's directory, empty, for the shell to
        start in while the checkout is put back. False when it can't be
        made (the spawn then takes the plain road and its fallback)."""
        try:
            os.makedirs(worktree, exist_ok=True)
        except OSError:
            return False
        return Path(worktree).is_dir()

    def _recreated(self, ok: bool) -> bool:
        """The recreate landed: type the command where the session should
        run. Back to the directory the tab was handed once it exists again
        — an agent that had moved into a subdirectory of the worktree
        resumes there — else the worktree itself; and when it couldn't be
        put back, where _finish_spawn's fallback would have started
        (the repository, else HOME), with its warning. The shell is up
        already, so a move is a `cd` typed ahead of the command."""
        pending, self._recreating = self._recreating, None
        if pending is None or not self.host.alive():
            return GLib.SOURCE_REMOVE
        cwd, session_id, worktree = pending
        if ok and Path(worktree).is_dir():
            inside = cwd is not None and _within(worktree, cwd) and Path(cwd).is_dir()
            target = cwd if inside else worktree
        else:
            root = worktree_project_root(worktree)
            target = root if root and Path(root).is_dir() else str(Path.home())
            self.host.paint(
                _("warning: project dir {cwd} no longer exists, starting in {fallback}").format(
                    cwd=worktree, fallback=target
                )
            )
        if target != worktree:
            self.write_text(shell_command(f"cd {shlex.quote(target)}\n"))
        self.cwd = target
        self.host.cli_restarting()  # the checkout may have outlived the startup hold
        self._type_launch(target, session_id)
        return GLib.SOURCE_REMOVE

    def _finish_spawn(self, cwd: str | None, session_id: str | None) -> None:
        if cwd is None or not Path(cwd).is_dir():
            if cwd is not None:
                # A worktree that couldn't be put back still belongs to a
                # repository: start there rather than in HOME, which is where
                # the CLI relocates the session anyway.
                root = worktree_project_root(cwd)
                # Else where the session started (the store's row): the
                # resume directory a client sends is the scan's, and a
                # folder the agent `cd`ed into may have gone since (the
                # Fable review of PR 622, N2). Home last.
                recorded = getattr(self.host, "recorded_cwd", None)
                started = recorded() if callable(recorded) else None
                fallback = next(
                    (d for d in (root, started) if d and d != cwd and Path(d).is_dir()),
                    str(Path.home()),
                )
                self.host.paint(
                    _("warning: project dir {cwd} no longer exists, starting in {fallback}").format(
                        cwd=cwd, fallback=fallback
                    )
                )
                cwd = fallback
            else:
                cwd = str(Path.home())
        self.cwd = cwd

        # Run the user's interactive shell and type the agent command into it,
        # so aliases/env apply and the tab drops to a prompt when the agent exits.
        # The tab closes when the *shell* exits.
        self.initial_command = None
        self._settle_launch(cwd, session_id)
        # Inherit, plus the progress-OSC coaxing — unless the experimental
        # setting is off, in which case a plain inherited environment.
        self.host.spawn_shell(cwd, agent_environment() if self.progress_env else None)

    def _settle_launch(self, cwd: str, session_id: str | None) -> str | None:
        """The command the launch types (the sandbox settled first), kept
        as `initial_command`, and whether a `-w` launch is to be watched."""
        command = self._launch_command(cwd, session_id)
        if command is None and self.fork_of is not None and self.provider.cli_path() is not None:
            self.host.paint(
                _(
                    "warning: this Claude Code no longer takes an id for a fork; "
                    "fork the session again. Starting a plain shell"
                )
            )
        elif command is None:
            self.host.paint(
                _("warning: `{cli}` not found in PATH — starting a plain shell").format(
                    cli=self.provider.cli
                )
            )
        else:
            self.initial_command = command
            # A fresh launch that asked for a worktree is the one launch that
            # can die before the agent ever draws a frame, and the session is
            # what notices (see _check_worktree_launch). Resumes and
            # continues don't cut worktrees, so they have nothing to watch.
            self.worktree_launch = (
                session_id is None
                and not self.continue_recent
                and bool(self.options and self.options.worktree)
            )
        self._freshen_owed = self.worktree_launch
        return command

    def _type_launch(self, cwd: str, session_id: str | None) -> None:
        """A shell already up: settle the launch for *cwd* and type it."""
        self._settle_launch(cwd, session_id)
        self.shell_spawned()

    def adopt(self, cwd: str, box: str = "", plan: str | None = None, attached: bool = False) -> None:
        """The session of a pty a restarted service took over from the
        keeper (PR-3.6, §3.10 item 2): the shell is up and the agent most
        likely running, so nothing is typed and no launch is settled. What
        the launch would have left on this object is set from the pty's
        row: where the shell runs, and for a sandboxed session its box and
        the plan file it launched from (the box is held again and its
        grants registered by the core, in §3.9's order, once the sandbox
        host is up; the plan is this session's to release at its exit, as
        one it wrote itself), and whether what runs is attached to a
        background agent (*attached*). Nothing of the transcript resolver
        runs: a session whose id the row did not carry stays unresolved."""
        self._adopted = True
        self.cwd = cwd
        self.initial_command = None
        self.worktree_launch = False
        if plan and box and os.path.isfile(plan):
            self.sandbox_plan_path = plan
            self.sandbox_plan_adopted = False
            self.sandbox_box = box
        elif box:
            # The plan file is gone (swept, or never ours): the box id is
            # kept so the chip's restart rebuilds in the same home.
            self.sandbox_box = box
        self.attached_background = attached
        if attached:
            self._settle_reach(False)  # as its launch did

    def shell_spawned(self) -> None:
        """The shell is up on the pty (its pid is the pty's now): type the
        agent command, and start watching a worktree launch. With a
        worktree still being put back nothing is typed yet: `_recreated`
        comes back here once it is."""
        if self._recreating is not None or self._freshening:
            return
        if self._freshen_owed:
            self._freshen_owed = False
            self._start_freshen(self.cwd)
            return
        if self.initial_command:
            if self._held_off(self.worktree_launch):
                if self.worktree_launch:
                    self._end_worktree_watch(cli_left=False)
                return
            self.write_text(f"{self.initial_command}\n", launch=True)
        if self.worktree_launch:
            self._worktree_asked = self.scheduler.time()
            self.worktree_launch_ticks = 0
            self._worktree_cli_missed = None
            self.scheduler.timeout_add(WORKTREE_LAUNCH_POLL_MS, self._check_worktree_launch)

    def _start_freshen(self, cwd: str) -> None:
        """Fetch the default branch of *cwd*'s repository off the main
        loop, and type the launch once it has (_freshened)."""
        self._freshening = True
        self.host.paint(_("fetching the default branch for the new worktree"))

        def run() -> None:
            try:
                outcome, detail = freshen(cwd)
            except Exception as exc:  # noqa: BLE001 - whatever it is, the launch is typed
                # With nothing landed the launch would never be typed, and
                # `worktree_launch` stay on with no watch to end it.
                log.exception("session %s: the fetch for a new worktree failed", self.handle)
                outcome, detail = "failed", type(exc).__name__
            # It advances the spawn, so it lands at PRIORITY_DEFAULT: a
            # default-idle callback starves under CI's Xvfb.
            self.scheduler.idle_add(
                self._freshened, outcome, detail, priority=GLib.PRIORITY_DEFAULT
            )

        self.scheduler.background(run)

    def _freshened(self, outcome: str, detail: str) -> bool:
        """The fetch landed: say so when it failed (the worktree then
        branches from whatever ref the repository has), and type the
        launch."""
        self._freshening = False
        if not self.host.alive():
            return GLib.SOURCE_REMOVE
        if outcome == "failed":
            self.host.paint(
                _("warning: couldn't fetch the default branch ({why}) — "
                  "the worktree may start from a stale base").format(why=detail)
            )
        self.shell_spawned()
        return GLib.SOURCE_REMOVE

    def _check_worktree_launch(self) -> bool:
        """Catch a worktree launch that never started, and start the session
        without the worktree instead.

        `claude -w` cuts the worktree before it starts a session, and when it
        can't it prints one line and exits (see
        Provider.worktree_launch_failed). Nothing downstream notices: the
        shell is alive, so the tab stays open; no session is ever created, so
        the transcript resolver polls on forever and the sidebar keeps a "New
        Thread" placeholder that never resolves. All the user sees is a shell
        prompt where their session should be.

        The fallback is the session they asked for, minus the part that
        failed: the same command in the same directory, without the worktree
        flag. It is typed into the same shell, visibly, so what happened
        reads off the terminal itself.

        Two things have to be true before anything is typed: the error is on
        screen, and the CLI is not running. The second is what makes a false
        positive harmless — a screen that merely quotes the error while an
        agent is up (its own scrollback discussing this very code, say) is
        never typed into.

        While the watch runs the shell is this launch's, whoever shows it:
        the host ends no shell alone under it
        (`SessionRecord.close_if_orphan_shell`). So every end of the watch
        tells the host, which asks that question then: the CLI is starting
        again (`cli_restarting`, by the relaunch), or the watch is over
        (`launch_watch_over`). A CLI that was up and left with no refusal on
        the screen (a crash, a quit, a bad login) has nothing to retry, and
        ends the watch as soon as two looks in a row miss it, whether a look
        or the host saw it up. The screen is read before each of the two, so
        a refusal that lands behind the exit is still retried.
        """
        if not self.host.alive() or not self.worktree_launch:
            return GLib.SOURCE_REMOVE
        self.worktree_launch_ticks += 1
        if self.worktree_launch_ticks > WORKTREE_LAUNCH_POLL_TICKS:
            # Long since up; nothing failed.
            return self._end_worktree_watch(cli_left=False)
        if self.agent_is_running():
            return GLib.SOURCE_CONTINUE
        if self.provider.worktree_launch_failed(self.visible_screen_text()):
            self.worktree_launch = False
            self.relaunch_without_worktree()
            return GLib.SOURCE_REMOVE
        if self._worktree_cli_missed is None:
            return GLib.SOURCE_CONTINUE  # not up yet: the shell may still run its rc
        self._worktree_cli_missed += 1
        if self._worktree_cli_missed < WORKTREE_LAUNCH_GONE_TICKS:
            return GLib.SOURCE_CONTINUE
        return self._end_worktree_watch(cli_left=True)

    def entering_worktree(self) -> bool:
        """Whether the CLI was asked for a worktree (`claude -w`) a moment ago
        and is not in one yet. One that has begun its transcript has long
        entered; the directory it was launched in may be a worktree itself."""
        since = self._worktree_asked
        if since is None:
            return False
        where = worktree_dir(self.current_agent_cwd())
        if (
            self.session_id is None
            and self.options is not None
            and self.options.worktree
            and 0 <= self.scheduler.time() - since < WORKTREE_ENTER_S
            and (where is None or where == worktree_dir(self.cwd))
        ):
            return True
        self._worktree_asked = None
        return False

    def _end_worktree_watch(self, cli_left: bool) -> bool:
        self.worktree_launch = False
        if cli_left:
            self._worktree_asked = None
        self.host.launch_watch_over(cli_left)
        return GLib.SOURCE_REMOVE

    def relaunch_without_worktree(self) -> None:
        """Type the same new-session command again with the worktree dropped.
        The session's own options lose the flag too, so anything that later
        asks what this session was started with is told what actually ran.

        A sandboxed launch that was narrowed to the worktree gets a box
        built again first: the one it has holds the checkout read-only,
        which is no place to start a session in."""
        self.host.cli_restarting()
        narrowed = self._drop_reserved_worktree()
        self.shells_follow_armed = False  # no worktree to follow into
        if narrowed and self.options is not None and self.options.sandbox:
            self._unregister_sandbox_box(
                lambda: self.scheduler.idle_add(
                    self._type_without_worktree, True, priority=GLib.PRIORITY_DEFAULT
                )
            )
            return
        self._type_without_worktree(False)

    def _drop_reserved_worktree(self) -> bool:
        """Forget the worktree this launch asked for — the flag, the name
        and the reserved directory, which is tidied off the main loop — and
        say whether one had been reserved."""
        if self.options is not None:
            self.options = replace(self.options, worktree=False, worktree_name="")
        reserved, self.reserved_worktree = self.reserved_worktree, ""
        if reserved:
            self.scheduler.background(sandboxplan.retire_worktree, reserved)
        return bool(reserved)

    def _type_without_worktree(self, rebuild: bool) -> bool:
        if not self.host.alive() or self._held_off():
            return GLib.SOURCE_REMOVE
        if rebuild:
            self.host.cli_restarting()  # from now: unmounting the old box took its time
            self.options = self._sandbox_options(self.cwd or str(Path.home()), fresh=True)
            self.host.sandbox_changed()
        command = self._fresh_command()
        if command is None:  # the CLI vanished from PATH between the two launches
            return GLib.SOURCE_REMOVE
        self.host.paint(
            _("couldn't create a worktree — starting the session in {cwd} instead").format(
                cwd=display_path(self.cwd or "")
            )
        )
        self.initial_command = command
        self.write_text(f"{command}\n", launch=True)
        return GLib.SOURCE_REMOVE

    def _launch_command(self, cwd: str, session_id: str | None, restart: bool = False) -> str | None:
        """The agent command to type into the shell for a launch in *cwd*:
        the --continue of the newest conversation (`continue_recent`), the
        resume for *session_id*, or a fresh start, the fork of *session_id*
        under an id of its own (`fork_of`) among them — with the sandbox
        settled first, since the plan is a function of the settled cwd (a
        recreated worktree included) and is written here, at the last
        moment. None with no CLI.

        *restart* turns the first two around: a --continue session that has
        since resolved its id resumes *that* session rather than whatever
        is newest in the directory now. Only the sandbox restart passes it;
        an initial spawn honours the continue it was asked for."""
        if self.options is not None and self.options.sandbox:
            fresh = session_id is None and not self.continue_recent
            self.options = self._sandbox_options(cwd, fresh=fresh)
        self._settle_reach(self.reach_asked)
        self.host.sandbox_changed()
        resume_first = restart and session_id is not None
        if self.fork_of is not None and not resume_first:
            return self._fresh_command()
        if self.continue_recent or session_id is not None:
            self.minted_id = None  # neither command below carries one
        if self.continue_recent and not resume_first:
            # The wrappers in front, and the flags an existing conversation
            # takes from the settled options (the permission mode) behind —
            # settled, so a box that couldn't be built never leaves a
            # bypass flag typed.
            command = self.provider.continue_command(self.options)
            if command is None:
                return None
            return (
                self.provider.reach_prefix(self.options)
                + self.provider.sandbox_prefix(self.options)
                + command
                + self.provider.session_flags(self.options)
            )
        if session_id is not None:
            command = self.provider.resume_command(session_id, fork=self.fork, options=self.options)
            self._set_attached(bool(command) and self.provider.is_attach_command(command))
            if self.attached_background:
                # The CLI's daemon runs that session, in its own network.
                self._settle_reach(False)
            return command
        return self._fresh_command()

    def _fresh_command(self) -> str | None:
        """The command of a fresh session, under an id minted here when the
        CLI takes one (`minted_id`). A new id every time a command is built:
        the CLI refuses one whose session it has already begun, which a
        launch that is typed again may have done. A fork (`fork_of`) has no
        command without one: it would be found by its folder, if at all."""
        before = self.minted_id
        minted = str(uuid.uuid4()) if self.provider.supports_session_id() else None
        if self.fork_of is None:
            command = self.provider.new_command(self.options, session_id=minted)
        elif minted is not None:
            command = self.provider.resume_command(
                self.fork_of, fork=True, options=self.options, fork_id=minted
            )
        else:
            command = None
        self.minted_id = minted if command is not None else None
        self._minted_wait_since, self._minted_wait_told = None, False
        if self.minted_id is None and self.fork_of is not None:
            # No fork runs, and what a person starts in the shell instead is
            # none: nothing in the folder is this session's.
            self.resolver_cwd = None  # ends a search that is on
        elif self.minted_id is None and before is not None and self.resolver_cwd is not None:
            # The search was armed with nothing left out, the name being
            # enough. From here the folder decides, so what is in it now is
            # another session's.
            self._known_transcripts = set(self.provider.transcripts_for_cwd(self.resolver_cwd))
        if self.minted_id != before:
            self.host.minted(self.minted_id)
        return command

    def _set_attached(self, attached: bool) -> None:
        if self.attached_background != attached:
            self.attached_background = attached
            self.host.attached_changed(attached)

    # -- a launch able to route to a client's network ------------------------------

    def _settle_reach(self, wanted: bool) -> None:
        """Whether this launch is made able to route to a client's network:
        with *wanted*, when the host has a config for it, and the options
        then say so, which is all that puts the launcher in the line. The
        config of the launch before goes. A session that was never to
        launch so is left exactly as it is, and its line with it."""
        had = self.options is not None and bool(self.options.reach_config)
        if not (wanted or had or self.reach_refused):
            return
        self._release_reach_config()
        config = self.host.reach_config() if wanted else None
        self.reach_refused = wanted and not config
        if config:
            self.options = replace(self.options or SessionOptions(), reach=True, reach_config=config)
        self.host.reach_settled()

    @property
    def launch_settled(self) -> bool:
        """Whether the options say how the CLI is launched. Not in a shell
        that waits for its worktree to be put back: its line is made then."""
        return self._recreating is None

    def reach_config_failed(self) -> None:
        """The config this launch was settled on could not be written, for a
        spawn once its pty was there: the session is no more able to route
        than one the service could make no config for. The line stands as it
        was composed; its launcher finds no config, says so, and starts the
        session plainly."""
        self._release_reach_config()
        self.reach_refused = True

    def _release_reach_config(self) -> None:
        """Remove the config this session launched on (the launcher read it
        once), and forget it."""
        if self.options is not None and self.options.reach_config:
            reach.release_config(self.options.reach_config)
            self.options = replace(self.options, reach=False, reach_config="")

    def restart_reach(self, ready: bool) -> bool:
        """Exit the CLI and resume the session in the same shell, able to
        route to a client's network or (*ready* False) no longer. A
        sandboxed session gets its box rebuilt with it, as *Restart to
        apply* does. False when it can't be restarted."""

        def prepare() -> None:
            self.reach_asked = ready

        if ready:
            typing = _("restarting the session, able to use a client's network")
        else:
            typing = _("restarting the session without a client's network")
        gave_up = _("the session didn't exit, so it wasn't restarted. "
                    "Exit it and resume it yourself to apply the change")
        return self._restart_with(prepare, gave_up, typing)

    # -- a restart: the CLI exited and the session resumed in the same shell -------

    def can_restart(self) -> bool:
        """Whether this session can be restarted: there is a conversation to
        resume, and for a sandboxed one a box of its own to rebuild.

        Never a fork, whose own id the session doesn't hold (a resume would
        fork the origin a second time). Never before the session knows what
        to resume — a session whose id the transcript resolver hasn't bound
        yet would be *replaced* by a fresh one, not restarted. And never
        for a session running a plan derived from another session's (a
        start_session sibling): the box it holds was built for its
        parent's workspace, and a restart rebuilds for this session's own
        cwd, which would silently narrow it. Never one attached to an agent
        the CLI's daemon hosts: it would only be attached to again."""
        return (
            not self.fork
            and not self.attached_background
            and not (self.sandboxed and self.sandbox_plan_adopted)
            and (self.session_id is not None or self.continue_recent)
            and self.restart_ticks is None
        )

    def can_restart_sandboxed(self) -> bool:
        """Whether *Restart to apply* is on offer."""
        return self.sandboxed and self.can_restart()

    def restart_sandboxed(self) -> bool:
        """The footer chip's *Restart to apply*: ask the CLI to exit
        (its Ctrl+C Ctrl+C), and once the shell has the terminal back,
        resume this session in it with a plan rebuilt from the state now —
        the grants added or removed, the shares flipped since the launch.
        The same shell, the same tab, the same row: only the box changes.
        False when nothing can be restarted (an unsandboxed session, a
        fork, one already restarting)."""
        if not self.sandboxed:
            return False
        return self._restart_with(
            lambda: None,
            _("the session didn't exit, so the sandbox wasn't restarted — "
              "exit it and resume it yourself to apply the change"),
            _("restarting the session with the sandbox's new plan"),
        )

    def _restart_with(self, prepare: Callable[[], None], gave_up: str, typing: str) -> bool:
        """The restart both kinds are: *prepare* changes what the resume is
        launched with, once it is sure that there will be a restart;
        *gave_up* and *typing* are what the terminal is told when the CLI
        never exits and as the resume is typed. False when the session
        can't be restarted."""
        if not self.can_restart():
            return False
        prepare()
        self._restart_words = (gave_up, typing)
        self.restart_ticks = 0
        if self.has_running_command():
            exit_text = self.provider.graceful_exit()
            if exit_text:
                self.write_text(exit_text)
        self.scheduler.timeout_add(RESTART_POLL_MS, self._poll_restart)
        return True

    def _poll_restart(self) -> bool:
        if not self.host.alive() or self.restart_ticks is None:
            self.restart_ticks = None
            return GLib.SOURCE_REMOVE
        self.restart_ticks += 1
        if self.has_running_command():
            accept = self.worktree_exit_prompt_keystrokes()
            if accept:
                # The exit landed on the CLI's "keep or remove this
                # worktree?" dialog: keep, as the window's close does.
                self.write_text(accept)
            elif self.restart_ticks in RESTART_NUDGE_TICKS:
                # A mid-turn agent spends the first ask interrupting itself.
                exit_text = self.provider.graceful_exit()
                if exit_text:
                    self.write_text(exit_text)
            if self.restart_ticks >= RESTART_GIVE_UP_TICKS:
                self.restart_ticks = None
                self.host.paint(self._restart_words[0])
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE
        # The shell has the terminal back. What was mounted into the old
        # box goes first — the next plan is prepared in a home with its
        # links gone — and that is the grants' worker's job, not the main
        # loop's: a bindfs server a process inside still held a file of
        # takes seconds to end. The relaunch lands when it is done;
        # restart_ticks stays set meanwhile, so no second restart starts.
        self._unregister_sandbox_box(
            lambda: self.scheduler.idle_add(
                self._relaunch_sandboxed, priority=GLib.PRIORITY_DEFAULT
            )
        )
        return GLib.SOURCE_REMOVE

    def _held_off(self, worktree: bool = False) -> bool:
        """Whether the launch about to be typed is not: it would run in a
        worktree whose background agent is being stopped, or, asking for a
        *worktree*, may be given that one. Said on the terminal, whose shell
        stays. Asked right before every launch is typed: a stop may have begun
        since the shell was spawned (a fetch or a checkout came between)."""
        why = self.host.held_off(self.cwd, self.transcript.path, worktree)
        if why:
            self.restart_ticks = None
            self.host.paint(why)
        return bool(why)

    def _relaunch_sandboxed(self) -> bool:
        if not self.host.alive() or self.restart_ticks is None:
            self.restart_ticks = None
            return GLib.SOURCE_REMOVE
        if self._held_off():
            return GLib.SOURCE_REMOVE
        state = (
            recreatable_worktree(self.transcript.path, self.reserved_worktree)
            if self.reserved_worktree
            else None
        )
        if state is not None and state.get("worktreePath") == self.reserved_worktree:
            # The CLI reaped the worktree as it exited (an untouched one
            # goes without a question), and the resume would leave the
            # session in the checkout, which this box holds read-only. Put
            # it back first, as a resume from the sidebar does (spawn) —
            # off the main loop, and restart_ticks stays set meanwhile.
            self.host.paint(
                _("recreating removed worktree {path}").format(
                    path=display_path(self.reserved_worktree)
                )
            )

            def recreate() -> None:
                lost = not recreate_worktree(state)
                self.scheduler.idle_add(
                    self._type_restart, lost, priority=GLib.PRIORITY_DEFAULT
                )

            self.scheduler.background(recreate)
            return GLib.SOURCE_REMOVE
        if not self.sandboxed and self._recreate_for_restart():
            return GLib.SOURCE_REMOVE
        return self._type_restart()

    def _recreate_for_restart(self) -> bool:
        """The same for a session with no box, which has no reserved
        directory to go by: a worktree its transcript left it in and the CLI
        reaped as it exited is put back, or the resume would leave the
        session at work in the checkout. False when there is none to put
        back, else the resume is typed once that is done."""
        state = recreatable_worktree(self.transcript.path, self.cwd or "")
        if state is None:
            return False
        worktree = str(state["worktreePath"])
        self.host.paint(_("recreating removed worktree {path}").format(path=display_path(worktree)))

        def back(there: bool) -> bool:
            if not there:
                self.host.paint(
                    _("warning: the worktree {path} couldn't be recreated").format(
                        path=display_path(worktree)
                    )
                )
            if self.host.alive() and self.cwd and _within(worktree, self.cwd):
                # The shell started in it, so its directory is the one that
                # went: the new one has to be entered.
                if not Path(self.cwd).is_dir():
                    root = worktree_project_root(worktree)
                    target = next(
                        (d for d in (worktree, root) if d and Path(d).is_dir()), str(Path.home())
                    )
                    self.host.paint(
                        _("warning: project dir {cwd} no longer exists, starting in {fallback}").format(
                            cwd=self.cwd, fallback=target
                        )
                    )
                    self.cwd = target
                self.write_text(shell_command(f"cd {shlex.quote(self.cwd)}\n"))
            return self._type_restart()

        def recreate() -> None:
            there = recreate_worktree(state)
            self.scheduler.idle_add(back, there, priority=GLib.PRIORITY_DEFAULT)

        self.scheduler.background(recreate)
        return True

    def _type_restart(self, lost: bool = False) -> bool:
        """Type the resume. *lost* is a reaped worktree that couldn't be
        put back: the box is built as it was all the same — around the
        directory, which the plan makes again, with the checkout read-only
        — and says what the session is about to find. Never around the
        checkout instead: a restart doesn't widen what a session can
        write."""
        if not self.host.alive() or self.restart_ticks is None:
            self.restart_ticks = None
            return GLib.SOURCE_REMOVE
        if self._held_off():
            return GLib.SOURCE_REMOVE
        self.restart_ticks = None
        if lost:
            self.host.paint(
                _("warning: the worktree {path} couldn't be recreated — it is empty, "
                  "and the repository is read-only inside the sandbox").format(
                    path=display_path(self.reserved_worktree)
                )
            )
        # The launch cwd, not the agent's last one: a resume re-enters a
        # worktree the transcript records by itself, and the CLI has to
        # start where it was launched — the checkout — to find it. A
        # launch narrowed to its worktree binds that worktree again
        # (_sandbox_options); any other has it inside its workspace.
        boxed = self.sandboxed
        command = self._launch_command(self.cwd or str(Path.home()), self.session_id, restart=True)
        if command is None:
            return GLib.SOURCE_REMOVE
        if boxed:
            self.host.mark_stale_shells()
        self.host.paint(self._restart_words[1])
        self.initial_command = command
        self.write_text(f"{command}\n")
        return GLib.SOURCE_REMOVE

    # -- the sandbox ------------------------------------------------------------

    def _sandbox_options(self, cwd: str, fresh: bool = False):
        """The launch options with the sandbox plan written for *cwd* — or,
        when no box can be built here (bubblewrap missing, a refused
        workspace), the same options with the sandbox dropped: an
        unsandboxed launch that says so on screen, and never one that keeps
        a bypass mode the box was the justification for.

        *fresh* is a new session's launch, the one that can ask the CLI
        for a worktree: the session reserves the directory first, so the
        box is narrowed to it (_reserve_worktree)."""
        options = self.options
        host = self._sandbox_host()
        if options.sandbox_plan and options.sandbox_plan != self.sandbox_plan_path:
            # A plan settled by the caller — a sibling spawned from inside
            # a sandboxed session inherits its parent's exact box
            # (sandboxplan.derive_plan) rather than one built from the
            # settings now. Adopted: this session releases it when its
            # shell exits, like one it wrote itself.
            self._release_sandbox_plan()
            if os.path.isfile(options.sandbox_plan):
                self.sandbox_plan_path = options.sandbox_plan
                self.sandbox_plan_adopted = True
                # The box the deriver minted and holds for this session
                # (SandboxHost.derive): released with the plan.
                self.sandbox_box = options.sandbox_box
                self._register_sandbox_box()
                return options
            if options.sandbox_box and host is not None:
                # The deriver's hold, with no plan left to adopt: the
                # launch below takes this session's own.
                host.release(options.sandbox_box)
        self._release_sandbox_plan()
        if fresh and options.worktree and host is not None:
            options = self._reserve_worktree(cwd, options)
        elif self.reserved_worktree:
            # A restart: the worktree the session has, made again if it is
            # gone — a bind needs a source. One that can't be leaves the
            # box with the checkout read-only, never with it writable.
            name = os.path.basename(self.reserved_worktree)
            if sandboxplan.reserve_worktree(cwd, name) is None:
                self.host.paint(
                    _("warning: the worktree {path} can't be put in the sandbox — "
                      "the repository is read-only inside it").format(
                        path=display_path(self.reserved_worktree)
                    )
                )
        worktree = self.reserved_worktree
        # The session's own box, else the one this session already launched
        # in (a restart keeps the home), else a fresh one — which starts with
        # its project's default grants, unless this is a --continue launch:
        # that one can't know which session it will land on, and takes its
        # grants when it resolves (MainWindow._on_session_resolved).
        box = options.sandbox_box or self.sandbox_box
        if not box and host is not None:
            seeded = not self.continue_recent
            # Seeded against what the session can write: a default inside
            # the checkout is not "already inside" a worktree's box.
            box = host.mint_box(worktree or cwd, seed=seeded)
            self.sandbox_defaults_owed = not seeded
        plan = host.prepare_launch(cwd, box, worktree=worktree) if host is not None else None
        if plan:
            self.sandbox_plan_path = plan
            self.sandbox_plan_adopted = False
            self.sandbox_box = box
            self._register_sandbox_box()
            return replace(options, sandbox_plan=plan, sandbox_box=box)
        if host is not None:
            # Whatever the attempt left, on disk and of grants, unless a
            # session names the box.
            host.forget_box(box)
        self.sandbox_box = ""
        self.sandbox_defaults_owed = False
        self.host.paint(
            _("warning: no sandbox could be built here — starting the session unsandboxed")
        )
        mode = "" if options.permission_mode == "bypassPermissions" else options.permission_mode
        return replace(
            options, sandbox=False, sandbox_plan="", sandbox_box="", permission_mode=mode
        )

    def _reserve_worktree(self, cwd: str, options):
        """*options* for a sandboxed launch that asks the CLI for a
        worktree, with the worktree settled first: the CLI makes it after
        it has started, inside the box, and a box binds only what is there
        when it is built. So the session picks the name and makes the
        directory, and the box holds that one worktree read-write and the
        checkout read-only.

        Where the launch is in a repository's main checkout and the
        directory can't be made, the session starts without a worktree
        and says so — never in a box that holds the whole repository
        writable for the sake of a worktree. Anywhere else (a checkout
        that is itself a linked worktree) the launch is as it was."""
        if sandboxplan.worktree_base(os.path.realpath(cwd)) is None:
            return options
        reserved = sandboxplan.reserve_worktree(cwd)
        if reserved is None:
            self.shells_follow_armed = False
            self.host.paint(
                _("couldn't create a worktree — starting the session in {cwd} instead").format(
                    cwd=display_path(cwd)
                )
            )
            return replace(options, worktree=False, worktree_name="")
        name, self.reserved_worktree = reserved
        return replace(options, worktree_name=name)

    def _register_sandbox_box(self) -> None:
        """Tell the live grants this session's box is up on the plan just
        settled, so what this session is allowed from here on reaches it
        while it runs. The registration lasts as long as the plan path —
        past the CLI's exit, while the shell lives — since a sandboxed
        panel shell binds the same home and carrier."""
        grants = self._sandbox_grants()
        if grants is not None:
            grants.register(sandboxplan.load_plan(self.sandbox_plan_path))

    def _unregister_sandbox_box(self, then: Callable[[], Any]) -> None:
        """Have what was mounted into this session's box while it ran
        unmounted, and call *then()* once it is — on the grants' worker
        thread, or here and now when there is nothing to unmount. Never
        waits: the main loop goes on, and *then* lands itself where it needs
        to be."""
        grants = self._sandbox_grants()
        if grants is None or not self.sandbox_box:
            then()
            return
        grants.unregister(self.sandbox_box, done=lambda _gone: then())

    def _release_sandbox_plan(self) -> None:
        """Let go of the plan file, of what was mounted into the box while
        it ran, and of the box's lease — before a launch builds the next
        plan. The box id stays: a restart launches in the same home.

        Both callers that can have anything mounted — the restart and the
        shell's exit — unregister the box first and come here from its
        callback (_unregister_sandbox_box), so the wait below is for a box
        that is already unknown and returns at once. It stays as the
        guarantee that no plan is prepared over a box still registered."""
        if self.sandbox_plan_path is not None and self.sandbox_box:
            grants = self._sandbox_grants()
            if grants is not None:
                grants.unregister(self.sandbox_box, wait=True)
            host = self._sandbox_host()
            if host is not None:
                host.release(self.sandbox_box)
        sandboxplan.release_plan(self.sandbox_plan_path)
        self.sandbox_plan_path = None

    def shell_exited(self, status: int) -> None:
        """The shell is gone, and the box with it (--die-with-parent). What
        was mounted into it goes on the grants' worker, and the rest
        follows from there: the main loop waits for none of it. Then the
        tab hears the exit (`SessionHost.process_exited`). A close in
        flight is over with the shell: `closing` is not left True on a
        record the exit has dropped."""
        self.end_close()
        box, host = self.sandbox_box, self._sandbox_host()
        held = self.sandbox_plan_path is not None and bool(box)
        sandboxplan.release_plan(self.sandbox_plan_path)
        self.sandbox_plan_path = None
        self._release_reach_config()
        if self.reserved_worktree:
            # What the CLI's own removal of the worktree couldn't finish
            # from inside the box: the emptied directory, and its branch.
            # A worktree with anything in it is left as it is.
            self.scheduler.background(sandboxplan.retire_worktree, self.reserved_worktree)

        def gone() -> bool:
            if host is not None and box:
                if held:
                    host.release(box)
                # Nothing happens to a box a session names. This forgets
                # the box of a launch that never produced a transcript,
                # and of a fork whose id never resolved — its grants with
                # it — once nothing is mounted in it: a box with a mount
                # under it is never removed.
                host.forget_box(box)
            return GLib.SOURCE_REMOVE

        # On the main loop, where the state is written: the grants' worker
        # only says when.
        self._unregister_sandbox_box(
            lambda: self.scheduler.idle_add(gone, priority=GLib.PRIORITY_DEFAULT)
        )
        self.host.process_exited(status)

    # -- closing ----------------------------------------------------------------

    def begin_close(
        self, exit_text: str, backgrounding: bool, force_close: Callable[[], Any]
    ) -> None:
        """The graceful close, once the window has settled how: feed
        *exit_text* (the provider's exit, or its /bg when *backgrounding*)
        and poll until the shell — and with it the tab — is gone, calling
        *force_close* when a budget runs out.

        Raw keystrokes, exactly as the provider spells them: a control byte
        for Claude's Ctrl+C Ctrl+C, and for a typed command like /bg the
        Enter that submits it — carriage return in a raw-mode TUI, not
        newline. A typed command goes as `post_prompt` sends a prompt, the
        text first and its Return a beat later, so the handoff submits
        whatever length the CLI reads as a paste (§5 ruling 57); the Ctrl+C
        pair stays one write, as `graceful_exit` requires. A plain exit
        gets a short budget — the user already said to
        end the session, so a CLI that hasn't gone by then gets terminated
        rather than holding the tab (or a quit) hostage. A /bg handoff keeps
        a much longer one: forking the background agent takes real time, and
        force-closing mid-handoff risks stranding it.

        The window calls `end_close` when the page finally goes, which is
        what stops the poll."""
        self.closing = True
        self._close_ticks = 0
        self._close_backgrounding = backgrounding
        self._force_close = force_close
        if exit_text.endswith("\r") and exit_text[:-1]:
            self.post_prompt(exit_text[:-1])
        else:
            self.write_text(exit_text)
        self.scheduler.timeout_add(CLOSE_POLL_MS, self._poll_close)

    def end_close(self) -> None:
        """The page this session's tab sat in is closed: no poll goes on."""
        self.closing = False
        self._shell_exit_ticks = None

    def close_phase(self) -> str:
        """Where a close stands: "agent" while the CLI is being asked to
        leave, "shell" once the shell has been told to exit (the `close`
        event's `phase`)."""
        return "shell" if self._shell_exit_ticks is not None else "agent"

    def _poll_close(self) -> bool:
        if not self.closing:
            return GLib.SOURCE_REMOVE  # already closed
        # Once the shell has been told to exit the CLI is behind us for good:
        # keep taking this branch rather than dropping back into the nudges
        # below, which would aim a CLI's exit keystroke at a bare shell.
        if self._shell_exit_ticks is not None or not self.has_running_command():
            return self._poll_shell_exit()
        self._close_ticks += 1
        backgrounding = self._close_backgrounding
        accept = self.worktree_exit_prompt_keystrokes()
        if accept:
            # Ctrl+C Ctrl+C landed on Claude's own "keep or remove this
            # worktree?" dialog rather than exiting outright. Answer it —
            # "keep", its default and first item, since a close initiated by
            # closing the tab is never a signal to throw the worktree away —
            # instead of re-nudging with more Ctrl+C below, which the dialog
            # would read as a menu keystroke, not the exit it means at the
            # terminal prompt.
            self.write_text(accept)
        # One ask doesn't always land. A mid-turn agent spends the first
        # Ctrl+C Ctrl+C interrupting itself and clearing its input box rather
        # than exiting, and /bg sometimes drops the CLI to its session-list
        # screen instead (seen with tabs attached to a detached session) —
        # either would hang the close until the force-close below. A CLI still
        # owning the terminal this long after being asked to leave is the
        # tell: ask again — early enough on the exit path to still beat its
        # shorter force-close budget. Safe for a merely-slow exit too — the
        # extra input queues behind the pending command and is discarded when
        # the CLI exits.
        elif self._close_ticks in (BG_NUDGE_TICKS if backgrounding else EXIT_NUDGE_TICKS):
            self.nudge_exit()
        if self._close_ticks >= (BG_FORCE_TICKS if backgrounding else EXIT_FORCE_TICKS):
            self._force_close()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _poll_shell_exit(self) -> bool:
        """The CLI is gone and the shell has the terminal back. Ending that
        shell is what closes the tab, so ask it to exit — once — and hold
        the poll open until it does.

        The exit goes through shellinput.shell_command, which clears the
        shell's input line first: the shell can inherit input the CLI never
        read, and a bare "exit" landing on top of it joins into one unknown
        command (``35;3;25Mexit``, from a real close) that the shell survives,
        stranding the tab on a terminal full of "command not found". See
        shellinput for the whole of the reasoning, the queued mouse reports
        that cause it, and why the reset carries a leading space.

        A shell that still hasn't gone by SHELL_EXIT_TICKS gets force-closed
        rather than left behind: input can always arrive after the line reset
        too, and this poll is the last thing watching the tab."""
        ticks = self._shell_exit_ticks or 0
        if ticks == 0:
            # the shell's exit closes the tab
            self.write_text(shell_command("exit\r"))
        elif ticks >= SHELL_EXIT_TICKS:
            log.info("close: shell ignored its exit; force-closing the tab")
            self._force_close()
            return GLib.SOURCE_REMOVE
        self._shell_exit_ticks = ticks + 1
        return GLib.SOURCE_CONTINUE

    def nudge_exit(self) -> None:
        """The CLI was asked to leave (by its exit keystroke or /bg) yet still
        owns the terminal — typically parked on its session-list screen.
        Feed the exit keystroke to dismiss it so a pending close can finish.
        A no-op when the CLI already exited (then the keystroke would only
        reach the shell, which the close is about to end anyway)."""
        if self.host.alive() and self.has_running_command():
            exit_text = self.provider.graceful_exit()
            if exit_text:
                self.write_text(exit_text)
