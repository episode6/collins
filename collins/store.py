# Modified from the original agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
# fork. Last modified: 2026-12-29. Full change history: git log for this file.

"""SessionStore: the single source of truth between disk and UI.

Owns discovery (off the main thread), file monitoring, grouping/ordering,
and all state mutations. The UI listens to the `refreshed` signal and to
SessionItem property notifications; items are reused across refreshes, so
property bindings survive and full list rebuilds only happen when the
row *order* actually changes.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from gi.repository import Gio, GLib, GObject

from . import chats, panelhistory, remotearchive, uploads
from .i18n import _
from .models import CHATS_GROUP, FAV_GROUP, SessionItem
from .prattach import PromptAttacher
from .providers import discoverable_providers
from .prstatus import newest_title
from .prstore import PrStore
from .sessions import (
    Session,
    discover_sessions,
    is_discoverable_transcript,
    project_name_for_cwd,
    worktree_project_root,
)
from .state import AppState, merge_project_order, move_in_order
from .titles import TitleGenerator, fallback_title, regenerate_setting
from .titles import enabled as titles_enabled

log = logging.getLogger(__name__)

_DEBOUNCE_MS = 2000


def _trash_file(path: Path) -> str | None:
    """Move one file to the system trash. Returns an error message or None."""
    try:
        Gio.File.new_for_path(str(path)).trash(None)
    except GLib.Error as err:
        return err.message
    return None


def _group_key(session: Session) -> tuple:
    """The sidebar group a session belongs to: the virtual Chats group for
    sessions living in throwaway chat directories, its project otherwise."""
    return CHATS_GROUP if chats.is_chat_cwd(session.cwd) else ("proj", session.project_name)


def emptied_projects(sessions: Iterable[Session], doomed_ids: set[str]) -> list[str]:
    """Projects that lose *every* session they have when `doomed_ids` go —
    what the keep-projects checkbox offers to remember. Chat sessions don't
    count on either side: their temp-dir basenames aren't projects, and the
    Chats group is permanent."""
    losing: set[str] = set()
    surviving: set[str] = set()
    for session in sessions:
        if chats.is_chat_cwd(session.cwd):
            continue
        target = losing if session.session_id in doomed_ids else surviving
        target.add(session.project_name)
    return sorted(losing - surviving)


def display_name_for(state: AppState, session: Session) -> str:
    """The name a session's row shows, read off *state*: a manual name, the
    CLI's own title (when cli_title_sessions is on), the generated or PR
    title, the first words of the prompt, the id's head. One function for
    the service's store and the client's mirror of it (remotestore), so
    the two can never disagree about a name."""
    cli_title = (
        state.get_cli_title(session.session_id) if state.get_setting("cli_title_sessions") else None
    )
    return (
        state.get_name(session.session_id)
        or cli_title
        or state.get_generated_name(session.session_id)
        or session.preview
        or session.session_id[:8]
    )


def _relative_time(dt: datetime) -> str:
    delta = datetime.now() - dt
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    if seconds < 7 * 86400:
        return f"{seconds // 86400}d ago"
    return dt.strftime("%Y-%m-%d")


class SessionStore(GObject.Object):
    __gsignals__ = {
        # order_changed: True when rows were re-spliced (UI must rebuild rows)
        "refreshed": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
        # A session's unread flag actually flipped (session id, new value).
        # Emitted from set_unread itself so no caller has to remember to
        # announce it — the status icon's badge repaints off this edge.
        "unread-changed": (GObject.SignalFlags.RUN_FIRST, None, (str, bool)),
        # A session's busy flag actually flipped (session id, new value), from
        # set_busy itself for the same reason. The badge's "unread and not
        # working" rule needs both edges: a flagged row going back to work
        # leaves the count, and comes back when the turn ends (see
        # App._sync_green).
        "busy-changed": (GObject.SignalFlags.RUN_FIRST, None, (str, bool)),
        # A session was archived (session id) — one emission per session, from
        # every path that puts one away. Archiving is the user saying they are
        # done with it, so anything still asking for their attention on its
        # behalf goes with it (see _put_away).
        "archived": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self, state: AppState) -> None:
        super().__init__()
        self.state = state
        # The app-wide pull request hub: every surface writes a session's PR
        # list through it and hears about every change — see prstore. It
        # lives on the session store because everything that shows a PR (the
        # window, the sidebar, each tab) already holds this store.
        self.pr_store = PrStore(state)
        # pr_title_sessions rides the same hub: any write that lands a titled
        # record — a tab's poll, the sweep, a row's menu — can retitle.
        self.pr_store.connect(
            "session-changed", lambda _store, session_id: self.apply_pr_title(session_id)
        )
        self.model = Gio.ListStore(item_type=SessionItem)
        self.sessions: dict[str, Session] = {}
        self.group_counts: dict[tuple, int] = {}
        # Projects with no rows under their group (all sessions archived or
        # favorited): (group_key, label, cwd), newest first.
        self.empty_groups: list[tuple[tuple, str, str | None]] = []
        # Project names in display order (new projects prepended
        # alphabetically + persisted user order), covering archived
        # projects too.
        self.resolved_project_order: list[str] = []
        self.show_archived = False

        # Delivers on the worker thread; hop to the main loop before mutating.
        # The gate reads this store's own AppState — the one the preferences
        # dialog writes — so a title queued before a switch to None is
        # dropped at its turn (see TitleGenerator).
        self._titles = TitleGenerator(
            lambda session_id, title: GLib.idle_add(self._on_title_generated, session_id, title),
            enabled=lambda: titles_enabled(self.state),
        )
        # Same worker-thread delivery, same hop (see prattach).
        self._prompt_prs = PromptAttacher(
            lambda session_id, prs: GLib.idle_add(self._on_prompt_prs, session_id, prs)
        )
        self._items: dict[str, SessionItem] = {}
        self._last_sessions: list[Session] = []
        self._first_scan = True
        self._applied = False  # set by the first _apply
        self._regen_pending: set[str] = set()  # ids whose regen should replace a manual name
        # Last-seen pr_title_sessions value, so apply_pr_titles sweeps only
        # when the setting flips on rather than on every preferences apply.
        self._pr_titles_on = bool(state.get_setting("pr_title_sessions"))
        # Same for cli_title_sessions: apply_cli_titles re-projects only when
        # the switch actually moved.
        self._cli_titles_on = bool(state.get_setting("cli_title_sessions"))
        # One per watched folder, by path, kept for as long as the folder is
        # listed: a cancelled monitor delivers nothing, so one replaced at a
        # landing takes with it the event of a file written since that scan
        # looked.
        self._monitors: dict[str, Gio.FileMonitor] = {}
        self._refresh_queued = False
        self._scanning = False
        # Another scan has to start after the one under way, which may have
        # looked already. Main loop only, like the two above.
        self._rescan = False
        self._force_rebuild = False

    # -- discovery -----------------------------------------------------------

    def start(self) -> None:
        self._setup_monitors()  # watch, then look
        self.refresh()

    def refresh(self, force_rebuild: bool = False) -> None:
        """Rescan every agent's sessions off the main thread.

        *force_rebuild* makes the resulting `refreshed` signal report an
        order change even when nothing moved, so listeners rebuild rows
        whose construction bakes in on-disk state (e.g. project icons).

        Main loop only. Asked during a scan, any number of times, it is one
        more scan once that one has landed.
        """
        if force_rebuild:
            self._force_rebuild = True
        if self._scanning:
            self._rescan = True
            return
        self._scanning = True
        self._rescan = False  # this one starts after all that was asked so far

        def work() -> None:
            sessions: list[Session] | None = None
            try:
                sessions = discover_sessions()
            except Exception:
                # It lands all the same: the gate must open again.
                log.exception("the scan of the sessions failed")
            # PRIORITY_DEFAULT, not idle: this landing resets the _scanning
            # gate, and an idle-priority callback can be starved for the
            # life of the process where the frame clock never goes quiet
            # (CI's Xvfb) — every refresh after it would then be dropped.
            GLib.idle_add(self._on_scanned, sessions, priority=GLib.PRIORITY_DEFAULT)

        try:
            threading.Thread(target=work, daemon=True).start()
        except RuntimeError:
            # No thread to be had: nothing will land, so the gate opens here.
            # The next event or refresh tries again.
            self._scanning = False
            log.exception("the scan of the sessions could not start")

    def _on_scanned(self, sessions: list[Session] | None) -> bool:
        """Land a scan; None is one that failed, and the rows stand. It starts
        another only for a `refresh` asked meanwhile or a folder it has just
        begun to watch: were a file event a reason too, a session that writes
        all the time would have scans run back to back."""
        self._scanning = False
        try:
            if sessions is None:
                self._setup_monitors()
            else:
                self._land_sessions(sessions)
        finally:
            # A landing that raises owes the refresh asked meanwhile too.
            if self._rescan:
                self.refresh()
        return GLib.SOURCE_REMOVE

    @property
    def scanned(self) -> bool:
        """Whether the first scan is in: until then the store knows no session."""
        return not self._first_scan

    def _land_sessions(self, sessions: list[Session]) -> None:
        self._last_sessions = sessions
        self._record_cli_titles(sessions)
        if self._first_scan:
            self._first_scan = False
            self._backfill_names(sessions)
            # The backlog's prompts predate the run and mostly carry their
            # PRs already (via pr-links); only a session still waiting on its
            # first prompt stays eligible, same as titling.
            self._prompt_prs.skip(s.session_id for s in sessions if s.preview)
            # Trashing a chat session leaves (or fails to trash) its throwaway
            # directory; reap empty leftovers once per run.
            chats.sweep_orphan_chat_dirs({s.cwd for s in sessions if s.cwd})
        self._adopt_worktree_archives()
        self._apply()
        self._setup_monitors()  # pick up new project dirs
        self._request_titles(sessions)
        self._request_prompt_prs(sessions)

    def _adopt_worktree_archives(self) -> None:
        """Migration: worktree sessions used to group under phantom projects
        named after the worktree directory, and archiving that phantom project
        was the only way to hide their rows. Now that they group under the
        repository's project, convert those project archives into per-session
        archives — nothing the user hid resurfaces — and drop phantom entries
        that no current project or kept header answers to. Idempotent: after
        the entries are dropped, every scan is a no-op."""
        adopted: set[str] = set()
        for session in self._last_sessions:
            if not session.cwd or not worktree_project_root(session.cwd):
                continue
            leaf = Path(session.cwd).name
            if leaf == session.project_name or not self.state.is_project_archived(leaf):
                continue
            adopted.add(leaf)
            if not self.state.is_archived(session.session_id):
                self.state.set_archived(session.session_id, True)
        current = {s.project_name for s in self._last_sessions}
        for leaf in adopted:
            if leaf not in current and leaf not in self.state.get_virtual_projects():
                self.state.set_project_archived(leaf, False)

    def _record_cli_titles(self, sessions: list[Session]) -> None:
        """Remember each transcript's newest CLI title record, every scan.

        Recorded whether or not cli_title_sessions is on: the scan only sees
        a transcript's last 64KB, so a title observed once must survive
        scrolling out of that window, and a switch flipped on later should
        find the names already known. The setting gates display alone
        (display_name), which is what makes flipping it instant both ways."""
        titles = {
            s.session_id: s.cli_title
            for s in sessions
            if s.cli_title and s.cli_title != self.state.get_cli_title(s.session_id)
        }
        if titles:
            self.state.set_cli_titles(titles)

    def _cli_titled(self, session_id: str) -> bool:
        """Whether the CLI's own title is what display_name would show for an
        unnamed session — in which case generating another title that it
        would shadow is wasted work."""
        return bool(
            self.state.get_setting("cli_title_sessions")
            and self.state.get_cli_title(session_id)
        )

    def _backfill_names(self, sessions: list[Session]) -> None:
        """On the first scan of a run, give every unnamed pre-existing session
        a cheap local title (the first words of its prompt) — persisted, so
        the API titling below only ever sees sessions created while the app
        runs, not a user's entire backlog. Runs whatever the title model
        setting says, None included: it costs nothing, and a sidebar of blank
        rows was never what turning the model off was for."""
        names: dict[str, str] = {}
        for session in sessions:
            session_id = session.session_id
            if (
                session.preview
                and not self.state.get_name(session_id)
                and not self.state.get_generated_name(session_id)
                and not self._cli_titled(session_id)
            ):
                names[session_id] = fallback_title(session.preview)
        if names:
            self.state.set_generated_names(names)

    def _request_titles(self, sessions: list[Session]) -> None:
        """Queue background API titling for sessions that have no name after
        the launch backfill — i.e. sessions that appeared while the app is
        running. A session whose transcript has no real user prompt yet is
        picked up on a later refresh, once its preview appears. Nothing is
        queued with the title model set to None (titles.enabled)."""
        if not titles_enabled(self.state):
            return
        for session in sessions:
            session_id = session.session_id
            if (
                session.preview
                and not self.state.get_name(session_id)
                and not self.state.get_generated_name(session_id)
                and not self._cli_titled(session_id)
            ):
                self._titles.submit(session_id, session.preview, session.cwd)

    def _request_prompt_prs(self, sessions: list[Session]) -> None:
        """Queue first-prompt PR attachment for sessions that appeared while
        the app runs — the launch backlog was marked skipped in _on_scanned.
        The attacher ignores ids it has seen, so every refresh offers all of
        them; a session whose first prompt hasn't landed yet has no preview
        and is picked up when it does."""
        if not self.state.get_setting("attach_prompt_prs"):
            return
        for session in sessions:
            if session.preview:
                self._prompt_prs.submit(session.session_id, session.jsonl_path, session.cwd)

    def _on_prompt_prs(self, session_id: str, prs: list) -> bool:
        """Land one first prompt's PRs (main loop; the attacher's callback
        hops here). The hub does the merging — the prompt's PRs go after
        whatever the session has already accumulated, and a PR both sides
        know keeps the saved copy — and its session-changed signal is what
        reaches the open tab and the sidebar row."""
        self.pr_store.attach(session_id, prs)
        return GLib.SOURCE_REMOVE

    def regenerate_name(self, session_id: str) -> None:
        """Right-click → Regenerate name: re-title one session via the API,
        replacing any existing generated or manual name once it arrives.

        Available under a title model of None too — the click is an explicit
        ask, the same consent the icon dialog's Generate button gives — and
        then runs on the automatic default (the newest Haiku), which is what
        the menu item said it would (titles.regenerate_name_label). The
        model is fixed here, at the click, never read at the run: an item
        queued on the preference is dropped by the worker if the preference
        turns to None while it waits, and an explicit ask must survive a
        preference change made after it."""
        session = self.sessions.get(session_id)
        if session is None or not session.preview:
            return
        self._regen_pending.add(session_id)
        setting = regenerate_setting(self.state.get_setting("title_model"))
        self._titles.submit(session_id, session.preview, session.cwd, force=True, setting=setting)

    def _on_title_generated(self, session_id: str, title: str) -> bool:
        self.state.set_generated_name(session_id, title)
        if session_id in self._regen_pending:
            self._regen_pending.discard(session_id)
            # An explicit regeneration replaces a manual rename too; the
            # automatic path never touches manually named sessions.
            self.state.set_name(session_id, "")
        self._apply()
        return GLib.SOURCE_REMOVE

    def _apply(self) -> None:
        """Project current sessions + app state into the list model."""
        sessions = self._last_sessions
        self.sessions = {s.session_id: s for s in sessions}

        visible = [s for s in sessions if self.show_archived or not self.is_out_of_sight(s)]
        favorites = [s for s in visible if self.state.is_favorite(s.session_id)]
        rest = [s for s in visible if not self.state.is_favorite(s.session_id)]

        # Sessions within a group, Favorites too, are sorted by creation time
        # (newest first) so rows don't jump around as sessions get activity;
        # the groups themselves follow the user-arranged persisted order.
        grouped: dict[tuple, list[Session]] = {}
        for session in rest:
            grouped.setdefault(_group_key(session), []).append(session)
        for group_sessions in (favorites, *grouped.values()):
            group_sessions.sort(key=lambda s: s.created, reverse=True)

        # Chat sessions never contribute their temp-dir basenames to the
        # project order: their group is pinned, not ranked.
        virtual = self.state.get_virtual_projects()
        previous_order = self.resolved_project_order
        self.resolved_project_order = merge_project_order(
            self.state.get_project_order(),
            [s.project_name for s in sessions if not chats.is_chat_cwd(s.cwd)] + list(virtual),
        )
        rank = {name: i for i, name in enumerate(self.resolved_project_order)}

        ordered: list[tuple[Session, tuple, str]] = [
            (s, FAV_GROUP, "Favorites") for s in favorites
        ]
        ordered.extend((s, CHATS_GROUP, "Chats") for s in grouped.get(CHATS_GROUP, []))
        for key in sorted(grouped, key=lambda k: rank.get(k[1], len(rank))):
            if key[0] != "proj":
                continue
            ordered.extend((s, key, key[1]) for s in grouped[key])

        self.group_counts = {}
        items: list[SessionItem] = []
        for session, group_key, group_label in ordered:
            item = self._items.get(session.session_id)
            if item is None:
                item = SessionItem(session)
                self._items[session.session_id] = item
            self._update_item(item, session, group_key, group_label)
            items.append(item)
            self.group_counts[group_key] = self.group_counts.get(group_key, 0) + 1

        # Projects whose sessions are all archived (or all favorited) get no
        # rows above, but should still show an empty header in the sidebar so
        # their "new session" button stays reachable.
        empty_groups: list[tuple[tuple, str, str | None]] = []
        for session in sessions:
            if chats.is_chat_cwd(session.cwd):
                # The sidebar renders the Chats header unconditionally; an
                # all-archived Chats group must not surface temp basenames.
                continue
            key = ("proj", session.project_name)
            if key in grouped or any(g[0] == key for g in empty_groups):
                continue
            if not self.show_archived and self.state.is_project_archived(session.project_name):
                continue
            empty_groups.append((key, session.project_name, self.project_cwd(session.project_name)))
        # Virtual projects: kept deliberately after their last session went
        # away, so they hang on as headers until removed. A project that has
        # sessions again is already covered above — never list it twice.
        for name, cwd in virtual.items():
            key = ("proj", name)
            if key in grouped or any(g[0] == key for g in empty_groups):
                continue
            if not self.show_archived and self.state.is_project_archived(name):
                continue
            empty_groups.append((key, name, cwd or None))
        empty_groups.sort(key=lambda g: rank.get(g[1], len(rank)))
        # The sidebar interleaves empty headers with session groups by
        # resolved order, so an order change alone must trigger a rebuild.
        empty_changed = (
            empty_groups != self.empty_groups
            or previous_order != self.resolved_project_order
        )
        self.empty_groups = empty_groups

        wanted_ids = {item.session_id for item in items}
        for session_id in list(self._items):
            if session_id not in wanted_ids:
                del self._items[session_id]

        current_ids = [self.model.get_item(i).session_id for i in range(self.model.get_n_items())]
        order_changed = (
            current_ids != [item.session_id for item in items]
            or empty_changed
            or self._force_rebuild
        )
        self._force_rebuild = False
        if order_changed:
            self.model.splice(0, self.model.get_n_items(), items)
        self._applied = True
        self.emit("refreshed", order_changed)

    def forward_state(self, session: Session) -> str:
        """How a session's forward (recorded when a legacy /bg forked it)
        affects its row: "moved" — the fork is discovered, this row is
        replaced by it; "syncing" — the fork's transcript exists and a scan
        will surface it, keep the row visible but disabled until then; "" —
        no forward, or the fork has no discoverable transcript, so this row
        goes on standing in for it (see rows_representing)."""
        target = self.state.resolve_forward(session.session_id)
        if target == session.session_id:
            return ""
        if target in self.sessions:
            return "moved"
        if is_discoverable_transcript(Path(session.jsonl_path).parent / f"{target}.jsonl"):
            return "syncing"
        return ""

    def rows_representing(self, session_id: str) -> list[str]:
        """The sidebar rows that stand for this session — normally just its own.

        A /bg fork only gets a row once the CLI writes the conversation copy,
        and it writes that copy lazily: a background agent that detaches and
        then sits idle leaves nothing but a metadata-only stub behind, possibly
        for its whole life. Such a fork is never discovered, so the session it
        forked from keeps standing in for it and has to carry its status.

        Any id along a row's forward chain counts, not just the newest. A
        session backgrounded a second time is mid-handoff under the *previous*
        fork's id at the moment the newest one is recorded; matching only the
        tail lost the row right then, so the handoff couldn't disable it or
        re-enable it afterwards.
        """
        rows = [session_id] if session_id in self._items else []
        rows += [
            row_id
            for row_id in self._items
            if row_id != session_id and session_id in self.state.forward_chain(row_id)
        ]
        return rows

    def _update_item(self, item: SessionItem, session: Session, group_key: tuple, group_label: str) -> None:
        item.session = session
        item.group_key = group_key
        item.group_label = group_label
        updates = {
            "display_name": self.display_name(session),
            # A row a /bg fork replaced only shows while "Show archived
            # sessions" is on; label it for what it is instead of implying
            # it's a live, restorable session.
            "subtitle": _("replaced")
            if self.forward_state(session) == "moved"
            else _relative_time(session.last_active),
            "preview": session.preview,
            "favorite": self.state.is_favorite(session.session_id),
            "state": session.state,
            "syncing": self.forward_state(session) == "syncing",
        }
        for prop, value in updates.items():
            if item.get_property(prop) != value:
                item.set_property(prop, value)

    def display_name(self, session: Session) -> str:
        return display_name_for(self.state, session)

    # -- file monitoring -------------------------------------------------------

    def _setup_monitors(self) -> None:
        """Watch what the providers list now: a monitor for each folder that has
        none, and those of folders no longer listed cancelled. The others are
        left alone. A new one asks for a scan (`_rescan`), since what was
        written in its folder before it has no event."""
        wanted = {
            str(path)
            for provider in discoverable_providers()
            for path in provider.watch_dirs()
        }
        for path in self._monitors.keys() - wanted:
            self._monitors.pop(path).cancel()
        for path in wanted - self._monitors.keys():
            monitor = self._watch(path)
            if monitor is None:
                continue  # asked for again at the next landing
            monitor.connect("changed", self._on_fs_event)
            self._monitors[path] = monitor
            self._rescan = True

    def _watch(self, path: str) -> Gio.FileMonitor | None:
        """A monitor of one folder, or None where none can be made."""
        try:
            return Gio.File.new_for_path(path).monitor_directory(
                Gio.FileMonitorFlags.NONE, None
            )
        except GLib.Error as err:
            log.debug("a watch of %s was refused: %s", path, err.message)
            return None

    def _on_fs_event(self, _monitor, _file, _other, _event) -> None:
        if self._refresh_queued:
            return
        self._refresh_queued = True
        GLib.timeout_add(_DEBOUNCE_MS, self._debounced_refresh)

    def _debounced_refresh(self) -> bool:
        if self._scanning:
            # The scan may have looked before the change. Asked again a
            # debounce later, and not at the landing (`_on_scanned`).
            return GLib.SOURCE_CONTINUE
        self._refresh_queued = False
        self.refresh()
        return GLib.SOURCE_REMOVE

    # -- lookups ---------------------------------------------------------------

    def get_item(self, session_id: str) -> SessionItem | None:
        return self._items.get(session_id)

    def get_session(self, session_id: str) -> Session | None:
        return self.sessions.get(session_id)

    # -- what the service publishes (service.core) ----------------------------

    @property
    def applied(self) -> bool:
        """Whether the first scan has been projected: before it, the store
        has no rows to tell anyone about."""
        return self._applied

    def all_sessions(self) -> list[Session]:
        """Every session the last scan found, in scan order, out of sight
        or not."""
        return list(self._last_sessions)

    def row_items(self) -> list[SessionItem]:
        """The rows, in the list's order."""
        return [self.model.get_item(i) for i in range(self.model.get_n_items())]

    # -- mutations (all UI changes go through here) ------------------------------

    def rename(self, session_id: str, name: str) -> None:
        self.state.set_name(session_id, name)
        self._apply()

    def apply_pr_title(self, session_id: str) -> None:
        """Retitle *session_id* after the newest PR it has opened.

        The whole pr_title_sessions setting: runs off the PR hub's
        session-changed signal, so it fires whenever a session's saved list
        is rewritten — a tab's poll, the sweep, a row's menu — and is a
        no-op until one of those lands a titled record. Writes the
        generated-name slot, so a manual rename still wins in display_name
        and the auto-title paths already know to skip the session.
        """
        if not self.state.get_setting("pr_title_sessions"):
            return
        title = newest_title(self.state.get_session_prs(session_id))
        if not title or title == self.state.get_generated_name(session_id):
            return
        self.state.set_generated_name(session_id, title)
        self._apply()

    def apply_pr_titles(self) -> None:
        """The catch-up half of pr_title_sessions: every known session at
        once, for when the setting is switched on with PRs already saved.

        Called on every preferences apply — that's the only signal there is —
        so the off→on flip is detected here: a save that didn't just flip the
        setting returns without walking a thing. While the setting stays on,
        apply_pr_title at each detection site is what keeps names current.
        """
        on = bool(self.state.get_setting("pr_title_sessions"))
        was_on, self._pr_titles_on = self._pr_titles_on, on
        if not on or was_on:
            return
        names: dict[str, str] = {}
        for session_id in self.sessions:
            title = newest_title(self.state.get_session_prs(session_id))
            if title and title != self.state.get_generated_name(session_id):
                names[session_id] = title
        if names:
            self.state.set_generated_names(names)
            self._apply()

    def apply_cli_titles(self) -> None:
        """Re-project display names when a preferences apply moved the
        cli_title_sessions switch — it changes display_name's answer without
        any session changing on disk. Called on every preferences apply
        (that's the only signal there is), so the flip is detected here;
        unlike apply_pr_titles both directions count, since switching off
        reverts every adopted name too."""
        on = bool(self.state.get_setting("cli_title_sessions"))
        was_on, self._cli_titles_on = self._cli_titles_on, on
        if on != was_on:
            self._apply()

    def toggle_favorite(self, session_id: str) -> None:
        self.state.toggle_favorite(session_id)
        self._apply()

    def set_archived(self, session_id: str, archived: bool) -> None:
        self.state.set_archived(session_id, archived)
        if archived:
            self._put_away([session_id])
        self._apply()
        self._sync_remote_archive([session_id], archived)

    def set_favorites(self, session_ids: list[str], favorite: bool) -> None:
        for session_id in session_ids:
            if self.state.is_favorite(session_id) != favorite:
                self.state.toggle_favorite(session_id)
        self._apply()

    def archive_many(self, session_ids: list[str]) -> None:
        for session_id in session_ids:
            self.state.set_archived(session_id, True)
        self._put_away(session_ids)
        self._apply()
        self._sync_remote_archive(session_ids, True)

    def restore_many(self, session_ids: list[str]) -> None:
        for session_id in session_ids:
            self.state.set_archived(session_id, False)
        self._apply()
        self._sync_remote_archive(session_ids, False)

    def _put_away(self, session_ids: list[str]) -> None:
        """Everything a session is still asking of the user goes out of sight
        with it — called by every archive, just before the rows leave.

        The unread flag lives on a SessionItem, and `_apply` drops that item
        the moment its row leaves the list, so a flag still set when an
        archive lands can never be taken off again: no row shows it, and
        nothing can clear a flag on an item that no longer exists. The status
        icon goes on counting it for as long as the session's *tab* outlives
        its row, as one archived from another window's list or in bulk does.
        That badge is then stuck: it counts a session
        with nowhere left to click.

        So the flag comes off here, while the item is still there to take it
        off — the flip announces itself through `unread-changed` like any
        other, and the badge falls with the row. The `archived` signal carries
        the same fact out to the notification center's rows, the cards and
        the desktop notification the session may have raised (see
        App._on_session_archived), all as stale as the badge once its
        session is put away.
        """
        for session_id in session_ids:
            self.set_unread(session_id, False)
            self.emit("archived", session_id)

    def _sync_remote_archive(self, session_ids: list[str], archived: bool) -> None:
        """Carry a user archive/restore over to claude.ai (see remotearchive).

        Only the toggle's own paths land here — the automatic archives
        (worktree adoption, orphaned /bg originals) write state directly and
        stay local. Best-effort by contract: runs after the local change and
        `_apply` have both landed, hands the work to a daemon thread, and a
        failure of any kind changes nothing here.
        """
        if not self.state.get_setting("archive_on_claude_ai"):
            return
        try:
            paths = [
                session.jsonl_path
                for session_id in session_ids
                if (session := self.sessions.get(session_id)) is not None
            ]
            remotearchive.sync_archived_async(paths, archived)
        except Exception:  # pragma: no cover - belt and suspenders
            log.warning("remote archive sync failed to start", exc_info=True)

    def is_out_of_sight(self, session: Session) -> bool:
        """Every reason the sidebar keeps a row out of the list: the user
        archived it, its whole project is archived, or a legacy /bg fork
        replaced it. Independent of `show_archived`, which only controls
        whether those rows are drawn anyway."""
        return (
            self.state.is_archived(session.session_id)
            or self.state.is_project_archived(session.project_name)
            or self.forward_state(session) == "moved"
        )

    def archived_sessions(self) -> list[Session]:
        """Every session the sidebar keeps out of sight — what "delete all
        archived sessions" acts on. A /bg fork's original counts: it is as
        invisible as an archived row, and the fork it was replaced by carries
        a copy of everything it held, so nothing survives only in it."""
        return [s for s in self._last_sessions if self.is_out_of_sight(s)]

    def project_cwd(self, project_name: str) -> str | None:
        """A project's working directory, from its most recent session that
        records one — what the group header's "new session here" button needs,
        and what a virtual project has to remember once its sessions are gone.
        A worktree session answers with its repository, not the worktree: new
        sessions belong in the project proper."""
        return next(
            (
                worktree_project_root(s.cwd) or s.cwd
                for s in self._last_sessions
                if s.project_name == project_name and s.cwd
            ),
            None,
        )

    def keep_projects(self, project_names: list[str]) -> None:
        """Keep these projects in the sidebar after their sessions go: they
        stay as empty headers, with their folder, until removed."""
        self.state.keep_virtual_projects(
            {name: self.project_cwd(name) or "" for name in project_names}
        )
        self._apply()

    def add_project(self, cwd: str) -> None:
        """Put a directory in the sidebar before any session has run there:
        the same persisted empty header a kept project leaves behind, so the
        group offers "new session here" without one having been started.

        A project that already has sessions is already in the sidebar, and
        is left alone: the folder chooser defaults to the visible project's
        directory, so re-adding a live project is an easy accident, and the
        entry it would leave behind outlives the moment it was true (see
        is_virtual_project)."""
        name = project_name_for_cwd(cwd)
        if any(s.project_name == name for s in self._last_sessions):
            return
        root = worktree_project_root(cwd) or cwd
        self.state.keep_virtual_projects({name: root})
        self._apply()

    def is_virtual_project(self, project_name: str) -> bool:
        """Is this group nothing but a kept header — a project the sidebar is
        holding open with no sessions of its own?

        The recorded entry alone doesn't answer that. It's written the moment
        a folder is added to the sidebar or kept through a bulk delete, and
        nothing clears it once sessions turn up (or come back) afterwards, so
        projects in daily use stay listed for good. Sessions win: a group with
        rows behind it is a real project whatever the state file remembers.

        Ask this, not the state's own accessor, wherever "no sessions left" is
        the actual question. Deliberately not a prune: keep_projects is called
        while the sessions it's keeping the header for are still there (see
        MainWindow._apply_keep_projects), and clearing the entry then would
        undo the very thing it was asked to record."""
        return self.state.is_virtual_project(project_name) and not any(
            s.project_name == project_name for s in self._last_sessions
        )

    def forget_project(self, project_name: str) -> None:
        """Drop a kept (virtual) project from the sidebar. Its sessions, if any
        ever come back, bring the group back with them."""
        self.state.forget_virtual_project(project_name)
        self._apply()

    def archived_breakdown(self) -> list[tuple[str, int, int]]:
        """What archived_sessions() covers, per project: (project name,
        archived count, total sessions in that project), biggest first. A
        project whose archived count equals its total loses every session it
        has — deleting them drops it from the sidebar altogether."""
        def display_project(session: Session) -> str:
            return "Chats" if chats.is_chat_cwd(session.cwd) else session.project_name

        totals: dict[str, int] = {}
        for session in self._last_sessions:
            totals[display_project(session)] = totals.get(display_project(session), 0) + 1
        archived: dict[str, int] = {}
        for session in self.archived_sessions():
            archived[display_project(session)] = archived.get(display_project(session), 0) + 1
        return sorted(
            ((name, count, totals[name]) for name, count in archived.items()),
            key=lambda row: (-row[1], row[0]),
        )

    def set_project_archived(self, project_name: str, archived: bool) -> None:
        self.state.set_project_archived(project_name, archived)
        if archived:
            # Archiving a project takes every row it has out of sight, so each
            # of them is put away exactly as an individually archived session
            # is (see _put_away).
            self._put_away(self.project_sessions(project_name))
        self._apply()

    def project_sessions(self, project_name: str) -> list[str]:
        """The ids of every session the last scan found in the project,
        archived ones too."""
        return [s.session_id for s in self._last_sessions if s.project_name == project_name]

    def record_forward(self, old_id: str, new_id: str) -> None:
        """A backgrounded session continued under a new id (a legacy /bg
        fork): carry the user's metadata (and panel history) over, hide the
        stale original row, and remember the forward so opening the old
        session redirects."""
        self.state.forward_session(old_id, new_id)
        panelhistory.copy(old_id, new_id)
        self._apply()

    def move_project(self, name: str, before: str | None) -> None:
        """Move a project in the sidebar order, before `before` (or to the
        end). Persists the full resolved order, so archived projects keep
        their slot too."""
        order = merge_project_order(
            self.state.get_project_order(),
            {s.project_name for s in self._last_sessions if not chats.is_chat_cwd(s.cwd)}
            | set(self.state.get_virtual_projects())
            | {name},
        )
        self.state.set_project_order(move_in_order(order, name, before))
        self._apply()

    def set_show_archived(self, show: bool) -> None:
        self.show_archived = show
        self._apply()

    def set_status(self, session_id: str, status: str) -> None:
        item = self._items.get(session_id)
        if item is not None and item.status != status:
            item.status = status

    def set_busy(self, session_id: str, flag: bool) -> None:
        item = self._items.get(session_id)
        if item is not None and item.busy != flag:
            item.busy = flag
            self.emit("busy-changed", session_id, flag)

    def set_unread(self, session_id: str, flag: bool) -> None:
        item = self._items.get(session_id)
        if item is not None and item.unread != flag:
            item.unread = flag
            self.emit("unread-changed", session_id, flag)

    def set_backgrounding(self, session_id: str, flag: bool) -> None:
        item = self._items.get(session_id)
        if item is not None and item.backgrounding != flag:
            item.backgrounding = flag

    def set_can_background(self, session_id: str, flag: bool) -> None:
        item = self._items.get(session_id)
        if item is not None and item.can_background != flag:
            item.can_background = flag

    def set_background(self, session_id: str, background: str) -> None:
        """Whether the row's conversation runs as a background agent:
        "running", "pending" or "" (service.bgagents decides)."""
        item = self._items.get(session_id)
        if item is not None and item.background != background:
            item.background = background

    def row_ids(self) -> list[str]:
        """Every session id with a row, so callers can re-evaluate a property
        across the whole list (the background gate is app-wide, not per-row)."""
        return list(self._items)

    def trash(self, session_id: str) -> str | None:
        """Move the transcript to trash. Returns an error message or None."""
        return self.trash_many([session_id]).get(session_id)

    def trash_many(self, session_ids: list[str]) -> dict[str, str]:
        """Move several transcripts to trash, refreshing the list once at the
        end. Returns the error message per session id that failed; ids missing
        from the result were trashed."""
        errors: dict[str, str] = {}
        trashed: set[str] = set()
        doomed: list[Session] = []
        for session_id in session_ids:
            session = self.sessions.get(session_id)
            if session is None:
                errors[session_id] = "session not found"
                continue
            error = _trash_file(session.jsonl_path)
            if error:
                errors[session_id] = error
            else:
                trashed.add(session_id)
                doomed.append(session)
        if trashed:
            self._last_sessions = [
                s for s in self._last_sessions if s.session_id not in trashed
            ]
            self._trash_chat_dirs(doomed)
            self._trash_uploads(trashed)
            self._archive_orphaned_forwards(trashed)
            self._apply()
        return errors

    def _trash_chat_dirs(self, doomed: list[Session]) -> None:
        """A trashed chat session takes its throwaway directory to the trash
        with it — unless a surviving session (e.g. a fork) still lives there.
        Failures are ignored: the startup sweep reaps empty leftovers."""
        survivor_cwds = {s.cwd for s in self._last_sessions if s.cwd}
        for cwd in {s.cwd for s in doomed if s.cwd and chats.is_chat_cwd(s.cwd)}:
            if cwd not in survivor_cwds:
                chats.trash_chat_dir(cwd)

    def _trash_uploads(self, gone: set[str]) -> None:
        """A trashed session's uploads (what a client dropped or pasted into
        it, split-service spec §3.11, PR-2.7) go to the trash with it —
        unlinked when this machine's trash refuses the directory (a tmpfs).
        The pending uploads (D37) are nobody's: the week's sweep takes
        them. Failures are logged, never raised: the transcript is gone."""
        for session_id in gone:
            error = uploads.remove(session_id, trash=lambda path: _trash_file(Path(path)))
            if error:
                log.warning("store: the uploads of %s stayed: %s", session_id, error)

    def _archive_orphaned_forwards(self, gone: set[str]) -> None:
        """A row suppressed as "moved" (a legacy /bg fork took its place) comes
        back the moment the fork's transcript disappears: forward_state reads
        the forward as stale. Keep those rows out of sight — they were already
        invisible, and trashing something else is no reason to resurface
        them."""
        for session in self._last_sessions:
            if self.state.resolve_forward(session.session_id) in gone:
                self.state.set_archived(session.session_id, True)

    def delete(self, session_id: str) -> str | None:
        """Permanently delete the transcript file (irreversible). Returns an
        error message or None."""
        session = self.sessions.get(session_id)
        if session is None:
            return "session not found"
        try:
            Path(session.jsonl_path).unlink(missing_ok=True)
        except OSError as err:
            return str(err)
        self._last_sessions = [s for s in self._last_sessions if s.session_id != session_id]
        if chats.is_chat_cwd(session.cwd) and not any(
            s.cwd == session.cwd for s in self._last_sessions
        ):
            # The transcript is gone for good; so is the throwaway directory
            # (errors only logged implicitly — the deletion itself succeeded).
            chats.delete_chat_dir(session.cwd)
        # Its uploads go for good with it (PR-2.7).
        error = uploads.remove(session_id)
        if error:
            log.warning("store: the uploads of %s stayed: %s", session_id, error)
        self._apply()
        return None
