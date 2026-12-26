# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""Background agents on the service (split-service spec §3.22, PR-1.12d).

What `MainWindow` did about /bg until PR-1.12d, moved whole to the machine
whose agent CLI and transcripts it reads, built by
`ServiceCore.start_background()`:

- **The listed agents.** `bgstatus.BackgroundStatusPoller` keeps the set of
  session ids the agent CLI lists as background agents (``claude agents
  --json``), woken by Gio monitors on each provider's watch directory and,
  behind the `background_status_poll` setting (read here, on the service),
  a timed poll. A row's conversation runs as a background agent when any id
  of its forward chain is listed ("running") or a /bg fed for it waits for
  the list to say so ("pending"): the row item's `background`, which a
  client reads to draw a row it has no tab for as running.
- **The handoff.** `handoff(record)` runs when a session's ``close {mode:
  background}`` arrives: the pending detach is written to the state (what
  a restart replays), the agents listed so far are noted, and a thread asks
  `bgstatus.match_background_fork` once a second for 30 s whether the
  session detached in place or forked under a new id; a fork is recorded
  (`store.record_forward`). Meanwhile every row standing for the session is
  `backgrounding` (disabled), until the match confirms it, the watch gives
  up, or the 45 s safety timer fires; the CLI is nudged off any screen it
  parked on once the detach is confirmed.
- **The gate.** Each row's `can_background`: a live session on this
  service stands for it whose /bg could be tracked (`bgblock.
  background_blocker`; one handoff at a time, app-wide).
- **The replay** of the pending detaches a previous service never saw
  through (at start), and **the repair** of a row's link to its agent (the
  row menu's *Repair session link*, the ``session.repair`` job).
- **The stop** (the ``agent.check`` and ``agent.stop`` jobs): what a person
  who puts such a session away is asked about, and the CLI's own `stop` once
  they have answered. Nothing else here, and no other road of the service,
  stops an agent; one that works beside another session in its worktree is
  never stopped, nor one Collins cannot be sure about.
- **The busy feed.** While a live session is attached to a background
  agent, the agent list's word on which agents are working is fetched every
  `activity.BACKGROUND_POLL_MS` and handed to the tracker
  (`tracking.ServiceActivity.background_busy`, the `BackgroundBusyWatch`
  behind it): a detached agent's environment is scrubbed and speaks no
  progress, so that list is the only word there is.

Every output is a store fact (`record_forward`, `set_pending_detach` /
`clear_pending_detach`, `set_backgrounding`, `set_can_background`,
`set_background`) and reaches the clients as `item` fields; `store.flags`
refuses the two a client used to send. GLib and Gio only through the
injected timers and `bgstatus`; nothing here imports GTK.
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from .. import bgblock, bgstatus, gitfiles, proctree, providers
from ..activity import BACKGROUND_POLL_MS
from ..i18n import N_
from ..sessions import (
    filed_under,
    first_message_uuid,
    path_within,
    worktree_at_end,
    worktree_dir,
    worktree_project_root,
)
from . import jobs

log = logging.getLogger(__name__)

# The fork watch: how many times, a second apart, the agent list is asked
# for the session a /bg just detached (the entry appears within seconds).
WATCH_ATTEMPTS = 30
WATCH_INTERVAL_S = 1.0
# How long a /bg's pre-emptive "detached" (and the row's disabled state)
# lasts with no confirmation before it is dropped (the persisted pending
# detach stays: the next start replays it).
PENDING_TIMEOUT_S = 45
# How long after a confirmed detach the CLI gets to leave the terminal on
# its own before it is nudged off a screen it parked on.
NUDGE_DELAY_MS = 700

RUNNING = "running"
PENDING = "pending"

# The CLI's stop: how long it may take, and how often the list is read after
# it for the job to have left (the CLI documents no exit status).
STOP_TIMEOUT_S = 30.0
STOP_READS = 3
STOP_READ_INTERVAL_S = 1.0
# How long a worktree's `git status` may take, and the main loop to say who
# else works there: late is "cannot tell".
WORKTREE_STATUS_S = 10.0
JUDGE_WAIT_S = 10.0

# Why an agent is not stopped. Each is a sentence a window shows as it is.
LIST_UNREAD_MSGID = N_("Claude Code's list of background agents could not be read")
STILL_PENDING_MSGID = N_("The session is on its way to the background; try again in a minute")
SEVERAL_AGENTS_MSGID = N_("The session runs as more than one background agent")
NO_STOP_MSGID = N_("Claude Code offers no way to stop this agent")
NO_CWD_MSGID = N_("Claude Code does not say where this agent works")
WORKTREE_UNREAD_MSGID = N_("The agent's worktree could not be read")
OTHERS_UNKNOWN_MSGID = N_("Collins cannot tell whether another session is working in the agent's worktree")
SHARED_MSGID = N_("Not stopped: another session is working in {path}.")
SHARED_FINISHED_MSGID = N_(
    "Not stopped: a finished background agent is still listed in {path}. Remove it in the CLI's "
    "agent view, or archive the session and leave the agent running."
)
NOT_STOPPED_MSGID = N_("Claude Code did not stop the background agent")
NOT_STOPPED_WHY_MSGID = N_("Claude Code did not stop the background agent: {error}")
UNSURE_STOPPED_MSGID = N_("Collins could not tell whether the background agent stopped")
UNSURE_STOPPED_WHY_MSGID = N_("Collins could not tell whether the background agent stopped: {error}")
SETTLING_MSGID = N_("This background agent's stop has not settled yet; try again in a moment")
ENTERING_MSGID = N_(
    "Not stopped: a session of this repository is still entering its worktree; try again in a moment"
)
# How long the worktree of an agent that may still be stopping stays held
# (`BackgroundAgents._late_holds`): a stop that has not happened by then is not
# coming, as far as can be told.
HOLD_UNSURE_S = 120.0
# Why nothing is started in a worktree meanwhile (`BackgroundAgents.held`).
HELD_MSGID = N_("A background agent in this worktree is being stopped")
# And no `claude -w` in its repository, which may pick that very worktree
# (`BackgroundAgents.held_repository`).
HELD_REPOSITORY_MSGID = N_("A background agent of this repository is being stopped; try again in a moment")


@dataclass
class _AgentFound:
    """What a fresh reading says of one row's agent (`_read_agent`)."""

    agent: providers.BackgroundAgent | None = None
    worktree: str = ""  # the worktree it works in, there on the disk
    dirty: bool = False
    problem: str = ""  # why it cannot be stopped, as a msgid; "" when it can
    # Everyone else on the list who may work in that worktree: the background
    # agents, and the terminals' sessions with the pids above each.
    others: list[providers.BackgroundAgent] = field(default_factory=list)
    terminals: list[tuple[providers.ForegroundAgent, set[int]]] = field(default_factory=list)


class _Look(NamedTuple):
    """Who else works in an agent's worktree (`_judge`)."""

    shared: bool = False  # somebody does
    finished: bool = False  # and only a finished agent, which the CLI still lists
    unsure: str = ""  # why it cannot be told, as a msgid
    entering: bool = False  # a `claude -w` of its repository may yet be handed it


class _LateHold(NamedTuple):
    """The hold on the worktree of an agent whose stop ended unknown."""

    job_id: str
    own: frozenset[str]  # the ids of the row it was stopped from
    timer: int  # lets go of it whatever the list says


def _works_in(worktree: str, cwd: str) -> bool:
    """Whether *cwd* is in *worktree*, each by the name it was given and by
    the one it resolves to."""
    return path_within(worktree, cwd) or path_within(os.path.realpath(worktree), os.path.realpath(cwd))


def _repository_of(cwd: str) -> str:
    """The main checkout of the repository *cwd* is in, whichever worktree of
    it that is, resolved; "" outside one. Read off the files git keeps (a few
    stats, no process), so the main loop may ask."""
    real = os.path.realpath(cwd)
    root = worktree_project_root(cwd) or worktree_project_root(real)
    if root is None:
        found, git = gitfiles.repo_root(real), gitfiles.git_dir(real)
        if found is None:
            return ""
        common = os.path.realpath(gitfiles.common_dir(git)) if git is not None else ""
        root = os.path.dirname(common) if os.path.basename(common) == ".git" else found
    return os.path.realpath(root)


def _last_line(result) -> str:
    """The last thing a finished command said, its stderr before its stdout."""
    for text in (result.stderr, result.stdout):
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        if lines:
            return "".join(ch for ch in lines[-1] if ch.isprintable())[:300]
    return ""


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

    # It advances the handoff's state: PRIORITY_DEFAULT, never default-idle
    # (CI's Xvfb starves those).
    GLib.idle_add(landed, priority=GLib.PRIORITY_DEFAULT)


def _thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, daemon=True).start()


def _watch_dirs() -> list[Path]:
    return [d for p in providers.available_providers() if (d := p.background_watch_dir()) is not None]


class BackgroundAgents:
    """See the module docstring.

    *store* and *state* are the service's; *records()* lists the live agent
    sessions' `hosting.SessionRecord`s; *activity* is the tracker the busy
    feed goes to (None: no feed); *running()* the session ids an agent pty
    on the service runs; *shares(session, path)* whether another session's
    agent pty works in *path* (None: nobody can tell), *owns_pids(pids)*
    whether one of these processes is an agent pty's, and *entering()* where
    each agent pty was started whose CLI was asked for a worktree and is not
    in it yet. The poller, the timers, the threads and the
    landings are GLib's unless a test hands in its own."""

    def __init__(
        self,
        *,
        store,
        state,
        records: Callable[[], list],
        activity=None,
        running: Callable[[], set[str]] = lambda: set(),
        shares: Callable[[str, str], bool | None] = lambda session_id, path: False,
        owns_pids: Callable[[set[int]], bool] = lambda pids: False,
        entering: Callable[[], list[str]] = lambda: [],
        get_setting: Callable[[str], Any] = lambda key: None,
        fetch_ids: Callable[[], set[str]] = bgstatus.fetch_background_ids,
        fetch_busy: Callable[[], set[str]] = bgstatus.fetch_background_busy_ids,
        watch_dirs: Callable[[], list[Path]] = _watch_dirs,
        get_provider: Callable[[str], Any] = providers.get_provider,
        timeout_add: Callable[..., int] | None = None,
        source_remove: Callable[[int], Any] | None = None,
        land: Callable[..., None] | None = None,
        spawn: Callable[[Callable[[], None]], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        poller=None,
    ) -> None:
        self.store = store
        self.state = state
        self._records = records
        self.activity = activity
        self._running = running
        self._shares = shares
        self._owns_pids = owns_pids
        self._entering = entering
        self._get_setting = get_setting
        self._fetch_busy = fetch_busy
        self._watch_dirs = watch_dirs
        self._get_provider = get_provider
        self._timeout_add = timeout_add or _glib_timeout_add
        self._source_remove = source_remove or _glib_source_remove
        self._land = land or _glib_land
        self._spawn = spawn or _thread
        self._sleep = sleep
        self.poller = poller or bgstatus.BackgroundStatusPoller(
            fetch=fetch_ids, on_change=self._on_ids_changed
        )
        if poller is not None:
            poller.set_on_change(self._on_ids_changed)
        # A /bg fed and not yet listed: session id -> the safety timer.
        self.pending: dict[str, int] = {}
        # A confirmed handoff's exit nudge not yet fed: session id -> timer.
        self._nudges: dict[str, int] = {}
        # The subset whose detach isn't confirmed yet: their rows stay
        # disabled (`backgrounding`), and the gate is shut app-wide.
        self.detaching: set[str] = set()
        # The worktrees an agent is being stopped in, each with how many stops
        # hold it: nothing is started there (`held`). The main loop's.
        self._held: dict[str, int] = {}
        # Those held on after a stop nobody knows the end of, by the path.
        self._late_holds: dict[str, _LateHold] = {}
        self._busy_poll: int | None = None
        self._busy_fetching = False
        self._stopped = False
        self._refreshed_handler = None

    # -- life -------------------------------------------------------------------------

    def start(self) -> None:
        """Watch, take the first reading, follow the setting, and give every
        /bg a previous service never saw through one more go."""
        self.poller.start(self._watch_dirs())
        self.settings_changed()
        self._refreshed_handler = self.store.connect("refreshed", self._on_refreshed)
        self.replay()
        self.sync_rows()
        self.refresh_affordances()
        # The sessions adopted from the last service came before this was
        # there to hear of them.
        self.sync_busy_poll()

    def stop(self) -> None:
        """Leave no timer, no listener and no landing behind: the safety
        timers, a pending exit nudge, the busy poll, the store's handler; and
        no worktree held."""
        self._stopped = True
        self._held.clear()
        for path in list(self._late_holds):
            self._release_late(path)
        self.poller.stop()
        for source in self.pending.values():
            self._source_remove(source)
        self.pending.clear()
        for source in self._nudges.values():
            self._source_remove(source)
        self._nudges.clear()
        if self._busy_poll is not None:
            self._source_remove(self._busy_poll)
            self._busy_poll = None
        if self._refreshed_handler is not None:
            try:
                self.store.disconnect(self._refreshed_handler)
            except TypeError:
                pass
            self._refreshed_handler = None

    def settings_changed(self) -> None:
        """The `background_status_poll` setting, read on the service: the
        timed-poll fallback follows it."""
        self.poller.set_polling(bool(self._get_setting("background_status_poll")))

    # -- what is background -------------------------------------------------------------

    @property
    def background_ids(self) -> set[str]:
        return self.poller.background_ids

    def chain(self, session_id: str) -> set[str]:
        """Every id a row's conversation has run under (its forward chain)."""
        return set(self.state.forward_chain(session_id))

    def listed(self, session_id: str) -> bool:
        return bool(self.chain(session_id) & self.background_ids)

    def is_detached(self, session_id: str) -> bool:
        """Whether the conversation runs as a background agent, under any of
        its ids — a pending /bg counting until the watch says otherwise."""
        chain = self.chain(session_id)
        return bool(chain & self.background_ids or chain & set(self.pending))

    def detaching_now(self, session_id: str) -> bool:
        return bool(self.chain(session_id) & self.detaching)

    def row_background(self, row_id: str) -> str:
        chain = self.chain(row_id)
        if chain & self.background_ids:
            return RUNNING
        if chain & set(self.pending):
            return PENDING
        return ""

    def sync_rows(self, session_ids=None) -> None:
        """Put the rows' `background` in line: every row, or the rows that
        stand for *session_ids*."""
        if session_ids is None:
            rows = list(self.store.row_ids())
        else:
            rows = []
            for session_id in session_ids:
                rows.extend(self.store.rows_representing(session_id))
        for row_id in dict.fromkeys(rows):
            self.store.set_background(row_id, self.row_background(row_id))

    def session_is_running(self, session_id: str) -> bool:
        """A live agent pty runs the conversation, or a background agent
        does: what the archive sweep skips."""
        chain = self.chain(session_id) | {session_id}
        try:
            running = set(self._running())
        except Exception:
            log.exception("bg: the running sessions could not be read")
            running = set()
        return bool(chain & running) or self.is_detached(session_id)

    def worktree_shared(self, session_id: str, path: str) -> bool:
        """Whether the session runs on as a background agent, or a background
        agent is working in *path* or under it (the archive's worktree ask:
        the half only the service can answer)."""
        if self.is_detached(session_id):
            return True
        for sid in set(self.background_ids):
            session = self.store.get_session(sid)
            if session is not None and session.cwd and path_within(path, session.cwd):
                return True
        return False

    # -- the gate -------------------------------------------------------------------------

    def blocker(self, session) -> str:
        """Why *session* (a live `service.session.Session`) can't be handed
        to the background right now, or ""."""
        session_id = session.session_id
        return bgblock.background_blocker(
            is_session=True,
            supports_detach=session.provider.background_exit() is not None,
            is_fork=bool(session.fork),
            is_sandboxed=bool(session.sandboxed),
            session_id=session_id,
            has_row=bool(session_id and self.store.rows_representing(session_id)),
            # Another session's handoff waiting for its agent, or this one's
            # own still pending: a second watch would race the first.
            detach_in_flight=bool(self.detaching)
            or bool(session_id and self.chain(session_id) & set(self.pending)),
        )

    def refresh_affordances(self) -> None:
        """Every row's `can_background`, at once: the gate is app-wide."""
        allowed: set[str] = set()
        for record in list(self._records()):
            if getattr(record, "exited", False):
                continue
            session = record.session
            try:
                if not self.blocker(session):
                    allowed.update(self.store.rows_representing(session.session_id))
            except Exception:
                log.exception("bg: the gate of %s could not be read", getattr(record, "handle", "?"))
        for row_id in self.store.row_ids():
            self.store.set_can_background(row_id, row_id in allowed)

    def sessions_changed(self) -> None:
        """A live session spawned, resolved or ended: the gate and the busy
        feed follow."""
        self.refresh_affordances()
        self.sync_busy_poll()

    def session_ended(self, session_id: str | None) -> None:
        """An agent pty exited. The cached agent list may predate this
        conversation's background job finishing, and nothing else in the
        close path re-polls: refresh, but only when the cache says detached
        (an ordinary exit has no reason to shell out to the CLI)."""
        if session_id and self.chain(session_id) & self.background_ids:
            self.poller.refresh()
        self.sessions_changed()

    # -- the handoff ----------------------------------------------------------------------

    def handoff(self, record) -> str:
        """A session's ``close {mode: background}``: watch for its agent and
        treat it as backgrounded right away (drawn running, the rows
        disabled) until the agent list confirms it. Returns "" when the
        handoff started, else why not (`blocker`'s reasons: one handoff of
        a session at a time, never a sandboxed one or a fork)."""
        session = record.session
        session_id = session.session_id
        reason = self.blocker(session)
        if reason:
            log.info("bg: no handoff of %s (%s)", session_id or record.handle, reason)
            return reason
        # Marked first, so a watch that lands at once finds it to confirm.
        self.mark_backgrounding(session_id)
        self.watch_fork(record)
        return ""

    def watch_fork(self, record) -> None:
        """Confirm the session is running detached, and record its successor
        id if the CLI forked one. Current Claude CLIs have been observed
        (2026-07) forking on /bg: the background agent runs under a *new*
        session id whose transcript is a copy of the conversation. The
        session's own id appearing in the agent list is an in-place detach;
        a fresh id with a matching conversation is a fork, recorded old ->
        new so the stale row hides, the user's metadata carries over, and
        opening the old session redirects to the live one."""
        session = record.session
        old_id = session.session_id
        provider = session.provider
        cwd = session.current_agent_cwd()
        old_session = self.store.get_session(old_id)
        old_uuid = first_message_uuid(old_session.jsonl_path) if old_session is not None else None
        # On disk, so a restart mid-handoff can finish the pairing (replay).
        self.state.set_pending_detach(old_id, provider=provider.id, cwd=cwd or "", uuid=old_uuid or "")
        # Finished jobs included, to mirror the matcher's candidate pool. Read
        # here, before the /bg is typed, as the window read it: an agent the
        # /bg itself makes must not be in it. This read (the transcript's
        # first uuid above and `claude agents --json`, up to its 2 s timeout)
        # runs on the service's main loop inside `_req_close`, stalling every
        # client's request and every pty's output for its duration: the
        # price of a `known` set that predates the /bg. Once the service
        # types the /bg itself from a landing, the read can move to the
        # thread ahead of it.
        try:
            known = {a.session_id for a in provider.background_agents(include_finished=True)}
        except Exception:
            log.exception("bg-watch: the agent list could not be read")
            known = set()

        def work() -> None:
            for attempt in range(WATCH_ATTEMPTS):
                try:
                    found = bgstatus.match_background_fork(provider, old_id, cwd, old_uuid, known)
                except Exception:
                    log.exception("bg-watch: matching %s failed", old_id)
                    found = None
                log.debug("bg-watch: attempt %s for %s: %r", attempt, old_id, found)
                if found is not None:
                    self._land(self._on_backgrounded, record, old_id, found)
                    return
                self._sleep(WATCH_INTERVAL_S)
            log.info("bg-watch: %s never appeared in the agent list; giving up", old_id)
            self._land(self.clear_backgrounding, old_id, "confirmation watch gave up")

        self._spawn(work)

    def _on_backgrounded(self, record, old_id: str, new_id: str) -> None:
        """The session is confirmed running detached (new_id is its fork's
        id, or "" when it detached in place)."""
        if self._stopped:
            return
        log.info("bg-watch: %s confirmed detached (fork id: %s)", old_id, new_id or "none")
        if new_id:
            self.store.record_forward(old_id, new_id)
        self.state.clear_pending_detach(old_id)  # paired; nothing left to replay
        self.confirm_backgrounding(old_id)
        # The agent list shows the detached session already: refresh now, so
        # the line lands even if the watch directory's monitor misses it.
        self.poller.refresh()
        self._nudges[old_id] = self._timeout_add(NUDGE_DELAY_MS, self._nudge, record, old_id)

    def _nudge(self, record, old_id: str = "") -> bool:
        """The CLI was asked to leave by /bg yet may still own the terminal,
        parked on its agent-list screen: feed the exit keystroke (a no-op
        once the CLI has exited). Kept in `_nudges` until it fires so
        `stop()` can cancel it."""
        self._nudges.pop(old_id, None)
        if not getattr(record, "exited", False):
            try:
                record.session.nudge_exit()
            except Exception:
                log.exception("bg: nudging %s failed", getattr(record, "handle", "?"))
        return False

    def _set_rows_backgrounding(self, session_id: str, flag: bool) -> None:
        for row_id in self.store.rows_representing(session_id):
            self.store.set_backgrounding(row_id, flag)

    def mark_backgrounding(self, session_id: str) -> None:
        """A /bg was just fed: treat the session as backgrounded right away
        — drawn running, its rows disabled — until the agent list reports
        it, the watch gives up, or the safety timer fires."""
        if session_id in self.pending:
            return
        log.info("bg-pending: %s marked (detach fed, awaiting confirmation)", session_id)
        self.detaching.add(session_id)
        self.pending[session_id] = self._timeout_add(
            PENDING_TIMEOUT_S * 1000, self._expired, session_id
        )
        self._set_rows_backgrounding(session_id, True)
        self.refresh_affordances()  # the gate closes app-wide
        self.sync_rows([session_id])

    def confirm_backgrounding(self, session_id: str) -> None:
        """The detach is confirmed: the rows are enabled again (opening one
        attaches to the live agent); the assumed-detached state, and so the
        running look, stays until the agent list catches up."""
        if session_id not in self.detaching:
            return
        log.info("bg-pending: %s row re-enabled (detach confirmed)", session_id)
        self.detaching.discard(session_id)
        self._set_rows_backgrounding(session_id, False)
        self.refresh_affordances()

    def clear_backgrounding(self, session_id: str, reason: str = "") -> None:
        source = self.pending.pop(session_id, None)
        if source is None:
            return
        log.info("bg-pending: %s cleared (%s)", session_id, reason or "unspecified")
        self._source_remove(source)
        self.state.clear_pending_detach(session_id)
        self.detaching.discard(session_id)
        self._set_rows_backgrounding(session_id, False)
        self.sync_rows([session_id])  # the line follows the agent list again
        self.refresh_affordances()

    def _expired(self, session_id: str) -> bool:
        # Confirmation never arrived (the agent exited right after
        # detaching): stop pretending. The persisted record stays: the agent
        # may still be starting, and the next start gets one more chance.
        log.info("bg-pending: %s expired (safety timeout, never confirmed)", session_id)
        self.pending.pop(session_id, None)
        self.detaching.discard(session_id)
        self._set_rows_backgrounding(session_id, False)
        self.sync_rows([session_id])
        self.refresh_affordances()
        return False

    def _on_ids_changed(self, changed: set[str]) -> None:
        """The agent list's membership moved. A pending /bg is confirmed by
        its conversation turning up (a fork by its fork's id), and the
        lines of every row standing for a changed id follow."""
        live = changed & self.background_ids
        for session_id in list(self.pending):
            if self.chain(session_id) & live:
                self.clear_backgrounding(session_id, "detach confirmed by the agent list")
        self.sync_rows(changed)

    def _on_refreshed(self, _store, _order_changed: bool) -> None:
        """Rows appeared or went: a new row starts with no line, and a
        pending /bg that forked is handed to the fork's row once the store
        has discovered it."""
        for session_id in list(self.pending):
            target = self.state.resolve_forward(session_id)
            if target != session_id and self.store.get_session(target) is not None:
                self.clear_backgrounding(session_id, "fork discovered; row handed off")
        self.sync_rows()
        self.refresh_affordances()

    # -- across restarts -------------------------------------------------------------------

    def replay(self) -> None:
        """Finish the /bg handoffs still in flight when the last service
        stopped. The evidence the pairing needs is persisted with each
        pending detach; a record that matches nothing is dropped (its agent
        is gone). An agent another row already forwards to is spoken for,
        and the pairing is strict (`match_background_fork`'s unique_cwd)."""
        pending = self.state.get_pending_detaches()
        if not pending:
            return
        log.info("bg-replay: %s pending detach(es) to re-check", len(pending))
        claimed = set(self.state.session_forwards.values())
        get_provider = self._get_provider

        def work() -> None:
            for old_id, info in pending.items():
                try:
                    provider = get_provider(info.get("provider") or "claude")
                    found = bgstatus.match_background_fork(
                        provider,
                        old_id,
                        info.get("cwd") or "",
                        info.get("uuid") or "",
                        claimed,
                        unique_cwd=True,
                    )
                except Exception:
                    log.exception("bg-replay: matching %s failed", old_id)
                    found = None
                self._land(self._on_replayed, old_id, found)

        self._spawn(work)

    def _on_replayed(self, old_id: str, found: str | None) -> None:
        if self._stopped:
            return
        if found is None:
            log.info("bg-replay: %s matches no running agent; dropping the record", old_id)
        else:
            log.info("bg-replay: %s paired with %s", old_id, found or "itself (in place)")
            if found:
                self.store.record_forward(old_id, found)
            self.sync_rows([old_id])
        self.state.clear_pending_detach(old_id)

    # -- the repair ------------------------------------------------------------------------

    def repair_inputs(self, session_id: str) -> dict | None:
        """What a repair of the row *session_id* matches with, read on the
        main loop: the end of its forward chain (a row forwarded once may
        have been backgrounded again from the fork), its directory, the
        first-message uuid its transcript carries, and the agents other rows
        already forward to (spoken for). None for a session the store does
        not know."""
        session = self.store.get_session(session_id)
        if session is None:
            return None
        old_id = self.state.resolve_forward(session_id)
        old_session = self.store.get_session(old_id) or session
        return {
            "session": session_id,
            "old": old_id,
            "provider": session.provider,
            "cwd": old_session.cwd or session.cwd or "",
            "uuid": first_message_uuid(old_session.jsonl_path) or "",
            "claimed": sorted(set(self.state.session_forwards.values())),
        }

    def repair_match(self, inputs: dict) -> str | None:
        """The repair's match, off the main loop: the agent's id, "" when
        the session is itself the listed agent, None when nothing matches
        (or more than one candidate does)."""
        provider = self._get_provider(inputs.get("provider") or "claude")
        return bgstatus.match_background_fork(
            provider,
            inputs["old"],
            inputs.get("cwd") or "",
            inputs.get("uuid") or "",
            set(inputs.get("claimed") or ()),
            unique_cwd=True,
        )

    def repair_landed(self, inputs: dict, found: str | None) -> None:
        """The match, back on the main loop: a fork is recorded; either way
        the agent list is the fresher truth now."""
        if found is None or self._stopped:
            return
        old_id = inputs["old"]
        if found:
            log.info("repair: %s linked to background agent %s", old_id, found)
            self.store.record_forward(old_id, found)
        else:
            log.info("repair: %s is itself the listed background agent", old_id)
        self.sync_rows([inputs["session"]])
        self.poller.refresh()

    # -- the stop --------------------------------------------------------------------------

    def own_ids(self, session_id: str) -> set[str]:
        """The ids the row *session_id* alone stands for (`AppState.own_chain`):
        a later id with a row of its own is not stopped from this one."""
        return set(
            self.state.own_chain(session_id, lambda sid: self.store.get_session(sid) is not None)
        )

    def runs_as_agent(self, session_id: str) -> bool:
        """Whether the row's own conversation is an agent the CLI lists, or is
        on its way there: its transcript has a writer."""
        own = self.own_ids(session_id)
        return bool(own & self.background_ids or own & set(self.pending))

    def stop_inputs(self, session_id: str) -> dict | None:
        """What the check and the stop go by, read on the main loop: the ids
        the row stands for and whether one of them is a /bg not yet listed.
        The agent itself is always read afresh. None for a session the store
        does not know."""
        session = self.store.get_session(session_id)
        if session is None:
            return None
        own = self.own_ids(session_id)
        return {
            "session": session_id,
            "provider": session.provider,
            "own": sorted(own),
            "pending": bool(own & set(self.pending)),
        }

    def _read_agent(self, inputs: dict) -> _AgentFound:
        """The row's agent off a fresh list, its worktree and what is in it.
        On a job's thread."""
        provider = self._get_provider(inputs.get("provider") or "claude")
        own = set(inputs["own"])
        listed = provider.read_agents()
        if listed is None:
            return _AgentFound(problem=LIST_UNREAD_MSGID)
        if self._late_holds:
            up = [a for a in listed.background if not a.finished]
            self._land(self._late_read, {a.session_id for a in up}, {a.job_id for a in up})
        mine = [a for a in listed.background if a.session_id in own and not a.finished]
        if not mine:
            return _AgentFound(problem=STILL_PENDING_MSGID if inputs.get("pending") else "")
        found = _AgentFound(agent=mine[0])
        if len(mine) > 1:
            found.problem = SEVERAL_AGENTS_MSGID
        elif provider.stop_background_argv(mine[0].job_id) is None:
            found.problem = NO_STOP_MSGID
        elif not mine[0].cwd:
            found.problem = NO_CWD_MSGID
        path = worktree_dir(os.path.normpath(mine[0].cwd)) if os.path.isabs(mine[0].cwd) else None
        if not path:
            return found
        try:
            os.lstat(path)
        except FileNotFoundError:
            return found  # gone already: nothing of it to lose
        except OSError:
            pass
        found.worktree = path
        # A directory whose own `.git` is gone would be answered for by the
        # repository around it.
        status = (
            gitfiles.status_porcelain(path, WORKTREE_STATUS_S)
            if os.path.lexists(os.path.join(path, ".git"))
            else None
        )
        found.dirty = status is None or bool(status.strip())
        if status is None:
            found.problem = found.problem or WORKTREE_UNREAD_MSGID
        found.others = [a for a in listed.background if a.session_id not in own]
        found.terminals = [
            (a, proctree.ancestor_pids(a.pid) if a.pid else set())
            for a in listed.foreground
            if a.session_id not in own
        ]
        return found

    def held(self, cwd: str) -> bool:
        """Whether *cwd* is in a worktree whose agent is being stopped, which
        the CLI may delete with it. On the main loop."""
        return any(_works_in(path, cwd) for path in self._holds())

    def held_transcript(self, path: Path) -> bool:
        """Whether a resume of the transcript at *path* goes back into a
        worktree whose agent is being stopped. By its end, and where that says
        nothing by its name: the CLI files a session under the worktree it has
        entered. On the main loop, so never by the whole file."""
        where = worktree_at_end(path)
        if where is None:
            return any(filed_under(path, tree) for tree in self._holds())
        return bool(where) and self.held(where)

    def held_repository(self, cwd: str) -> bool:
        """Whether an agent is being stopped in a worktree of the repository
        *cwd* is in: a `claude -w` there may take an unchanged worktree for
        its session, and that one is about to go. On the main loop."""
        roots = {os.path.realpath(root) for root in map(worktree_project_root, self._holds()) if root}
        return bool(roots) and _repository_of(cwd) in roots

    @property
    def holding(self) -> bool:
        """Whether any agent is being stopped in a worktree, or may be yet."""
        return bool(self._held or self._late_holds)

    def _holds(self) -> set[str]:
        return {*self._held, *self._late_holds}

    def _release(self, path: str) -> None:
        """The stop that held *path* is over, or the service (`stop`)."""
        left = self._held.pop(path, 0) - 1
        if left > 0:
            self._held[path] = left

    def _hold_late(self, path: str, job_id: str, own: set[str]) -> None:
        """The stop of *job_id* is over and its end is not known: the CLI's
        daemon may still take the worktree at *path* away. Held on until a
        job's own reading of the list has the agent as over (`_late_read`),
        and for `HOLD_UNSURE_S` at most. An agent in no worktree has nothing
        to hold. On the main loop."""
        if self._stopped or not path:
            return
        self._release_late(path)
        timer = self._timeout_add(int(HOLD_UNSURE_S * 1000), self._late_over, path)
        self._late_holds[path] = _LateHold(job_id, frozenset(own), timer)

    def _late_over(self, path: str) -> bool:
        late = self._late_holds.pop(path, None)
        if late is not None:
            log.info("agent.stop: job %s was not seen to end; %s is let go", late.job_id, path)
        return False  # one-shot

    def _release_late(self, path: str) -> None:
        late = self._late_holds.pop(path, None)
        if late is not None:
            self._source_remove(late.timer)

    def _late_read(self, sessions: set[str], job_ids: set[str]) -> None:
        """A job's reading of the agent list landed (`_read_agent`): the
        running agents' *sessions* and their *job_ids*. An agent that is on
        neither is over, and its worktree let go. The poller's readings don't
        come here: they have no job ids, and the agent may be up under
        another session id."""
        for path, late in list(self._late_holds.items()):
            if not late.own & sessions and late.job_id not in job_ids:
                self._release_late(path)

    def _settling(self, own: set[str]) -> bool:
        """Whether an agent of one of these ids was asked to stop a moment ago
        and may still do so. From a job's thread too."""
        return any(late.own & own for late in list(self._late_holds.values()))

    def _judge(self, session_id: str, found: _AgentFound) -> _Look:
        """Whether another session works in the agent's worktree, or may be on
        its way into it. On the main loop, and asked again right before a
        stop."""
        path = found.worktree
        if not path:
            return _Look()
        there = [a for a in found.others if a.cwd and _works_in(path, a.cwd)]
        if any(not a.finished for a in there):
            return _Look(shared=True)
        # One of a terminal of ours is the pty table's to place, below.
        elsewhere = [a for a, pids in found.terminals if not (pids and self._owns_pids(pids))]
        if any(a.cwd and _works_in(path, a.cwd) for a in elsewhere):
            return _Look(shared=True)
        own = self.own_ids(session_id)
        for sid, record in self.state.get_pending_detaches().items():
            cwd = record.get("cwd") if sid in self.pending and sid not in own else ""
            if cwd and _works_in(path, cwd):
                return _Look(shared=True)
        shares = self._shares(session_id, path)
        if shares:
            return _Look(shared=True)
        if there:
            # A finished job counts too: the CLI lists it because it can be
            # opened again, in that directory.
            return _Look(shared=True, finished=True)
        nowhere = [a for a in found.others if not a.cwd and not a.finished]
        nowhere += [a for a in elsewhere if not a.cwd]
        if shares is None or nowhere:
            return _Look(unsure=OTHERS_UNKNOWN_MSGID)
        # The CLI may hand an unchanged worktree to a `-w` that was typed
        # before there was a hold: it is in none so far, so no look above sees
        # it.
        root = worktree_project_root(path)
        root = os.path.realpath(root) if root else ""
        return _Look(entering=bool(root) and any(_repository_of(cwd) == root for cwd in self._entering()))

    def _judged(self, session_id: str, found: _AgentFound, hold: bool = False) -> _Look:
        """`_judge` from a job's thread. One that fails, or does not land in
        time, cannot tell. With *hold*, a look that finds nothing in the way
        holds the worktree before the main loop does anything else, so that no
        session starts there after it: the caller releases it. One this thread
        has given up on holds nothing."""
        verdict: list[_Look] = []
        landed = threading.Event()
        turn = threading.Lock()
        late = False

        def land() -> None:
            look = _Look(unsure=OTHERS_UNKNOWN_MSGID)
            try:
                if not self._stopped:
                    look = self._judge(session_id, found)
            except Exception:
                log.exception("agent.stop: who else works in %s could not be judged", found.worktree)
            with turn:
                if not late:
                    if hold and found.worktree and not (look.shared or look.unsure or look.entering):
                        self._held[found.worktree] = self._held.get(found.worktree, 0) + 1
                    verdict.append(look)
            landed.set()

        self._land(land)
        landed.wait(JUDGE_WAIT_S)
        with turn:
            late = True
        return verdict[0] if verdict else _Look(unsure=OTHERS_UNKNOWN_MSGID)

    def agent_check(self, job, args: dict) -> dict:
        """The ``agent.check`` job, on its thread: what a person is told
        before the row's agent is stopped. ``job`` null beside a true
        ``can_stop`` is a conversation no agent runs any more; with a false
        one there is, or may be, an agent that cannot be stopped, and
        ``error`` says why."""
        inputs = args.get("inputs")
        if not isinstance(inputs, dict):
            raise jobs.JobRefused("No such session")
        found = self._read_agent(inputs)
        look = self._judged(inputs["session"], found) if found.worktree else _Look()
        problem = found.problem or look.unsure
        agent = found.agent
        result = {
            "job": (agent.job_id or None) if agent is not None else None,
            "cwd": agent.cwd if agent is not None else "",
            "worktree": found.worktree or None,
            "dirty": found.dirty,
            "shared": look.shared,
            "finished": look.finished,
            "can_stop": not problem,
        }
        if problem:
            result["error"] = problem
        return result

    def agent_stop(self, job, args: dict) -> dict:
        """The ``agent.stop`` job, on its thread: the CLI's stop for the
        row's agent, once a person has said so at a window. Everything is read
        and judged anew, and what cannot be told is not stopped. From that
        look until this is over the worktree is held, and on from there when
        its end is not known (`_hold_late`). ``done`` means the list
        says the agent is over; ``worktree_removed`` that the CLI took its
        worktree with it."""
        inputs = args.get("inputs")
        if not isinstance(inputs, dict):
            raise jobs.JobRefused("No such session")
        found = self._read_agent(inputs)
        if found.problem:
            raise jobs.JobFailed(found.problem)
        agent = found.agent
        if agent is None:
            self._land(self._agent_over, inputs["session"])
            return {"worktree_removed": False}
        if self._settling(set(inputs["own"])):
            raise jobs.JobRefused(SETTLING_MSGID, {"unsure": True})
        provider = self._get_provider(inputs.get("provider") or "claude")
        argv = provider.stop_background_argv(agent.job_id)
        if argv is None:
            raise jobs.JobFailed(NO_STOP_MSGID)
        job.check()
        look = self._judged(inputs["session"], found, hold=True)
        if look.finished:
            raise jobs.JobRefused(SHARED_FINISHED_MSGID, {"path": found.worktree, "finished": True})
        if look.shared:
            raise jobs.JobRefused(SHARED_MSGID, {"path": found.worktree})
        if look.unsure:
            raise jobs.JobFailed(look.unsure)
        if look.entering:
            raise jobs.JobRefused(ENTERING_MSGID, {"entering": True})
        try:
            return self._stop_held(inputs, found, provider, argv)
        finally:
            self._land(self._release, found.worktree)

    def _stop_held(self, inputs: dict, found: _AgentFound, provider, argv: list[str]) -> dict:
        """`agent_stop` once nothing stands in the way."""
        agent = found.agent
        log.info("agent.stop: %s, job %s", inputs["session"], agent.job_id)
        late = False
        try:
            said = _last_line(providers.run_cli(argv, timeout=STOP_TIMEOUT_S))
        except subprocess.TimeoutExpired:
            # The command was ended, and not what it had asked of the CLI's
            # daemon: that may be done, or come yet.
            said, late = "", True
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("agent.stop: %s: %s", agent.job_id, error)
            raise jobs.JobFailed(NOT_STOPPED_MSGID) from error
        over = self._is_over(provider, agent, set(inputs["own"]))
        if late and not over:
            over = None
        if over is None:
            # Lands ahead of the release of this stop's own hold.
            self._land(self._hold_late, found.worktree, agent.job_id, set(inputs["own"]))
        if not over:
            log.warning("agent.stop: job %s %s: %s", agent.job_id,
                        "is not known to be over" if over is None else "is still up", said)
            plain, why = (
                (UNSURE_STOPPED_MSGID, UNSURE_STOPPED_WHY_MSGID)
                if over is None
                else (NOT_STOPPED_MSGID, NOT_STOPPED_WHY_MSGID)
            )
            details: dict = {"unsure": True} if over is None else {}
            raise jobs.JobFailed(why, {**details, "error": said}) if said else jobs.JobFailed(plain, details)
        self._land(self._agent_over, inputs["session"])
        return {"worktree_removed": bool(found.worktree) and not os.path.lexists(found.worktree)}

    def _is_over(self, provider, agent, own: set[str]) -> bool | None:
        """Whether the list, read up to `STOP_READS` times, no longer has the
        job or the conversation as running; None when the last reading failed."""
        over = None
        for attempt in range(STOP_READS):
            if attempt:
                self._sleep(STOP_READ_INTERVAL_S)
            listed = provider.read_agents()
            over = None if listed is None else not any(
                (a.job_id == agent.job_id or a.session_id in own) and not a.finished
                for a in listed.background
            )
            if over:
                break
        return over

    def _agent_over(self, session_id: str) -> None:
        """The row's agent is known to be over: say so now, ahead of the next
        reading, so that what the window does next finds it so."""
        if self._stopped:
            return
        own = self.own_ids(session_id)
        for sid in own & set(self.pending):
            self.clear_backgrounding(sid, "its agent is over")
        self.poller.forget(own)
        self.sync_rows([session_id])
        self.poller.refresh()

    # -- the busy feed ---------------------------------------------------------------------

    def sync_busy_poll(self) -> None:
        """Poll the agent list for working agents while a live session is
        attached to one, and only then."""
        attached = any(
            getattr(r.session, "attached_background", False)
            for r in list(self._records())
            if not getattr(r, "exited", False)
        )
        if attached and self._busy_poll is None and not self._stopped:
            self._busy_poll = self._timeout_add(BACKGROUND_POLL_MS, self._poll_busy)
            self._poll_busy()  # the first answer shouldn't wait a beat
        elif not attached and self._busy_poll is not None:
            self._source_remove(self._busy_poll)
            self._busy_poll = None

    def _poll_busy(self) -> bool:
        if self._busy_fetching:
            return True
        self._busy_fetching = True

        def work() -> None:
            try:
                busy = self._fetch_busy()
            except Exception:  # noqa: BLE001 - a failed read is "no answer", not a crash
                busy = None
            self._land(self._busy_landed, busy)

        self._spawn(work)
        return True

    def _busy_landed(self, busy_ids: set[str] | None) -> None:
        self._busy_fetching = False
        if self._stopped or self.activity is None:
            return
        self.activity.background_busy(busy_ids)
