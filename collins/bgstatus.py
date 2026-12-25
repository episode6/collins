"""Tracks which agent sessions are running detached (backgrounded), so the
sidebar can draw them as running rows.

There is no supported push mechanism for background-agent state — no hook
event fires when a session is backgrounded or when a background agent exits —
so the only data source is polling the agent CLI
(`provider.background_agents()`). To stay fresh without a hot poll loop,
refreshes are triggered by a file monitor on each provider's background watch
dir (e.g. Claude's `~/.claude/jobs/` — undocumented, so used strictly as a
wake-up signal, never parsed) plus explicit app events (startup, the /bg close
flow). A ~20s timed poll exists as a fallback behind the
`background_status_poll` setting, default off, so that if the watch dir stops
working under a future CLI, flipping the setting restores a working state
without a code change.

The same agent list also says which of those agents is *working* right now
(`fetch_background_busy_ids`), which the service polls on its own, much
shorter beat while a session is attached to a background agent — the watch
dir stays silent for the whole length of a turn, so nothing here would wake
for it.

All of it runs on the service (`service.bgagents`, split-service spec
§3.22, PR-1.12d): the poller, the fork watch, the replay and the repair read
the agent CLI and the transcripts of the service's machine, and their
outputs reach a client as the store's `item` fields. The /bg gate the window
reads too lives in `bgblock` (re-exported here).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

from gi.repository import Gio, GLib

from .bgblock import (  # noqa: F401 - re-exported: the gate's old home
    BLOCK_IN_FLIGHT,
    BLOCK_NOT_SESSION,
    BLOCK_SANDBOXED,
    BLOCK_UNREGISTERED,
    BLOCK_UNSUPPORTED,
    background_blocker,
)
from .providers import available_providers
from .sessions import first_message_uuid

log = logging.getLogger(__name__)

_POLL_INTERVAL_S = 20
_DEBOUNCE_MS = 1000


class ListUnreadable(Exception):
    """The agent CLI's list could not be read (`fetch_background_ids`)."""


def fetch_background_ids() -> set[str]:
    """Session ids currently running as background agents, across providers.
    Shells out to the agent CLI — never call on the main thread.

    Raises `ListUnreadable` when a list could not be read, or no CLI is there to
    ask: an unread list is not one with no agent on it, and a row that stopped
    saying "background" would be archived or trashed with nobody asked about
    the agent. The poller keeps what it last knew."""
    ids: set[str] = set()
    found = available_providers()
    if not found:
        raise ListUnreadable("no agent CLI is installed")
    for provider in found:
        agents = provider.read_background_agents(include_finished=False)
        if agents is None:
            raise ListUnreadable(f"the agent list of {provider.id} could not be read")
        ids.update(agent.session_id for agent in agents)
    return ids


def fetch_background_busy_ids() -> set[str]:
    """Session ids whose background agent says it is working right now, across
    providers. Shells out to the agent CLI — never call on the main thread.

    Finished jobs are left out (the default `background_agents()` pool): one
    can't be working, and a job the CLI still lists as resident-but-done
    reports itself idle anyway.
    """
    ids: set[str] = set()
    for provider in available_providers():
        ids.update(agent.session_id for agent in provider.background_agents() if agent.busy)
    return ids


def match_background_fork(
    provider,
    old_id: str,
    cwd: str | None,
    old_uuid: str | None,
    known: set[str],
    unique_cwd: bool = False,
) -> str | None:
    """Look for `old_id`'s detached agent in the provider's agent list.

    Returns the fork's session id, "" when the session detached in place
    (its own id is listed), or None when nothing there is it. Shells out to
    the agent CLI — never call on the main thread.

    Agents already listed before the /bg (`known`) can't be the new one. A
    candidate is the same conversation when its transcript starts with the same
    message uuid — /bg copies the conversation verbatim, uuids included — which
    disambiguates several same-project tabs backgrounded at once (e.g. the quit
    flow). Uuids are unavailable while the fork holds only a metadata stub, so
    matching falls back to the working directory; `unique_cwd` makes that
    fallback demand a single candidate in that directory, for callers with no
    `known` set to narrow things down (see bgagents.BackgroundAgents.replay).

    Finished jobs stay in the candidate pool: the pairing records which
    transcript a job forked from, which outlives the job. A fork that
    finished before this caught up (a quit mid-handoff, replayed after the
    agent ran to completion) still needs its old row forwarded to it —
    otherwise the record is dropped and the completed work surfaces as an
    unlinked new row next to a stale old one. Callers snapshotting `known`
    must include finished jobs too, or a stale finished job in the same
    directory becomes a fresh-looking candidate.
    """
    agents = provider.background_agents(include_finished=True)
    fresh = [a for a in agents if a.session_id not in known and a.session_id != old_id]
    if any(a.session_id == old_id for a in agents):
        return ""  # detached in place: no fork to record

    def transcript_uuid(agent) -> str | None:
        path = next(
            (p for p in provider.transcripts_for_cwd(agent.cwd) if p.stem == agent.session_id),
            None,
        )
        return first_message_uuid(path) if path is not None else None

    if old_uuid:
        for agent in fresh:
            if transcript_uuid(agent) == old_uuid:
                return agent.session_id
    if not cwd:
        return None
    same_cwd = [
        a
        for a in fresh
        if a.cwd
        and a.cwd == cwd
        # A candidate whose transcript names a different conversation is not
        # this one, however well its directory matches.
        and not (old_uuid and (found := transcript_uuid(a)) and found != old_uuid)
    ]
    if unique_cwd and len(same_cwd) != 1:
        # Ambiguous (or nothing): a wrong pairing would hide a good row and
        # redirect it at someone else's agent, so decline to guess.
        return None
    return same_cwd[0].session_id if same_cwd else None


class BackgroundStatusPoller:
    """Owns `background_ids`, the last-known set of detached session ids.

    `fetch` runs off the main thread and returns the current ids; `on_change`
    runs on the main thread with the ids whose membership changed. Refreshes
    are coalesced: at most one fetch is in flight, and requests landing
    meanwhile queue exactly one follow-up.
    """

    def __init__(
        self,
        fetch: Callable[[], set[str]] = fetch_background_ids,
        on_change: Callable[[set[str]], None] = lambda changed: None,
    ) -> None:
        self.background_ids: set[str] = set()
        self._fetch = fetch
        self._on_change = on_change
        self._on_read: Callable[[set[str]], None] = lambda ids: None
        self._monitors: list[Gio.FileMonitor] = []
        self._refresh_running = False
        self._refresh_pending = False
        self._forgotten = 0  # how often `forget` was called: an older reading is stale
        self.read_once = False  # a reading has landed (an empty one counts, a failed one does not)
        self._first_read: Callable[[], None] | None = None  # told once, when it has
        self._debounce_source: int | None = None
        self._poll_source: int | None = None
        self._stopped = False

    def set_on_change(self, on_change: Callable[[set[str]], None]) -> None:
        """Replace the listener a change in the ids runs (the service's
        `BackgroundAgents` takes over a poller built for it)."""
        self._on_change = on_change

    def set_on_read(self, on_read: Callable[[set[str]], None]) -> None:
        """Have every reading that lands told, with the ids it has, whether
        they changed or not; one that failed, or is stale, is none."""
        self._on_read = on_read

    def on_first_read(self, told: Callable[[], None]) -> None:
        """Have *told* called, once, when the first reading lands: with one
        that already has, never."""
        self._first_read = told

    def start(self, watch_dirs: list[Path]) -> None:
        """Monitor the watch dirs as refresh triggers and do a first refresh.
        A dir that can't be monitored (e.g. doesn't exist yet) is skipped —
        behavior degrades to the explicit triggers and the optional poll."""
        for path in watch_dirs:
            try:
                monitor = Gio.File.new_for_path(str(path)).monitor_directory(
                    Gio.FileMonitorFlags.NONE, None
                )
            except GLib.Error as err:
                log.info("bgstatus: cannot watch %s: %s", path, err.message)
                continue
            monitor.connect("changed", self._on_fs_event, str(path))
            self._monitors.append(monitor)
            log.info("bgstatus: watching %s", path)
        self.refresh()

    def stop(self) -> None:
        self._stopped = True
        for monitor in self._monitors:
            monitor.cancel()
        self._monitors = []
        self._first_read = None
        for source in (self._debounce_source, self._poll_source):
            if source is not None:
                GLib.source_remove(source)
        self._debounce_source = None
        self._poll_source = None

    def set_polling(self, enabled: bool) -> None:
        """Start or stop the timed-poll fallback (the setting's escape hatch).
        Turning it on refreshes immediately; the file monitors keep running
        either way."""
        if enabled and self._poll_source is None:
            log.info("bgstatus: timed-poll fallback on (every %ss)", _POLL_INTERVAL_S)
            self._poll_source = GLib.timeout_add_seconds(_POLL_INTERVAL_S, self._on_poll_tick)
            self.refresh()
        elif not enabled and self._poll_source is not None:
            log.info("bgstatus: timed-poll fallback off")
            GLib.source_remove(self._poll_source)
            self._poll_source = None

    def refresh(self) -> None:
        if self._stopped:
            return
        if self._refresh_running:
            self._refresh_pending = True
            return
        self._refresh_running = True
        forgotten = self._forgotten
        threading.Thread(target=lambda: self._work(forgotten), daemon=True).start()

    def forget(self, ids: set[str]) -> None:
        """These agents are over (`agent.stop` read it off the list itself):
        drop them now, and any reading that began before, which may still have
        them."""
        self._forgotten += 1
        gone = self.background_ids & ids
        if gone:
            self.background_ids = self.background_ids - gone
            self._on_change(gone)

    def _work(self, forgotten: int) -> None:
        try:
            ids = set(self._fetch())
        except Exception as error:
            log.info("bgstatus: the agent list was not read: %s", error)
            ids = None  # keep the last-known set
        # It advances the handoff's state on the service (a pending /bg
        # confirmed by the list): PRIORITY_DEFAULT, never default-idle.
        GLib.idle_add(self._apply, ids, forgotten, priority=GLib.PRIORITY_DEFAULT)

    def _apply(self, ids: set[str] | None, forgotten: int | None = None) -> bool:
        self._refresh_running = False
        if self._stopped:
            return GLib.SOURCE_REMOVE
        if forgotten is not None and forgotten != self._forgotten:
            ids, self._refresh_pending = None, True  # read before the stop: ask again
        told = None
        if ids is not None:
            self.read_once = True
            told, self._first_read = self._first_read, None
            changed = ids ^ self.background_ids
            self.background_ids = ids
            if changed:
                log.info(
                    "bgstatus: background sessions now %s (changed: %s)",
                    sorted(ids) or "none",
                    sorted(changed),
                )
                self._on_change(changed)
            else:
                log.debug("bgstatus: refresh found no membership change")
            self._on_read(set(ids))
        if told is not None:
            told()
        if self._refresh_pending:
            self._refresh_pending = False
            self.refresh()
        return GLib.SOURCE_REMOVE

    def _on_fs_event(self, _monitor, file, _other, event, path: str) -> None:
        # The watch dir churns while agents run; debounce so a burst of
        # events becomes one refresh.
        log.debug(
            "bgstatus: fs event %s on %s", event.value_nick, file.get_path() or path
        )
        if self._debounce_source is not None:
            return
        log.info("bgstatus: %s changed -> refresh in %sms", path, _DEBOUNCE_MS)
        self._debounce_source = GLib.timeout_add(_DEBOUNCE_MS, self._debounced_refresh)

    def _debounced_refresh(self) -> bool:
        self._debounce_source = None
        self.refresh()
        return GLib.SOURCE_REMOVE

    def _on_poll_tick(self) -> bool:
        log.debug("bgstatus: timed-poll tick")
        self.refresh()
        return GLib.SOURCE_CONTINUE
