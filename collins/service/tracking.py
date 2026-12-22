# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""Busy and finish detection on the service (spec §3.6, §3.19, PR-1.12a).

`MainWindow` used to own one `activity.ActivityTracker` per window, fed by
its tabs' VTEs (the ``contents-changed`` redraws behind the echo gate, the
``vte.progress.hint`` termprop, every ``commit``), by a ``/proc`` poll over
the open tabs and by the agent list's word on attached background agents,
and it turned the verdicts into `store.flags` requests. `ServiceActivity`
is that tracker moved whole, one for the service, fed by the stream
filter's `Progress` events in place of the termprop, by the pty's output
bytes after the filter in place of the redraws (`on_output`, coalesced to
the screen's 50 ms settle), by the input frames in place of the commits
(`on_input`: the echo gate's poke, Enter's arm and pre-emptive mark), by
the same ``/proc`` poll over every live agent pty, and by the agent list's
word on the sessions attached to a background agent (`background_busy`,
fed by `bgagents.BackgroundAgents`' poll, PR-1.12d). Its
verdicts call the store directly: `set_busy` on the rows a session stands
for, and on a counted finish (`finish.FinishJudge`) `set_unread(True)` and
a `finished` word to the session's clients, which refresh the pull requests
and announce the run the way they always did. A session with no row yet
(a tab's placeholder) hears the verdicts as `busy` and `finished` fields
of its `session` event, keyed by its handle. With no client subscribed
that counted finish is also owed a push (`finishpush.FinishPush`, the
`notify_command`), which goes out once `_working` has said for a while
that the session is not, with no key of it gone busy in between
(`_touch_owed`).

What stays a client's (D29): "the person typed here" (`unread: false`)
and "attention" (the row's status), which arrive as `store.flags`. The /bg
handoff's `backgrounding` ("a /bg was fed and not yet confirmed") is the
service's own since PR-1.12d (`bgagents`); both are read here off the
items (a row's status ``background`` is "detached and no tab").

GLib only through the injected timers and the one idle landing; nothing
here imports GTK.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from .. import mcptools
from ..activity import (
    BACKGROUND_IDLE_S,
    PROCESS_IDLE_S,
    PROCESS_POLL_MS,
    PROGRESS_FINISH_GRACE_S,
    PROGRESS_IDLE_S,
    ActivityTracker,
    BackgroundBusyWatch,
)
from . import finish as finish_mod
from . import finishpush, termstream

log = logging.getLogger(__name__)

def _glib_timeout_add(ms: int, fn: Callable[..., bool], *args: Any) -> int:
    from gi.repository import GLib

    return GLib.timeout_add(ms, fn, *args)


def _glib_source_remove(source: int) -> None:
    from gi.repository import GLib

    GLib.source_remove(source)


def _glib_land(fn: Callable[..., Any], *args: Any) -> None:
    from gi.repository import GLib

    def landed() -> bool:
        fn(*args)
        return False

    GLib.idle_add(landed, priority=GLib.PRIORITY_DEFAULT)


class ServiceActivity:
    """See the module docstring.

    *records()* lists the live agent sessions' records (`hosting.
    SessionRecord`: each with a `session`, a `handle`, `send(fields)` and
    `refresh_facts()`); *store* and *state* are the service's (None in a
    core with no store: the verdicts then reach the clients as `session`
    fields alone); *get_setting* reads the service's settings; the timers
    are GLib's unless a test hands in its own. *push_finished(session_id)*
    is the push for a finish nobody is there to see, *has_clients* and
    *push_delay* (seconds) what its hold asks (finishpush); without it no
    push is owed."""

    def __init__(
        self,
        *,
        records: Callable[[], list],
        store=None,
        state=None,
        get_setting: Callable[[str], Any] = lambda key: None,
        timeout_add: Callable[..., int] | None = None,
        source_remove: Callable[[int], Any] | None = None,
        land: Callable[..., None] | None = None,
        clock: Callable[[], float] | None = None,
        announce: Callable[[str], None] | None = None,
        push_finished: Callable[[str], None] | None = None,
        has_clients: Callable[[], bool] = lambda: False,
        push_delay: Callable[[], float] = lambda: 0.0,
    ) -> None:
        self._records = records
        self.store = store
        self.state = state
        self._get_setting = get_setting
        self._timeout_add = timeout_add or _glib_timeout_add
        self._source_remove = source_remove or _glib_source_remove
        self._land = land or _glib_land
        self._announce = announce
        kwargs = {"clock": clock} if clock is not None else {}
        self.tracker = ActivityTracker(
            self._on_change,
            on_finished=self._on_finished,
            add_timeout=self._timeout_add,
            remove_timeout=self._source_remove,
            **kwargs,
        )
        self.judge = finish_mod.FinishJudge(
            self._session_for, self._land_finish, self._timeout_add, self._source_remove
        )
        self.push: finishpush.FinishPush | None = None
        if push_finished is not None:
            self.push = finishpush.FinishPush(
                working=self._working,
                send=push_finished,
                has_clients=has_clients,
                delay_s=push_delay,
                timeout_add=self._timeout_add,
                source_remove=self._source_remove,
            )
        self.bg_busy = BackgroundBusyWatch()
        self._process_poll: int | None = None
        # Told whenever the live sessions move (a spawn, a resolve, an
        # exit): the background agents' busy poll follows them (bgagents).
        self.on_sessions_changed: Callable[[], None] | None = None
        # Sessions that spawned their CLI fresh (no id at the spawn): no
        # agent can be mid-turn in one before its first submit, so even the
        # ungated pole starters hold through the startup paint (by handle).
        self._fresh: set[str] = set()
        # The plumbing baseline absorbed per fresh session before its id
        # resolved (by handle), persisted under the id once it does.
        self._captures: dict[str, set[str]] = {}
        self._infra = mcptools.infrastructure_cmdlines()
        if store is not None:
            store.connect("refreshed", self._on_refreshed)

    # -- the sessions ----------------------------------------------------------------

    def _record_for(self, session_id: str):
        for record in self._records():
            if record.session.session_id == session_id:
                return record
        return None

    def _session_for(self, session_id: str):
        record = self._record_for(session_id)
        return record.session if record is not None else None

    def _record_by_handle(self, handle: str):
        for record in self._records():
            if record.handle == handle:
                return record
        return None

    @staticmethod
    def _keys(session) -> list[str]:
        """What a session is tracked as: its id, and its handle (the
        placeholder row's), both marked on every verdict — a new thread
        that just resolved keeps its placeholder until the store finds the
        session."""
        return [key for key in (session.session_id, session.handle) if key]

    def started(self, record, fresh: bool) -> None:
        """A session was spawned (*fresh*: with no id, a new session or a
        --continue, whose pristine window is when its plumbing baseline is
        captured)."""
        if fresh:
            self._fresh.add(record.handle)
            self.absorb_baseline(record.session)
        record.on_settled = self.on_settled
        self._sync_polls()

    def ended(self, record) -> None:
        """The session's pty exited: nothing is left to be busy."""
        session = record.session
        for key in self._keys(session):
            self.tracker.clear(key)
            self.judge.drop(key)
        self._fresh.discard(record.handle)
        self._captures.pop(record.handle, None)
        record.on_settled = None
        self._sync_polls()

    def resolved(self, record) -> None:
        """The resolver bound the session to its id: what was absorbed
        into the baseline before the id was known has a home now, and the
        polls may have a new reason to run."""
        session = record.session
        captured = self._captures.get(record.handle)
        if captured and session.session_id and self.state is not None:
            self.state.set_process_baseline(session.session_id, captured)
        self._sync_polls()

    def startup_held(self, session) -> bool:
        """Whether this session's ungated pole starters are still held: a
        fresh spawn whose first submit hasn't armed its gate (see
        activity.EchoGate.armed)."""
        return session.handle in self._fresh and not session.echo_gate.armed

    # -- the feeds -------------------------------------------------------------------

    def on_settled(self, record) -> None:
        """A burst of output on the session's pty settled (`hosting.
        SessionRecord.output_arrived`, 50 ms): the redraw verdict."""
        session = record.session
        # The verdict itself is the session's (Session.redraw_counts): the
        # echo gate, then the spinner's second opinion, then the quiet the
        # agent's own turn-end opens. While the agent's own hint reads busy
        # a redraw mark carries the termprop's window, not the terminal's
        # short one (activity.PROGRESS_IDLE_S says why).
        agent_output = session.redraw_counts(self.startup_held(session))
        progress = session.progress
        idle_s = PROGRESS_IDLE_S if progress is not None and progress.busy else None
        for key in self._keys(session):
            if agent_output or self.tracker.is_busy(key):
                self.tracker.mark(key, idle_s=idle_s)

    def on_progress(self, record, event: termstream.Progress) -> None:
        """The agent's own busy signal: an OSC 9;4 progress change off the
        stream (what VTE's termprop carried). A busy hint marks with the
        wide termprop window; a clear arms the one honest turn-end finish."""
        if not self._get_setting("progress_termprop"):
            return
        session = record.session
        watch = session.progress
        if watch is None:
            return
        hint = None if event.state == 0 else event.state
        action = watch.reading(hint)
        held = self.startup_held(session)
        log.debug(
            "progress: %s hint=%s -> %s%s", record.handle, hint, action, " (startup hold)" if held else ""
        )
        if held or action is None:
            # A spawning CLI blips its progress hint with no turn in sight:
            # the blip's action is dropped, the watch still listens.
            return
        for key in self._keys(session):
            if action == "mark":
                self.tracker.resume(key)
                self.tracker.mark(key, idle_s=PROGRESS_IDLE_S)
            else:
                self.tracker.finish(key, grace_s=PROGRESS_FINISH_GRACE_S)

    def on_input(self, record, data: bytes) -> None:
        """A client's input frame: what the VTE committed, on its way to
        the gate (activity.EchoGate.poked). A carriage return in it is the
        arming edge — the last pristine instant of a fresh spawn, so the
        baseline takes one final snapshot first — and the pole starts on it
        pre-emptively, as the window started it on the Enter key."""
        text = data.decode("utf-8", errors="replace")
        session = record.session
        submit = "\r" in text
        if submit:
            # Before the write lands: a resolver paused for want of a client
            # (`hosting.SessionRecord.mapped`) resumes with a baseline that
            # cannot hold the transcript this submit is about to create.
            session.arm_resolver()
            self.absorb_baseline(session)
        session.echo_gate.poked(text)
        # The pole starts pre-emptively on a bare Return alone, as the
        # window started it on the Enter key: a Return inside a bracketed
        # paste is a newline in the box, Alt+Enter is one too.
        if data == b"\r":
            for key in self._keys(session):
                self.tracker.mark(key)

    def cli_left(self, record) -> None:
        """The CLI left the pty (`ServiceCore.cli_changed`'s falling edge:
        killed mid-turn, or exited on its own). A standing progress hint
        kept the pole up for its 60 s window after the process was gone, so
        `busy` outlived the agent by a minute (§5 ruling 39). The hint's
        window closes, and the pole finishes with the clear's grace,
        through the judge as any finish: a killed turn whose records were
        written counts (the person should look), and a pole already down
        is a no-op, so a clean exit after an idle turn flags nothing."""
        session = record.session
        progress = session.progress
        if progress is not None:
            progress.turn_ended()
        for key in self._keys(session):
            self.tracker.finish(key, grace_s=PROGRESS_FINISH_GRACE_S)

    def input_sent(self, record, text: str) -> None:
        """The session's own write (`Session.write_text`, through its
        host's `input_sent`): an injected prompt, a switch, a close flow's
        keys. On the service's pty these bytes never pass a client's VTE,
        so they never arrive as an input frame (`on_input`); the session
        pokes and arms its own gate, and this takes the baseline's last
        pristine snapshot on a "\\r" — told before the write lands, so the
        agent can't have spawned anything for the turn yet. No pre-emptive
        mark: the pole comes up on the agent's own hint, as it did for the
        window's `_on_input_sent` (PR 602)."""
        if "\r" in (text or ""):
            record.session.arm_resolver()  # before the write, as in on_input
            self.absorb_baseline(record.session)

    def startup_held_for(self, handle: str) -> bool:
        """`startup_held` by the session's handle: what an e2e check reads
        through the probe where the window's `_startup_held(page)` was."""
        record = self._record_by_handle(handle)
        return record is not None and self.startup_held(record.session)

    def busy_count(self) -> int:
        """How many sessions are busy: a session marked under both its id
        and its handle counts once; a busy id with no live session (a
        background agent's) counts as its own."""
        busy = set(self.tracker.busy())
        count = 0
        for record in self._records():
            keys = set(self._keys(record.session))
            if keys & busy:
                count += 1
                busy -= keys
        return count + len(busy)

    # -- the verdicts ----------------------------------------------------------------

    def _on_change(self, key: str, busy: bool) -> None:
        log.debug("activity: %s -> %s", key, "busy" if busy else "idle")
        if busy:
            # A real new turn: a finish held for the transcript's word is moot.
            self.judge.drop(key)
            self._touch_owed(key)
        record = self._record_by_handle(key)
        if record is not None:
            # Through the record's facts, not a bare send: the attach
            # snapshot answers `busy` from what was last sent.
            record.busy_changed(busy)
            return
        self._sync_row_busy(key)

    def _on_finished(self, key: str) -> None:
        record = self._record_by_handle(key)
        if record is not None:
            # The handle's edge is for a placeholder with no transcript to
            # judge by. Once the id is bound the id's edge is judged and a
            # counted finish lands on this same record (`_land_finish`
            # finds it by id), so the handle's edge sends nothing from then
            # on: it sent a second `finished` per turn and one per idle
            # repaint (§5 ruling 35).
            if not record.session.session_id:
                record.send({"finished": True})
            return
        self.judge.edge(key)

    def _chain(self, session_id: str) -> set[str]:
        if self.state is None:
            return {session_id}
        return set(self.state.forward_chain(session_id))

    def _rows(self, session_id: str) -> list[str]:
        if self.store is None:
            return []
        return list(self.store.rows_representing(session_id))

    def _sync_row_busy(self, session_id: str) -> None:
        """Push the busy flag onto every row this session shows up as: a
        row is busy when any id along its chain is."""
        busy = self.tracker.busy()
        for row_id in self._rows(session_id):
            self.store.set_busy(row_id, bool(self._chain(row_id) & busy))

    def _on_refreshed(self, _store, _order_changed: bool) -> None:
        """The store found rows: a session marked busy while it had none
        (mid-first-turn) gets its pole on the row that exists now."""
        for key in self.tracker.busy():
            if self._record_by_handle(key) is None:
                self._sync_row_busy(key)

    def _detaching(self, row_id: str) -> bool:
        """Whether a /bg was fed for this row and not yet confirmed (the
        window's `backgrounding` flag, a client's)."""
        item = self.store.get_item(row_id) if self.store is not None else None
        return bool(item is not None and item.backgrounding)

    def _detaching_now(self, session_id: str) -> bool:
        """Whether a /bg is in flight for *session_id* under any row that
        stands for it (the window's `_detaching_now`, which read its chain)."""
        return any(self._detaching(row_id) for row_id in self._rows(session_id))

    def _detached_without_tab(self, row_id: str) -> bool:
        """A row running as a background agent with no tab on it: its line
        is the yellow of its status, never a flag."""
        item = self.store.get_item(row_id) if self.store is not None else None
        return bool(item is not None and item.status == "background")

    def _land_finish(self, session_id: str) -> None:
        """A finish that counts: the session's clients re-read its pull
        requests and announce the run, and its rows are flagged unread —
        the way MainWindow._land_finish always did it, exemptions
        included."""
        busy = self.tracker.busy()
        if not (self._chain(session_id) & busy or self._detaching_now(session_id)):
            # Every subscriber hears the finish (a `notify` of kind finished,
            # never persisted): the delivery and the PR refresh run there.
            record = self._record_for(session_id)
            if record is not None:
                record.send({"finished": True})
            if self._announce is not None:
                self._announce(session_id)
            if self.push is not None:
                self.push.owe(session_id)
        for row_id in self._rows(session_id):
            # A row whose conversation still runs under another of its ids
            # hasn't finished; a detaching session's parting progress-clear
            # is a handoff, not a turn; a detached row with no tab keeps
            # its status's line.
            if self._chain(row_id) & busy:
                continue
            if self._detaching(row_id) or self._detached_without_tab(row_id):
                continue
            self.store.set_unread(row_id, True)

    def _held_as(self, session_id: str) -> tuple[set[str], Any]:
        """What the finish push's hold reads *session_id* by: its tracker
        keys (every id of its forward chain, and the id and handle of the
        live session the conversation runs in) and that session, or None.
        The session is found through the chain (`_attached_session`), not
        by the finished id alone: a conversation that runs on under a
        later id still has its processes, and its transcript, looked at."""
        session = self._attached_session(session_id)
        keys = self._chain(session_id)
        if session is not None:
            keys |= set(self._keys(session))
        return keys, session

    def _working(self, session_id: str) -> str:
        """Why *session_id* is not idle, for the finish push's hold (``""``:
        it is). ``"busy"``: what a window shows as the pole, a key of the
        session marked busy or a background shell under its agent, read
        now, since the poll that marks one runs every 2 s. ``"tasks"``: its
        transcript shows background tasks it has not heard back from, with
        the tracker idle. A background agent is normally ``"busy"`` already:
        it runs inside the CLI's own process, but the CLI keeps its progress
        hint busy and repaints the agent's row every second until the last
        one has reported and the turn after it has ended (measured
        2026-12-22, CLI 2.1.352 through 2.1.355), so this reason is what is
        left when that word is missing."""
        keys, session = self._held_as(session_id)
        if keys & self.tracker.busy():
            return "busy"
        if session is not None:
            try:
                if session.has_background_descendant(self._ignores(session)):
                    return "busy"
            except Exception:
                log.exception("finish push: the processes under %s could not be read", session_id)
            # As current as the look needs: the read the finish was judged
            # by already held the launches, and a task's end wakes the agent
            # (busy) or is in the next read.
            tasks = getattr(getattr(session, "transcript", None), "open_background_tasks", 0)
            if isinstance(tasks, int) and tasks > 0:
                return finishpush.TASKS
        return ""

    def _touch_owed(self, key: str) -> None:
        """A tracker key went busy: every session owed a push that is
        tracked under it has been seen working (`FinishPush.touched`), so a
        burst that starts and ends between two of the hold's looks still
        costs the push its quiet. Every rise counts, an idle repaint's
        too: it is what a window would show as the pole, and it costs one
        more delay, never the push."""
        if self.push is None:
            return
        try:
            for session_id in self.push.owed():
                if key in self._held_as(session_id)[0]:
                    self.push.touched(session_id)
        except Exception:
            log.exception("finish push: the rise of %s could not be placed", key)

    def transcript_landed(self, record) -> None:
        """A transcript read landed: a held finish is judged again."""
        self.judge.transcript_landed(record.session)

    # -- the plumbing baseline -------------------------------------------------------

    def absorb_baseline(self, session) -> bool:
        """Fold what runs under a pristine fresh spawn's agent into its
        plumbing baseline, reporting whether the capture window is still
        open (the whole pre-submit life of a fresh spawn: the gate arming
        freezes the set for good)."""
        handle = session.handle
        if handle not in self._fresh or session.echo_gate.armed:
            return False
        seen = session.background_descendant_cmdlines()
        captured = self._captures.setdefault(handle, set())
        if seen - captured:
            captured |= seen
            if session.session_id and self.state is not None:
                self.state.set_process_baseline(session.session_id, captured)
        return True

    def _ignores(self, session) -> set[str]:
        """The cmdlines under this session's agent that are plumbing, not
        work: its persisted baseline, what was absorbed before the id
        resolved, and the MCP servers Collins itself configures."""
        ignores: set[str] = set()
        if session.session_id and self.state is not None:
            ignores |= self.state.get_process_baseline(session.session_id)
        ignores |= self._captures.get(session.handle, set())
        ignores |= self._infra
        return ignores

    # -- the polls -------------------------------------------------------------------

    def _sync_polls(self) -> None:
        records = list(self._records())
        if records and self._process_poll is None:
            self._process_poll = self._timeout_add(PROCESS_POLL_MS, self._poll_processes)
        elif not records and self._process_poll is not None:
            self._source_remove(self._process_poll)
            self._process_poll = None
        if self.on_sessions_changed is not None:
            self.on_sessions_changed()

    def _poll_processes(self) -> bool:
        records = list(self._records())
        if not records:
            self._process_poll = None
            return False
        for record in records:
            session = record.session
            # The process facts are read every tick, a fresh spawn's too (a
            # sandboxed launch's `agent_running` turns true under one).
            record.refresh_process_facts()
            if self.absorb_baseline(session):
                continue  # nothing ever submitted: children are plumbing, not work
            if session.has_background_descendant(self._ignores(session)):
                for key in self._keys(session):
                    self.tracker.mark(key, idle_s=PROCESS_IDLE_S)
        return True

    def background_busy(self, busy_ids: set[str] | None) -> None:
        """One tick of the agent list's word on which background agents are
        working (bgagents' poll; None: the read failed, no answer): only
        agents a live session is attached to count, and dropping out of
        that set reads as the run ending."""
        if busy_ids is None:
            return
        watched = {sid for sid in busy_ids if self._attached_session(sid) is not None}
        marks, finishes = self.bg_busy.reading(watched)
        for session_id in marks:
            self.tracker.resume(session_id)
            self.tracker.mark(session_id, idle_s=BACKGROUND_IDLE_S)
        for session_id in finishes:
            session = self._attached_session(session_id)
            if session is not None and session.progress is not None:
                session.progress.turn_ended()
            self.tracker.finish(session_id, grace_s=PROGRESS_FINISH_GRACE_S)

    def _attached_session(self, session_id: str):
        """The live session attached to the conversation *session_id* runs
        as, through its forward chain, newest first."""
        chain = self.state.forward_chain(session_id) if self.state is not None else [session_id]
        for sid in reversed(list(chain)):
            session = self._session_for(sid)
            if session is not None:
                return session
        return None

    def stop(self) -> None:
        self.tracker.stop()
        self.judge.stop()
        if self.push is not None:
            self.push.stop()
        if self._process_poll is not None:
            self._source_remove(self._process_poll)
        self._process_poll = None
