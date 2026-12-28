# Modified from the original agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
# fork. Last modified: 2026-12-27. Full change history: git log for this file.
"""Main window: composes the session sidebar with the tabbed terminal area."""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

from . import (
    APP_ID,
    DEBUG_APP_ID,
    __version__,
    apilink,
    archiverules,
    buildinfo,
    chats,
    checkouts,
    choosers,
    clonedialog,
    connectdialog,
    contextmenu,
    desktopentry,
    dialogs,
    envdialog,
    footerapps,
    gitloads,
    gitops,
    is_debug_app_id,
    jobclient,
    keybindings,
    keymap,
    newchat,
    notifycenter,
    notifyoverlay,
    notifypanel,
    notifysound,
    openwith,
    paneldnd,
    panelhistory,
    pkgrepos,
    quitrules,
    reachstatus,
    remotefiles,
    remoteicons,
    sandboxstatus,
    uistate,
    updatecheck,
    versionmismatch,
    welcome,
)
from .api import protocol
from .api.protocol import RequestRefused
from .caffeine import (
    DURATION_KEYS,
    WHILE_ACTIVE,
    countdown_tooltip,
    duration_label,
    follows_activity,
    format_remaining,
    toggle_tooltip,
)
from .chatsessionview import ChatSessionTab
from .copylabel import open_uri
from .editorwindow import EditorWindow
from .flash import flash
from .formatting import blast_radius_body
from .ghwelcome import command_row
from .gitinfo import github_url, has_changes
from .i18n import _, translate
from .keybindingsdialog import KeyboardBindingsDialog
from .licenses import legal_sections
from .models import SessionItem
from .notifycenter import Notification, NotificationCenter, sound_display_name
from .panelstrip import holds_focus
from .prefs import PreferencesDialog
from .providers import SessionOptions, get_provider
from .prstatus import from_records, newest_title
from .quickopen import QuickOpenDialog
from .remotecli import available_providers, default_provider
from .remotestate import RemoteState
from .remotestore import RemoteStore, transcript_export
from .replayview import ReplayTab
from .sessions import (
    Session,
    path_within,
    project_name_for_cwd,
    session_from_file,
    worktree_project_root,
)
from .sidebar import ARCHIVE_GHOST_MS, SessionSidebar, package_repo_label
from .state import clamp_window_size, editor_pops_out, panel_size_key
from .store import emptied_projects
from .svgtexture import svg_texture
from .switcher import QuickSwitcher
from .taborder import neighbour_tab, tab_order
from .terminal import TerminalTab
from .traymodel import TraySession, session_entry, tabless_sessions

log = logging.getLogger(__name__)

_GHOSTTY = shutil.which("ghostty")

# Window (and content header) title while the tab bar is showing the tab names.
_APP_TITLE = "Collins"

# The desktop notification id the first hide posts its notice under (see
# _maybe_show_hide_notice). Named rather than spelled twice: the app withdraws
# it from the other side, when the windows come back (App._dismiss_hide_notice).
HIDE_NOTICE_ID = "collins-hidden"

# How long after the store's first scan the launch PR sweep waits before going
# out to gh (see _schedule_launch_sweep). Long enough for the restored tabs to
# have spawned their shells, short enough that the marks are current by the
# time anyone has read the panel.
_LAUNCH_SWEEP_DELAY_MS = 2500

# How long a graceful close waits on a server with no `internal` before the
# window closes the tab with `kill` (MainWindow._graceful_close; the Collins
# service keeps this budget itself, about as long).
CLOSE_BUDGET_S = 6

# How long the archive of a running session that has no tab here waits for it
# to stop before it lands anyway, the service then ending what is left: the
# stop's own budget, the five seconds a forced close has, and a second. And how
# often it looks.
ARCHIVE_STOP_WAIT_S = 12
_ARCHIVE_STOP_LOOK_MS = 250

# The geometry a background session's terminal is spawned at when there is no
# visible agent terminal to copy (see start_background_session). Never shown is
# never allocated, so this is the width the CLI lays its output out to for as
# long as nobody selects the tab — wide enough that its boxes and diffs aren't
# wrapped into nonsense by VTE's 80x24 default.
_BACKGROUND_TERMINAL_SIZE = (120, 40)
# How long after the last change to a new-chat screen (a keystroke, the
# worktree box, a panel page) its draft is written (see _on_new_chat_changed).
_NEW_CHAT_SAVE_MS = 600

# How long the "session archived" snackbar offers its Undo button before
# sliding away (see _offer_undo). The undo itself lives longer: Ctrl+Shift+Z
# works until the next archive replaces it.
_UNDO_TOAST_SECONDS = 4

# The project row's git actions ("Git pull", "Checkout main"): long enough
# for a fetch over a slow link, short enough that a pull hung on a dead remote
# or a credential prompt (there's no terminal here to answer one) ends in an
# error dialog rather than a thread parked forever. A checkout never waits on
# the network, so the same ceiling is only ever a backstop there.
_GIT_TIMEOUT_S = 120

# The graceful close's poll — how often it checks whether the CLI has
# released the terminal, when it re-asks, and the force-close budget — is
# the session's (Session.begin_close and the CLOSE_* / EXIT_* /
# SHELL_EXIT_TICKS beside it).

# Bare modifiers and locks: presses VTE sends nothing to the child for. They
# don't count as "typing into the terminal" when a keystroke clears the
# selected tab's unread flag — half of them are the first half of a shortcut
# aimed elsewhere (a Ctrl held for Ctrl+PgDn is leaving the tab, not reading
# it).
_MODIFIER_KEYVALS = frozenset((
    Gdk.KEY_Shift_L, Gdk.KEY_Shift_R,
    Gdk.KEY_Control_L, Gdk.KEY_Control_R,
    Gdk.KEY_Alt_L, Gdk.KEY_Alt_R,
    Gdk.KEY_Super_L, Gdk.KEY_Super_R,
    Gdk.KEY_Meta_L, Gdk.KEY_Meta_R,
    Gdk.KEY_Hyper_L, Gdk.KEY_Hyper_R,
    Gdk.KEY_ISO_Level3_Shift, Gdk.KEY_ISO_Level5_Shift,
    Gdk.KEY_Caps_Lock, Gdk.KEY_Num_Lock, Gdk.KEY_Scroll_Lock,
))

class _KeepProjects(NamedTuple):
    """The "keep the emptied projects" check button and what it applies to."""

    check: Gtk.CheckButton
    projects: list[str]


class _TabWiring(NamedTuple):
    """What a page's tab was connected to its window by — the signal handlers
    (object and id, so they can be disconnected) and the event controllers
    mounted on its terminal. See MainWindow._wire_tab."""

    handlers: list[tuple[GObject.Object, int]]
    controllers: list[tuple[Gtk.Widget, Gtk.EventController]]


class _CarriedPage(NamedTuple):
    """A page's per-window bookkeeping, packed up for the window it is moving
    to (see MainWindow.hand_over_page). Everything here is keyed by page in the
    window that holds it, so it has to travel by hand. (Busy and the finish
    verdict don't: they are the service's, on the session, and ride along
    inside the tab: PR-1.12a.)"""

    base_title: str | None
    local_title: bool
    pending_resolved: tuple[str, str] | None
    archive_on_close: str | None
    worktree_deletion: dict | None


# Tabs carry no status dot of their own: AdwTabView already marks a tab with
# unread output, and the dot it competed with said only "this tab is open",
# which the tab being there says already.


def _monitor_sizes() -> list[tuple[int, int]]:
    display = Gdk.Display.get_default()
    if display is None:
        return []
    monitors = display.get_monitors()
    sizes = []
    for i in range(monitors.get_n_items()):
        geometry = monitors.get_item(i).get_geometry()
        sizes.append((geometry.width, geometry.height))
    return sizes


def _monitor_logical_width(window: Gtk.Window) -> int:
    """Scaled px width of the monitor `window` is currently on (0 when it
    can't be determined, e.g. the window isn't realized yet).

    GTK monitor geometry is in logical "application pixels" — the physical
    resolution divided by the display scale, e.g. 1536 for a 3072-px panel
    at 2×. That's deliberately what the pop-out threshold compares against:
    it's the same unit windows are laid out in, so it measures the space a
    terminal-plus-editor split actually has, not what the spec sheet says.
    """
    surface = window.get_surface()
    display = window.get_display()
    if surface is None or display is None:
        return 0
    monitor = display.get_monitor_at_surface(surface)
    if monitor is None:
        return 0
    return monitor.get_geometry().width


def _debug_build(window: Gtk.Window) -> bool:
    """Whether this window belongs to a debug instance — the debug build, or
    any COLLINS_APP_ID derived from its id (see is_debug_app_id)."""
    app = window.get_application()
    return is_debug_app_id(app.get_application_id() if app is not None else None)


def _app_icon_name(window: Gtk.Window) -> str:
    """The debug build wears a recolored icon so the two apps read apart in
    a dock."""
    return DEBUG_APP_ID if _debug_build(window) else APP_ID


def session_window(
    app: Gtk.Application | None, session_id: str, skip: MainWindow | None = None
) -> MainWindow | None:
    """The window holding this session's tab, if any is open in one.

    Tabs are per-window but the sidebar's session list is app-wide, so every
    window offers to open every session — including the ones another window
    already has running. Resuming a live conversation a second time would put
    two CLIs on one transcript, so the callers jump to the tab that exists
    instead. `skip` leaves the asking window out when it has already looked
    through its own tabs."""
    windows = app.get_windows() if app is not None else []
    return next(
        (
            window
            for window in windows
            if window is not skip
            and isinstance(window, MainWindow)
            and window.has_session_tab(session_id)
        ),
        None,
    )


class _StoppingArchive:
    """An archive waiting for its session to stop (`_stop_then_archive`)."""

    def __init__(self) -> None:
        self.source = 0  # the timer that looks
        self.handler = 0  # the store's `running-changed`
        self.deadline: float | None = None  # none while a question may still cancel it
        self.land: Callable[[bool], None] = lambda _stopped: None


class MainWindow(Adw.ApplicationWindow):
    # A window shows one session: selecting a tab puts the others away
    # (_make_room). Only an e2e check turns this off, to hold what still
    # takes several tabs.
    SINGLE_SESSION_TAB = True

    def __init__(self, state: RemoteState, store: RemoteStore, **kwargs) -> None:
        super().__init__(**kwargs)
        # The app's mirrors of the service's state and store (see
        # remotestate, remotestore): every read here is local, every
        # write a request the mirror makes optimistically.
        self.state = state
        self.store = store
        self.set_title(_APP_TITLE)
        self.set_icon_name(_app_icon_name(self))
        self._restore_window_geometry()
        self._pages: dict[str, Adw.TabPage] = {}  # session_id -> open tab
        # Whether each session's project directory is there, the service's
        # answer (`fs.stat`): session id -> (the directory asked about, is a
        # directory); and the asks still out (PR-3.0 item 9).
        self._project_dirs_there: dict[str, tuple[str, bool]] = {}
        self._project_dirs_asked: set[tuple[str, str]] = set()
        self._confirmed_closes: set[Adw.TabPage] = set()
        # Graceful closes in progress (their polls are the tabs' sessions':
        # Session.begin_close).
        self._closing_pages: set[Adw.TabPage] = set()
        self._close_asking: set[Adw.TabPage] = set()  # busy-tab confirm dialog open
        self._close_ok: set[Adw.TabPage] = set()  # user okayed closing the busy tab
        # Archive requested for an open session: applied only once its tab
        # really closes (page -> session id).
        self._archive_on_close: dict[Adw.TabPage, str] = {}
        # Archives whose row is sliding out (_land_archive), by session id:
        # the timeout that lands each, and what it runs.
        self._landing_archives: dict[str, tuple[int, Callable[[], bool]]] = {}
        # Archives of sessions with no tab here that wait for the session to
        # stop (_stop_then_archive), by session id, and those whose question
        # about stopping a working session is up.
        self._stopping_archives: dict[str, _StoppingArchive] = {}
        self._archive_asking: set[str] = set()
        # The sessions among all of these that ran until their archive, for
        # the toast; and those of the archive Undo would bring back.
        self._archive_stops: set[str] = set()
        self._undo_stopped: set[str] = set()
        # Sessions whose archive is waiting on the "trash the worktree?"
        # dialog (see _set_archived), and the worktree-state records of the
        # ones whose answer was Trash, keyed by session id, for
        # _settle_archived_worktree to act on once the archive has landed.
        self._worktree_asking: set[str] = set()
        self._worktree_deletions: dict[str, dict] = {}
        # The worktree-state records of the worktrees an archive moved to
        # the trash, keyed by session id, while Undo could still bring the
        # session back (see _trash_worktree, _undo_archive_now): Undo
        # restores the worktree along with the session. Pruned with the
        # undo itself (_offer_undo, _drop_undo).
        self._trashed_worktrees: dict[str, dict] = {}
        # What Undo (the snackbar's button, and Ctrl+Shift+Z) would restore:
        # the session ids of the last archive that landed. Replaced by the
        # next archive, emptied when the sessions come back — by Undo itself,
        # or by restoring or trashing them some other way (see _drop_undo).
        # Deliberately outliving its snackbar: the shortcut stays good after
        # the toast times out, until the next archive re-arms it.
        self._undo_archive: list[str] = []
        self._undo_toast: Adw.Toast | None = None
        self._quitting = False  # window close confirmed; draining tabs
        self._quit_asking = False  # a quit dialog (editor save or session confirm) is open
        # One-shot pass for the reissued close after the quit flow's editor
        # dialog: the user saved (or agreed to lose) the buffers, so the next
        # close-request must not ask about them again.
        self._editor_quit_ok = False
        # app.quit reached this window: the close it issues must never take
        # the hide branch — quit means quit, from any state (see request_quit).
        self._quit_requested = False
        # The status icon's Quit reached this window: every running session
        # detaches with no question, whatever quit_with_running_sessions
        # says (they keep running in the service, so nothing is lost). Held
        # across the Save Changes? question and its reissued close; cleared
        # when the flow is cancelled (see request_quit).
        self._quit_detach = False
        # Pages closing as a *Detach* (§3.21): no ask, no graceful exit, the
        # pty left running on the service (see detach_page).
        self._detached_pages: set[Adw.TabPage] = set()
        # The pass that puts the other tabs away after a switch, while one
        # is due (_schedule_make_room), and the kept tabs already explained
        # in a toast since they were last selected.
        self._make_room_source = 0
        self._kept_told: set[Adw.TabPage] = set()
        # This window closed for real (a quit, its own close): its tabs are
        # no longer among the device's open tabs (App.persist_open_tabs).
        self.closed_for_good = False
        # The open_tabs entries a reopen could not place yet (a session the
        # service's store had not scanned): tried again on the next refresh.
        self._reopen_waiting: list[str] = []
        self._reopen_active: str | None = None
        # The service banner's two states (set_reconnecting,
        # set_restart_pending).
        self._banner_reconnecting = False
        self._banner_restart_pending = False
        # A remote service that speaks another protocol, after the dialog's
        # Cancel: the name shown with a *Connect to…* button (set_mismatch).
        self._banner_mismatch = ""
        # A service from before this window's version (spec D18): named
        # with a *Restart service* button, for as long as its hello is the
        # last one (sync_legacy_banner).
        self._banner_legacy = False
        # The version banner's last (remote, service, window, service build,
        # window build), and the remote one its *Dismiss* put away for this
        # window's life.
        self._version_pair: tuple = ("", None, "", "", "")
        self._version_dismissed: tuple | None = None
        # Active tab's session at the first close request, before the tab
        # drain disturbs the selection ("" = none); persisted when the last
        # window really closes so the next launch can reopen it.
        self._last_active_session = ""
        # Session to reopen once the store's first scan delivers it.
        self._restore_session_id: str | None = None
        # The startup PR sweep is a once-per-window thing, and it can only run
        # after the first scan has said which sessions there are.
        self._launch_sweep_source: int | None = None
        self._launch_sweep_done = False
        self._menu_page: Adw.TabPage | None = None
        self._base_titles: dict[Adw.TabPage, str] = {}  # fork/new tab title without emoji
        # Tabs whose session id was just resolved, waiting for the store to
        # discover the session: page -> (session id, title at resolution).
        self._pending_resolved: dict[Adw.TabPage, tuple[str, str]] = {}
        # New-session tabs shown as "New Thread" placeholder rows in the
        # sidebar until the store discovers their session: page -> placeholder id.
        self._placeholder_pages: dict[Adw.TabPage, str] = {}
        # New-chat pages whose Send waits for the checkout answer.
        # A held Send per page (`_on_new_chat_send`), each hold a token of
        # its own: a page handed to another window and back inside one
        # round trip launches with the Send that is current, not the first.
        self._new_chat_sends_held: dict[Adw.TabPage, object] = {}
        # The keys this window has sent a desktop notification under (see
        # _send_desktop_notification) — read by the placeholder → real-row
        # handoff, which is the one place a notification has to be re-sent
        # under a new name (_rekey_notifications). Never pruned on withdraw:
        # a stale key costs nothing but a set entry.
        self._desktop_keys: set[str] = set()
        # Session ids whose green is being re-raised under a new key by the
        # placeholder → real-row handoff (see _reraise_green): a finish
        # already announced under the placeholder's key, not a new one.
        self._reraised_greens: set[str] = set()
        # Session (or placeholder) keys whose green is coming up *because a
        # finish was counted* — or because `notify_user` forced the flag
        # (_flag_unread) — set for exactly the synchronous set_unread that
        # raises it (see _owing_announcement). A green that comes back for
        # any other reason (a busy blip ending, see App._sync_green) finds no
        # mark and announces nothing; it still re-enters the center, so the
        # badge and the history keep meaning "waiting for you".
        self._announce_owed: set[str] = set()
        self._placeholder_seq = 0
        # Tabs renamed locally before their session was bound: never auto-sync
        # their titles from the store.
        self._local_titles: set[Adw.TabPage] = set()
        # Tabs whose editor pane is popped out into its own window right now.
        # One entry per tab; the pane itself still belongs to the tab, so
        # dirty counts and state capture keep working through it.
        self._editor_windows: dict[TerminalTab, EditorWindow] = {}
        self._switcher: QuickSwitcher | None = None
        self._preferences: PreferencesDialog | None = None  # while it is open
        self._quickopen: QuickOpenDialog | None = None
        # Set while the app pushes shared Caffeine state into this window's
        # toggle, so the resulting "toggled" isn't mistaken for a click and
        # bounced back at the app (which would cancel the timer it just armed).
        self._syncing_caffeine = False
        # Set while _sort_tabs moves pages around, so the "page-reordered" it
        # provokes isn't mistaken for the user dragging a tab; the source id is
        # the snap-back that a real drag schedules.
        self._sorting_tabs = False
        self._sort_tabs_source: int | None = None
        # Which sessions are working right now is the service's to say
        # (service.tracking.ServiceActivity, PR-1.12a): a row's pole is its
        # item's `busy`, a placeholder's the tab's "activity-changed", and a
        # finished run flags its rows on the service and reaches the tab as
        # "run-finished" (see _on_tab_run_finished).
        # Per new-chat tab, the pending debounced write of its draft (see
        # _on_new_chat_changed): a keystroke's worth of typing shouldn't be a
        # state.json write each.
        self._new_chat_saves: dict[Adw.TabPage, int] = {}
        # New-chat pages closing at the sidebar's trash button: the close
        # drops the page's draft instead of filing it (see
        # _discard_new_chat_draft and _save_new_chat_draft).
        self._discarding_drafts: set[Adw.TabPage] = set()
        # What each open page's tab is connected to this window by: the
        # handlers and controllers _wire_tab put on it, kept so a page handed
        # to another window can be unwired from this one first.
        self._tab_wiring: dict[Adw.TabPage, _TabWiring] = {}

        self._install_actions()
        self._install_shortcuts()

        # --- content pane: header + tab bar + tab view ---
        self.tab_view = Adw.TabView()
        self.tab_view.connect("close-page", self._on_close_page)
        self.tab_view.connect("notify::selected-page", self._on_selected_page_changed)
        self.tab_view.connect("setup-menu", self._on_tab_setup_menu)
        # Window title follows the active tab while the tab bar is hidden, so
        # every page's renames have to be watched (see _sync_window_title).
        self._title_handlers: dict[Adw.TabPage, int] = {}
        self.tab_view.connect("page-attached", self._on_page_attached)
        self.tab_view.connect("page-detached", self._on_page_detached)
        # The tab bar's own drag-to-reorder would put the two panes out of step
        # (see _on_page_reordered).
        self.tab_view.connect("page-reordered", self._on_page_reordered)
        # Native tab DnD is process-global: without this, a panel-strip
        # shell tab could be dropped onto the session tab bar (tabguard).
        paneldnd.guard_view(self.tab_view, "session")

        self._tab_menu = Gio.Menu()
        self._sync_tab_menu()
        self.tab_view.set_menu_model(self._tab_menu)

        self.tab_bar = Adw.TabBar(view=self.tab_view)
        self.tab_bar.set_autohide(False)
        self.tab_bar.set_visible(bool(self.state.get_setting("show_tab_bar")))

        content_header = Adw.HeaderBar()
        # Kept for the visual bell: a terminal's BEL flashes this bar.
        self._content_header = content_header
        self.sidebar_toggle = Gtk.ToggleButton(icon_name="sidebar-show-symbolic", active=True)
        self.sidebar_toggle.set_tooltip_text(_("Toggle sidebar (F9)"))
        content_header.pack_start(self.sidebar_toggle)

        self._new_menu = new_menu = Gio.Menu()
        self._alt_new_asked = 0  # which ask of the service the entry waits on
        self._sync_new_menu()
        new_btn = Adw.SplitButton(icon_name="tab-new-symbolic")
        new_btn.set_tooltip_text(_("New session (Ctrl+Shift+T)"))
        new_btn.set_menu_model(new_menu)
        popover = new_btn.get_popover()
        if popover is not None:
            popover.connect("show", lambda *_: self._refresh_alt_new_session_item())
        self.tab_bar_toggle = Gtk.ToggleButton(
            icon_name="view-paged-symbolic",
            active=self.tab_bar.get_visible(),
        )
        self.tab_bar_toggle.set_tooltip_text(_("Show or hide the tab bar"))
        self.tab_bar_toggle.connect("toggled", self._on_tab_bar_toggled)
        content_header.pack_start(self.tab_bar_toggle)

        new_btn.connect("clicked", lambda *_: self._new_session())
        content_header.pack_start(new_btn)

        # A stop square, not an X: exiting a session isn't deleting anything,
        # and the close-style X read like it was.
        self.exit_btn = Gtk.Button(icon_name="media-playback-stop-symbolic", visible=False)
        self.exit_btn.set_tooltip_text(_("Exit session and close tab"))
        self.exit_btn.connect("clicked", lambda *_: self._exit_current_tab())
        content_header.pack_start(self.exit_btn)

        # The notification bell: first pack_end child, so it sits immediately
        # left of the window controls (minimize/maximize/close), wearing the
        # unread count the tray icon and the dock badge show. Toggling it
        # shows the history sheet (see the split below); the two are bound.
        self.notify_bell = notifypanel.NotificationBell()
        content_header.pack_end(self.notify_bell)
        # Caffeine Mode: packed after the bell, so it lands one slot to its
        # left.
        self.caffeine_btn = Gtk.ToggleButton(
            active=bool(getattr(self.get_application(), "caffeine_enabled", False))
        )
        self.caffeine_btn.connect("toggled", self._on_caffeine_toggled)
        # A right-click asks how long to stay awake for; it never reaches the
        # button itself, which only activates on a primary click.
        caffeine_menu = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        caffeine_menu.connect("pressed", self._on_caffeine_secondary)
        self.caffeine_btn.add_controller(caffeine_menu)
        content_header.pack_end(self.caffeine_btn)
        # Packed after the button, so it lands to its left: the shut-off timer
        # counting down, hidden whenever there isn't one running.
        self.caffeine_timer = Gtk.Label(visible=False)
        self.caffeine_timer.add_css_class("numeric")  # tabular figures: no jitter per tick
        self.caffeine_timer.add_css_class("dim-label")
        content_header.pack_end(self.caffeine_timer)
        self._sync_caffeine_visuals()

        placeholder = Adw.StatusPage(
            icon_name="utilities-terminal-symbolic",
            title=_("No session open"),
            description=_("Pick a session from the sidebar, or start a new one."),
        )

        self.content_stack = Gtk.Stack()
        self.content_stack.add_named(placeholder, "empty")
        self.content_stack.add_named(self.tab_view, "tabs")

        # The notification history, as a sheet over the content stack (see
        # notifypanel.wrap_content): the toolbar view's content is the split,
        # and the stack is the split's — every caller that flips the stack
        # between "empty" and "tabs" still holds the stack itself. Inside the
        # toolbar view rather than around it, so the sheet starts under the
        # header bar, and inside the lightbox overlay with everything else,
        # so a lightbox still floats over an open sheet.
        self.notify_center = self._notification_center()
        self.notify_sheet = notifypanel.NotificationSheet(
            self.notify_center,
            on_open=self._open_notification,
            on_preferences=lambda: self._show_preferences("notifications"),
            on_close=lambda: self.notify_bell.button.set_active(False),
            project_icon=self._notification_texture,
            sound_name=lambda: sound_display_name(
                self.state.get_setting(notifypanel.SOUND_SETTING)
            ),
            fallback_icon_name=_app_icon_name(self),
        )
        self.notify_split = notifypanel.wrap_content(self.content_stack, self.notify_sheet)
        # The bell is the sheet's switch, and the sheet's own ways out — the
        # ×, the scrim, Escape — turn the bell off through the same binding.
        self.notify_bell.button.bind_property(
            "active",
            self.notify_split,
            "show-sidebar",
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE,
        )
        self.notify_split.connect("notify::show-sidebar", self._on_notify_sheet_toggled)
        self._notify_listener = self.notify_center.connect(self._on_notifications_changed)
        self.connect("destroy", lambda *_: self.notify_center.disconnect(self._notify_listener))
        self._on_notifications_changed()

        content_view = Adw.ToolbarView()
        content_view.add_top_bar(content_header)
        content_view.add_top_bar(self.tab_bar)
        content_view.set_content(self.notify_split)

        # --- sidebar ---
        self.sidebar = SessionSidebar(self.store)
        # A row's PR actions need to know whether that session is sitting at an
        # empty prompt, and what its terminal's working tree looks like; only
        # the tab knows either, and only the window holds the tabs.
        self.sidebar.prompt_block = self._session_prompt_block
        self.sidebar.has_changes = self._session_has_changes
        self.sidebar.live_cwd = self._session_live_cwd
        self.sidebar.has_tab = self._session_has_tab
        self.sidebar.pty_shown = self._pty_shown_on_device
        self.sidebar.lent_tooltip = self._lent_tooltip
        # The sidebar can't see which instance it is in; the window can, and
        # only a debug one gets the developer items in the hamburger menu.
        if _debug_build(self):
            self.sidebar.offer_debug_items()
        self.sidebar.connect("open-session", self._on_sidebar_open)
        self.sidebar.connect("open-many", self._on_sidebar_open_many)
        self.sidebar.connect("trash-many", self._on_sidebar_trash_many)
        self.sidebar.connect("archive-many", self._on_sidebar_archive_many)
        self.sidebar.connect("open-placeholder", self._on_sidebar_open_placeholder)
        self.sidebar.connect("close-placeholder", self._on_sidebar_close_placeholder)
        self.sidebar.connect("rows-reordered", lambda *_: self._sort_tabs())
        self.store.connect("refreshed", self._on_store_refreshed)
        # The service's busy verdicts land on the items; the header's pole
        # and the tray follow them (PR-1.12a).
        self.store.connect("busy-changed", self._on_row_busy_changed)
        # The service's agent ptys: running rows come and go (§3.21).
        self._running_handler = self.store.connect(
            # (and the open tabs follow: a kept entry gone, a CLI that left)
            "running-changed", lambda *_a: self._open_tabs_changed()
        )
        self.connect("destroy", lambda *_a: self.store.disconnect(self._running_handler))
        if hasattr(self.state, "connect_changed"):
            # A name the service wrote (the set_session_title tool runs there
            # since PR-1.11): the session's open tab wears it, as a rename
            # made here does (rename_session_tab).
            self.state.connect_changed(self._on_state_name_changed)
            self.connect("destroy", lambda *_a: self.state.disconnect_changed(self._on_state_name_changed))

        # The running look of a /bg agent's row is the service's
        # (service.bgagents, spec §3.22): its word arrives as each row's
        # `background`.
        self._background_handler = self.store.connect("background-changed", self._on_backgrounded)
        # A session the service forgot by itself (the archive sweep): what
        # this device kept for it goes too.
        self._forgotten_handler = self.store.connect(
            "forgotten", lambda _store, session_id: self._forget_on_device(session_id)
        )
        self.connect("destroy", lambda *_a: self.store.disconnect(self._background_handler))
        self.connect("destroy", lambda *_a: self.store.disconnect(self._forgotten_handler))
        self.connect("destroy", lambda *_: self._stop_watchers())

        self.sidebar.set_size_request(180, -1)  # minimum drag width
        self.split = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.split.set_start_child(self.sidebar)
        self.split.set_end_child(content_view)
        self.split.set_resize_start_child(False)  # window resize grows the content, not the sidebar
        self.split.set_shrink_start_child(False)
        self.split.set_position(int(self.state.get_setting("sidebar_width")))
        self.split.connect("notify::position", self._schedule_save_sidebar_width)
        # The image lightbox (lightbox.py) floats in this overlay, above
        # everything — sidebar, tabs, editor. It looks the widget up on the
        # root window by this attribute name.
        self.lightbox_overlay = Gtk.Overlay(child=self.split)
        # "Reconnecting to the Collins service" (spec §3.2, §3.20): shown
        # from the link's loss until the connection manager is back,
        # over content that stays readable.
        self.reconnect_banner = Adw.Banner(title=_("Reconnecting to the Collins service"))
        # Plain text, pinned: a connection's name and ssh's last line go in
        # the title as they are (rule 5; the property's default is markup).
        self.reconnect_banner.set_use_markup(False)
        self.reconnect_banner.set_revealed(False)
        # The same place says "Restarting when idle" while a restart waits
        # for the sessions, with the button that calls it off (§3.21).
        self.reconnect_banner.connect("button-clicked", self._on_banner_button)
        # The service and this window run different Collins builds (a
        # package upgrade leaves the running service, or this window, on the
        # old code): orange, above the service banner, for as long as the
        # last hello says so (sync_version_banner, versionmismatch.py).
        self.version_banner = Adw.Banner(title="")
        self.version_banner.set_use_markup(False)
        self.version_banner.add_css_class("version-mismatch")
        self.version_banner.set_revealed(False)
        self.version_banner.connect("button-clicked", self._on_version_banner_button)
        content_with_banner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content_with_banner.append(self.version_banner)
        content_with_banner.append(self.reconnect_banner)
        self.lightbox_overlay.set_vexpand(True)
        content_with_banner.append(self.lightbox_overlay)
        self.set_content(content_with_banner)
        # The in-app notification cards (notifyoverlay): a stack at the
        # top-right of the content, in the same overlay — added before any
        # lightbox is, so a lightbox floats over the cards. The header bar
        # is inside this overlay too (it belongs to the toolbar view under
        # the Paned), which is why the stack measures it to sit underneath
        # rather than assuming a height.
        self.notify_cards = notifyoverlay.NotificationCards(
            self._content_header,
            on_open=self._open_card,
            project_icon=self._notification_texture,
            fallback_icon_name=_app_icon_name(self),
        )
        self.notify_cards.attach(self.lightbox_overlay)
        self.notify_cards.apply_settings(self.state.settings)

        # Toggle button reflects (and controls) sidebar visibility.
        self._sidebar_width_save_source: int | None = None
        self.sidebar.bind_property(
            "visible",
            self.sidebar_toggle,
            "active",
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE,
        )
        self.sidebar_toggle.connect(
            "toggled", lambda b: self.sidebar.set_visible(b.get_active())
        )

        # Persist window geometry (debounced, like the sidebar width).
        self._geometry_save_source: int | None = None
        for prop in ("default-width", "default-height", "maximized"):
            self.connect(f"notify::{prop}", self._schedule_save_window_geometry)
        self.connect("close-request", self._on_close_request)
        # Unhiding (any present() — the status icon, a notification, a
        # relaunch) brings back the editor windows that hid alongside.
        self.connect("notify::visible", self._on_visible_changed)
        # Coming back to the app re-checks the visible tab's PR statuses.
        self.connect("notify::is-active", self._on_is_active_changed)

    # -- window geometry persistence -----------------------------------------

    def _restore_window_geometry(self) -> None:
        """Reopen at the last used size, clamped to fit the current monitors.

        GTK4 has no API to read or set a window's on-screen position (Wayland
        compositors own placement), so only size + maximized state persist."""
        width = int(self.state.get_setting("window_width"))
        height = int(self.state.get_setting("window_height"))
        self.set_default_size(*clamp_window_size(width, height, _monitor_sizes()))
        if self.state.get_setting("window_maximized"):
            self.maximize()

    def _schedule_save_window_geometry(self, *_args) -> None:
        if self._geometry_save_source is not None:
            GLib.source_remove(self._geometry_save_source)
        self._geometry_save_source = GLib.timeout_add(600, self._save_window_geometry)

    def _save_window_geometry(self) -> bool:
        self._geometry_save_source = None
        values = {"window_maximized": bool(self.is_maximized())}
        # default-width/height track the floating (unmaximized) size live.
        width, height = self.get_default_size()
        if not self.is_maximized() and width > 0 and height > 0:
            values["window_width"] = width
            values["window_height"] = height
        self.state.update_settings(values)
        return GLib.SOURCE_REMOVE

    def _on_close_request(self, *_args) -> bool:
        if self._geometry_save_source is not None:
            GLib.source_remove(self._geometry_save_source)
        self._save_window_geometry()
        if self._quitting:
            # The user insisted mid-drain: any tabs still alive skip the
            # per-tab drain, so capture their panel histories and state now
            # (a no-op for tabs that already drained through _on_close_page).
            # A plain Quit lands here too: every tab still open leaves its
            # session running, and stays attached to it until the app goes,
            # since nothing closes its page — except an unstarted thread,
            # which has nothing to keep (quitrules).
            self._release_all_editor_windows()
            self._save_panel_data()
            self._persist_last_session()
            for tab in self._terminal_tabs():
                if tab.pty_id is not None and tab.unstarted_thread():
                    tab.release_pty()
                    tab.release_panel_ptys()
            self._close_for_good()
            return False  # tabs drained (or the user insisted) — really close
        self._last_active_session = self.active_tab_entry() or ""
        busy = self._busy_tab_count()
        behavior = "detach" if self._quit_detach else self.state.get_setting("quit_with_running_sessions")
        if busy and not self._quit_requested and not self._quit_asking and behavior == "hide":
            # Keep everything exactly as it is; only the surface goes. The
            # window object lives on with every tab, handler and timer, so
            # nothing about a session changes. An idle window (busy == 0)
            # still closes for real, as today.
            self._hide_window()
            return True
        editor_ok = self._editor_quit_ok  # one-shot: granted by _begin_quit_flow
        self._editor_quit_ok = False
        if busy == 0 and (editor_ok or self._editor_dirty_total() == 0):
            # This close skips the per-tab drain, so capture panel histories
            # and state here. Popped-out editors dock back first — closing
            # the main window must not leave an orphan editor window behind.
            self._release_all_editor_windows()
            self._save_panel_data()
            self._persist_last_session()
            # Stop sessions and quit, with nothing busy to drain: what is
            # left ends with the window, as it always did. An unstarted
            # thread ends with it whatever the setting (nothing to keep;
            # otherwise every abandoned New Session would be a CLI left in
            # the service), and so does a tab whose CLI has exited: a shell
            # alone is no session to leave running. The rest — a spawn or
            # attach whose CLI is still coming up among them — are left
            # running (quitrules), and attached until the app goes: nothing
            # closes their pages, so nothing says `retire` to them either.
            for tab in self._terminal_tabs():
                fate = self._quit_fate(tab, behavior)
                if fate == quitrules.RELEASE:
                    tab.release_pty()
                if fate != quitrules.DETACH:
                    tab.release_panel_ptys()  # the window going would leave them running
                tab.release_editor()  # the window's panes go with it: their watches too
            self._close_for_good()
            return False  # nothing running or unsaved; continue with the normal close
        if not self._quit_asking:  # one flow for however many sessions/buffers
            self._begin_quit_flow()
        return True

    def _terminal_tabs(self) -> list[TerminalTab]:
        tabs = []
        for i in range(self.tab_view.get_n_pages()):
            tab = self.tab_view.get_nth_page(i).get_child()
            if isinstance(tab, TerminalTab):
                tabs.append(tab)
        return tabs

    @staticmethod
    def _quit_fate(tab: TerminalTab, behavior: str) -> str | None:
        """What a quit that asks nothing more does with *tab*
        (`quitrules.tab_fate` over the tab's mirror facts)."""
        return quitrules.tab_fate(
            behavior=behavior,
            has_pty=tab.pty_id is not None,
            cli_exited=tab.cli_exited(),
            unstarted=tab.unstarted_thread(),
        )

    def _close_for_good(self) -> None:
        """This window is going for real: the device's open tabs are written
        one last time with this window's own (they come back at the next
        launch) — kept by the app when other windows stay (`App.keep_open_tabs`:
        its tabs are left running, rows in the sidebar, and still reopen) —
        and, for the last window, no write follows (§3.21)."""
        if self.closed_for_good:
            return
        self._flush_landing_archives()
        self.sidebar.stop_draft_wait()
        app = self.get_application()
        others = [
            w for w in (app.get_windows() if app is not None else [])
            if isinstance(w, MainWindow) and w is not self and not w.closed_for_good
        ]
        if others:
            if hasattr(app, "keep_open_tabs"):
                app.keep_open_tabs(self.open_tab_entries())
            self.closed_for_good = True
            if hasattr(app, "persist_open_tabs"):
                app.persist_open_tabs(now=True)
            return
        if hasattr(app, "persist_open_tabs"):
            app.persist_open_tabs(now=True)
            app.freeze_open_tabs()
        self.closed_for_good = True

    def active_tab_entry(self) -> str | None:
        """The selected tab as `last_active_session` names it: its
        `open_tabs` entry, so that a reopen finds the one in the other, else
        what else could bring it back (`_active_restore_id`: a draft, an
        ended session), "" for nothing. None while the window quits: its tabs
        go one by one, and the quit writes the one that was selected when it
        was asked for (_persist_last_session)."""
        if self._quitting:
            return None
        page = self.tab_view.get_selected_page()
        entry = self._tab_entry(page) if page is not None else None
        return entry or self._active_restore_id() or ""

    def _tab_entry(self, page: Adw.TabPage) -> str | None:
        """*page* as an `open_tabs` entry: the session id of a tab showing a
        live pty, ``pty:<id>`` for one whose session has not resolved (or a
        fork, whose id is its origin's). None for a tab that is no open
        session: a new-chat screen, no pty, a shell alone, an unstarted New
        Thread, a replay, or a page mid-close (the person is ending it). A
        spawn or attach whose CLI is still coming up is one
        (`quitrules.records_as_open`)."""
        tab = page.get_child()
        if not isinstance(tab, TerminalTab):
            return None
        pty = tab.pty_id
        if not quitrules.records_as_open(
            has_pty=pty is not None,
            cli_exited=tab.cli_exited(),
            unstarted=tab.unstarted_thread(),
            settling=self._page_settling(page),
        ):
            return None
        if tab.session_id and not tab.fork:
            return tab.session_id
        return f"pty:{pty}"

    def open_tab_entries(self) -> list[str]:
        """This window's tabs as `open_tabs` entries, in tab order
        (`_tab_entry`)."""
        pages = [self.tab_view.get_nth_page(i) for i in range(self.tab_view.get_n_pages())]
        return [entry for entry in map(self._tab_entry, pages) if entry is not None]

    def _open_tabs_changed(self) -> None:
        """A tab opened, closed, detached, resolved, moved or used: the device's
        `open_tabs` follow (debounced, App.persist_open_tabs), and the
        sidebar's running rows."""
        if self.closed_for_good:
            return
        app = self.get_application()
        if hasattr(app, "persist_open_tabs"):
            app.persist_open_tabs()
        self.sidebar.refresh_running_rows()

    def _page_for_pty(self, pty: int) -> Adw.TabPage | None:
        for i in range(self.tab_view.get_n_pages()):
            page = self.tab_view.get_nth_page(i)
            tab = page.get_child()
            if isinstance(tab, TerminalTab) and tab.pty_id == pty:
                return page
        return None

    @staticmethod
    def _pty_runs_cli(pty: int) -> bool:
        """Whether agent pty *pty* still runs its CLI (`pty.info`'s
        running command): only then is opening its session an attach.
        Unknown (no link, a refusal) reads as running: the attach finds
        out, and falls back to a resume when it is refused."""
        link = apilink.current()
        if link is None:
            return True
        try:
            return bool(link.call({"t": "pty.info", "pty": pty}).get("running_command", True))
        except RequestRefused:
            return True

    def shows_agent(self, pty: int, session_id: str | None) -> bool:
        """Whether this window has a tab for agent pty *pty*, or for the
        session it runs."""
        return self._page_for_pty(pty) is not None or (
            bool(session_id) and self.has_session_tab(session_id)
        )

    def _pty_shown_on_device(self, pty: int) -> bool:
        """Whether some window of this app shows agent pty *pty*."""
        app = self.get_application()
        windows = app.get_windows() if app is not None else [self]
        return any(
            isinstance(w, MainWindow) and w._page_for_pty(pty) is not None for w in windows
        )

    def _active_session_id(self) -> str | None:
        page = self.tab_view.get_selected_page()
        return self._session_id_of(page) if page is not None else None

    def _active_restore_id(self) -> str | None:
        """What "reopen the last session" should bring back for the active
        tab: its session id — or, for a new-chat screen with something on
        it, its draft id (the draft is written on the way out, so the id
        will name a record by the time the next launch reads it). A screen
        with nothing on it is nothing to come back to."""
        page = self.tab_view.get_selected_page()
        if page is None:
            return None
        session_id = self._session_id_of(page)
        if session_id:
            return session_id
        tab = page.get_child()
        draft_id = self._placeholder_pages.get(page)
        if (
            isinstance(tab, TerminalTab)
            and tab.is_new_chat
            and tab.new_chat_worthy()
            and newchat.is_draft_id(draft_id)
        ):
            return draft_id
        return None

    def _persist_last_session(self, among_visible: bool = False) -> None:
        """Remember the active tab when the last window closes, so the next
        launch reopens it: `active_tab_entry`, as it was at the first close
        request. A tab that nothing would bring back (a replay, a shell
        alone, an empty new-chat screen) clears the memory instead —
        reopening would restore a tab the user wasn't actually looking at.

        `among_visible` is the hide path's variant of the "another window
        remains" guard: a hide that leaves nothing on screen records this
        window's session (crash safety — a hidden window may never get a real
        close), while other still-visible windows keep the claim exactly as
        other open windows do for a close."""
        app = self.get_application()
        windows = app.get_windows() if app is not None else []
        others = [w for w in windows if isinstance(w, MainWindow) and w is not self]
        if among_visible:
            others = [w for w in others if w.get_visible()]
        if others:
            return  # another window remains; its close (or hide) records the session
        if self.state.get_setting("last_active_session") != self._last_active_session:
            self.state.set_setting("last_active_session", self._last_active_session)

    def _hide_window(self) -> None:
        """Hide this window (and its popped-out editors) with every session
        intact — the third answer to closing with sessions running, beside
        the graceful exit and /bg.

        Saves what the close path saves first: a crash or power cut while
        hidden must not lose panel history, panel/editor state, geometry or
        last_active_session, because a hidden window may never see a real
        close. The editor windows are hidden, not docked back — docking is a
        teardown, and hiding tears nothing down; capture_editor_state records
        a popped-out pane as an open editor, which is what a restore wants."""
        if self._geometry_save_source is not None:
            GLib.source_remove(self._geometry_save_source)
        self._save_window_geometry()
        self._save_panel_data(closing=False)
        self._persist_last_session(among_visible=True)
        for win in self._editor_windows.values():
            win.set_visible(False)
        self.set_visible(False)
        self._maybe_show_hide_notice()

    def _on_visible_changed(self, *_args) -> None:
        """Unhidden by any of the existing present() paths — the status
        icon's Show Collins, a notification, app.focus-session, a relaunch:
        the editor windows that hid alongside come back too."""
        # Both directions matter to the status icon: its first menu row and
        # its Status read whether any window is hidden (see App.tray_view).
        self._notify_tray()
        if not self.get_visible():
            return
        for win in self._editor_windows.values():
            if not win.get_visible():
                win.present()

    def _maybe_show_hide_notice(self) -> None:
        """Once per install, the first time a window actually hides: say
        where Collins went. A user who has never hidden a window before just
        watched it vanish with their sessions in it, and the difference
        between "went to the top bar" and "quit and took everything with it"
        is exactly what this feature must never leave to guesswork.

        A desktop notification rather than a dialog — a modal would interrupt
        the flow the user chose for being non-interruptive — sent through the
        app like notify_session's. Clicking it is the icon's own restore
        (app.show-windows): every hidden window comes back, not just one —
        the notice and the tray menu's Show Collins are the same promise. On
        a desktop with no tray host there is no top bar to point at, so the
        wording says how to get back without one. The flag is recorded when
        the notice is sent: once per install means once, whichever desktop
        the first hide happened on.

        It comes down again the moment the windows do, by whichever route
        (see App._dismiss_hide_notice): a notice saying where Collins
        went is answered by Collins being back, and left standing it is a
        badge on the launcher icon that never clears.
        """
        app = self.get_application()
        if app is None or self.state.get_setting("hide_notice_shown"):
            return
        self.state.set_setting("hide_notice_shown", True)
        if getattr(app, "tray_host_present", False):
            body = _("Find it in the top bar.")
        else:
            body = _("Reopen it by relaunching Collins, or from a session's notification.")
        notification = Gio.Notification.new(_("Collins is still running"))
        notification.set_body(body)
        notification.set_default_action("app.show-windows")
        app.send_notification(HIDE_NOTICE_ID, notification)

    def request_quit(self, detach: bool = False) -> None:
        """app.quit's way in: a real close, never the hide branch.

        With hiding on, the close button no longer destroys anything, so this
        is the path that reaches the drain — dialogs and all. The flag only
        covers the synchronous close-request; the quit flow's later reissued
        closes come in under _quitting or the nothing-busy fast path.

        *detach* (the status icon's Quit): skip the running-sessions question
        and detach every session, as the dialog's plain Quit would. Unsaved
        editor buffers are still asked about, and so is a command in a
        terminal panel that the quit would end (`_panel_ends`). The flag is set
        only when this request can start a flow: one already asking keeps its own answer,
        and a flag left over would turn every later close into a detach."""
        if detach and not self._quit_asking and not self._quitting:
            self._quit_detach = True
        self._quit_requested = True
        try:
            self.close()
        finally:
            self._quit_requested = False
            if not self._quit_asking and not self._quitting:
                self._quit_detach = False

    def _sync_new_menu(self) -> None:
        """Fill the New menu for the service as the last hello lists it: at
        build, and again on every hello (`apply_families`)."""
        menu = self._new_menu
        menu.remove_all()
        providers = available_providers()
        for provider in providers:
            menu.append(
                _("New {name} session…").format(name=provider.name),
                f"win.new-session-provider::{provider.id}",
            )
        # A one-off launch in the visible project with the *opposite* of its
        # effective worktree choice. Label and target depend on which tab is
        # visible, so the item is rebuilt every time the dropdown opens (see
        # _refresh_alt_new_session_item); this records where it goes.
        self._alt_new_pos = menu.get_n_items()
        self._alt_new_present = False
        # The sidebar's Chats project: a session in a throwaway directory
        # ("chat" here ≠ the native streaming chat entries below), whose
        # folder is made by a job (chats.trust).
        if apilink.has(protocol.CAP_JOBS):
            menu.append(_("New chat (scratch folder)"), "win.new-session-in-chats")
        for provider in providers:
            menu.append(
                _("Continue last {name} session…").format(name=provider.name),
                f"win.continue-session::{provider.id}",
            )
        # Native streaming chat runs the agent in this process, on this
        # device: a local extra (D54 (3), PR-3.0 item 2), hidden for a
        # client that is not on the service's machine, and slated for
        # removal. Its variants are this device's CLI's.
        chat_providers = providers if apilink.is_local() else []
        for provider in chat_providers:
            for variant in provider.chat_variants():  # native streaming chat
                if variant.label:
                    text = _("New {name} native chat ({mode}) (experimental)").format(
                        name=provider.name, mode=_(variant.label)
                    )
                else:
                    text = _("New {name} native chat (experimental)…").format(name=provider.name)
                menu.append(text, f"win.new-chat-provider::{provider.id}:{variant.key}")
        menu.append(_("New window"), "app.new-window")

    def _sync_tab_menu(self) -> None:
        """Fill the tabs' context menu, for the tab it opens on and the
        service as the last hello lists it: at build, as it opens
        (`_on_tab_setup_menu`) and on every hello (`apply_families`)."""
        menu = self._tab_menu
        menu.remove_all()
        menu.append(_("Rename…"), "win.rename-tab")
        menu.append(_("Set emoji…"), "win.set-tab-emoji")
        # A session with no id yet, or a fork under its origin's, has no
        # variables of its own to show.
        page = self._menu_page
        if apilink.has(protocol.CAP_ENV) and page is not None and self._session_id_of(page):
            menu.append(_("Environment…"), "win.tab-environment")
        menu.append(_("Copy session ID"), "win.copy-tab-session-id")
        menu.append(_("Close"), "win.close-menu-tab")

    def apply_families(self) -> None:
        """A hello listed the service's families (the app's `_on_connected`):
        what this window built from the last one's follows, which is every
        `apilink.has` read at construction; everything else asks as it is
        shown or sent. Nothing is closed or opened here (no dock surgery on
        a hello): a page whose family went ends as its pty's or its next
        request's refusal says."""
        self.sync_legacy_banner()
        self._sync_new_menu()
        self._sync_tab_menu()
        self.sidebar.apply_families()
        if self._preferences is not None:
            self._preferences.apply_families()
        for index in range(self.tab_view.get_n_pages()):
            tab = self.tab_view.get_nth_page(index).get_child()
            if isinstance(tab, TerminalTab):
                tab.apply_families()

    def reach_link_lost(self) -> None:
        """The link went, and with it what this device lent each tab's
        session: every Client access chip says so."""
        for index in range(self.tab_view.get_n_pages()):
            tab = self.tab_view.get_nth_page(index).get_child()
            if isinstance(tab, TerminalTab):
                tab.reach_link_lost()

    def sync_lent(self) -> None:
        """What this device lends some session moved (`ReachClient.on_change`,
        the store's rows told already): the sidebar's rows for sessions with
        no id yet, which have no item to hear it from, and the open tabs'
        chips."""
        self.sidebar.sync_lent()
        for index in range(self.tab_view.get_n_pages()):
            tab = self.tab_view.get_nth_page(index).get_child()
            if isinstance(tab, TerminalTab):
                tab.sync_reach()

    def _lent_tooltip(self, row_id: str) -> str:
        """What a sidebar row's mark says the session may do here."""
        client = getattr(self.get_application(), "reach_client", None)
        if client is None:
            return ""
        states = [client.state(pty) for pty in self.store.lent_ptys(row_id)]
        return "\n".join(dict.fromkeys(filter(None, map(reachstatus.lent_sentences, states))))

    def _stop_client_access(self, row_id: str) -> None:
        """A row's *Stop Client Access*: everything this device lends the
        session is taken back, whether or not a tab shows it, and a command
        it runs here ends. That session alone: one it started keeps what it
        has, so a toast says how many others are lent something still."""
        app = self.get_application()
        if not hasattr(app, "take_back_access"):
            return
        app.take_back_access(self.store.lent_ptys(row_id))
        # (Off the client's own records: the rows hear of the stop in a moment.)
        if others := self.store.lent_sessions(app.reach_client.lent()):
            self.show_toast(
                _("Other sessions that still have access to this computer: {n}").format(n=others)
            )

    def sync_legacy_banner(self) -> None:
        """Say so when the last hello is a pre-family Collins service's, which
        a package upgrade leaves running (spec D18): every family stays hidden,
        and this is the way out. It goes with the next hello that lists one."""
        self._banner_legacy = apilink.predates_families()
        self._sync_service_banner()

    def sync_version_banner(self) -> None:
        """Raise the orange banner when the last hello is a Collins
        service of another version than this window's (`versionmismatch`);
        lower it otherwise. It speaks for the hello it was read off, so it
        is lowered while the service banner says that hello no longer
        stands (reconnecting, a restart pending, a remote that speaks
        another protocol): `_sync_service_banner` calls this on every
        change. On this machine's service the button is *Restart service*
        when the service is the older one, or the two run different commits
        of one version (`buildinfo.own_build`: a debug checkout, an
        install-service.sh stamp; the words name reopening the window too,
        since builds have no order), and a restart is served; on a
        remote, where neither a restart nor a reopen changes a version, the
        words only name both and the button dismisses the pair."""
        banner = getattr(self, "version_banner", None)
        if banner is None:
            return
        service = apilink.collins_service_version()
        service_build = apilink.collins_service_build() or ""
        window_build = buildinfo.own_build() or ""
        verdict = versionmismatch.compare(service, __version__, service_build, window_build)
        app = self.get_application()
        remote = app.connection_label() if hasattr(app, "connection_label") else ""
        pair = (remote, service, __version__, service_build, window_build)
        if (
            verdict is None
            or self._banner_reconnecting
            or self._banner_mismatch
            or self._banner_restart_pending
            or pair == self._version_dismissed
        ):
            banner.set_revealed(False)
            return
        banner.set_title(versionmismatch.banner_words(
            verdict, service, __version__, remote=remote,
            service_build=service_build, window_build=window_build))
        if remote:
            label = _("Dismiss")
        elif verdict in versionmismatch.RESTART_HELPS and apilink.serves_restart():
            label = _("Restart service")
        else:
            label = None
        banner.set_button_label(label)
        self._version_pair = pair
        banner.set_revealed(True)

    def _on_version_banner_button(self, _banner) -> None:
        if self._version_pair[0]:
            self._version_dismissed = self._version_pair
            self.sync_version_banner()
        else:
            self._ask_restart_service()

    def _legacy_banner_title(self) -> str:
        app = self.get_application()
        label = app.connection_label() if hasattr(app, "connection_label") else ""
        default_id = app is not None and app.get_application_id() == APP_ID
        return quitrules.legacy_banner_words(remote=bool(label), default_id=default_id)

    def set_reconnecting(self, reconnecting: bool, name: str = "", detail: str = "") -> None:
        """Raise or lower the reconnect banner (`App._on_connection_state`).
        *name* is a remote connection's ("Reconnecting to <name>", §3.24),
        "" for the local service; *detail* the last reason given (ssh's
        last line), shown after it."""
        self._banner_reconnecting = bool(reconnecting)
        self._banner_name = name or ""
        self._banner_detail = detail or ""
        self._sync_service_banner()

    def set_restart_pending(self, pending: bool) -> None:
        """Say "Restarting when idle", with Cancel, in the reconnect
        banner's place (`App.restart_service`)."""
        self._banner_restart_pending = bool(pending)
        self._sync_service_banner()

    def set_mismatch(self, name: str) -> None:
        """A remote service that speaks another protocol, with the dialog
        answered Cancel (§3.24): nothing is connected, so say so in the
        banner with a *Connect to…* button; "" lowers it."""
        self._banner_mismatch = name or ""
        self._sync_service_banner()

    def _sync_service_banner(self) -> None:
        self.sync_version_banner()
        banner = getattr(self, "reconnect_banner", None)
        if banner is None:
            return
        if self._banner_reconnecting:
            name = getattr(self, "_banner_name", "")
            if name:
                detail = getattr(self, "_banner_detail", "")
                if detail:
                    title = _("Reconnecting to {name}: {detail}").format(name=name, detail=detail)
                else:
                    title = _("Reconnecting to {name}").format(name=name)
                banner.set_title(title)
            else:
                banner.set_title(_("Reconnecting to the Collins service"))
            banner.set_button_label(None)
            banner.set_revealed(True)
        elif self._banner_mismatch:
            banner.set_title(_("{name} speaks another protocol; nothing is connected").format(
                name=self._banner_mismatch))
            banner.set_button_label(_("Connect to…"))
            banner.set_revealed(True)
        elif self._banner_restart_pending:
            banner.set_title(_("Restarting when idle"))
            banner.set_button_label(_("Cancel"))
            banner.set_revealed(True)
        elif self._banner_legacy:
            banner.set_title(self._legacy_banner_title())
            banner.set_button_label(_("Restart service"))
            banner.set_revealed(True)
        else:
            banner.set_revealed(False)

    def _on_banner_button(self, _banner) -> None:
        app = self.get_application()
        if self._banner_mismatch and not self._banner_reconnecting:
            self._open_connect_dialog()
            return
        if self._banner_restart_pending and hasattr(app, "cancel_service_restart"):
            app.cancel_service_restart()
            return
        if self._banner_legacy:
            self._ask_restart_service()

    def close_panel_ptys(self) -> None:
        """The app is quitting: every tab still here lets its panel shells go
        (`TerminalTab.close_panel_ptys`), which run on as the agents do."""
        for i in range(self.tab_view.get_n_pages()):
            tab = self.tab_view.get_nth_page(i).get_child()
            if isinstance(tab, TerminalTab):
                try:
                    tab.close_panel_ptys()
                except Exception:
                    log.exception("a tab's panel shells did not close")

    def reattach_tabs(self) -> None:
        """The link came back: every tab re-attaches its pty and its panel
        shells theirs (spec §3.20)."""
        for i in range(self.tab_view.get_n_pages()):
            tab = self.tab_view.get_nth_page(i).get_child()
            if not isinstance(tab, TerminalTab):
                continue
            try:
                tab.reattach()
            except Exception:
                log.exception("a tab failed to reattach")
            # With the link down no client showed the session: its agent, or
            # another device, may have opened terminals or used one. Asked
            # before the shells attach, which spends the mark on the latter.
            try:
                if tab.keeps_shells():
                    tab.find_live_shells()
            except Exception:
                log.exception("a tab failed to find its shells again")
            for shell in tab.panel_shells():
                try:
                    shell.reattach()
                except Exception:
                    log.exception("a panel shell failed to reattach")
        self._resync_statuses()

    def _resync_statuses(self) -> None:
        """Say again what this window shows (D29: a row's `status` is what a
        person did at a client's screen, kept on the service's items in
        memory). A service that restarted under the tabs (PR-3.6) starts
        every row blank and knows nothing of the tabs it adopted the ptys
        of, so the sidebar's "open" rows and the footer's count would stay
        lost; a reconnect to the same service finds nothing to change.
        Differences only, so it runs on every store refresh too: the
        restarted service sends no rows until its first scan has landed
        (storefeed.subscribe), and the window reconnects as soon as it
        listens, so on a large projects directory the reattach finds an
        empty mirror and the rows come later (V5-S1)."""
        rows = set(self._pages)
        rows.update(sid for sid in self.store.row_ids() if self._is_detached(sid))
        for row_id in rows:
            item = self.store.get_item(row_id)
            if item is None or item.status == self._row_status(row_id):
                continue
            try:
                self._sync_status(row_id)
            except Exception:
                log.exception("a row's status did not resync")

    def _save_panel_data(self, closing: bool = True) -> None:
        """Save what every tab of this window holds. *closing*: the tabs go
        with it; off for a hide, which they live through."""
        for i in range(self.tab_view.get_n_pages()):
            page = self.tab_view.get_nth_page(i)
            tab = page.get_child()
            if isinstance(tab, TerminalTab):
                # A new-chat screen's draft first: it files the panel history
                # under the draft id, which the generic save below then reuses.
                self._save_new_chat_draft(tab, page)
                if closing:
                    tab.settle_front()
                tab.save_panel_history()
                self._save_panel_layout(tab)
                self._save_editor_state(tab)
                self._save_composer_draft(tab, closing)

    def _save_panel_layout(self, tab: TerminalTab) -> None:
        """Persist the tab's dock layout for its session. A tab that never
        used the panel leaves the session's saved layout alone."""
        if tab.fork or not tab.session_id:
            return
        layout = tab.capture_panel_layout()
        if layout is not None:
            self.state.set_panel_layout(tab.session_id, layout)

    def _save_editor_state(self, tab: TerminalTab) -> None:
        """Persist the tab's editor open/width/files for its session. A tab
        that never used the editor leaves the session's saved state alone."""
        if tab.fork or not tab.session_id:
            return
        state = tab.capture_editor_state()
        if state is not None:
            self.state.set_editor_state(tab.session_id, state)

    def _save_composer_draft(self, tab: TerminalTab, closing: bool = True) -> None:
        """Persist the tab's unsent prompt for its session — the draft in an
        open composer included, which is the one nothing else would catch:
        the window going away doesn't close the panel, so that text has
        never been through a stash.

        Unlike the layout and editor saves above, an empty answer is written
        (as a deletion): a draft that has been sent, or taken back into the
        agent's own input box, must not be waiting on the next launch.

        A session with no id, or a fork, has nowhere to file it: when the tab
        is *closing*, however it goes, it becomes a new chat's draft."""
        if tab.fork or not tab.session_id:
            if closing:
                self._keep_orphan_draft(tab)
            return
        self.state.set_session_draft(tab.session_id, tab.capture_composer_draft())
        # A close: the draft goes to the service now, not after the
        # mirror's debounce (remotestate).
        self.state.flush_drafts(tab.session_id)

    def _busy_tab_count(self) -> int:
        """Tabs that make quitting a question: an agent owning its terminal,
        or a command running in a terminal panel that the quit would end
        (`_panel_ends`; the dialog has to say so, and its heading counts the
        agents alone). An unstarted New Thread (empty input box, first
        prompt never sent) has nothing going on, so it doesn't count — and a
        quit with only such tabs open takes _on_close_request's nothing-busy
        fast path, which releases its pty (quitrules: nothing to keep) rather
        than detaching it to run on in the service or draining it through a
        graceful exit."""
        count = 0
        for i in range(self.tab_view.get_n_pages()):
            tab = self.tab_view.get_nth_page(i).get_child()
            if isinstance(tab, TerminalTab) and (
                (tab.has_running_command() and not tab.unstarted_thread())
                or self._panel_ends(tab)
            ):
                count += 1
        return count

    def _agent_busy_count(self) -> int:
        """The sessions that keep running after a quit: tabs whose agent
        owns its terminal (an unstarted New Thread aside) — the quit
        dialog's heading, which a tab busy only in its panel must not
        count (`quitrules.quit_heading`)."""
        return sum(
            1 for tab in self._terminal_tabs()
            if tab.has_running_command() and not tab.unstarted_thread()
        )

    def _panel_busy(self) -> bool:
        """Whether a command runs in any tab's terminal panel: the quit
        dialog names it (`quitrules.quit_body`)."""
        return any(tab.panel_has_running_command() for tab in self._terminal_tabs())

    def _panel_ends(self, tab: TerminalTab, behavior: str | None = None) -> bool:
        """Whether quitting now would end a command running in *tab*'s
        terminal panel: its shells go with the tab where nothing keeps them
        (`TerminalTab.keeps_panel_commands`), and with a session the quit ends.
        *behavior* is the quit's, the one being asked for by default."""
        if behavior is None:
            stored = self.state.get_setting("quit_with_running_sessions")
            behavior = "detach" if self._quit_detach else stored
        outlives = tab.keeps_panel_commands() and self._quit_fate(tab, behavior) == quitrules.DETACH
        return not outlives and tab.panel_has_running_command()

    def _editor_dirty_total(self) -> int:
        """Unsaved editor buffers across every tab — counted separately from
        `_busy_tab_count` (which is about running commands) so its number
        keeps meaning "active sessions". Each concern gets its own dialog:
        the editor's Save Changes? first, then the sessions confirm."""
        total = 0
        for i in range(self.tab_view.get_n_pages()):
            tab = self.tab_view.get_nth_page(i).get_child()
            if isinstance(tab, TerminalTab):
                total += tab.editor_dirty_count()
        return total

    def _ask_save_editors(self, tabs: list[TerminalTab], on_proceed, on_cancel=None) -> None:
        """Gate a close on the dirty editor buffers in `tabs` with the Save /
        Don't Save / Cancel dialog. Nothing dirty proceeds straight through.
        Cancel aborts the whole action that asked — the close, exit, detach
        or quit — never just the save. Save proceeds only once every buffer
        has actually written out; a failed save cancels instead, with the
        pane's banner naming the file that refused."""
        dirty_tabs = [tab for tab in tabs if tab.editor_dirty_count()]
        names = [name for tab in dirty_tabs for name in tab.editor_dirty_names()]
        if not names:
            on_proceed()
            return
        if len(names) == 1:
            body = _(
                "“{name}” contains unsaved changes. "
                "Changes which are not saved will be permanently lost."
            ).format(name=names[0])
        else:
            body = _(
                "{n} files contain unsaved changes. "
                "Changes which are not saved will be permanently lost."
            ).format(n=len(names))

        def save_all() -> None:
            state = {"left": len(dirty_tabs), "ok": True}

            def done(success: bool) -> None:
                state["ok"] = state["ok"] and success
                state["left"] -= 1
                if state["left"] == 0:
                    if state["ok"]:
                        on_proceed()
                    elif on_cancel is not None:
                        on_cancel()

            for tab in dirty_tabs:
                tab.editor_save_all(done)

        dialogs.save_changes_dialog(self, body, save_all, on_proceed, on_cancel)

    def _begin_quit_flow(self) -> None:
        """Window close with something to lose. The editor's Save Changes?
        question comes first, as its own dialog (Save / Don't Save / Cancel);
        the active-sessions confirm follows only if agents are still busy.
        Cancelling either dialog keeps the window open."""
        self._quit_asking = True
        explicit_quit = self._quit_requested  # captured: the dialogs are async
        detach = self._quit_detach
        tabs = []
        for i in range(self.tab_view.get_n_pages()):
            tab = self.tab_view.get_nth_page(i).get_child()
            if isinstance(tab, TerminalTab):
                tabs.append(tab)

        def after_editor() -> None:
            busy = self._busy_tab_count()
            if busy:
                self._confirm_quit(busy, explicit_quit, detach)
                return
            # Nothing running, and the buffers are saved or their loss agreed
            # to: reissue the close, waving it past the editor check once.
            self._quit_asking = False
            self._editor_quit_ok = True
            self.close()

        def cancelled() -> None:
            self._quit_asking = False
            self._quit_detach = False

        self._ask_save_editors(tabs, after_editor, cancelled)

    def _confirm_quit(self, busy: int, explicit_quit: bool = False, detach: bool = False) -> None:
        self._quit_asking = True

        def do_quit() -> None:
            self._quit_asking = False
            self._quitting = True
            # The window-level dialog already covered every tab: don't let
            # each one ask again. Agents still get their graceful exit;
            # unsaved editor
            # buffers were already saved — or given up — in _begin_quit_flow's
            # Save Changes? step before this dialog appeared.
            pages = [self.tab_view.get_nth_page(i) for i in range(self.tab_view.get_n_pages())]
            for page in pages:
                self._close_ok.add(page)
            # _on_close_page reissues the window close once the last tab drains
            # (immediately, if every close completes synchronously).
            self._close_all_tabs()

        def do_hide() -> None:
            self._quit_asking = False
            self._quit_detach = False
            self._hide_window()

        def do_detach() -> None:
            # Plain Quit (§3.21, D30): nothing is asked of any agent. The
            # open tabs are recorded (open_tabs brings each back at the next
            # launch), then every tab detaches and its session keeps running
            # in the Collins service — except a page already mid-close (a
            # graceful exit), which drains as do_quit's do,
            # and a shell whose CLI has exited or an unstarted New Thread,
            # which end (quitrules). _on_close_page reissues the window
            # close once the last page is gone.
            self._quit_asking = False
            self._quitting = True
            self._close_for_good()
            pages = [self.tab_view.get_nth_page(i) for i in range(self.tab_view.get_n_pages())]
            for page in pages:
                self._close_ok.add(page)
                tab = page.get_child()
                if not isinstance(tab, TerminalTab) or self._page_settling(page):
                    continue
                fate = self._quit_fate(tab, "detach")
                if fate == quitrules.DETACH:
                    self._detached_pages.add(page)
                elif fate == quitrules.RELEASE:
                    # An unstarted thread, or a shell left after its CLI:
                    # torn down with the window, no graceful drain.
                    self._confirmed_closes.add(page)
            if not pages:
                GLib.idle_add(self.close, priority=GLib.PRIORITY_DEFAULT)
                return
            for page in pages:
                self.tab_view.close_page(page)

        behavior = self.state.get_setting("quit_with_running_sessions")
        # Whether every panel's running command outlives a plain Quit.
        keeps_shells = not any(self._panel_ends(tab, "detach") for tab in self._terminal_tabs())
        if detach and keeps_shells:
            # The status icon's Quit: the sessions run on in the service, so
            # there is nothing to ask — whatever the setting says. A command
            # in a terminal panel that would end with its tab still gets the
            # dialog below, whatever the setting says too.
            do_detach()
            return
        if not detach and behavior == "exit":
            do_quit()
            return
        # "background" is what an older build stored for handing every
        # session to /bg: keeping them running is a detach now.
        if not detach and behavior in ("detach", "background"):
            do_detach()
            return
        # "ask" — or "hide" during an explicit app.quit, which never hides
        # silently: the dialog offers all the answers instead. The words
        # are quitrules' (GTK-free): the heading counts the agents alone
        # (*busy* counts a tab busy only in its panel too), and the body
        # names a panel's running command: whether it runs on with its
        # session, or Quit ends it with its tab as Stop Sessions does.
        app = self.get_application()
        other_windows = any(
            isinstance(w, MainWindow) and w is not self and not w.closed_for_good
            for w in (app.get_windows() if app is not None else [])
        )
        first_notice = not self.state.get_setting("quit_notice_shown")
        heading = quitrules.quit_heading(self._agent_busy_count(), self._panel_busy())
        body = quitrules.quit_body(
            other_windows=other_windows,
            panel_busy=self._panel_busy(),
            keeps_shells=keeps_shells,
            tray_present=bool(getattr(app, "tray_host_present", False)),
            first_notice=first_notice,
            lent=self.store.lent_sessions(),
        )
        if first_notice:
            # Once per device: the icon going is no sign the agents did.
            self.state.set_setting("quit_notice_shown", True)

        def answered(response: str) -> None:
            if response == "quit":
                do_detach()
            elif response == "stop":
                do_quit()
            elif response == "hide":
                do_hide()
            else:
                self._quit_asking = False
                self._quit_detach = False

        dialogs.answer_dialog(
            self,
            heading,
            body,
            [
                ("hide", _("Keep Running (Hide Window)"), ""),
                ("stop", _("Stop Sessions and Quit"), "destructive"),
                ("quit", _("Quit"), "suggested"),
            ],
            answered,
            default_response="quit",
            keys={"q": "quit", "s": "stop", "k": "hide", "c": "cancel"},
        )

    # -- sidebar width persistence -------------------------------------------

    def _schedule_save_sidebar_width(self, *_args) -> None:
        if not self.sidebar.get_visible():
            return  # don't persist the collapsed position
        if self._sidebar_width_save_source is not None:
            GLib.source_remove(self._sidebar_width_save_source)
        self._sidebar_width_save_source = GLib.timeout_add(600, self._save_sidebar_width)

    def _save_sidebar_width(self) -> bool:
        self._sidebar_width_save_source = None
        position = self.split.get_position()
        if position >= 150:
            self.state.set_setting("sidebar_width", position)
        return GLib.SOURCE_REMOVE

    # -- actions / shortcuts -------------------------------------------------

    def _install_actions(self) -> None:
        plain = {
            "refresh": lambda *_: self._refresh_everything(),
            "new-session": lambda *_: self._new_session(),
            "new-session-in-chats": lambda *_: self._new_session_in_chats(),
            "preferences": lambda *_: self._show_preferences(),
            "keyboard-bindings": lambda *_: self._show_keyboard_bindings(),
            "mcp-servers": lambda *_: dialogs.mcp_browser_dialog(self),
            # No default accelerator: Ctrl+K is the keyboard way to a session
            # and Ctrl+Shift+F is held back for a future session-content
            # search. The sidebar's search button remains; the action stays
            # for custom keybindings.
            "focus-search": lambda *_: self.sidebar.focus_search(),
            "close-tab": lambda *_: self._close_panel_page_or_tab(),
            "next-tab": lambda *_: self.tab_view.select_next_page(),
            "prev-tab": lambda *_: self.tab_view.select_previous_page(),
            "about": lambda *_: self._show_about(),
            "quick-switch": lambda *_: self._quick_switch(),
            "rename-tab": lambda *_: self._rename_tab(),
            "set-tab-emoji": lambda *_: self._set_tab_emoji(),
            "toggle-tab-emoji": lambda *_: self._toggle_tab_emoji(),
            "open-session-file": lambda *_: self._open_session_file(),
            "add-project": lambda *_: self._choose_add_project_folder(),
            "clone-project": lambda *_: self._show_clone_dialog(),
            "copy-tab-session-id": lambda *_: self._copy_tab_session_id(),
            "tab-environment": lambda *_: self._show_tab_environment(),
            "close-menu-tab": lambda *_: self._close_menu_tab(),
            "toggle-panel": lambda *_: self._toggle_panel(),
            # Ctrl+; — the tab row's rotate button, from the keyboard.
            "rotate-panel-page": lambda *_: self._rotate_panel_page(),
            "clear-panel": lambda *_: self._clear_panel(),
            "toggle-composer": lambda *_: self._toggle_composer(),
            "toggle-attachments": lambda *_: self._toggle_attachments(),
            "toggle-git": lambda *_: self._toggle_git(),
            "open-pr-page": lambda *_: self._open_pr_page(),
            # Deliberately no default accelerator or menu surface: the
            # dock's visible affordances (per-tab drag handles, drop
            # zones) cover moving, and Ctrl+; rotates a single tab; these
            # exist for custom keybindings.
            "swap-panel": lambda *_: self._swap_panel(),
            "move-panel-page": lambda *_: self._move_panel_page(),
            "toggle-editor": lambda *_: self._toggle_editor(),
            "editor-save": lambda *_: self._editor_save(),
            "focus-editor": lambda *_: self._focus_editor(),
            "quick-open": lambda *_: self._quick_open_file(),
            "toggle-sidebar": lambda *_: self.sidebar.set_visible(
                not self.sidebar.get_visible()
            ),
            # Ctrl+Shift+B — the header bell, from the keyboard; the sheet
            # follows the button through their binding.
            "toggle-notifications": lambda *_: self.notify_bell.button.set_active(
                not self.notify_bell.button.get_active()
            ),
            "trash-archived": lambda *_: self._trash_archived(),
            "stop-archived-running": lambda *_: self._stop_archived_running(),
            "install-desktop": lambda *_: self._install_desktop_entry(),
            "add-package-repo": lambda *_: self._add_package_repo(),
            # Reached from the menu on the debug build only ("Show NUX
            # (debug)", see SessionSidebar.offer_debug_items); the action
            # exists everywhere, like the other menu-only ones, so a custom
            # keybinding can name it.
            "show-welcome": lambda *_: self._show_welcome(),
            "archive-current-session": lambda *_: self._archive_current_session(),
            # Never disabled, even with nothing to undo: its shortcut must
            # always land here and be swallowed — a shortcut whose action is
            # disabled falls through, and Ctrl+Shift+Z falling through to a
            # terminal would type into the agent (see _install_shortcuts).
            "undo-archive": lambda *_: self._undo_archive_now(),
            # The app menu's *Restart service* (§3.21).
            "restart-service": lambda *_: self._ask_restart_service(),
            # The app menu's *Connect to…* (§3.24): the connections dialog.
            "connect-to": lambda *_: self._open_connect_dialog(),
        }
        for name, callback in plain.items():
            action = Gio.SimpleAction(name=name)
            action.connect("activate", callback)
            self.add_action(action)

        # Greyed out until something is actually archived; kept in sync on
        # every store refresh (archiving/restoring goes through one).
        self._trash_archived_action = self.lookup_action("trash-archived")
        self._sync_trash_archived_action()

        per_session = {
            "new-session-provider": lambda _a, p: self._choose_new_session_folder(
                get_provider(p.get_string())
            ),
            "new-session-in": lambda _a, p: self._start_new_session(p.get_string()),
            # One-off launch the other way around: whatever the target
            # project's effective worktree choice is, use the opposite —
            # without touching the setting or the project's pin.
            "new-session-in-inverted": lambda _a, p: self._start_new_session(
                p.get_string(), worktree=not self._worktree_for_new_session(p.get_string())
            ),
            "new-chat-provider": lambda _a, p: self._new_chat_session_target(p.get_string()),
            "continue-session": lambda _a, p: self._continue_session(get_provider(p.get_string())),
            "open-session": self._on_open_action,
            "open-session-new-window": self._on_open_new_window,
            "move-session-new-window": self._on_move_session_new_window,
            "new-session-in-new-window": self._on_new_session_new_window,
            "fork-session": self._on_fork_action,
            "replay-session": self._on_replay_action,
            "resume-chat": self._on_resume_chat_action,
            "delete-session": self._on_delete_session,
            "open-ghostty": self._on_open_ghostty,
            "rename-session": self._on_rename_action,
            "rename-to-pr": self._on_rename_to_pr,
            "repair-session": self._on_repair_action,
            "regenerate-name": lambda _a, p: self.store.regenerate_name(p.get_string()),
            "toggle-favorite": lambda _a, p: self.store.toggle_favorite(p.get_string()),
            "copy-session-id": lambda _a, p: self.get_clipboard().set(p.get_string()),
            "reveal-transcript": self._on_reveal_transcript,
            "export-session": self._on_export_session,
            "session-details": self._on_session_details,
            "session-environment": lambda _a, p: self._show_environment(p.get_string()),
            "stop-session": lambda _a, p: self._stop_session(p.get_string()),
            "stop-client-access": lambda _a, p: self._stop_client_access(p.get_string()),
            "archive-session": self._on_archive_session,
            # Archive, never restore: what a landed "Merge and archive" asks
            # for (see archive_session), which the sidebar's toggle can't be.
            "archive-session-now": lambda _a, p: self.archive_session(p.get_string()),
            "archive-project": self._on_archive_project,
            "generate-icon": self._on_generate_icon,
            "forget-project": lambda _a, p: self.store.forget_project(p.get_string()),
            "trash-session": self._on_trash_session,
            "open-folder": self._on_open_folder,
            "open-folder-terminal": self._on_open_folder_terminal,
            "open-github": self._on_open_github,
            "git-pull": self._on_git_pull,
            # The Keyboard Bindings dialog opened on one of its groups (a
            # keybindings.GROUP_* id): what a page's `?` fires.
            "keyboard-bindings-group": lambda _a, p: self._show_keyboard_bindings(p.get_string()),
        }
        for name, callback in per_session.items():
            action = Gio.SimpleAction(name=name, parameter_type=GLib.VariantType("s"))
            action.connect("activate", callback)
            self.add_action(action)

        # (project root, branch): the branch the menu named is the one that
        # gets checked out, so a menu built a moment before can't act on a
        # remote HEAD that moved under it. The sidebar arms the enabled flag
        # per menu (see Sidebar._set_window_action_enabled).
        checkout = Gio.SimpleAction(name="git-checkout", parameter_type=GLib.VariantType("(ss)"))
        checkout.connect("activate", self._on_git_checkout)
        self.add_action(checkout)

        # (path, line, col) with line/col 1-based and 0 meaning "no cursor" —
        # clicked file references carry a position, tool chips and the
        # lightbox handoff pass zeros.
        open_in_editor = Gio.SimpleAction(
            name="open-in-editor", parameter_type=GLib.VariantType("(sii)")
        )
        open_in_editor.connect("activate", self._on_open_in_editor)
        self.add_action(open_in_editor)
        # The same, for a remote window's clicked link to a file no tab's
        # project holds: it opens read-only in the current tab's editor
        # instead of nowhere (the default app is a local extra).
        view_in_editor = Gio.SimpleAction(
            name="view-in-editor", parameter_type=GLib.VariantType("(sii)")
        )
        view_in_editor.connect("activate", self._on_view_in_editor)
        self.add_action(view_in_editor)

        # (setting key, value) from the git page's keys and header menu (the
        # native viewer's layout, line numbers, wrap, hide whitespace):
        # written to the settings and fanned out like a Preferences change,
        # so every open page follows. Keys outside the page's own four are
        # ignored.
        git_option = Gio.SimpleAction(name="git-option", parameter_type=GLib.VariantType("(sv)"))
        git_option.connect("activate", self._on_git_option)
        self.add_action(git_option)

        # The two-part targets: (desktop-file ID, folder), and the session plus
        # the prompt a row's PR menu wants typed into it.
        open_folder_app = Gio.SimpleAction(
            name="open-folder-app", parameter_type=GLib.VariantType("(ss)")
        )
        open_folder_app.connect("activate", self._on_open_folder_app)
        self.add_action(open_folder_app)

        # The Caffeine button's context menu: the picked duration's key.
        caffeine_timer = Gio.SimpleAction(
            name="caffeine-timer", parameter_type=GLib.VariantType("s")
        )
        caffeine_timer.connect("activate", self._on_caffeine_timer)
        self.add_action(caffeine_timer)

        # Until idle is the one duration the menu can show as picked: it is the
        # mode the app keeps a name for (the clock options only leave a
        # deadline behind, and the header countdown is where those show
        # themselves). Its tick doubles as the off switch — ticking a running
        # Until idle off is the same as clicking the button.
        self._caffeine_idle_action = Gio.SimpleAction.new_stateful(
            "caffeine-until-idle", None, GLib.Variant.new_boolean(False)
        )
        self._caffeine_idle_action.connect("activate", self._on_caffeine_until_idle)
        self.add_action(self._caffeine_idle_action)

        # …and the same menu's checkbox for the keep-the-screen-on setting,
        # which Preferences also offers. Its state is refreshed from the
        # setting each time the menu opens, so another window (or the
        # Preferences dialog) changing it can't leave this one showing a
        # stale tick.
        self._caffeine_screen_action = Gio.SimpleAction.new_stateful(
            "caffeine-screen",
            None,
            GLib.Variant.new_boolean(bool(self.state.get_setting("caffeine_keep_screen_on"))),
        )
        self._caffeine_screen_action.connect("activate", self._on_caffeine_screen)
        self.add_action(self._caffeine_screen_action)

        send_prompt = Gio.SimpleAction(
            name="send-prompt", parameter_type=GLib.VariantType("(ss)")
        )
        send_prompt.connect("activate", lambda _a, p: self._send_prompt(*p.unpack()))
        self.add_action(send_prompt)

        view_pr = Gio.SimpleAction(
            name="view-pr", parameter_type=GLib.VariantType("(ssb)")
        )
        view_pr.connect("activate", lambda _a, p: self.view_pr(*p.unpack()))
        self.add_action(view_pr)

        show_archived = Gio.SimpleAction.new_stateful(
            "show-archived", None, GLib.Variant.new_boolean(False)
        )
        show_archived.connect("change-state", self._on_show_archived)
        self.add_action(show_archived)

        select_sessions = Gio.SimpleAction.new_stateful(
            "select-sessions", None, GLib.Variant.new_boolean(False)
        )
        select_sessions.connect("change-state", self._on_select_sessions)
        self.add_action(select_sessions)

    def _refresh_everything(self) -> None:
        """What the sidebar's refresh button does: re-read the sessions, and
        re-read the pull requests behind the marks on their rows.

        Two independent passes, deliberately not chained: the scan is a
        filesystem walk that lands in a blink and reorders the list, the sweep
        is `gh` over every session it lists and takes as long as GitHub does.
        Waiting for the second before showing the first would make the button
        feel broken.
        """
        self.store.refresh(force_rebuild=True)
        self.sidebar.refresh_pull_requests()

    def _install_shortcuts(self) -> None:
        """The window's `win.*` chords, from the keybindings catalogue with
        the user's overrides applied. Capture phase, so a chord the window
        claims never reaches a terminal: every Ctrl+letter bound here is one
        the agent's own input box never sees again. The defaults' reasoning
        — punctuation for the panel chords because Ctrl+L is the input box's
        clear-screen, function keys for the surfaces beside the terminal —
        is in keybindings.BINDINGS, next to the chords themselves.
        """
        self._shortcut_controller = keymap.shortcut_controller(
            self.state.get_setting(keybindings.SETTING), "win", Gtk.PropagationPhase.CAPTURE
        )
        self.add_controller(self._shortcut_controller)

    def reinstall_shortcuts(self) -> None:
        """Rebuild the window's chords after the keybindings setting changed
        (see CollinsApp.apply_keybindings). The editor and terminal chords
        live on the tabs and follow through apply_settings."""
        self.remove_controller(self._shortcut_controller)
        self._install_shortcuts()

    def _suspend_shortcuts(self, suspended: bool) -> None:
        """Take every chord off while the Keyboard Bindings dialog records
        one — the capture dialog sits inside this window, and Ctrl+W has to
        arrive there as a key, not as close-tab. The application's table
        goes too: Ctrl+Q should be recordable, not acted on."""
        app = self.get_application()
        if suspended:
            self.remove_controller(self._shortcut_controller)
            for action in keybindings.BY_ACTION:
                if action.startswith("app."):
                    app.set_accels_for_action(action, [])
        else:
            self.add_controller(self._shortcut_controller)
            keymap.apply_app_accels(app, self.state.get_setting(keybindings.SETTING))

    def _show_keyboard_bindings(self, group: str | None = None) -> None:
        KeyboardBindingsDialog(
            self.state, self._apply_keybindings, self._suspend_shortcuts, group=group
        ).present(self)

    def _apply_keybindings(self) -> None:
        # Through the app, which re-applies to every window; hasattr rather
        # than isinstance because window.py can't import App (app.py
        # imports this module) — the same shape as apply_preferences.
        app = self.get_application()
        if hasattr(app, "apply_keybindings"):
            app.apply_keybindings()
        else:
            keybindings.set_current(self.state.get_setting(keybindings.SETTING))
            self.reinstall_shortcuts()
        self._apply_settings_to_tabs()

    # -- sidebar signal handlers -------------------------------------------------

    def _on_sidebar_open(self, _sidebar, item: SessionItem, fork: bool) -> None:
        self.open_session(item.session, fork=fork)

    def _on_sidebar_open_many(self, _sidebar, items: list[SessionItem]) -> None:
        for item in items:
            self.open_session(item.session)

    def _on_sidebar_trash_many(self, _sidebar, items: list[SessionItem]) -> None:
        names = {item.session_id: item.display_name for item in items}
        keep = self._keep_projects_check(list(names))
        self._ask_remove(
            names,
            _("Move {n} transcript(s) to trash?").format(n=len(items)),
            _("The files are moved to the trash and can be restored."),
            _("Move to Trash"),
            keep,
            self.store.trash_many,
            lambda errors: self._show_remove_errors(names, errors),
        )

    def _on_sidebar_archive_many(self, _sidebar, items: list[SessionItem]) -> None:
        session_ids = [item.session_id for item in items]
        if len(session_ids) == 1 and not self.state.is_archived(session_ids[0]):
            self._archive_session(session_ids[0])  # one is one, however it was picked
            return

        def archive(session_ids: list[str], stopped: list[str]) -> None:
            self.store.archive_many(session_ids)
            self._offer_undo(session_ids, stopped)

        if len(items) == 1:
            heading = _("Stop and archive this session?")
        else:
            heading = _("Archive {n} sessions?").format(n=len(items))
        self._archive_several(heading, session_ids, [], archive)

    # -- putting sessions away: what is asked, and what is closed ----------------

    def _row_page(self, session_id: str) -> Adw.TabPage | None:
        """This window's tab of what a gesture on the session's row ends: the
        ids the row speaks for (`RemoteStore.own_chain`), newest first. Not
        `_page_for`, which also finds the tab of a session with its own row."""
        return next(
            (
                page
                for sid in reversed(self.store.own_chain(session_id))
                if (page := self._pages.get(sid)) is not None
            ),
            None,
        )

    def _put_away_pages(self, session_ids: list[str], ptys: list[int]) -> list[Adw.TabPage]:
        """This window's tabs of the sessions a gesture puts away, and of the
        agent ptys *ptys* it ends besides."""
        running = [pty for sid in session_ids if (pty := self.store.pty_for(sid)) is not None]
        pages: list[Adw.TabPage] = []
        for page in (*map(self._row_page, session_ids), *map(self._page_for_pty, [*running, *ptys])):
            if page is not None and page not in pages:
                pages.append(page)
        return pages

    def _row_working(self, session_id: str) -> bool:
        """Whether the service runs this row's session and it works right now."""
        return self.store.pty_for(session_id) is not None and any(
            map(self.store.is_busy, self.store.own_chain(session_id))
        )

    def _running_counts(self, session_ids: list[str]) -> tuple[int, int]:
        return archiverules.running_counts(
            archiverules.Row(self.store.pty_for(sid) is not None, self._row_working(sid))
            for sid in session_ids
        )

    @staticmethod
    def _panel_sentence(pages: list[Adw.TabPage]) -> str:
        """What a gesture that closes *pages* does to a command in their
        terminal panels; "" when none runs."""
        for page in pages:
            tab = page.get_child()
            if isinstance(tab, TerminalTab) and tab.panel_has_running_command():
                return _("A command is still running in a terminal panel and will be terminated.")
        return ""

    def _save_then_close(
        self,
        pages: list[Adw.TabPage],
        proceed: Callable[[], None],
        cancelled: Callable[[], None] | None = None,
    ) -> None:
        """The unsaved files of *pages* asked about, in one question whose
        Cancel cancels the gesture; then *proceed*. Nothing has ended until
        then."""
        tabs = [tab for page in pages if isinstance(tab := page.get_child(), TerminalTab)]
        self._ask_save_editors(tabs, proceed, cancelled)

    def _pages_elsewhere(self, session_ids: Iterable[str]) -> list[Adw.TabPage]:
        """The tabs other windows have of what a gesture on these ends."""
        session_ids = list(session_ids)
        return [
            page for window in self._main_windows()[1:] for page in window._put_away_pages(session_ids, [])
        ]

    def _ask_every_window(
        self,
        session_ids: Iterable[str],
        pages: list[Adw.TabPage],
        proceed: Callable[[], None],
        confirm_label: str = "",
        cancelled: Callable[[], None] | None = None,
    ) -> None:
        """What closing *pages* loses, asked before an agent of *session_ids*
        is stopped, by the window that has each: the unsaved files, and in
        another window, with *confirm_label*, the command its panel runs, which
        no dialog here has shown. Then *proceed*; a Cancel in any of them is
        one of the whole gesture (*cancelled*)."""
        asked = [sid for sid in session_ids if sid not in self._archive_asking]
        self._archive_asking.update(asked)
        windows = [window for window in self._main_windows() if any(map(window._holds_page, pages))]

        def over(go: Callable[[], None] | None) -> None:
            self._archive_asking.difference_update(asked)
            if go is not None:
                go()

        def ask_next() -> None:
            if self.get_application() is None:
                over(cancelled)  # the window has gone meanwhile, and its question with it
            elif not windows:
                over(proceed)
            else:
                window = windows.pop(0)
                held = [page for page in pages if window._holds_page(page)]
                if window is self:
                    self._save_then_close(held, ask_next, lambda: over(cancelled))
                else:
                    window._ask_for_another(held, confirm_label, ask_next, lambda: over(cancelled))

        ask_next()

    def _ask_for_another(
        self,
        pages: list[Adw.TabPage],
        confirm_label: str,
        proceed: Callable[[], None],
        cancelled: Callable[[], None],
    ) -> None:
        """`_ask_every_window`'s questions about this window's *pages*, for a
        gesture made in another: this one comes forward with them. One that is
        up already about such a tab is left alone, and is a Cancel."""
        if not self._close_asking.isdisjoint(pages):
            self.present()
            cancelled()
            return
        busy = self._panel_sentence(pages) if confirm_label else ""
        if busy or self._unsaved(pages):
            self.present()
        self._close_asking.update(pages)

        def over(go: Callable[[], None]) -> None:
            self._close_asking.difference_update(pages)
            go()

        def after_editors() -> None:
            said = self._panel_sentence(pages) if confirm_label else ""
            if not said:
                over(proceed)
                return
            dialogs.confirm_dialog(
                self,
                _("Stop this background agent?"),
                said,
                confirm_label,
                lambda: over(proceed),
                on_dismiss=lambda: over(cancelled),
            )

        self._save_then_close(pages, after_editors, lambda: over(cancelled))

    def _close_settled_elsewhere(
        self, session_ids: Iterable[str], settled: set[tuple[Adw.TabPage, str]] | None = None
    ) -> None:
        """Close the tabs other windows have of these sessions, which
        `_ask_every_window` has asked about: with *settled*, those with no
        unsaved file but the ones in it."""
        for page in self._pages_elsewhere(session_ids):
            if settled is None or self._unsaved([page]) <= settled:
                for window in self._main_windows():
                    window._close_settled(page)

    def _close_settled(self, page: Adw.TabPage) -> None:
        """Close a tab whose every question has been answered."""
        if self._page_alive(page) and page not in self._closing_pages:
            self._close_ok.add(page)
            self.tab_view.close_page(page)

    @staticmethod
    def _unsaved(pages: list[Adw.TabPage]) -> set[tuple[Adw.TabPage, str]]:
        """The files with unsaved changes in the editors of *pages*."""
        return {
            (page, name)
            for page in pages
            if isinstance(tab := page.get_child(), TerminalTab)
            for name in tab.editor_dirty_names()
        }

    def _archive_several(
        self,
        heading: str,
        session_ids: list[str],
        ptys: list[int],
        archive: Callable[[list[str], list[str]], None],
        whole: bool = False,
    ) -> None:
        """Archive several sessions, or a project's: the *ptys* are those the
        service ends with them that no row speaks for. Asks when the setting
        does and something runs, and always when a background agent is among
        them; stops the agents, closes the tabs open here and calls *archive*
        with the ids and those of them that ran. The rows go at once: the
        question has said what will stop, and the service stops it, tab or no
        tab. A session whose agent runs on is left out and named afterwards;
        with *whole* (a project's) nothing is archived then, and those whose
        agents were stopped before it are named too.

        The tabs go first, so that the service finds their sessions already
        leaving and does not type the exit keys a second time."""

        def stayed(
            why: dict[str, str], over: Sequence[str] = (), failed: Iterable[archiverules.Agent] = ()
        ) -> None:
            if why and whole:
                names = [self._name_of_one([sid]) for sid in over]
                said = archiverules.project_stays(self._reasons(why), names)
                dialogs.error_dialog(self, archiverules.not_stopped_heading(failed), said)
            elif why:
                dialogs.error_dialog(self, _("Some sessions were not archived"), self._reasons(why))

        def checked(agents: dict[str, archiverules.Agent]) -> None:
            left = self._agents_left(agents)
            if whole and left:
                stayed(left)
                return
            chosen = [sid for sid in session_ids if sid not in left]
            stopping = {sid: agent for sid, agent in agents.items() if sid not in left}
            pages = self._put_away_pages(chosen, ptys)
            every_page = [*pages, *self._pages_elsewhere(stopping)]
            said = []
            if self.state.get_setting("archive_running_session") == "ask":
                running, busy = self._running_counts([sid for sid in chosen if sid not in agents])
                said.append(archiverules.stop_sentence(running + len(ptys), busy))
            said.append(self._panel_sentence(pages))
            body = "\n\n".join(
                filter(
                    None,
                    [
                        " ".join(filter(None, said)),
                        archiverules.agents_sentence(stopping.values()),
                    ],
                )
            )

            def proceed() -> None:
                self._stop_agents(stopping, self._unsaved(every_page), every_page, stopped, whole)

            def ask_first() -> None:
                self._ask_every_window(stopping, every_page, proceed, _("Stop and Archive"))

            def stopped(over: list[str], failed: dict[str, archiverules.Agent]) -> None:
                left.update(self._agents_left(failed))
                going = [sid for sid in chosen if sid not in left]
                if not left or (going and not whole):
                    ran = [sid for sid in going if sid in over or self.store.pty_for(sid) is not None]
                    for page in self._put_away_pages(going, ptys):
                        self._close_settled(page)
                    self._close_settled_elsewhere(over)
                    archive(going, ran)
                stayed(left, over, failed.values())

            if left and not chosen:
                stayed(left)
            elif not body:
                ask_first()
            else:
                dialogs.confirm_dialog(self, heading, body, _("Stop and Archive"), ask_first)

        self._check_agents(session_ids, checked)

    # -- background agents: always asked about, and stopped before anything else --

    def _check_agents(
        self, session_ids: list[str], then: Callable[[dict[str, archiverules.Agent]], None]
    ) -> None:
        """Ask the service about the background agents that run any of these
        sessions (the ``agent.check`` job), all of them before *then* is called
        with what it said of each, by session id: at once when no row says
        one runs. A second gesture on one of them meanwhile does nothing."""
        asked = [sid for sid in session_ids if self.store.background_of(sid)]
        if not self._archive_asking.isdisjoint(asked):
            return
        self._archive_asking.update(asked)
        found: dict[str, archiverules.Agent | None] = {}

        def landed(session_id: str, event: jobclient.JobEvent) -> None:
            if not event.finished:
                return
            found[session_id] = archiverules.agent_of(event.ok, event.result, event.text)
            if len(found) == len(asked):
                self._archive_asking.difference_update(asked)
                if self.get_application() is not None:  # else the window has gone meanwhile
                    then({sid: agent for sid in asked if (agent := found[sid]) is not None})

        if not asked:
            then({})
        for session_id in asked:
            jobclient.start(
                "agent.check", {"session": session_id}, lambda event, sid=session_id: landed(sid, event)
            )

    @staticmethod
    def _agents_left(agents: dict[str, archiverules.Agent]) -> dict[str, str]:
        """Which of *agents* will not be stopped, and why."""
        return {sid: why for sid, agent in agents.items() if (why := archiverules.agent_stands(agent))}

    def _reasons(self, why: dict[str, str]) -> str:
        return archiverules.reasons({sid: self._name_of_one([sid]) for sid in why}, why)

    def _stop_agents(
        self,
        agents: dict[str, archiverules.Agent],
        unsaved: set[tuple[Adw.TabPage, str]],
        pages: list[Adw.TabPage],
        then: Callable[[list[str], dict[str, archiverules.Agent]], None],
        whole: bool = False,
    ) -> None:
        """Stop these background agents, by their sessions' ids, one after
        another (the ``agent.stop`` job). **Only ever from a dialog that asked
        about them and was answered.** Their rows wait, greyed out. *then* is
        called with the sessions whose agent is over and with what stood in
        the way of each other one; with *whole* the first failure is the last
        stop tried. It is called at once with no agent, and not at all when a
        file was edited meanwhile in *pages*, any window's (one that is not of
        *unsaved*), and the question about it is cancelled."""
        session_ids = list(agents)
        waiting = list(agents)
        over: list[str] = []
        failed: dict[str, archiverules.Agent] = {}
        removed: list[str] = []
        self._archive_asking.update(session_ids)
        for session_id in session_ids:
            self.sidebar.hold_for_archive(session_id)

        def settled() -> None:
            self._archive_asking.difference_update(session_ids)
            for session_id in session_ids:
                self.sidebar.clear_archiving(session_id)
            if self.get_application() is None:
                return  # the window has gone meanwhile, and its rows with it
            if removed:
                self.show_toast(archiverules.removed_title(removed))
            alive = self._still_open(pages)
            if self._unsaved(alive) <= unsaved:
                then(over, failed)
            else:
                self._ask_every_window(session_ids, alive, lambda: then(over, failed))

        def landed(event: jobclient.JobEvent) -> None:
            if not event.finished:
                return
            session_id = waiting.pop(0)
            if event.ok:
                over.append(session_id)
                if event.result.get("worktree_removed") is True:
                    removed.append(agents[session_id].worktree)
            else:
                failed[session_id] = archiverules.not_stopped(
                    agents[session_id], event.state == protocol.JOB_REFUSED, event.args, event.text
                )
            stop_next()

        def stop_next() -> None:
            if not waiting or (whole and failed):
                settled()
                return
            jobclient.start("agent.stop", {"session": waiting[0]}, landed)

        stop_next()

    def _still_open(self, pages: list[Adw.TabPage]) -> list[Adw.TabPage]:
        """Those of *pages* that some window still has."""
        return [page for page in pages if any(w._holds_page(page) for w in self._main_windows())]

    def _stop_agent_first(
        self, session_id: str, confirm_label: str, archiving: bool, then: Callable[[bool, bool], None]
    ) -> None:
        """What stands in front of the archive, trash or delete of one session:
        with a background agent running it, the question, whatever the settings
        say, and then the stop. *then* is called with whether an agent was
        stopped and whether anything was asked, which covers the unsaved files
        and the panel's command of its tab, in whichever window: neither with
        no agent there, both after a stop, the second alone when, *archiving*,
        the person left the agent running. Not called at all when the gesture
        is over: cancelled, or an agent that is not stopped."""

        def stands(agent: archiverules.Agent) -> None:
            heading = archiverules.not_stopped_heading([agent])
            passing = agent.entering  # over in a moment, and nothing was asked of the agent
            body = (
                archiverules.agent_stands(agent)
                if agent.shared or passing
                else archiverules.cannot_stop_sentence(agent, archiving)
            )
            # Nothing of a session at work there is touched. A finished one is
            # no reason not to archive this one and leave its agent alone.
            if not archiving or passing or (agent.shared and not agent.finished):
                dialogs.info_dialog(self, heading, body, close_label=_("Close"))
                return
            ask(heading, body, _("Archive Only"), lambda _pages: then(False, True), destructive=False)

        def ask(
            heading: str,
            body: str,
            label: str,
            go: Callable[[list[Adw.TabPage]], None],
            destructive: bool,
        ) -> None:
            """The question, then those of the tabs, and *go* with them."""
            own = self._put_away_pages([session_id], [])
            pages = [*own, *self._pages_elsewhere([session_id])]
            self._archive_asking.add(session_id)
            dialogs.confirm_dialog(
                self,
                heading,
                "\n\n".join(filter(None, [body, self._panel_sentence(own)])),
                label,
                lambda: self._ask_every_window(
                    [session_id], pages, lambda: answered(lambda: go(pages)), label, answered
                ),
                on_dismiss=answered,
                destructive=destructive,
            )

        def answered(go: Callable[[], None] | None = None) -> None:
            self._archive_asking.discard(session_id)
            if go is not None:
                go()

        def checked(agents: dict[str, archiverules.Agent]) -> None:
            if archiving and self.state.is_archived(session_id):
                return  # archived some other way meanwhile
            if not agents:
                then(False, False)
                return
            agent = agents[session_id]
            if archiverules.agent_stands(agent):
                stands(agent)
                return

            def stop(pages: list[Adw.TabPage]) -> None:
                self._stop_agents(agents, self._unsaved(pages), pages, stopped)

            def stopped(_over: list[str], failed: dict[str, archiverules.Agent]) -> None:
                if failed:
                    stands(failed[session_id])
                else:
                    then(True, True)

            ask(
                _("Stop this background agent?"),
                archiverules.agent_sentence(self._name_of_one([session_id]), agent),
                confirm_label,
                stop,
                destructive=not archiving or agent.dirty,
            )

        self._check_agents([session_id], checked)

    def _ask_remove(
        self,
        names: dict[str, str],
        heading: str,
        body: str,
        confirm_label: str,
        keep: _KeepProjects | None,
        send: Callable[[list[str], Callable[[dict[str, str]], None]], None],
        done: Callable[[dict[str, str]], None],
        stop_label: str | None = None,
    ) -> None:
        """Trash or delete the transcripts of *names* (session id -> name), by
        *send*, after a confirmation that says what will be stopped. The
        service stops the sessions before it takes a file, and answers when it
        has: the rows stay, greyed out, until then. *done* is told why for
        each file that is still there, and nothing when the connection went
        before the answer: whether one is, nobody here knows then.

        A background agent is always asked about and stopped first, since the
        service takes no file from under one: in a dialog of its own after the
        confirmation for one session (*stop_label* its button, *Stop and Move
        to Trash* when it is not given), and in the confirmation for several,
        where one that runs on keeps its file."""
        if len(names) == 1:
            stop_label = stop_label or _("Stop and Move to Trash")
            self._confirm_remove(names, {}, heading, body, confirm_label, keep, send, done, stop_label)
            return

        def checked(agents: dict[str, archiverules.Agent]) -> None:
            self._confirm_remove(names, agents, heading, body, confirm_label, keep, send, done)

        self._check_agents(list(names), checked)

    def _confirm_remove(
        self,
        names: dict[str, str],
        agents: dict[str, archiverules.Agent],
        heading: str,
        body: str,
        confirm_label: str,
        keep: _KeepProjects | None,
        send: Callable[[list[str], Callable[[dict[str, str]], None]], None],
        done: Callable[[dict[str, str]], None],
        stop_label: str = "",
    ) -> None:
        """`_ask_remove` once the service has said what *agents* there are."""
        left = self._agents_left(agents)
        stopping = {sid: agent for sid, agent in agents.items() if sid not in left}
        session_ids = [sid for sid in names if sid not in left]
        pages = self._put_away_pages(session_ids, [])
        every_page = [*pages, *self._pages_elsewhere(stopping)]
        counts = self._running_counts([sid for sid in session_ids if sid not in agents])
        stops = " ".join(
            filter(
                None,
                [archiverules.trash_sentence(len(names), *counts), self._panel_sentence(pages)],
            )
        )
        of_agents = archiverules.agents_sentence(stopping.values())

        def confirmed() -> None:
            if stop_label:
                self._stop_agent_first(session_ids[0], stop_label, False, agent_settled)
            else:
                self._ask_every_window(stopping, every_page, stop, confirm_label)

        def agent_settled(_stopped: bool, asked: bool) -> None:
            if asked:
                remove(list(session_ids), {})
            else:
                self._save_then_close(pages, stop)

        def stop() -> None:
            self._stop_agents(stopping, self._unsaved(every_page), every_page, remove)

        def remove(over: list[str], failed: dict[str, archiverules.Agent]) -> None:
            left.update(self._agents_left(failed))
            session_ids[:] = [sid for sid in session_ids if sid not in left]
            if not session_ids:
                done(left)
                return
            if keep is not None:
                gone = emptied_projects(self.store.sessions.values(), set(session_ids))
                self._apply_keep_projects(keep._replace(projects=gone))
            for page in self._put_away_pages(session_ids, []):
                self._close_settled(page)
            self._close_settled_elsewhere(over)
            for session_id in session_ids:
                self.sidebar.hold_for_archive(session_id)
            send(session_ids, answered)

        def answered(errors: dict[str, str]) -> None:
            gone = [sid for sid in session_ids if sid not in errors]
            for session_id in errors:
                self.sidebar.clear_archiving(session_id)
            for session_id in gone:
                self._forget_transcript(session_id)
                self.sidebar.release_archive_hold(session_id)
            self._drop_undo(gone)
            lost = archiverules.lost_answer(errors)
            if lost is not None:
                dialogs.error_dialog(self, *lost)
                return
            done({**left, **errors})

        dialogs.confirm_dialog(
            self,
            heading,
            body + ("\n" + stops if stops else "") + ("\n\n" + of_agents if of_agents else ""),
            confirm_label,
            confirmed,
            extra_child=keep.check if keep else None,
        )

    def _show_remove_errors(self, names: dict[str, str], errors: dict[str, str]) -> None:
        if not errors:
            return
        dialogs.error_dialog(
            self,
            _("Some transcripts could not be trashed"),
            "\n".join(f"{names[sid]}: {why}" for sid, why in errors.items() if sid in names),
        )

    # -- tabs --------------------------------------------------------------

    def reopen_tabs(self) -> None:
        """A launch's first window: of the tabs this device had open on this
        service (`open_tabs`, §3.21) the one that was active comes back,
        attached when the service still runs it, else resumed. With none
        recorded, the "reopen the last session" setting still reopens the
        active one (restore_last_session)."""
        entries = self.state.get_open_tabs()
        if not entries:
            self.restore_last_session()
            return
        self.reopen_open_tabs(entries, active=self.state.get_setting("last_active_session") or None)

    def reopen_open_tabs(self, entries: list[str], active: str | None = None) -> None:
        """Open each `open_tabs` entry not shown already: a session id is
        opened as the sidebar's row would be (attached when running,
        resumed when not); ``pty:<id>`` is attached when the service still
        runs it and dropped when it does not (an unresolved session with no
        id has nothing to resume). A session the store has not scanned yet
        waits for its first refresh.

        A window shows one session, so one entry comes back: *active*, or
        the first. None does over a tab already here (a reconnect's, attached
        again; a new-chat screen being written on), except one whose session
        is gone and that only waits for an answer about its unsaved files.
        The sessions of the others run on in the service."""
        if self.SINGLE_SESSION_TAB:
            pages = [self.tab_view.get_nth_page(i) for i in range(self.tab_view.get_n_pages())]
            if not all(map(self._shows_dead_session, pages)):
                return
            entries = [active] if active in entries else entries[:1]
        app = self.get_application()
        waiting: list[str] = []
        for entry in entries:
            pty = uistate.open_tab_pty(entry)
            if pty is not None:
                if self.store.pty_running(pty) and not self._pty_shown_on_device(pty):
                    self.open_running_pty(pty)
                continue
            if session_window(app, entry) is not None:
                continue
            session = self.store.get_session(entry)
            if session is None:
                waiting.append(entry)
                continue
            self.open_session(session)
        self._reopen_waiting = waiting
        self._reopen_active = active
        self._select_reopened(active)

    @staticmethod
    def _shows_dead_session(page: Adw.TabPage) -> bool:
        """Whether *page* is a session's tab whose pty is gone."""
        tab = page.get_child()
        return isinstance(tab, TerminalTab) and not tab.is_new_chat and tab.pty_id is None

    def _select_reopened(self, active: str | None) -> None:
        pty = uistate.open_tab_pty(active) if active else None
        if pty is not None:
            page = self._page_for_pty(pty)
        else:
            page = self._page_for(active) if active else None
        if page is not None:
            self.tab_view.set_selected_page(page)

    def _apply_reopen_waiting(self) -> None:
        """One more go for the entries the store had not scanned (once)."""
        entries, self._reopen_waiting = self._reopen_waiting, []
        app = self.get_application()
        for entry in entries:
            if session_window(app, entry) is not None:
                continue
            session = self.store.get_session(entry)
            if session is not None:
                self.open_session(session)
        self._select_reopened(self._reopen_active)

    def open_running_pty(
        self, pty: int, background: bool = False, cwd: str | None = None
    ) -> TerminalTab | None:
        """A tab over agent pty *pty*, which the service runs with no tab
        on this device (a running "New session" row, an ``open_tabs``
        entry of an unresolved session): attached, never spawned. Jumps to
        the tab that shows it already; None when the service no longer
        runs it.

        *background* with *cwd* is the service's own ask (`pty.show`: a
        session it just started for start_session, in *cwd*): the tab
        takes neither the selection, the focus nor the view, a tab that
        shows the pty already is left where it is, and the pty need not be
        in the table yet (its row comes when its CLI is up)."""
        app = self.get_application()
        for window in app.get_windows() if app is not None else [self]:
            if isinstance(window, MainWindow):
                page = window._page_for_pty(pty)
                if page is not None:
                    if not background:
                        window.tab_view.set_selected_page(page)
                        if window is not self:
                            window.present()
                    return page.get_child()
        row = self.store.agent_ptys().get(pty)
        if row is None:
            if not (background and cwd):
                return None
            row = {"cwd": cwd}
        if row.get("session"):
            session = self.store.get_session(row["session"])
            if session is not None:
                self.open_session(session)
                return self._session_tab(row["session"])
        cwd = row.get("cwd") or str(Path.home())
        provider = self._default_provider()
        tab = TerminalTab(
            cwd=cwd,
            session_id=None,
            settings=self.state.settings,
            provider=provider,
            attach_pty=pty,
            initial_size=self._background_terminal_size() if background else None,
        )
        if tab.attach_refused:
            tab.detach_pty()
            tab.retire()  # it never gets a page to close
            return None
        tab.find_live_shells()  # by its pty: such a session has no saved layout
        page = self._add_tab(
            tab,
            _("New chat") if chats.is_chat_cwd(cwd) else GLib.path_get_basename(cwd),
            f"{provider.name} session — {cwd}",
            background=background,
        )
        self._add_placeholder(page, tab, cwd)
        return tab

    def restore_last_session(self) -> None:
        """Reopen the session that was in the active tab when the app was last
        closed, unless the setting (on by default) is off: then a launch
        with no `open_tabs` starts with no session open. Called only for a
        launch's first window; the store scans in the background, so the open
        may wait for its first refresh."""
        if not self.state.get_setting("restore_last_session"):
            return
        session_id = self.state.get_setting("last_active_session")
        if not session_id:
            return
        if newchat.is_draft_id(session_id):
            # The active tab was a new-chat screen with a kept draft: back
            # onto the screen, then, text and all (see _open_new_chat_draft).
            self._open_new_chat_draft(str(session_id))
            return
        pty = uistate.open_tab_pty(session_id)
        if pty is not None:
            # A session with no id of its own (unresolved, or a fork): shown
            # again while the service runs it; there is nothing to resume.
            if self.store.pty_running(pty) and not self._pty_shown_on_device(pty):
                self.open_running_pty(pty)
            return
        session = self.store.get_session(session_id)
        if session is not None:
            self.open_session(session)
        else:
            self._restore_session_id = str(session_id)

    def _apply_restore_session(self) -> None:
        """One shot on the store's first refresh: if the remembered session
        still exists (and the user hasn't opened anything first), reopen it."""
        session_id, self._restore_session_id = self._restore_session_id, None
        if not session_id or self.tab_view.get_n_pages() > 0:
            return
        session = self.store.get_session(session_id)
        if session is not None:
            self.open_session(session)

    def open_session(self, session: Session, fork: bool = False) -> None:
        provider = get_provider(session.provider)
        fork = fork and provider.supports_fork
        # A live /bg fork with no row of its own, which this row stands in for:
        # the tab binds to it, so the CLI attaches to the running agent.
        attach_id: str | None = None
        # Sticky per session: a resume rebuilds the box the session was
        # started in, and never attaches — a daemon-hosted job is a host
        # process outside any box (see ClaudeProvider.resume_command).
        sandboxed = self.state.is_sandboxed(session.session_id)
        if not fork:
            if self._detaching_now(session.session_id):
                # Mid-/bg handoff: attach isn't possible until the CLI lists
                # the agent, so opening now would resume a new foreground turn
                # over the transcript. The sidebar row is disabled; guard the
                # other entry paths (switcher, session restore) too.
                return
            # A backgrounded session may have continued under a new id (older
            # CLIs' /bg forked the conversation): open the live end of the
            # chain instead of the stale original. Forks stay on the id the
            # user picked.
            forward = self.store.forward_state(session)
            target = self.state.resolve_forward(session.session_id)
            if forward == "moved":
                session = self.store.get_session(target)
            elif forward == "syncing":
                # The fork exists but the store hasn't scanned it yet.
                # Its sidebar row is disabled during this window; guard
                # the other entry paths (switcher, session restore) too
                # rather than open the stale original.
                return
            elif (
                target != session.session_id
                and self._background_of(session.session_id) == "running"
                and not sandboxed
            ):
                # The fork is running but has only a metadata stub for a
                # transcript, so it has no row of its own and may never get
                # one (see SessionStore.rows_representing). Bind the tab to
                # the fork's id — resume_command attaches to the live agent —
                # while the sidebar keeps showing the row that was clicked.
                attach_id = target
            # Otherwise the forward is stale (fork transcript gone, or a dead
            # /bg stub with no live agent): open the original normally.
            page = self._page_for(session.session_id)
            if page is not None:
                self.tab_view.set_selected_page(page)
                # Selecting a tab reads its finished run (_on_selected_page_changed),
                # but selecting the tab that is already selected emits nothing —
                # and a row clicked while its own tab is up is still the user
                # saying they've looked at it. Clear it here too.
                self._clear_unread(page)
                return
            # Open in another window: jump to it rather than resuming the
            # conversation a second time here, which would leave two CLIs
            # writing one transcript.
            other = session_window(self.get_application(), session.session_id, skip=self)
            if other is not None:
                other.focus_session(session.session_id)
                # Nothing opened here, so this window's highlight stays with the
                # tab it is already showing, and the click is spent.
                self._update_active_row()
                return

        cwd = session.resume_at  # the service's answer (PR-3.0 item 3)
        # A session the Collins service already runs is shown, not resumed
        # a second time (D31): a tab over its pty, its facts arriving with
        # the attach. A fork always starts its own.
        attach_pty = None if fork else self.store.pty_to_open(session.session_id)
        if attach_pty is not None and (
            self._pty_shown_on_device(attach_pty) or not self._pty_runs_cli(attach_pty)
        ):
            # Shown here already, or a shell whose CLI has exited: the
            # resume below is what the service takes for that one (it
            # closes the shell-only pty and spawns the session afresh).
            attach_pty = None
        if attach_pty is not None:
            attach_id = self.store.agent_ptys().get(attach_pty, {}).get("session") or attach_id
            if attach_id == session.session_id:
                attach_id = None
        # A chat's throwaway directory that was swept or trashed since is
        # made again on the service, by the spawn (PR-1.12d).
        # The session's own box is its $HOME, as it left it; the service
        # mints one where there is none yet (a session recorded before the
        # boxes, a transcript back from the trash) and a fork's own, seeded
        # with a copy of its origin's grants and tool switches
        # (ServiceCore._box_for_launch, PR-1.12a).
        box = "" if fork else self.state.sandbox_box(session.session_id) if sandboxed else ""
        # The tab is bound to the id the CLI actually runs, which for an
        # attached fork is the fork's — including its (still stubby) transcript.
        bound_id = attach_id or session.session_id
        if not session.has_transcript:
            jsonl_path = None  # a server's row with no transcript to name (spec D6)
        elif attach_id:
            jsonl_path = str(Path(session.jsonl_path).parent / f"{attach_id}.jsonl")
        else:
            jsonl_path = session.jsonl_path
        tab = None
        if attach_pty is not None:
            tab = TerminalTab(
                cwd=cwd,
                session_id=bound_id,
                settings=self.state.settings,
                provider=provider,
                jsonl_path=jsonl_path,
                attach_pty=attach_pty,
            )
            if tab.attach_refused:
                # It ended between the sidebar's word and the click: resumed
                # instead, as any session with no pty is.
                tab.detach_pty()
                tab.retire()
                tab = None
        if tab is None:
            tab = TerminalTab(
                cwd=cwd,
                session_id=bound_id,
                fork=fork,
                settings=self.state.settings,
                provider=provider,
                jsonl_path=jsonl_path,
                # The box, and the prompts-off mode the setting gives it: the
                # CLI restores no permission mode on --resume by itself.
                options=replace(self._sandboxed_options(SessionOptions()), sandbox_box=box)
                if sandboxed
                else None,
            )
        title = f"{self.store.display_name(session)} (fork)" if fork else self._tab_title(session)
        project = "Chats" if chats.is_chat_cwd(session.cwd) else session.project_name
        page = self._add_tab(tab, title, f"{project} — {bound_id}")
        if not fork:
            self._pages[bound_id] = page
            self._sync_status(bound_id)
            # The panel shells it has from before run on: found first, so that
            # the rebuilt dock shows those and spawns the others.
            tab.find_live_shells()
            saved_panel = self.state.get_panel_layout(bound_id)
            if saved_panel:  # rebuild the dock the way this session left it
                tab.restore_panel_layout(saved_panel)
            saved_editor = self.state.get_editor_state(bound_id)
            if saved_editor:  # reopen the editor's files the way this session left them
                tab.restore_editor_state(saved_editor)
            # The PRs this session opened, back on the footer row before the
            # first transcript poll (and including any that only a lookup knew).
            tab.restore_prs(self.store.pr_store.records(bound_id))
            self._open_owed_pr_pages(tab, bound_id)
            # And the images it was shown, which nothing else would recover:
            # the terminal's scrollback starts empty on a resume.
            tab.restore_attachments(self.state.get_session_attachments(bound_id))
            # And the prompt it was in the middle of writing, waiting for the
            # next composer this session opens (see restore_composer_draft).
            tab.restore_composer_draft(self.state.get_session_draft(bound_id))

    def _open_owed_pr_pages(self, tab: TerminalTab, session_id: str) -> None:
        """The pull requests this session picked up while it had no tab
        (`App.owed_pr_pages`): their pages open at this first look at it."""
        owed = getattr(self.get_application(), "owed_pr_pages", None)
        if owed is not None:
            saved = [pr.url for pr in from_records(self.store.pr_store.records(session_id))]
            tab.open_owed_pr_pages(owed.take(session_id, saved))

    def _tab_title(self, session: Session) -> str:
        """Tab title with the session's saved emoji prefix (tabs only)."""
        name = self.store.display_name(session)
        emoji = self.state.get_emoji(session.session_id)
        return f"{emoji} {name}" if emoji else name

    def _default_provider(self):
        """The agent a plain new session starts, used by the quick button: the
        service's word on its CLI (remotecli), never this process's PATH."""
        return default_provider()

    def _visible_project_candidate(self) -> tuple[str, str] | None:
        """(session id, project directory) of the session in the visible
        tab, whether or not the directory is there. A session's recorded
        cwd can itself be a Claude-managed worktree (worktree-entry forks
        rewrite every cwd in the copied transcript), so it is mapped back
        to the repository — new sessions belong in the project proper, or
        they cascade into the worktree."""
        session_id = self._active_session_id()
        if session_id is None:
            return None
        session = self.store.get_session(session_id)
        if session is None or not session.cwd:
            return None
        return session_id, worktree_project_root(session.cwd) or session.cwd

    def _visible_project_dir(self) -> str | None:
        """Project directory of the session in the visible tab
        (`_visible_project_candidate`). None when the visible tab has no
        bound session or the directory is not known to be there: whether it
        is, is the service's answer (`fs.stat`, PR-3.0 item 9), asked on tab
        selection (`_refresh_visible_project_dir`) and read here with no
        round trip; until it answered the directory counts as gone, which
        is the safe direction (the chooser opens, at the service's home)."""
        candidate = self._visible_project_candidate()
        if candidate is None:
            return None
        session_id, cwd = candidate
        known = self._project_dirs_there.get(session_id)
        if known is None or known[0] != cwd:
            self._refresh_visible_project_dir()  # asked now, for the next time
            return None
        return cwd if known[1] else None

    def _ask_visible_project_dir_if_unknown(self) -> None:
        """`_refresh_visible_project_dir` when the visible session's
        directory has no answer yet: a tab that resolved its session while
        selected, or whose row the store has only now (the Fable review of
        PR 622, S1), so the next new session started from it finds the
        answer rather than opening the chooser."""
        candidate = self._visible_project_candidate()
        if candidate is None:
            return
        session_id, cwd = candidate
        known = self._project_dirs_there.get(session_id)
        if known is None or known[0] != cwd:
            self._refresh_visible_project_dir()

    def _refresh_visible_project_dir(self) -> None:
        """Ask the service whether the visible session's project directory
        is a directory (`fs.stat`, off the main loop), and keep the answer
        for `_visible_project_dir`: once per session and directory while an
        ask is out."""
        candidate = self._visible_project_candidate()
        if candidate is None:
            return
        session_id, cwd = candidate
        if (session_id, cwd) in self._project_dirs_asked:
            return
        self._project_dirs_asked.add((session_id, cwd))

        def landed(kind: str, value) -> None:
            self._project_dirs_asked.discard((session_id, cwd))
            there = kind == "ok" and value.is_dir
            self._project_dirs_there[session_id] = (cwd, there)

        remotefiles.off_main(lambda: remotefiles.stat_path(cwd), landed, name="window-project-dir")

    def _new_session(self, provider=None) -> None:
        """Start in the visible session's project directory, else ask."""
        provider = provider or self._default_provider()
        default = self._visible_project_dir()
        if default and chats.is_chat_cwd(default):
            # The visible tab is a chat: its directory is throwaway, so a new
            # session gets a fresh one instead of silently sharing it.
            self._new_session_in_chats(provider)
        elif default:
            self._start_new_session(default, provider)
        else:
            self._choose_new_session_folder(provider)

    def _refresh_alt_new_session_item(self) -> None:
        """Rebuild the header dropdown's one-off worktree entry for the visible
        project: launch there with the opposite of its effective choice. Hidden
        when there's no visible git project to invert for (chats included).
        Whether the project is a checkout is the service's answer
        (`checkouts.ask`, off the main loop), so the entry appears when it
        lands; an ask a newer refresh has overtaken adds nothing."""
        if self._alt_new_present:
            self._new_menu.remove(self._alt_new_pos)
            self._alt_new_present = False
        self._alt_new_asked += 1
        asked = self._alt_new_asked
        cwd = self._visible_project_dir()
        if not cwd or chats.is_chat_cwd(cwd):
            return
        checkouts.ask(cwd, lambda is_git: self._add_alt_new_session_item(cwd, asked, is_git))

    def _add_alt_new_session_item(self, cwd: str, asked: int, is_git: bool) -> None:
        if not is_git or asked != self._alt_new_asked or self._alt_new_present:
            return
        project = project_name_for_cwd(cwd)
        label = (
            _("New session in {project} (no worktree)").format(project=project)
            if self._worktree_for_new_session(cwd)
            else _("New session in {project} (in a worktree)").format(project=project)
        )
        item = Gio.MenuItem.new(label, None)
        item.set_action_and_target_value(
            "win.new-session-in-inverted", GLib.Variant("s", cwd)
        )
        self._new_menu.insert_item(self._alt_new_pos, item)
        self._alt_new_present = True

    def _new_session_in_chats(self, provider=None) -> None:
        """A session in the virtual Chats project: launched in a fresh
        throwaway directory instead of a real project folder."""
        # The folder is the service's to make, and to pre-trust in the
        # CLI's config so the launch skips the folder-trust prompt: it is
        # an empty directory it made a moment before (the ``chats.trust``
        # job, chats.trust_chat_dir). The session starts when it lands. Its
        # ways in are hidden on a service with no jobs (D5).
        if not apilink.has(protocol.CAP_JOBS):
            return

        def landed(event: jobclient.JobEvent) -> None:
            if not event.finished:
                return
            cwd = event.result.get("cwd")
            if not event.ok or not isinstance(cwd, str) or not chats.is_chat_cwd(cwd):
                dialogs.error_dialog(self, _("Could not create chat directory"), event.text)
                return
            # Unknown groups start collapsed; the first chat must not vanish
            # the moment its placeholder resolves into a real row. (Key
            # matches the sidebar's _group_state_key for CHATS_GROUP.)
            self.state.set_group_expanded("chats:", True)
            self._start_new_session(cwd, provider)

        jobclient.start("chats.trust", {"create": True}, landed)

    def _choose_new_session_folder(self, provider=None) -> None:
        self._new_session_provider = provider or self._default_provider()
        choosers.choose_folder(
            self, _("Choose project directory"), self._visible_project_dir(), self._on_new_session_folder
        )

    def _on_new_session_folder(self, cwd: str) -> None:
        self._start_new_session(cwd, getattr(self, "_new_session_provider", None))

    def _choose_add_project_folder(self) -> None:
        choosers.choose_folder(
            self, _("Choose project directory"), self._visible_project_dir(), self._on_add_project_folder
        )

    def _on_add_project_folder(self, cwd: str) -> None:
        # Same trust gate as a launch — adding a project is an invitation to
        # run sessions in it — but the button says what actually happens next.
        self._with_folder_trust(
            cwd,
            self._default_provider(),
            lambda: self._add_project(cwd),
            confirm_label=_("Trust and add"),
        )

    def _show_clone_dialog(self) -> None:
        """Add project → Clone repository: clone into the target directory
        (the clone_directory setting, editable in the dialog), then add the
        checkout the way Open folder adds a picked one — trust gate and all.
        A clone is a job: nothing on a service with no `jobs` (D5), whose menu
        has no such item."""
        if not apilink.has(protocol.CAP_JOBS):
            return
        dialog = clonedialog.CloneDialog(
            self.state.get_setting("clone_directory"), self._on_project_cloned
        )
        dialog.present(self)

    def _on_project_cloned(self, cwd: str) -> None:
        self._with_folder_trust(
            cwd,
            self._default_provider(),
            lambda: self._add_project(cwd),
            confirm_label=_("Trust and add"),
        )

    def _add_project(self, cwd: str) -> None:
        """Put the chosen directory in the sidebar without starting a session:
        it lands as an empty project header whose "new thread" row is the
        invitation to start one later."""
        # Unknown groups start collapsed; a project added by hand must arrive
        # visible. (Key matches the sidebar's _group_state_key.)
        self.state.set_group_expanded(f"proj:{project_name_for_cwd(cwd)}", True)
        self.store.add_project(cwd)

    def _worktree_for_new_session(self, cwd: str) -> bool:
        """Whether a new session in `cwd` should launch with the worktree flag:
        the project's pinned choice, else the app setting. Whether `cwd` is a
        git checkout, where the flag means anything, is the service's answer
        and not this method's: the new-chat screen asks it for its checkbox
        (`checkouts.ask`) and a background launch is handed it."""
        return self.state.worktree_for_project(project_name_for_cwd(cwd))

    def _sandbox_for_new_session(self, cwd: str, choice: bool | None = None) -> bool:
        """Whether a new session in `cwd` should launch inside a sandbox:
        *choice* (the Sandboxed box as the user left it) when there is one,
        else the project's pinned choice, else the app setting — and never
        where no box can be built, where the choice has no meaning
        (newchat.effective_sandbox). The probe's *cached* verdict decides
        that: the main loop never waits on the probe, and a launch before
        it lands is simply unsandboxed. Chats are never sandboxed: a
        scratch directory holds nothing a box would protect, and its
        throwaway dir is reaped by Collins itself."""
        if chats.is_chat_cwd(cwd):
            return False
        return newchat.effective_sandbox(
            choice,
            self.state.sandbox_for_project(project_name_for_cwd(cwd)),
            sandboxstatus.probe_reason() == "",
        )

    def refresh_sandbox_availability(self) -> None:
        """The probe's verdict landed (App._on_sandbox_probe_landed): every
        new-chat screen shows or hides its Sandboxed box accordingly."""
        for i in range(self.tab_view.get_n_pages()):
            tab = self.tab_view.get_nth_page(i).get_child()
            if isinstance(tab, TerminalTab) and tab.is_new_chat:
                tab.set_sandbox_available(
                    sandboxstatus.probe_reason() == "", self._sandbox_for_new_session(tab.cwd)
                )

    def _sandboxed_options(self, options):
        """*options* with the sandbox decision made for a launch that has
        none yet: the box on, and — when the setting says so and no mode
        was picked — permission prompts off inside it."""
        options = replace(options or SessionOptions(), sandbox=True)
        if not options.permission_mode and self.state.get_setting("sandbox_bypass_permissions"):
            options = replace(options, permission_mode="bypassPermissions")
        return options

    def _with_folder_trust(
        self,
        cwd: str,
        provider,
        proceed: Callable[[], None],
        confirm_label: str | None = None,
    ) -> None:
        """Run `proceed` once the folder is trusted, asking first the one time
        it isn't — and dropping the launch entirely if the answer is no.

        The agent's trust covers a directory *and everything under it*, so the
        question is asked about the project root (a session in a Claude-managed
        worktree is really about its repository) and answering it once also
        covers every worktree the agent creates there later.

        Chats are exempt: their directory is an empty one Collins created
        moments earlier and trusted itself (see chats.trust_chat_dir).
        """
        if chats.is_chat_cwd(cwd):
            proceed()
            return
        # The CLI's config is the service machine's: the question and the
        # answer are requests (trust.check, trust.grant).
        trusted, root = self.store.folder_trust(cwd)
        if trusted:
            proceed()
            return

        def accept() -> None:
            # Record the answer where the CLI reads it, so the terminal doesn't
            # open onto the agent's own copy of the question we just asked.
            self.store.trust_folder(root)
            proceed()

        dialogs.trust_folder_dialog(
            self, provider.name, root, accept, confirm_label=confirm_label
        )

    def _start_new_session(
        self, cwd: str, provider=None, options=None, worktree: bool | None = None
    ) -> None:
        """`worktree` forces this one launch on/off (the new-chat screen still
        shows its checkbox only in a git checkout); None resolves the
        project's effective value as usual."""
        provider = provider or self._default_provider()
        self._with_folder_trust(
            cwd, provider, lambda: self._launch_new_session(cwd, provider, options, worktree)
        )

    def start_background_session(
        self,
        cwd: str,
        provider=None,
        options=None,
        worktree: bool | None = None,
        is_git: bool | None = None,
    ) -> TerminalTab | None:
        """Start a session in a tab that never takes the selection, the focus,
        or the view. Returns the new tab, or None if the folder isn't
        trusted. (The `start_session` tool's sibling is started by the
        service and gets a tab only in a window that shows none:
        `ToolClient._on_pty_show`.)

        Trust is a *refusal* here, not a question: the whole point is that the
        user isn't interrupted, and a modal dialog over their work asking on
        behalf of an agent they can't see is the loudest interruption of all.
        Everything else the launch does — the sidebar's placeholder row, the
        bell, the header flash — stays on. Those are how a background session
        announces itself; only the ones that move the app under the user's
        hands are skipped.

        *is_git* is whether `cwd` is a git checkout, the service's answer
        (`checkouts.ask_answer`) the caller holds: a worktree launch needs it and
        nothing here may stat the directory. None (not asked) is "not a
        checkout", so no worktree.
        """
        provider = provider or self._default_provider()
        if not (chats.is_chat_cwd(cwd) or self.store.folder_trust(cwd)[0]):
            return None
        return self._launch_new_session(
            cwd, provider, options, worktree, background=True,
            initial_size=self._background_terminal_size(), is_git=is_git,
        )

    def _background_terminal_size(self) -> tuple[int, int]:
        """The geometry to spawn a never-shown terminal at: whatever the tab on
        screen is running at, so the hidden session lays out like the visible
        one, else the fixed fallback."""
        page = self.tab_view.get_selected_page()
        tab = page.get_child() if page is not None else None
        # Not every tab is a terminal — a chat or a replay has no geometry to
        # copy, and takes the fallback along with "nothing is selected".
        if isinstance(tab, TerminalTab):
            cols, rows = tab.terminal.get_column_count(), tab.terminal.get_row_count()
            if cols > 0 and rows > 0:
                return (cols, rows)
        return _BACKGROUND_TERMINAL_SIZE

    def _launch_new_session(
        self,
        cwd: str,
        provider,
        options=None,
        worktree: bool | None = None,
        background: bool = False,
        initial_size: tuple[int, int] | None = None,
        is_git: bool | None = None,
    ) -> TerminalTab:
        if worktree is None:
            worktree = self._worktree_for_new_session(cwd)
        if not background:
            # A session started by hand opens onto the new-chat screen: the
            # first prompt is written there, and its Send is what launches
            # the agent (_on_new_chat_send) — with the worktree decision as
            # the screen's checkbox then says, seeded from what was resolved
            # above. Nothing runs until then, so nothing is trusted or
            # flagged here either. *is_git* is for the background branch
            # below alone: here the checkout question is the screen's own
            # (`TerminalTab.when_checkout_known` holds a Send until the
            # service has answered).
            tab = TerminalTab(
                cwd=cwd, session_id=None, settings=self.state.settings, provider=provider,
                options=options, new_chat=True, worktree_default=worktree,
                sandbox_default=self._sandbox_for_new_session(cwd),
            )
            page = self._add_tab(
                tab,
                _("New chat") if chats.is_chat_cwd(cwd) else GLib.path_get_basename(cwd),
                f"new {provider.name} session — {cwd}",
            )
            # Its sidebar row is keyed by a draft id from the start, so the
            # row it has while empty ("New Thread") and the draft it becomes
            # are one row, and nothing has to be re-keyed when text lands.
            self._add_placeholder(page, tab, cwd, newchat.new_draft_id())
            return tab
        if not (options and options.sandbox) and self._sandbox_for_new_session(cwd):
            # A background launch (a sibling asked for by a session) has no
            # screen to decide on: it follows the project's default, unless
            # the caller already settled the box (the start_session tool
            # does, with the parent's own sandbox in mind).
            options = self._sandboxed_options(options)
        # Never outside a git checkout (`.git` is a file in worktree
        # checkouts, so either form counts), where the flag has no meaning.
        worktree = bool(worktree) and bool(is_git)
        if worktree:
            # The agent's worktree flag reads trust off the launch directory
            # itself, with none of the inheritance an ordinary session enjoys
            # — so the trust this launch is already proceeding on has to be
            # written down before it starts, or the CLI refuses to cut the
            # worktree and exits (see trust.trust_launch_dir; the tab catches
            # what still slips through, in _check_worktree_launch).
            self.store.trust_folder(cwd, launch=True)
            options = replace(options or SessionOptions(), worktree=True)
        tab = TerminalTab(
            cwd=cwd, session_id=None, settings=self.state.settings, provider=provider,
            options=options, initial_size=initial_size,
        )
        page = self._add_tab(
            tab,
            _("New chat") if chats.is_chat_cwd(cwd) else GLib.path_get_basename(cwd),
            f"new {provider.name} session — {cwd}",
            background=background,
        )
        self._add_placeholder(page, tab, cwd)
        return tab

    # -- sidebar placeholders for unresolved new-session tabs ----------------

    def _add_placeholder(
        self, page: Adw.TabPage, tab: TerminalTab, cwd: str, placeholder_id: str | None = None
    ) -> None:
        """Give a fresh new-session tab a transient "New Thread" sidebar row
        until the store discovers the real session, led by the mark of the
        agent *tab* runs. *placeholder_id* names the row for a new-chat tab
        (its draft id, see _launch_new_session); anything else gets a
        `placeholder-N` of its own."""
        if placeholder_id is None:
            self._placeholder_seq += 1
            placeholder_id = f"placeholder-{self._placeholder_seq}"
        self._placeholder_pages[page] = placeholder_id
        self.sidebar.add_placeholder(placeholder_id, cwd, tab.provider.icon_name)
        self._update_active_row()

    def _remove_placeholder(self, page: Adw.TabPage) -> None:
        placeholder_id = self._placeholder_pages.pop(page, None)
        if placeholder_id is not None:
            self.sidebar.remove_placeholder(placeholder_id)
            # And its synthetic "finished" row goes with its flag: the row
            # the flag sat on no longer exists (see _sync_placeholder_green).
            self._sync_placeholder_green(placeholder_id)

    def _set_placeholder_unread(self, placeholder_id: str, unread: bool) -> None:
        """Flag (or clear) a placeholder row, and everything that reads the
        flag: the sidebar's pulse, the notification center's synthetic row,
        and the status icon.

        The one door for a placeholder's flag. A real row's flag announces
        itself — set_unread emits unread-changed, and the app's listener
        feeds the center and the badge from there — but a placeholder's lives
        in the sidebar, where nothing is watching, so the three readers have
        to be told here, every time, or one of them shows a stale pulse.
        """
        self.sidebar.set_placeholder_unread(placeholder_id, unread)
        self._sync_placeholder_green(placeholder_id)
        self._notify_tray()

    def _sync_placeholder_green(self, placeholder_id: str) -> None:
        """Tell the notification center whether a placeholder's row is green
        right now — the placeholder half of App._sync_green, and the same
        rule: a live row, flagged unread, not under the barber pole. Keyed by
        the placeholder id, which is the only name the tab has yet; the
        resolve handoff (_apply_resolved_sessions) takes this row down with
        the placeholder and raises the session's own through the store.

        The center is asked for by name and skipped when absent: a window
        under an e2e harness has no App at all.
        """
        center = getattr(self.get_application(), "notification_center", None)
        if center is None:
            return
        green = (
            self.sidebar.has_placeholder(placeholder_id)
            and self.sidebar.placeholder_unread(placeholder_id)
            and not self.sidebar.placeholder_busy(placeholder_id)
        )
        page = self._placeholder_page(placeholder_id)
        raised = center.set_green(
            placeholder_id,
            green,
            title=page.get_title() if page is not None else "",
            project=self.sidebar.placeholder_project(placeholder_id),
        )
        if raised and green and page is not None:
            self._announce_finished(page, placeholder_id)

    def has_placeholder(self, placeholder_id: str) -> bool:
        """Whether this window's sidebar still holds this placeholder — asked
        across windows by the app when it reconciles the center's synthetic
        rows against what exists (see App._on_store_refreshed)."""
        return self.sidebar.has_placeholder(placeholder_id)

    def _placeholder_page(self, placeholder_id: str) -> Adw.TabPage | None:
        for page, pid in self._placeholder_pages.items():
            if pid == placeholder_id:
                return page
        return None

    def _on_sidebar_open_placeholder(self, _sidebar, placeholder_id: str) -> None:
        self._open_placeholder(placeholder_id)

    def _open_placeholder(self, placeholder_id: str) -> bool:
        """Go to a placeholder's tab here, or bring a kept draft back onto a
        screen. False when there is nothing to go to: no tab under that id in
        this window and no draft record to reopen (see _open_new_chat_draft)
        — the caller may have a row to leave standing (the notification
        sheet does)."""
        page = self._placeholder_page(placeholder_id)
        if page is not None:
            self.tab_view.set_selected_page(page)
            self._clear_unread(page)  # already-selected tabs emit no switch; see open_session
            return True
        pty = uistate.open_tab_pty(placeholder_id)
        if pty is not None:
            # A running "New session" row: the fresh session the service
            # runs with no tab here, shown by attaching (§3.21).
            if self.open_running_pty(pty) is None:
                return False
            # What it said with no tab is filed under its pty; the tab reads
            # rows by a name of its own (_clear_unread).
            self.notify_center.mark_session_read(placeholder_id)
            return True
        if newchat.is_draft_id(placeholder_id):
            return self._open_new_chat_draft(placeholder_id)  # a kept draft with no tab: reopen it
        return False

    def _on_sidebar_close_placeholder(self, _sidebar, placeholder_id: str) -> None:
        page = self._placeholder_page(placeholder_id)
        if page is None:
            if newchat.is_draft_id(placeholder_id):
                self._discard_new_chat_draft(placeholder_id)
            elif (pty := uistate.open_tab_pty(placeholder_id)) is not None:
                self._stop_pty(pty)  # a running "New session" row's stop button
            return
        tab = page.get_child()
        if (
            isinstance(tab, TerminalTab)
            and tab.is_new_chat
            and newchat.is_draft_id(placeholder_id)
        ):
            # A new-chat screen's row: the button closes the tab *and*
            # forgets its draft -- a screen closed from the sidebar is one
            # the user is done with, not one to keep as a row.
            self._discard_new_chat_draft(placeholder_id, page)
            return
        self.tab_view.close_page(page)  # usual close flow: busy tabs confirm first

    # -- new-chat drafts -----------------------------------------------------

    def _on_new_chat_changed(self, tab: TerminalTab, page: Adw.TabPage) -> None:
        """The screen's text, checkbox or dock moved: write the draft, a
        moment after the last change rather than on each."""
        self._cancel_new_chat_save(page)
        self._new_chat_saves[page] = GLib.timeout_add(
            _NEW_CHAT_SAVE_MS, self._flush_new_chat_save, tab, page
        )

    def _flush_new_chat_save(self, tab: TerminalTab, page: Adw.TabPage) -> bool:
        self._new_chat_saves.pop(page, None)
        self._save_new_chat_draft(tab, page, typing=True)
        return GLib.SOURCE_REMOVE

    def _cancel_new_chat_save(self, page: Adw.TabPage) -> None:
        source = self._new_chat_saves.pop(page, None)
        if source is not None:
            GLib.source_remove(source)

    def _save_new_chat_draft(self, tab: TerminalTab, page: Adw.TabPage, typing: bool = False) -> None:
        """Write a new-chat screen's draft to the state — or take it back
        out. A screen with text on it or a panel page beside it is kept
        (newchat.draft_worthy), under the draft id its sidebar row already
        carries, with the dock's layout and the shells' scrollback filed
        under the same id; one emptied back to nothing is forgotten, so an
        abandoned screen doesn't leave a "Draft" row behind. Every window's
        sidebar is told either way: the rows are read off the shared state.
        *typing*: the screen is in use, and a row that only reads differently
        waits for a rest (SessionSidebar.sync_drafts).

        Nor is anything written, or taken out, for a screen with nothing new
        on it whose draft somebody else has changed since (a phone:
        newchat.screen_is_stale): this runs on every close, hide and quit,
        and would put the older text back.

        No-op for anything but a live new-chat screen — a tab whose Send has
        gone through has no draft, and its panel history goes under the
        session id like every other tab's."""
        self._cancel_new_chat_save(page)
        draft_id = self._placeholder_pages.get(page)
        if not tab.is_new_chat or not newchat.is_draft_id(draft_id):
            return
        existing = self.state.get_new_chat_draft(draft_id)
        # A page closing at the sidebar's trash button is not kept, whatever
        # is on it (see _discard_new_chat_draft).
        discarding = page in self._discarding_drafts
        record = newchat.draft_record(
            cwd=tab.start_cwd or "",
            provider=tab.provider.id,
            text=tab.new_chat_text(),
            worktree=tab.new_chat_worktree_choice(),
            layout=None,
            created=existing["created"] if existing else time.time(),
            model=tab.new_chat_model(),
            effort=tab.new_chat_effort(),
            sandbox=tab.new_chat_sandbox_choice(),
        )
        content = newchat.draft_content(record)
        if not discarding and newchat.screen_is_stale(content, tab.draft_stated, existing):
            return
        if tab.new_chat_worthy() and not discarding:
            tab.set_new_chat_history_key(draft_id)
            tab.save_panel_history()
            layout = tab.capture_panel_layout()
            if layout:
                record["layout"] = layout
            tab.draft_stated = content
            if record == existing:
                return
            self.state.set_new_chat_draft(draft_id, record)
        else:
            tab.draft_stated = None  # typed again, the same text is new
            if existing is None:
                return
            self.state.remove_new_chat_draft(draft_id)
            panelhistory.delete(draft_id)
        self._refresh_draft_rows(typing)

    def _keep_orphan_draft(self, tab: TerminalTab) -> None:
        """Text a closing tab holds for a session that has no id to file it
        under (`_save_composer_draft`: an unresolved session, a fork) is kept
        as a new chat's draft, with what the tab launched with: a first
        prompt whose shell ended before it was typed, or a composer's text
        in a tab that is closed, detached or quit with. Once per tab: a quit
        can save one twice, itself and as its page closes."""
        if tab.is_new_chat or tab.orphan_draft_kept or not (tab.fork or not tab.session_id):
            return
        text = tab.capture_composer_draft()
        if not tab.start_cwd or not quitrules.has_text([text]):
            return
        options = tab.session.options
        self.state.set_new_chat_draft(
            newchat.new_draft_id(),
            newchat.draft_record(
                cwd=tab.start_cwd,
                provider=tab.provider.id,
                text=text,
                worktree=options.worktree if options else None,
                layout=None,
                created=time.time(),
                model=options.model if options else "",
                effort=options.effort if options else "",
                sandbox=options.sandbox if options else None,
            ),
        )
        tab.orphan_draft_kept = True
        self._refresh_draft_rows()
        self.show_toast(_("Your unsent prompt was kept as a draft"))

    def _on_new_chat_send(
        self,
        tab: TerminalTab,
        text: str,
        worktree: bool,
        sandbox: bool,
        model: str,
        effort: str,
        page: Adw.TabPage,
    ) -> None:
        """The screen's Send: settle the launch the way _launch_new_session
        settles a console launch — the worktree flag as the checkbox says
        (never outside a git checkout), trust written where the CLI's
        worktree flag reads it, the sandbox as the Sandboxed box says
        (never where no box can be built; permission prompts off inside it
        when the setting says so), --model and --effort as the pickers say
        ("" passes nothing, and the CLI runs on its configured default) —
        then start the session with the prompt, or with none: an empty
        *text* is the screen's *Empty Session*, the agent started at its
        own input box. The draft is spent: the text is about to be the
        session's first turn, and the dock's shells go on under the session
        id from here."""
        if page in self._new_chat_sends_held:
            return  # a second Send while the first waits below: one launch
        if not worktree:
            self._send_new_chat(tab, text, False, sandbox, model, effort, page)
            return
        # The checkbox is shown only in a checkout, and whether this is one
        # is the service's answer, which the tab asked for
        # (`checkouts.ask_answer`). A Send before the answer carries the
        # box's wish (the project's default, a draft's choice:
        # `newchat.worktree_wish`) and waits here for it. What the answer
        # then does is `newchat.send_outcome`: a worktree in a checkout,
        # plain in what is known to be none, and **no launch at all** when
        # the service could not be asked (a refusal, no link, nothing
        # within `checkouts.ANSWER_TIMEOUT_S`): a session started outside
        # the worktree the user asked for would edit the checkout it was
        # meant to protect, so the screen and its draft stay and a toast
        # says why.
        token = self._new_chat_sends_held[page] = object()

        def answered(answer: bool | None) -> None:
            held = self._new_chat_sends_held.get(page) is token
            if held:
                del self._new_chat_sends_held[page]
            if not newchat.send_goes_on(held, tab.get_root() is not None):
                return  # called off (the page left this window), or the tab went
            outcome = newchat.send_outcome(True, answer)
            if outcome == newchat.SEND_REFUSED:
                tab.set_new_chat_held(False)
                self.show_toast(
                    _("Couldn't check whether this folder is a git checkout. Nothing was started.")
                )
                return
            try:
                self._send_new_chat(
                    tab, text, outcome == newchat.SEND_WORKTREE, sandbox, model, effort, page
                )
            finally:
                # The launch declined, or raised: the screen is back (a no-op
                # once the launch took it down).
                tab.set_new_chat_held(False)

        tab.when_checkout_known(answered)
        if page in self._new_chat_sends_held:
            # The answer is still out: the screen waits with the Send, so
            # nothing typed or picked meanwhile is lost to the launch.
            tab.set_new_chat_held(True)

    def _call_off_new_chat_send(self, page: Adw.TabPage) -> None:
        """*page* is leaving this window (closed, or handed to another)
        with its Send still held: the hold is this window's, so it ends
        here without a launch, and the screen (should it live on in
        another window) is usable again."""
        if self._new_chat_sends_held.pop(page, None) is None:
            return
        tab = page.get_child()
        if isinstance(tab, TerminalTab):
            tab.set_new_chat_held(False)

    def _send_new_chat(
        self,
        tab: TerminalTab,
        text: str,
        worktree: bool,
        sandbox: bool,
        model: str,
        effort: str,
        page: Adw.TabPage,
    ) -> None:
        """`_on_new_chat_send` with the worktree flag settled (never outside
        a git checkout)."""
        if tab.get_root() is None:
            return  # the tab went while the service answered
        cwd = tab.start_cwd or ""
        if worktree:
            self.store.trust_folder(cwd, launch=True)  # see _launch_new_session
        options = replace(
            tab.launch_options or SessionOptions(),
            worktree=worktree,
            model=model or "",
            effort=effort or "",
            sandbox=False,
        )
        if self._sandbox_for_new_session(cwd, choice=bool(sandbox)):
            options = self._sandboxed_options(options)
        self._cancel_new_chat_save(page)
        draft_id = self._placeholder_pages.get(page)
        if newchat.is_draft_id(draft_id):
            self.state.remove_new_chat_draft(draft_id)
            panelhistory.delete(draft_id)
        tab.begin_session(options, text)
        self._refresh_draft_rows()  # the row reads "New Thread" again

    def _open_new_chat_draft(self, draft_id: str) -> bool:
        """Bring a kept draft back onto a new-chat screen — in the window
        that already has it open, if one does, else a fresh tab here, behind
        the same folder-trust question a new session gets. False when there
        is no such draft any more (sent, and its screen waiting on a session
        id; or discarded) — nothing was opened."""
        record = self.state.get_new_chat_draft(draft_id)
        if record is None:
            return False
        app = self.get_application()
        for other in (app.get_windows() if app is not None else []):
            if isinstance(other, MainWindow) and other is not self:
                page = other._placeholder_page(draft_id)
                if page is not None:
                    other.tab_view.set_selected_page(page)
                    other.present()
                    return True
        cwd = record["cwd"]
        provider = get_provider(record["provider"])

        def proceed() -> None:
            # A chat's throwaway dir that was swept is made again by the
            # service, at the spawn of the screen's shells or its session.
            tab = TerminalTab(
                cwd=cwd, session_id=None, settings=self.state.settings, provider=provider,
                new_chat=True, worktree_default=self._worktree_for_new_session(cwd),
                sandbox_default=self._sandbox_for_new_session(cwd),
            )
            page = self._add_tab(
                tab,
                _("New chat") if chats.is_chat_cwd(cwd) else GLib.path_get_basename(cwd),
                f"new {provider.name} session — {cwd}",
            )
            self._add_placeholder(page, tab, cwd, draft_id)
            tab.restore_new_chat(
                draft_id,
                record["text"],
                record.get("worktree"),
                record.get("layout"),
                record.get("model", ""),
                record.get("effort", ""),
                sandbox=record.get("sandbox"),
            )
            tab.draft_stated = newchat.draft_content(record)
            self._mark_draft_seen(draft_id, record)

        self._with_folder_trust(cwd, provider, proceed)
        return True

    def _mark_draft_seen(self, draft_id: str, record: dict) -> None:
        """Tell the service that the user has *record*'s text before them, when
        it came from the web: the record as it was shown, without the web's mark
        (newchat.WEB_MARK). From then on this window's writes and its removal
        are of a text it showed, and the service keeps no copy of it. A newer
        text the phone saved meanwhile is kept as one."""
        if record.get(newchat.WEB_MARK):
            self.state.set_new_chat_draft(draft_id, newchat.seen_draft(record))

    def _discard_new_chat_draft(self, draft_id: str, page: Adw.TabPage | None = None) -> None:
        """The draft row's trash button: forget the draft, after asking —
        it is the user's own writing, or a terminal panel kept for it, and
        there is no undo.

        With *page*, the draft is open on a new-chat screen in this window:
        the screen's text is what is asked about (the state's record trails
        it by a save delay), and the tab closes along with the draft — the
        close does the forgetting (see _save_new_chat_draft), so a close the
        tab's own confirmations decline (a running panel command, an
        unsaved editor buffer) keeps the draft as well. A screen with nothing
        written on it (only a shell beside it, or text just emptied) closes
        without a question: the shell is in view, and a running command in
        it gets the tab's own ask. A kept draft with no screen open always
        asks — what it holds is out of sight."""
        record = self.state.get_new_chat_draft(draft_id)
        tab = page.get_child() if page is not None else None
        if isinstance(tab, TerminalTab):
            text = tab.new_chat_text()
        elif record is not None:
            text = record["text"]
        else:
            return

        def discard() -> None:
            if page is not None:
                self._discarding_drafts.add(page)
                self.tab_view.close_page(page)
                return
            if record is not None:
                self._mark_draft_seen(draft_id, record)  # the question quoted it
            self.state.remove_new_chat_draft(draft_id)
            panelhistory.delete(draft_id)
            self._refresh_draft_rows()

        if page is not None and not text.strip():
            discard()
            return
        dialogs.confirm_dialog(
            self,
            _("Discard draft?"),
            _("“{label}” will be forgotten, along with any terminal panel it kept.").format(
                label=newchat.draft_label(text, _("Draft"))
            ),
            _("Discard"),
            discard,
        )

    def _refresh_draft_rows(self, typing: bool = False) -> None:
        """Every window's sidebar re-reads the drafts (they live in the
        shared state, so a change here is a change everywhere): now, or for
        one that is being typed once that has rested."""
        app = self.get_application()
        windows = app.get_windows() if app is not None else [self]
        for window in windows:
            if isinstance(window, MainWindow) and not window.closed_for_good:
                if typing:
                    window.sidebar.sync_drafts()
                else:
                    window.sidebar.refresh_drafts()

    # -- continue the last session in a folder ------------------------------

    def _continue_session(self, provider) -> None:
        self._cont_provider = provider or self._default_provider()
        choosers.choose_folder(
            self, _("Choose project directory"), self._visible_project_dir(), self._on_continue_folder
        )

    def _on_continue_folder(self, cwd: str) -> None:
        provider = getattr(self, "_cont_provider", None) or self._default_provider()
        self._with_folder_trust(cwd, provider, lambda: self._launch_continue(cwd, provider))

    def _launch_continue(self, cwd: str, provider) -> None:
        # A --continue picks up whatever session is newest there; the box
        # follows the project's default for new sessions (with the
        # prompts-off mode the setting gives a box), and the tab's resolver
        # marks the session it lands on as sandboxed.
        options = (
            self._sandboxed_options(SessionOptions()) if self._sandbox_for_new_session(cwd) else None
        )
        tab = TerminalTab(
            cwd=cwd, settings=self.state.settings, provider=provider,
            continue_recent=True, options=options,
        )
        self._add_tab(tab, GLib.path_get_basename(cwd), f"continue {provider.name} — {cwd}")

    def _add_tab(
        self, tab: TerminalTab, title: str, tooltip: str, background: bool = False
    ) -> Adw.TabPage:
        """`background` leaves the user where they were: the new page is
        appended and wired up as usual, but doesn't take the selection, raise
        the tab area, or pull the keyboard focus over (see
        start_background_session).

        With nothing selected, though, Adw.TabView selects the appended page
        itself, and a selected page whose content stack still shows the empty
        state is a tab nobody — not even the placeholder row's own open — can
        get back to. So an empty tab view falls through to the foreground tail:
        there was nothing on screen to interrupt anyway.
        """
        background = background and self.tab_view.get_selected_page() is not None
        page = self.tab_view.append(tab)
        page.set_title(title)
        page.set_tooltip(tooltip)
        self._wire_tab(tab, page)
        if not background:
            self.tab_view.set_selected_page(page)
            self.content_stack.set_visible_child_name("tabs")
        # Runs either way: the bar's order is the sidebar's, and the new row
        # this tab brings with it reshuffles that order regardless.
        self._sort_tabs()  # appended at the end; slot it in beside its row
        if not background:
            self._focus_terminal_soon(tab)
        return page

    @staticmethod
    def _focus_terminal_soon(tab: TerminalTab) -> None:
        """Give *tab*'s terminal the keyboard on the next turn of the main
        loop, before anything the user does next. Never at an idle's own
        priority: that waits for the drawing to pause, and then takes the
        keyboard from wherever the user has put it meanwhile (the sidebar's
        search). A composer raised for a draft then takes it from the terminal
        (`TerminalTab.open_composer`), so the search never gets it back. A
        menu or dialog the tab was opened from takes nothing back as it closes
        (check_single_tab_text.py has a row's menu)."""
        GLib.idle_add(tab.grab_terminal_focus, priority=GLib.PRIORITY_DEFAULT)

    # -- tab wiring ----------------------------------------------------------

    def _wire_tab(self, tab: TerminalTab, page: Adw.TabPage) -> None:
        """Connect a page's tab to this window — every signal and controller an
        open tab is watched through, plus the lookups it reads back.

        Recorded rather than fired and forgotten, because a page can leave for
        another window (see hand_over_page) and everything wired here has to
        come off first: the handlers are bound to *this* window, and a
        transferred page left wired to the one it came from would go on
        reporting its agent's turns to a sidebar it no longer sits in.
        """
        handlers: list[tuple[GObject.Object, int]] = []
        controllers: list[tuple[Gtk.Widget, Gtk.EventController]] = []

        def watch(obj: GObject.Object, signal: str, handler, *args) -> None:
            handlers.append((obj, obj.connect(signal, handler, *args)))

        watch(tab, "process-exited", self._on_process_exited, page)
        watch(tab, "session-resolved", self._on_session_resolved, page)
        watch(tab, "fork-resolved", self._on_fork_resolved)
        watch(tab, "toast", self._on_tab_toast)
        watch(tab, "panel-size-changed", self._on_panel_size_changed)
        watch(tab, "panel-position-changed", self._on_panel_position_changed)
        watch(tab, "editor-size-changed", self._on_editor_size_changed)
        watch(tab, "editor-pop-out-requested", self._pop_out_editor)
        watch(tab, "bell", self._on_bell)
        watch(tab, "attachments-changed", self._on_tab_attachments_changed)
        watch(tab, "activity-changed", self._on_tab_activity_changed, page)
        watch(tab, "run-finished", self._on_tab_run_finished, page)
        watch(tab, "close-budget", self._on_tab_close_budget, page)
        watch(tab, "draft-changed", self._on_tab_draft_changed)
        watch(tab, "new-chat-changed", self._on_new_chat_changed, page)
        watch(tab, "new-chat-send", self._on_new_chat_send, page)
        # Its first prompt is in: a tab that was waiting for that can go now.
        watch(tab, "prompt-typed", lambda _tab: self._schedule_make_room())
        # An unstarted thread is no open tab for the record, and it is known for
        # one only at its empty box, long after its page opened.
        watch(tab, "unstarted-changed", lambda _tab: self._open_tabs_changed())
        # The PR hub: the tab writes its footer list through it and follows
        # everyone else's writes and fetches from it (see prstore).
        tab.set_pr_store(self.store.pr_store)
        tab.set_panel_size_lookup(self._panel_size_seed)
        tab.set_editor_width_lookup(lambda: int(self.state.get_setting("editor_width") or 0))
        # A redraw of an unselected tab is output the user hasn't seen:
        # the page's attention mark (the busy verdict itself is the
        # service's, off the pty's own output).
        watch(tab.terminal, "contents-changed", self._on_terminal_output, page)
        # Capture phase so the keystroke is seen even though VTE consumes it;
        # EVENT_PROPAGATE below leaves it for VTE to deliver as usual.
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_terminal_key_pressed, page)
        tab.terminal.add_controller(keys)
        controllers.append((tab.terminal, keys))
        # Any button, capture phase, never claimed: the click still reaches
        # VTE untouched, this only wants to know the user is at the terminal.
        # Hung on the terminal's area rather than the terminal, so the empty
        # gutter beside a width-limited terminal counts too.
        clicks = Gtk.GestureClick(button=0)
        clicks.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        clicks.connect("pressed", self._on_terminal_click, page)
        tab.terminal_area.add_controller(clicks)
        controllers.append((tab.terminal_area, clicks))
        self._tab_wiring[page] = _TabWiring(handlers, controllers)

    def _unwire_tab(self, page: Adw.TabPage) -> None:
        """Undo _wire_tab: the page's tab stops talking to this window, which
        it is leaving for another (`hand_over_page`) or for good
        (`_on_page_detached`): the wiring names the page, and a page that is
        named is not freed. A no-op the second time."""
        wiring = self._tab_wiring.pop(page, None)
        if wiring is None:
            return
        for obj, handler in wiring.handlers:
            obj.disconnect(handler)
        for widget, controller in wiring.controllers:
            widget.remove_controller(controller)

    # -- tab order mirrors the sidebar ---------------------------------------

    def _tab_row_id(self, page: Adw.TabPage, rows_by_session: dict[str, str]) -> str | None:
        """The sidebar row a tab belongs under, or None for a tab no row stands
        for — a chat, a replay, or a session archived out of the list while its
        tab stayed open."""
        placeholder_id = self._placeholder_pages.get(page)
        if placeholder_id is not None:
            return placeholder_id
        tab = page.get_child()
        if not isinstance(tab, TerminalTab) or not tab.session_id:
            return None
        return rows_by_session.get(tab.session_id)

    def _rows_by_session(self) -> dict[str, str]:
        """Which sidebar row stands for each session id. A tab is bound to the
        id the CLI runs, which after a /bg is a fork's; the row it belongs
        under is the one further up that chain. Topmost row wins if two claim
        the same id."""
        rows_by_session: dict[str, str] = {}
        for row_id in self.sidebar.row_order():
            for session_id in self.state.forward_chain(row_id):
                rows_by_session.setdefault(session_id, row_id)
        return rows_by_session

    def _sort_tabs(self) -> None:
        """Put the tab bar back in the sidebar's order, left to right.

        Every path that opens a tab appends it, and the sidebar reshuffles
        itself whenever a project moves or a session appears, so this runs
        after both. Tabs are moved into place one at a time from the left: each
        page already sitting at its target index stays put, so a bar that is
        already in order does no work at all.
        """
        if self._sorting_tabs:
            return
        pages = [self.tab_view.get_nth_page(i) for i in range(self.tab_view.get_n_pages())]
        if len(pages) < 2:
            return
        order = self.sidebar.row_order()
        rows_by_session = self._rows_by_session()
        row_ids = [self._tab_row_id(page, rows_by_session) for page in pages]
        wanted = tab_order(row_ids, order)
        if wanted == list(range(len(pages))):
            return
        self._sorting_tabs = True
        try:
            for position, index in enumerate(wanted):
                self.tab_view.reorder_page(pages[index], position)
        finally:
            self._sorting_tabs = False

    def _on_page_reordered(self, _view, _page: Adw.TabPage, _position: int) -> None:
        """A tab dragged to a new spot snaps back: the bar's order is the
        sidebar's, and the sidebar is where it can be changed (drag a project
        header there instead). Deferred to an idle so the snap lands after the
        tab bar has finished settling the drag."""
        self._open_tabs_changed()
        if self._sorting_tabs or self._sort_tabs_source is not None:
            return
        self._sort_tabs_source = GLib.idle_add(self._snap_tabs_back)

    def _snap_tabs_back(self) -> bool:
        self._sort_tabs_source = None
        self._sort_tabs()
        return GLib.SOURCE_REMOVE

    def _on_bell(self, tab: TerminalTab) -> None:
        """Ring for a terminal's BEL — how depends on where the user is.

        The bell goes through the delivery table (notifycenter.delivery), by
        the user's focus relative to the ringing tab (_focus_state). From the
        *selected* tab of the active window it is what it always was: the
        display's beep and the flash, and no history row — a bell you were
        there for is not history. So is every bell while the *Bells from
        other sessions* setting is off. From any other tab the bell is a
        notification: a card and the sound while some Collins window is
        active (the beep never said which of six sessions rang), a desktop
        notification titled with the session when none is, and a history
        row either way, coalesced onto the session's unread bell row — five
        bells from one shell are "Rang the bell ×5". The flash happens in
        every branch.

        The ringing is the app's to do rather than VTE's (whose own audible
        bell is switched off in TerminalTab), because VTE refuses to ring for
        a widget that was never realized — and a tab that has never been
        selected is exactly the one whose bell there is no other way to hear.
        The beep is still the display's, not a sound of ours: it reaches the
        user through the compositor, so the desktop's own alert-sound setting
        has the last word on whether anything is heard. Panel shells' bells
        ride the same path (they re-emit through the dock), so a `make`
        finishing in a session's panel rings that session's row: the row
        names the session, not the terminal.
        """
        page = self.tab_view.get_page(tab)
        focus = self._focus_state(page) if page is not None else notifycenter.FOCUS_SELECTED
        if focus != notifycenter.FOCUS_SELECTED and not self.state.get_setting("bell_notifications"):
            focus = notifycenter.FOCUS_SELECTED  # the setting keeps every bell a beep
        self._deliver(
            page,
            notifycenter.KIND_BELL,
            notifycenter.bell_body(),
            notifycenter.delivery(notifycenter.KIND_BELL, focus),
            msgid=notifycenter.BELL_MSGID,
        )

    def _flash_session(self, page: Adw.TabPage | None) -> None:
        """Flash the header bar, the ringing session's terminal, and its tab
        header and sidebar row — the latter two being the places that say
        which session wants attention when the bell isn't the selected
        tab's, the terminal being the one that is seen when it is.

        Rung by a terminal's BEL and by the `notify_user` tool, which wants
        the same "this session" cue for anyone still looking at the app.
        Takes the page rather than the tab so notify_session, which needs the
        page anyway, doesn't look it up twice."""
        flash(self._content_header)
        if page is None:
            return
        # The terminal itself, for the tab the user is looking at: the
        # header's 400ms tint and a row that is already selected-orange are
        # easy to miss from inside the terminal (see TerminalTab.flash_bell).
        flash_bell = getattr(page.get_child(), "flash_bell", None)
        if flash_bell is not None:
            flash_bell()
        tab_widget = self._tab_widget(page)
        if tab_widget is not None:
            flash(tab_widget)
        row_id = self._tab_row_id(page, self._rows_by_session())
        if row_id is not None:
            self.sidebar.flash_row(row_id)

    def _tab_widget(self, page: Adw.TabPage) -> Gtk.Widget | None:
        """The tab bar's header widget for a page, or None while the bar is
        hidden. AdwTabBar doesn't expose its tabs, so this walks its internal
        tree for the AdwTab holding this page. Matched through the tab's page
        property, never by position: the tabs sit in creation order in the
        tree, which _sort_tabs's reordering leaves behind.

        "AdwTab" is a private libadwaita type, not API — a libadwaita bump
        could rename it and the walk would find nothing. That fails soft
        (no tab flash, header and row still flash), so tolerated."""
        if not self.tab_bar.get_visible():
            return None

        def walk(widget: Gtk.Widget) -> Gtk.Widget | None:
            child = widget.get_first_child()
            while child is not None:
                if child.__gtype__.name == "AdwTab":
                    if child.get_property("page") == page:
                        return child
                else:
                    found = walk(child)
                    if found is not None:
                        return found
                child = child.get_next_sibling()
            return None

        return walk(self.tab_bar)

    def _on_fork_resolved(self, tab: TerminalTab, forked_id: str) -> None:
        """A sandboxed fork tab found the id the CLI minted for the forked
        conversation: sticky like its origin, so its own row resumes boxed
        — in the box the fork launched in, not its origin's."""
        self.state.set_sandboxed(forked_id, True, box=tab.sandbox_box)

    def _on_tab_toast(self, _tab: TerminalTab, text: str) -> None:
        """A tab's short message for the user (the sandbox chip's verdict on
        a directory), floated over the sessions panel like the archive's
        Undo. Plain text: toast titles are markup by default, and a path
        can carry an ampersand."""
        self.show_toast(text)

    def show_toast(self, text: str) -> None:
        """A short plain-text message over the sessions panel: a tab's,
        or the app's (a write the service refused, see remotestate). The
        panel is narrow and a toast's own title is one ellipsized line, so
        the text wraps in a label of its own: its end is often the point."""
        label = Gtk.Label(
            label=text, wrap=True, xalign=0.0, max_width_chars=36, css_classes=["heading"]
        )
        self.sidebar.toast_overlay.add_toast(Adw.Toast(custom_title=label))

    def _on_session_resolved(self, tab: TerminalTab, session_id: str, page: Adw.TabPage) -> None:
        """A fresh tab (new / continue / fork) discovered its session id: bind the
        tab to the session so the sidebar highlight, open-dedup, rename and status
        sync work exactly like a tab opened from the sidebar. A fork that hears
        an id of its own is that session from here on, and no fork; its page
        loses the "(fork)" of its title with it (_apply_resolved_sessions)."""
        if self._pages.get(session_id) not in (None, page):
            return  # another tab already owns this session
        tab.fork = False
        self._pages[session_id] = page
        # The box a sandboxed launch ran in is recorded against the id, and
        # settled, on the service (ServiceCore.session_resolved); so is the
        # plumbing baseline absorbed before the id was known.
        # A `--continue` tab lands on a session that may already have PRs
        # saved; a brand-new one has none, and this is a no-op for it.
        tab.restore_prs(self.store.pr_store.records(session_id))
        self._open_owed_pr_pages(tab, session_id)
        # The same for its images — and this call does double duty, writing
        # down anything the tab was shown while it still had no id to file it
        # under (see TerminalTab.restore_attachments).
        tab.restore_attachments(self.state.get_session_attachments(session_id))
        # And its unsent draft, with the same double duty: a tab that stashed
        # one before it knew its id gets it written down now.
        tab.restore_composer_draft(self.state.get_session_draft(session_id))
        self._pending_resolved[page] = (session_id, page.get_title())
        self._open_tabs_changed()  # its entry is the id now, not pty:<id>
        self._sync_status(session_id)
        self._update_active_row()  # the resolved tab may be the selected one
        self._apply_resolved_sessions()
        # The visible tab's session is known now: whether its project
        # directory is there is asked at once (PR-3.0 item 9, review S1).
        self._ask_visible_project_dir_if_unknown()

    def _on_tab_attachments_changed(self, tab: TerminalTab, records: object) -> None:
        """A tab saw an image: save the list against that tab's session.

        Skipped for two tabs (as the tab's own PR writes are — see
        TerminalTab._remember_prs). A fork shares the original's session id
        and would overwrite its list; a tab whose session isn't resolved yet
        has nowhere to write, and hands the list over again the moment it is
        (see _on_session_resolved).
        """
        if tab.fork or not tab.session_id:
            return
        self.state.set_session_attachments(tab.session_id, list(records or []))

    def _on_tab_draft_changed(self, tab: TerminalTab, draft: str) -> None:
        """A tab stashed (or gave back) an unsent composer draft: save it
        against that tab's session, where a "" is a deletion.

        Skipped for the same two tabs as the images above — a fork would
        overwrite the original's draft, and an unresolved tab has nowhere to
        write, handing it over again the moment it has one (see
        TerminalTab.restore_composer_draft).
        """
        if tab.fork or not tab.session_id:
            return
        self.state.set_session_draft(tab.session_id, draft)
        # A stash is a composer's close (or a send that spent the
        # draft): flushed past the mirror's debounce (remotestate).
        self.state.flush_drafts(tab.session_id)

    def _panel_size_seed(self, scope: str, mode: str) -> int:
        """The app-wide px a dock strip opens at before the tab has sized it
        itself: the last size set for that scope on that axis. A docked-page
        strip nobody has resized yet falls back to the shell panel's size —
        the only evidence there is of how wide a panel this user wants —
        rather than jumping to the default fraction."""
        size = int(self.state.get_setting(panel_size_key(scope, mode)) or 0)
        if not size and scope != "home":
            size = int(self.state.get_setting(panel_size_key("home", mode)) or 0)
        return size

    def _on_panel_size_changed(self, _tab: TerminalTab, scope: str, mode: str, size: int) -> None:
        """A divider was dragged: remember the size app-wide, so every panel
        of that kind opened from now on (in any tab) defaults to it. The
        shells' panel and the strip docked pages (PR views, attachments, the
        composer) live in keep their sizes apart — widening a PR page should
        not widen the shell panel behind it."""
        key = panel_size_key(scope, mode)
        if self.state.get_setting(key) != size:
            self.state.set_setting(key, size)

    def _on_panel_position_changed(self, _tab: TerminalTab, mode: str) -> None:
        """Rotating a tab took the panel with it (its old strip emptied):
        the edge it landed on becomes the app-wide default, exactly as the
        bottom/right swap sets it."""
        if self.state.get_setting("panel_position") != mode:
            self.state.set_setting("panel_position", mode)

    def _on_editor_size_changed(self, _tab: TerminalTab, size: int) -> None:
        """A divider was dragged: remember the width app-wide, so every
        editor panel opened from now on (in any tab) defaults to it."""
        if self.state.get_setting("editor_width") != size:
            self.state.set_setting("editor_width", size)

    def _on_store_refreshed(self, _store, _order_changed: bool) -> None:
        self._sync_trash_archived_action()
        # A resolved session's row may land after the resolve itself.
        self._ask_visible_project_dir_if_unknown()
        if self._reopen_waiting:
            self._apply_reopen_waiting()
        if self._restore_session_id is not None:
            self._apply_restore_session()
        if self._pending_resolved:
            self._apply_resolved_sessions()
        # A transcript that moved under a session on worktree entry is the
        # service's to follow (ServiceCore.sync_transcript_paths, PR-1.12d).
        self._refresh_tab_titles()
        # Freshly discovered rows start with no status; re-assert the
        # status of the rows the service says run as /bg agents (a row made by
        # this refresh took its `background` without a signal) and the
        # in-tab status of the rows this window's tabs show (the rows of a
        # restarted service land after the reattach: V5-S1). Differences only.
        self._resync_statuses()
        # A row can come or go busy without a busy-changed (an archive takes
        # a working one off the list).
        self._sync_working_pole()
        self._schedule_launch_sweep()

    def _schedule_launch_sweep(self) -> None:
        """Line up the one PR sweep a launch runs by itself.

        A restored mark is the last thing the previous run knew (see
        prstatus.to_record), which is the right thing to *show* immediately and
        the wrong thing to leave standing: overnight the checks finished and
        somebody replied. So the panel asks once, unprompted, and the marks
        settle into today's answers a few seconds after the window opens —
        without a click, and without a poll pestering GitHub all day.

        Waits for the store's first scan, since a sweep with no sessions in it
        is nothing, and then a little longer: opening a window already spawns a
        shell per restored tab, and this is `gh` per directory on top. The
        delay keeps the two out of each other's way — the button spins for it,
        so the wait is visible rather than mysterious.
        """
        if self._launch_sweep_done or self._launch_sweep_source is not None:
            return
        if not self.store.session_count():
            return  # nothing to sweep yet; the next scan may have some
        if not self.state.get_setting("refresh_prs_on_launch"):
            self._launch_sweep_done = True
            return
        self._launch_sweep_source = GLib.timeout_add(_LAUNCH_SWEEP_DELAY_MS, self._launch_sweep)

    def _launch_sweep(self) -> bool:
        self._launch_sweep_source = None
        self._launch_sweep_done = True
        self.sidebar.refresh_pull_requests()
        return GLib.SOURCE_REMOVE

    def _apply_resolved_sessions(self) -> None:
        """Finish attaching resolved tabs once the store discovers their sessions
        (its rescan is debounced, so this may run a couple of seconds after the
        transcript appears)."""
        for page, (session_id, title) in list(self._pending_resolved.items()):
            session = self.store.get_session(session_id)
            if session is None:
                continue  # not scanned yet; retried on the next store refresh
            del self._pending_resolved[page]
            # A first turn that finished before this rescan landed flagged the
            # placeholder unread; the flag must outlive the row it sat on. So
            # must its synthetic "finished" row in the notification center:
            # removing the placeholder takes down the row under the
            # placeholder's key, and _reraise_green below raises the one
            # under the session's (see App._sync_green) — two synchronous
            # edges no idle-coalesced badge can see between, and the second
            # announced as the re-raise it is, not a new finish.
            placeholder_id = self._placeholder_pages.get(page, "")
            unread = self.sidebar.placeholder_unread(placeholder_id)
            self._remove_placeholder(page)  # the real sidebar row exists now
            # The message and bell rows the tab posted under the placeholder
            # id move to the session's, so a click on them and a visit to
            # the tab still find each other (see _rekey_notifications).
            self._rekey_notifications(placeholder_id, session_id, page)
            if page.get_title() == title:  # keep any manual rename/emoji
                page.set_title(self._tab_title(session))
            else:
                self._local_titles.add(page)
            page.set_tooltip(f"{session.project_name} — {session.session_id}")
            self._sync_status(session_id)
            # The busy flag's handoff is the service's: a session marked busy
            # while the store had no row for it gets its pole on the row
            # that exists now (service.tracking, on the store's refresh).
            if unread:
                self._reraise_green(session_id)
        self._update_active_row()  # hand the highlight from placeholder to real row

    def _reraise_green(self, session_id: str) -> None:
        """The handoff's half of a flag that outlives its placeholder: raise
        it on the session's row, whose synthetic row comes up in the center
        through the store's edge (App._sync_green) — and comes up quietly.

        A fresh green is announced (App._announce_finished → announce_finished),
        but this one is the placeholder's finish under a new name, announced
        already under the old one; a second card and a second chime for one
        finish would be one thing twice. The mark on _reraised_greens lasts
        exactly as long as the edge: set_unread emits synchronously, so the
        announcement runs, sees the mark, and keeps only the desktop banner
        (see _announce_finished) before the mark comes off.
        """
        self._reraised_greens.add(session_id)
        try:
            self.store.set_unread(session_id, True)
        finally:
            self._reraised_greens.discard(session_id)

    def _rekey_notifications(self, placeholder_id: str, session_id: str, page: Adw.TabPage) -> None:
        """The placeholder → real-row handoff, for the notification history
        and the desktop: every message and bell row *page*'s tab posted
        under *placeholder_id* is re-filed under *session_id*
        (NotificationCenter.rekey_session), and a desktop notification sent
        under the placeholder's key is taken down and, while the rows it
        spoke for are still unread, sent again under the session's.

        Left keyed by the placeholder, the rows would answer to nothing
        once the store's rescan lands: visiting the tab reads rows by the
        session id (_clear_unread), the sheet's click looks the session up
        by it (_open_notification), and the desktop notification is
        withdrawn by it (App._on_notifications_changed) — so a message from
        a brand-new tab would stay unread, its row a dead end and its
        banner standing, until marked read by hand. The card needs no
        rekey: it holds the page (see notifyoverlay.NotificationCard), and
        its row is the very object the center re-files.

        The re-send is what makes the banner's click land: sent under the
        placeholder, its action carried an empty session id (the tab had
        none), and the desktop shows a replacement under a new id as a new
        banner — a second one for the same message, but with a tab behind
        it, which for a user still away from Collins beats a banner whose
        click goes nowhere. It is only re-sent when one was sent in the
        first place (_desktop_keys) and the rows are still unread; one the
        user already read from the sheet was withdrawn then and stays down.
        A banner that spoke for the placeholder's *flag* rather than a row
        (*Announce finished runs*) is not this method's to re-send: the
        handoff carries the flag to the session's row next (_reraise_green),
        and the synthetic row coming up under the session's key re-sends it
        from there, with the tab behind it.
        """
        if not placeholder_id or not session_id:
            return
        center = self.notify_center
        center.rekey_session(placeholder_id, session_id)
        if placeholder_id not in self._desktop_keys:
            return
        self._desktop_keys.discard(placeholder_id)
        app = self.get_application()
        if app is not None:
            app.withdraw_notification(placeholder_id)
        latest = next(
            (
                row
                for row in center.rows()
                if row.session_id == session_id and not row.read and row.kind != notifycenter.KIND_FINISHED
            ),
            None,
        )
        if latest is not None:
            self._send_desktop_notification(
                page, session_id, latest.title or page.get_title(), notifycenter.row_body(latest)
            )

    def _refresh_tab_titles(self) -> None:
        """Keep tab titles in sync with the store: auto-generated titles arrive
        after the tab is already open, and sidebar renames / regenerated names
        land through here too. Session-bound titles are always derived from
        persisted state, so recomputing them never loses a manual rename."""
        for session_id, page in self._pages.items():
            if page in self._pending_resolved or page in self._local_titles:
                continue
            session = self.store.get_session(session_id)
            if session is None:
                continue
            title = self._tab_title(session)
            if page.get_title() != title:
                page.set_title(title)

    # -- chat sessions (headless streaming) --------------------------------

    def _new_chat_session_target(self, target: str) -> None:
        provider_id, _, variant_key = target.partition(":")
        self._new_chat_session(get_provider(provider_id), variant_key)

    def _new_chat_session(self, provider, variant_key: str = "") -> None:
        self._new_chat_provider = provider
        self._new_chat_variant_key = variant_key
        choosers.choose_folder(
            self, _("Choose project directory"), self._visible_project_dir(), self._on_new_chat_folder
        )

    def _on_new_chat_folder(self, cwd: str) -> None:
        self._start_new_chat_session(
            cwd,
            getattr(self, "_new_chat_provider", None),
            getattr(self, "_new_chat_variant_key", ""),
        )

    def _start_new_chat_session(self, cwd: str, provider=None, variant_key: str = "") -> None:
        # Same gate as the terminal launches: a chat session runs the agent
        # headlessly, where the CLI's own trust prompt never appears, so this
        # dialog is the only thing standing between an arbitrary picked folder
        # and an agent editing in it.
        provider = provider or self._default_provider()
        self._with_folder_trust(
            cwd, provider, lambda: self._launch_new_chat_session(cwd, provider, variant_key)
        )

    def _launch_new_chat_session(self, cwd: str, provider, variant_key: str = "") -> None:
        if not apilink.is_local():
            # A local extra (D54 (3)): the chat runs on this device, in a
            # folder of the service's. The menus hide the entries too.
            return
        variants = provider.chat_variants()
        variant = provider.chat_variant(variant_key) or (variants[0] if variants else None)
        if variant is None:
            return
        tab = ChatSessionTab(cwd=cwd, provider=provider, variant=variant)
        page = self.tab_view.append(tab)
        page.set_title(_("Chat — {dir}").format(dir=GLib.path_get_basename(cwd)))
        page.set_tooltip(f"{provider.name} chat — {cwd}")
        self.tab_view.set_selected_page(page)
        self.content_stack.set_visible_child_name("tabs")

    def _on_resume_chat_action(self, _action, param: GLib.Variant) -> None:
        variant_key, _, session_id = param.get_string().partition(":")
        session = self.store.get_session(session_id)
        if session is None:
            return
        if not apilink.is_local():
            # A local extra (D54 (3)), as in _launch_new_chat_session.
            return
        provider = get_provider(session.provider)
        variants = provider.chat_variants()
        variant = provider.chat_variant(variant_key) or (variants[0] if variants else None)
        if variant is None:
            return
        tab = ChatSessionTab(
            cwd=session.resume_at, provider=provider, variant=variant,
            resume_session_id=session_id,
        )
        page = self.tab_view.append(tab)
        page.set_title(_("Chat — {name}").format(name=self.store.display_name(session)))
        page.set_tooltip(f"{provider.name} chat — {session.session_id}")
        self.tab_view.set_selected_page(page)
        self.content_stack.set_visible_child_name("tabs")

    # -- session replay ----------------------------------------------------

    def _on_replay_action(self, _action, param: GLib.Variant) -> None:
        session = self._session_for(param)
        if session is not None:
            self._open_replay(session)

    def _open_replay(self, session: Session) -> None:
        tab = ReplayTab(session)
        page = self.tab_view.append(tab)
        page.set_title(_("Replay — {name}").format(name=self.store.display_name(session)))
        page.set_tooltip(f"replay — {session.project_name} — {session.session_id}")
        self.tab_view.set_selected_page(page)
        self.content_stack.set_visible_child_name("tabs")

    def _on_tab_bar_toggled(self, button: Gtk.ToggleButton) -> None:
        """Purely visual: the tabs (and their sessions) keep running underneath."""
        show = button.get_active()
        self.tab_bar.set_visible(show)
        self.state.set_setting("show_tab_bar", show)
        self._sync_window_title()

    # -- window title --------------------------------------------------------

    def _sync_window_title(self) -> None:
        """With the tab bar hidden nothing on screen names the session you are
        looking at, so the window title (content header, alt-tab, dock) carries
        the active tab's title instead of the bare app name. Showing the tab
        bar hands that job back to the tabs and restores "Collins"."""
        page = self.tab_view.get_selected_page()
        title = page.get_title().strip() if page is not None else ""
        if self.tab_bar.get_visible() or not title:
            self.set_title(_APP_TITLE)
        else:
            self.set_title(title)

    def _on_page_attached(self, _view: Adw.TabView, page: Adw.TabPage, _pos: int) -> None:
        # Titles are set from a dozen places (session rename, emoji, store
        # refresh…); watching the page itself catches all of them.
        self._title_handlers[page] = page.connect("notify::title", self._on_page_title_changed)
        # An unresolved tab has no session to sync a status for, and it is
        # still a tab: the item is Active for it and counts it in the tooltip.
        self._notify_tray()
        self._open_tabs_changed()

    def _on_page_detached(self, _view: Adw.TabView, page: Adw.TabPage, _pos: int) -> None:
        handler = self._title_handlers.pop(page, None)
        if handler is not None:
            page.disconnect(handler)
        # Closed or dragged to another window either way: this window's
        # per-page trackers are done with it. (A handover has already taken
        # copies of the ones the destination keeps, and unwired the tab.)
        self._unwire_tab(page)
        if self._menu_page is page:  # the last one a tab's menu was opened on
            self._menu_page = None
        self._cancel_new_chat_save(page)
        self._call_off_new_chat_send(page)
        self._discarding_drafts.discard(page)
        self._kept_told.discard(page)
        self._notify_tray()
        self._open_tabs_changed()

    def _on_page_title_changed(self, page: Adw.TabPage, _pspec) -> None:
        if page is self.tab_view.get_selected_page():
            self._sync_window_title()

    def _on_caffeine_toggled(self, button: Gtk.ToggleButton) -> None:
        if self._syncing_caffeine:  # the app pushing its state in, not a click
            return
        app = self.get_application()
        if hasattr(app, "set_caffeine_enabled"):
            # A plain click arms the default mode, Until idle — off once the
            # sessions have been quiet a while. The context menu is what picks
            # a clock timer or Indefinitely instead. (Ignored turning off.)
            app.set_caffeine_enabled(button.get_active(), duration=WHILE_ACTIVE)
        self._sync_caffeine_visuals()

    def _on_caffeine_secondary(self, gesture: Gtk.GestureClick, *_args) -> None:
        """The button's right-click. Claimed, or the press keeps bubbling up
        to the header bar's window handle, whose own gesture answers any
        secondary click with the compositor's window menu (Take Screenshot,
        Minimize, Maximize, Close) -- under mutter that request never fails,
        so the window menu took the grab and our popover never showed."""
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._show_caffeine_menu()

    def _show_caffeine_menu(self) -> None:
        """Right-click on the Caffeine button: how long to stay awake for, and
        whether staying awake includes the screen."""
        menu = Gio.Menu()
        for key in DURATION_KEYS:
            if follows_activity(key):
                # Ticked while it's the running mode, so the menu shows what a
                # plain click armed — and untickable, to turn it off again.
                menu.append(duration_label(key), "win.caffeine-until-idle")
            else:
                menu.append(duration_label(key), f"win.caffeine-timer::{key}")
        # The screen switch under a separator: a different question from how
        # long. (The menu used to be flat to dodge the separator sizing bug
        # contextmenu.popup_from now sidesteps.)
        screen = Gio.Menu()
        screen.append(_("Keep screen on"), "win.caffeine-screen")
        menu.append_section(None, screen)
        self._caffeine_screen_action.set_state(
            GLib.Variant.new_boolean(bool(self.state.get_setting("caffeine_keep_screen_on")))
        )
        self._sync_caffeine_menu_state()
        popover = Gtk.PopoverMenu.new_from_model(menu)
        contextmenu.popup_from(popover, self.caffeine_btn)

    def _on_caffeine_screen(self, action: Gio.SimpleAction, _param) -> None:
        """The menu's checkbox: same setting Preferences writes, and it lands
        on a Caffeine Mode that's already running rather than waiting for the
        next time it's turned on."""
        keep_on = not action.get_state().get_boolean()
        action.set_state(GLib.Variant.new_boolean(keep_on))
        self.state.set_setting("caffeine_keep_screen_on", keep_on)
        app = self.get_application()
        if hasattr(app, "refresh_caffeine_inhibit"):
            app.refresh_caffeine_inhibit()  # resyncs every window's button too
        else:
            self._sync_caffeine_visuals()

    def _on_caffeine_until_idle(self, action: Gio.SimpleAction, _param) -> None:
        """The menu's Until idle tick. Ticking it on arms the default mode, the
        same as clicking the button; ticking it off turns Caffeine Mode off
        rather than leaving it on with no duration picked. The state itself is
        set from the app afterwards (`_sync_caffeine_menu_state`), so a refused
        inhibit can't leave a tick standing over a mode that never started."""
        app = self.get_application()
        if hasattr(app, "set_caffeine_enabled"):
            if action.get_state().get_boolean():
                app.set_caffeine_enabled(False)
            else:
                app.set_caffeine_enabled(True, duration=WHILE_ACTIVE)

    def _on_caffeine_timer(self, _action, param: GLib.Variant) -> None:
        """A duration was picked: turn Caffeine Mode on for that long, replacing
        whatever timer was running before."""
        app = self.get_application()
        if hasattr(app, "set_caffeine_enabled"):
            app.set_caffeine_enabled(True, duration=param.get_string())

    def sync_caffeine_toggle(self) -> None:
        """Called by the app so every window's button tracks the shared state."""
        app = self.get_application()
        self._syncing_caffeine = True
        try:
            self.caffeine_btn.set_active(bool(getattr(app, "caffeine_enabled", False)))
        finally:
            self._syncing_caffeine = False
        self._sync_caffeine_visuals()

    def _sync_caffeine_visuals(self) -> None:
        app = self.get_application()
        on = self.caffeine_btn.get_active()
        remaining = getattr(app, "caffeine_remaining", None) if on else None
        self.caffeine_btn.set_icon_name(
            "caffeine-cup-full-symbolic" if on else "caffeine-cup-empty-symbolic"
        )
        keep_screen_on = bool(self.state.get_setting("caffeine_keep_screen_on"))
        if remaining is None:
            # No countdown under Until idle means something is still working —
            # or the mode is dozing, its grace long spent: the tooltip is the
            # only place that can tell the two apart.
            tooltip = toggle_tooltip(
                on=on,
                keep_screen_on=keep_screen_on,
                while_active=bool(getattr(app, "caffeine_follows_activity", False)),
                dozing=bool(getattr(app, "caffeine_dozing", False)),
            )
        else:
            tooltip = countdown_tooltip(remaining, keep_screen_on=keep_screen_on)
        self.caffeine_btn.set_tooltip_text(tooltip)
        self._sync_caffeine_menu_state()
        self.caffeine_timer.set_visible(remaining is not None)
        if remaining is not None:
            self.caffeine_timer.set_label(format_remaining(remaining))
            self.caffeine_timer.set_tooltip_text(tooltip)

    def _sync_caffeine_menu_state(self) -> None:
        """Point the Until idle tick at the app's mode. Called on every visual
        refresh as well as when the menu opens, so a menu left open while the
        mode changes elsewhere — another window, a timer running out — doesn't
        keep showing a tick that no longer means anything."""
        app = self.get_application()
        self._caffeine_idle_action.set_state(
            GLib.Variant.new_boolean(bool(getattr(app, "caffeine_follows_activity", False)))
        )

    def _close_panel_page_or_tab(self) -> None:
        """Ctrl+W, closing one thing at a time from the inside out: the panel
        tab holding the focus (or the last one fronted), and only once this
        tab's dock has none left on show does the press reach the session tab
        itself. Dismissing a split is the cheap, repeated intent; ending a
        session is the expensive one, and it shouldn't sit one keystroke deep
        behind an open panel."""
        tab = self._current_terminal_tab()
        if tab is not None and tab.close_recent_panel_page():
            return
        self._close_current_tab()

    def _close_current_tab(self) -> None:
        page = self.tab_view.get_selected_page()
        if page is not None:
            self.tab_view.close_page(page)

    def _close_all_tabs(self) -> None:
        pages = [self.tab_view.get_nth_page(i) for i in range(self.tab_view.get_n_pages())]
        for page in pages:
            self.tab_view.close_page(page)

    def _exit_current_tab(self) -> None:
        """Header button: exit the focused session and close its tab without
        the session confirmation dialog — the click itself is the confirmation."""
        page = self.tab_view.get_selected_page()
        if page is not None:
            self._close_tab_direct(page)

    def _close_session_tab(
        self,
        session_id: str,
        going: Callable[[], None] | None = None,
        cancelled: Callable[[], None] | None = None,
        settled: set[tuple[Adw.TabPage, str]] | None = None,
    ) -> None:
        """Exit the session's own tab, whether or not it is the focused one —
        same no-dialog behavior as the header button. A session with no open
        tab has nothing to close (_stop_session ends one of those).
        *going*, *cancelled* and *settled* are `_close_tab_direct`'s."""
        page = self._row_page(session_id)
        if page is None:
            return
        self._close_tab_direct(page, going, cancelled, settled)

    def _stop_session(
        self,
        session_id: str,
        going: Callable[[], None] | None = None,
        cancelled: Callable[[], None] | None = None,
        settled: set[tuple[Adw.TabPage, str]] | None = None,
    ) -> None:
        """Sidebar row's stop button, and what an archive of a session with no
        tab here stops it with: end the session, wherever it runs — its
        tab here, its tab in another window (whose editor may have edits to
        ask about), or with no tab at all, in the service alone. *going* is
        called when nothing can cancel it any more, *cancelled* when the
        person did; *settled* is `_close_tab_direct`'s."""
        window = next((w for w in self._main_windows() if w._row_page(session_id) is not None), None)
        if window is not None:
            window._close_session_tab(session_id, going, cancelled, settled)
            return
        pty = self.store.pty_for(session_id)
        if pty is not None:
            self._stop_pty(pty, going, cancelled)

    # Agent ptys with no tab here whose stop is under way: pty -> the attempt.
    # The app's, not a window's: every window's sidebar has the row.
    _stopping_ptys: dict[int, object] = {}

    def _stop_pty(
        self,
        pty: int,
        going: Callable[[], None] | None = None,
        cancelled: Callable[[], None] | None = None,
    ) -> None:
        """End the session agent pty *pty* runs: through the tab showing it,
        when some window has one (a tab can be bound to no session id), else
        by the service's own graceful close, which needs no client attached."""
        app = self.get_application()
        for window in app.get_windows() if app is not None else [self]:
            page = window._page_for_pty(pty) if isinstance(window, MainWindow) else None
            if page is not None:
                window._close_tab_direct(page, going, cancelled)
                return
        if going is not None:
            going()
        link = apilink.current()
        if link is None or pty in self._stopping_ptys:
            return  # a second click would type the exit keys again
        stopping = self._stopping_ptys
        attempt = stopping[pty] = object()

        def kill() -> None:
            stopping.pop(pty, None)
            current = apilink.current()
            if current is not None and self.store.pty_running(pty):
                current.send({"t": "close", "pty": pty, "mode": "kill"})

        def refused(refusal: RequestRefused) -> None:
            log.info("stop of pty %s refused: %s", pty, refusal.msgid)
            stopping.pop(pty, None)
            if refusal.error == protocol.ERROR_REFUSED:
                kill()  # no exit keys for this agent: forced, as a tab's close is

        def over() -> bool:
            # The service forces a close nobody is attached to; another
            # client's attached window is told instead, and answers only for
            # a close of its own. So the budget is kept here as well. (The
            # other client loses no edits: its tab asks before it closes.)
            if stopping.get(pty) is attempt:
                kill()
            return GLib.SOURCE_REMOVE

        # No text: the exit keys are the service's to know.
        link.send({"t": "close", "pty": pty, "mode": "exit"}, on_refused=refused)
        GLib.timeout_add_seconds(CLOSE_BUDGET_S, over)

    def _close_tab_direct(
        self,
        page: Adw.TabPage,
        going: Callable[[], None] | None = None,
        cancelled: Callable[[], None] | None = None,
        settled: set[tuple[Adw.TabPage, str]] | None = None,
    ) -> None:
        """Shared tail of the no-dialog close paths above. The click confirmed
        exiting the *session* — it said nothing about unsaved
        editor edits, so those still get the Save Changes? ask before the page
        is waved through `_on_close_page`'s checks via `_close_ok`. Cancelling
        that dialog cancels the exit along with it. Popped-out editors
        count too: the pane still belongs to the tab.

        *cancelled* is another window's archive of the session: it hears of a
        Cancel here, and of a question already open here (which it leaves
        alone). The tab's panel is a thing that window could not show, so a
        command running in it is asked about too, and this window comes
        forward with its questions. *going* is called once none is left.
        With *settled*, the unsaved files somebody has said to lose, both were
        asked about already (`_ask_every_window`), and only a file that is not
        among them asks again."""
        tab = page.get_child()
        terminal = tab if isinstance(tab, TerminalTab) else None
        if page in self._close_asking:
            self.present()
            if cancelled is not None:
                cancelled()
            return
        if settled is not None and self._unsaved([page]) <= settled:
            if going is not None:
                going()
            self._close_settled(page)
            return
        if (
            cancelled is not None
            and terminal is not None
            and (terminal.editor_dirty_count() or terminal.panel_has_running_command())
        ):
            self.present()

        def proceed() -> None:
            self._close_asking.discard(page)
            if going is not None:
                going()
            if not self._page_alive(page):
                return  # the tab closed some other way while the dialog sat open
            self._close_ok.add(page)
            self.tab_view.close_page(page)

        def dismissed() -> None:
            self._close_asking.discard(page)
            self._archive_cancelled(page)  # cancelled: keep the session visible
            if cancelled is not None:
                cancelled()

        def after_editors() -> None:
            said = self._panel_sentence([page]) if cancelled is not None else ""
            if not said:
                proceed()
                return
            terminal.select_busy_panel_tab()
            dialogs.confirm_dialog(
                self,
                _("Stop and archive this session?"),
                said,
                _("Stop and Archive"),
                proceed,
                on_dismiss=dismissed,
            )

        self._close_asking.add(page)
        self._ask_save_editors([terminal] if terminal is not None else [], after_editors, dismissed)

    def _session_prompt_block(self, session_id: str) -> str:
        """Why a prompt sent to this session wouldn't land, or "" when it would.

        What the sidebar asks for a row's PR prompt actions (see
        SessionSidebar.prompt_block): the tab that would receive one is the
        window's, and only it can read what its agent is waiting at. With no
        tab at all the answer is this window's own — there is nothing here to
        type into, and opening the session is what changes that.
        """
        tab = self._session_tab(session_id)
        if tab is None:
            return _("This session has no tab open.")
        return tab.prompt_block()

    def _session_has_changes(self, session_id: str) -> bool:
        """Whether this session's terminal is sitting over uncommitted work.

        The other half of what a row's PR menu asks (see
        SessionSidebar.has_changes) — and the cwd it is asked about is the
        tab's live one, since an agent that moved into a worktree took the
        changes worth opening a pull request for with it.
        """
        tab = self._session_tab(session_id)
        return tab is not None and has_changes(tab.current_agent_cwd())

    def _session_live_cwd(self, session_id: str) -> str | None:
        """Where this session's terminal is right now, if it is open in a tab.

        What the sidebar asks before building a row's "Open In…" (see
        SessionSidebar.live_cwd): an open tab's agent may have moved since the
        transcript last recorded a cwd, and only the tab can see that.
        """
        tab = self._session_tab(session_id)
        return tab.current_agent_cwd() if tab is not None else None

    def _send_prompt(self, session_id: str, prompt: str) -> None:
        """A sidebar PR menu's prompt action: type it into the session's own
        tab, and bring that tab to the front so the answer is where the user is
        looking.

        Both checks again rather than assuming: rows are built long before they
        are clicked, and the tab may have been closed — or its prompt started —
        since the menu was opened. That is a race, not an ordinary no (the menu
        greys an action out for as long as it knows the session can't take one),
        so it is worth saying out loud: the click looked like it did something,
        and nothing was typed anywhere."""
        tab = self._session_tab(session_id)
        # The mirror's word first (no round trip for the plain no), then the
        # service's, off the live screen: the box must be empty right now.
        if tab is None or not tab.takes_prompt() or not tab.inject_prompt(prompt, when_empty=True):
            dialogs.error_dialog(
                self,
                _("Couldn't send that to the session"),
                self._session_prompt_block(session_id),
            )
            return
        self.tab_view.set_selected_page(self._page_for(session_id))

    def view_pr(self, session_id: str, url: str, unresolved: bool) -> None:
        """A sidebar PR mark's "View in Collins": the PR's native page, docked
        beside its session. With *unresolved*, the page lands on its first
        unresolved thread — the menu's deep-link row.

        The page lives in the session tab's panel dock, so the tab is what this
        follows. Another window holding it is handed the click — window and tab
        raised first, so the page opens where the user is now looking — because
        a session open over there is one this window must not resume a second
        time (see session_window). Only with no tab anywhere does this window
        open the session itself: the row said "show me this session's PR", and
        the session comes with it.
        """
        tab = self._session_tab(session_id)
        if tab is None:
            other = session_window(self.get_application(), session_id, skip=self)
            if other is not None:
                other.focus_session(session_id)
                other.view_pr(session_id, url, unresolved)
                return
            session = self.store.get_session(session_id)
            if session is None:
                return
            self.open_session(session)
            tab = self._session_tab(session_id)
            if tab is None:
                return
        page = self._page_for(session_id)
        if page is not None:
            self.tab_view.set_selected_page(page)
        tab.open_pr_page_url(url, unresolved=unresolved)

    def _session_has_tab(self, session_id: str) -> bool:
        """Whether this session is open in a tab — in any window, not just this
        one.

        What the sidebar asks before sending a PR mark's plain click to
        `view_pr` (see SessionSidebar.has_tab). Across windows because that is
        where the click would land: a session another window is running is one
        this window jumps to rather than opens, so it counts as open.
        """
        if self._session_tab(session_id) is not None:
            return True
        return session_window(self.get_application(), session_id, skip=self) is not None

    def _session_tab(self, session_id: str) -> TerminalTab | None:
        """The terminal tab a session is open in, if it is open in one."""
        page = self._page_for(session_id)
        tab = page.get_child() if page is not None else None
        return tab if isinstance(tab, TerminalTab) else None

    def _close_confirmed(self, page: Adw.TabPage) -> None:
        """Force-close (terminate the child) — the graceful-close fallback."""
        self._confirmed_closes.add(page)
        self.tab_view.close_page(page)

    def _page_alive(self, page: Adw.TabPage) -> bool:
        return any(
            self.tab_view.get_nth_page(i) is page for i in range(self.tab_view.get_n_pages())
        )

    def _ask_editor_then_tab_close(self, page: Adw.TabPage, tab: TerminalTab) -> None:
        """Two separate questions, in order: the editor's Save Changes? dialog
        first (when it has dirty buffers), then the session/panel confirm
        (when anything is busy). Cancelling either one leaves the tab open."""
        self._close_asking.add(page)

        def after_editor() -> None:
            if not self._page_alive(page):
                self._close_asking.discard(page)
                return
            if self._close_asks_agent(page, tab) or tab.panel_has_running_command():
                self._ask_tab_close(page, tab)  # manages _close_asking itself
                return
            self._close_asking.discard(page)
            self._close_ok.add(page)
            self.tab_view.close_page(page)

        def cancelled() -> None:
            self._close_asking.discard(page)
            self._archive_cancelled(page)  # cancelled: keep the session visible

        self._ask_save_editors([tab], after_editor, cancelled)

    def _close_asks_agent(self, page: Adw.TabPage, tab: TerminalTab) -> bool:
        """Whether closing *page* asks about its agent. A close does while the
        agent runs; an archive, which stops it either way, only while it works
        and the setting says to ask. An unstarted New Thread never counts."""
        session_id = self._archive_on_close.get(page)
        if session_id is not None:
            return (
                self.state.get_setting("archive_running_session") == "ask"
                and self._row_working(session_id)
            )
        return tab.has_running_command() and not tab.unstarted_thread()

    def _ask_tab_close(self, page: Adw.TabPage, tab: TerminalTab) -> None:
        """Confirm closing a tab with an active agent session and/or a command
        running in its panel shell. Unsaved editor buffers are not this
        dialog's concern — `_ask_editor_then_tab_close` already settled them
        with the Save Changes? dialog before asking here."""
        self._close_asking.add(page)
        archiving = self._archive_on_close.get(page)
        # With neither busy the no-op branch below closes without asking.
        agent_busy = self._close_asks_agent(page, tab)
        panel_busy = tab.panel_has_running_command()
        if panel_busy:
            # Reveal what's about to be killed: fronts the busy shell's tab,
            # showing its strip first if that strip is hidden.
            tab.select_busy_panel_tab()

        def do_close() -> None:
            self._close_asking.discard(page)
            self._close_ok.add(page)
            if self._page_alive(page):  # continue: graceful agent close, then teardown
                self.tab_view.close_page(page)

        def do_detach() -> None:
            # Detach instead (§3.21): the tab closes, the agent runs on in
            # the Collins service, and its panel shells beside it where the
            # service keeps them. The editors were settled before this dialog.
            self._close_asking.discard(page)
            if not self._page_alive(page):
                return
            self._close_ok.add(page)
            self._detached_pages.add(page)
            self.tab_view.close_page(page)

        if not agent_busy and not panel_busy:
            # Everything finished while the editor dialog sat open: nothing
            # left to confirm.
            do_close()
            return

        # An archive stops the session, so it offers no detach.
        can_detach = (
            agent_busy and tab.pty_id is not None and not tab.is_new_chat and archiving is None
        )
        if archiving is not None:
            heading = _("Stop and archive this session?")
            said = [self._working_sentence(archiving)] if agent_busy else []
            body = " ".join([*said, *filter(None, [self._panel_sentence([page])])])
        elif agent_busy and panel_busy:
            heading = _("Close tab with an active session?")
            body = _("The agent is asked to exit cleanly first; the command "
                     "running in this tab's terminal panel will be terminated.")
        elif agent_busy:
            heading = _("Close tab with an active session?")
            body = _("The agent is asked to exit cleanly first.")
        else:
            heading = _("Close tab with a running command?")
            body = _("A command is still running in this tab's terminal panel "
                     "and will be terminated.")
        if can_detach:
            body += " " + _("Detaching instead keeps the agent running in the "
                            "Collins service — open the session later to re-attach.")
            if panel_busy and not tab.keeps_panel_commands():
                body += " " + _("The command ends either way.")
        # A panel-only-busy tab has no agent session to exit — say "Close Tab".
        confirm_label = _("Exit Session") if agent_busy else _("Close Tab")
        if archiving is not None:
            confirm_label = _("Stop and Archive")

        def dismiss() -> None:
            self._close_asking.discard(page)
            self._archive_cancelled(page)  # cancelled: keep the session visible

        dialogs.confirm_dialog(
            self,
            heading,
            body,
            confirm_label,
            do_close,
            on_dismiss=dismiss,
            # Detach is what putting a session away means everywhere else, so
            # it is the default here; an archive is the person done with the
            # session, and offers none.
            default_response="extra" if can_detach else "confirm",
            extra_label=_("Detach Session") if can_detach else None,
            on_extra=do_detach if can_detach else None,
            keys={"e" if archiving is None else "s": "confirm", "d": "extra", "c": "cancel"},
        )

    def _working_sentence(self, session_id: str) -> str:
        name = next((item.display_name for item in self._items_for(session_id)), session_id[:8])
        return _("“{name}” is working right now. The agent is asked to exit cleanly first.").format(
            name=name
        )

    def _graceful_close(self, page: Adw.TabPage) -> None:
        """Ask the agent to exit cleanly (e.g. Claude's Ctrl+C Ctrl+C), then close
        once the shell returns. Falls back to a force-close after a timeout.
        Agents with no clean-exit command are force-closed directly. Collins
        never feeds /bg: a session kept running is a Detach (detach_page)."""
        tab = page.get_child()
        if not isinstance(tab, TerminalTab):
            self._close_confirmed(page)
            return
        exit_text = tab.provider.graceful_exit()
        if not exit_text:
            self._close_confirmed(page)
            return
        self._closing_pages.add(page)
        self._leave_closing_tab(page)
        # The keystrokes and the poll that follows them — nudges, the
        # worktree dialog's answer, the shell's exit, the force-close
        # budgets — are the session's, on the service; a budget running
        # out comes back as the tab's "close-budget" (_on_tab_close_budget).
        if not apilink.has(protocol.CAP_INTERNAL):
            # The close poll and its budget are the Collins service's; a
            # server without them may never say the agent left, so the
            # window keeps a budget of its own and closes with `kill` (spec
            # §3.4). The tab that left in time is no longer in the set.
            GLib.timeout_add_seconds(CLOSE_BUDGET_S, self._close_budget_over, page)
        if not tab.session.begin_close(exit_text):
            self._close_confirmed(page)

    def _close_budget_over(self, page: Adw.TabPage) -> bool:
        if page in self._closing_pages:
            self._close_confirmed(page)
        return GLib.SOURCE_REMOVE

    def _on_tab_close_budget(self, _tab: TerminalTab, _phase: str, page: Adw.TabPage) -> None:
        """The service's close poll ran out of budget for this page: the CLI
        (or its shell) never left. Force the close, as the window's budget
        always did."""
        if page in self._closing_pages:
            self._close_confirmed(page)

    def _leave_closing_tab(self, page: Adw.TabPage) -> None:
        """Hand the screen to a neighbouring tab as *page* starts draining.

        Stopping or archiving the session that is up on screen is the user
        saying they're done with it, but the tab lives on for as long as the
        graceful exit takes — Ctrl+C Ctrl+C, its nudges, then the shell's own
        exit — which is seconds of watching a session die. So make the switch
        the close is heading for now instead of when the page finally goes:
        the next tab along, or the previous one at the end of the strip, the
        same order AdwTabView would pick.

        Only when this page is the visible one, and only for a neighbour that
        isn't draining itself — closing every tab at quit would otherwise walk
        the selection across all of them on its way out (and the window is
        going anyway). With nothing else open there is nowhere to go and the
        tab stays up until it closes.
        """
        if self.tab_view.get_selected_page() is not page or self._quitting:
            return
        n_pages = self.tab_view.get_n_pages()
        pages = [self.tab_view.get_nth_page(i) for i in range(n_pages)]
        draining = {i for i, other in enumerate(pages) if other in self._closing_pages}
        position = neighbour_tab(self.tab_view.get_page_position(page), n_pages, draining)
        if position is not None:
            self.tab_view.set_selected_page(pages[position])

    def _on_repair_action(self, _action, param: GLib.Variant) -> None:
        """The row's "Repair session link" item: look for the background agent
        this row should reach, and link the row to it. Recovers the pairings
        the automatic paths can miss — a fork watch that died with the
        service before the CLI listed the agent, a replay that declined an
        ambiguous match, a restart-respawned job — where the row goes on
        pointing at a frozen transcript while its agent runs (or sits
        finished) with no row leading to it. The service's ``session.repair``
        job matches (the agent CLI and the transcripts are its machine's)
        and records the link; the answer is said here."""
        session_id = param.get_string()
        if self.store.get_session(session_id) is None or not apilink.has(protocol.CAP_JOBS):
            return

        def landed(event: jobclient.JobEvent) -> None:
            if not event.finished:
                return
            if not event.ok:
                log.info("repair %s: %s", session_id, event.text)
                self._on_repair_matched(session_id, None)
                return
            found = event.result.get("found")
            self._on_repair_matched(session_id, found if isinstance(found, str) else None)

        jobclient.start("session.repair", {"session": session_id}, landed)

    def _on_repair_matched(self, session_id: str, found: str | None) -> bool:
        """A repair's match: `found` is the agent's session id, "" when this
        session is itself the listed agent, or None when nothing in the agent
        list matches. The service has recorded the link and refreshed its
        agent list already; the row's line follows as its item does."""
        if found is None:
            dialogs.error_dialog(
                self,
                _("No matching agent"),
                _(
                    "No background agent matches this session — either its "
                    "agent is gone, or more than one candidate matched and "
                    "guessing would link the wrong one. The transcript "
                    "itself is intact."
                ),
            )
            return GLib.SOURCE_REMOVE
        if found:
            dialogs.info_dialog(
                self,
                _("Session linked"),
                _("Linked to its running background agent."),
            )
        else:
            dialogs.info_dialog(
                self,
                _("Nothing to repair"),
                _(
                    "This session is already its own background agent. "
                    "Opening it attaches to that agent."
                ),
            )
        return GLib.SOURCE_REMOVE

    def _on_backgrounded(self, _store, session_id: str) -> None:
        """A row's background-agent facts moved on the service (its
        `background`; service.bgagents, PR-1.12d): the look of a row
        with no tab follows."""
        self._sync_status(session_id)

    def _chain(self, session_id: str) -> set[str]:
        """Every id a row's conversation has run under — its own and each /bg
        fork's. They all stand for the same conversation, so a row's tab,
        status and pending-detach state can hang off any of them.

        The whole chain, not just its ends: a session backgrounded twice is
        mid-handoff under its previous fork's id while the newest one is being
        recorded, and that id is in the middle."""
        return set(self.state.forward_chain(session_id))

    def _page_for(self, session_id: str) -> Adw.TabPage | None:
        """The tab a sidebar row's session is open in. A row standing in for a
        live /bg fork is opened by attaching to that fork, so its tab is bound
        to the fork's id — look through the forwards too, newest first, so the
        liveliest binding wins if more than one is open."""
        return next(
            (
                page
                for sid in reversed(self.state.forward_chain(session_id))
                if (page := self._pages.get(sid))
            ),
            None,
        )

    def _items_for(self, session_id: str) -> list[SessionItem]:
        """The row items that speak for *session_id*: its own row's, or (an
        id with no row, such as a live /bg fork's stub) the rows standing
        in for it."""
        item = self.store.get_item(session_id)
        if item is not None:
            return [item]
        return [
            row_item
            for row_id in self.store.rows_representing(session_id)
            if (row_item := self.store.get_item(row_id)) is not None
        ]

    def _background_of(self, session_id: str) -> str:
        """The service's word on whether a row's conversation runs as a
        background agent (its item's `background`): "running" when the
        agent list lists it under any id of its chain, "pending" while a /bg
        fed for it waits for the list, "" otherwise."""
        return next((item.background for item in self._items_for(session_id) if item.background), "")

    def _is_detached(self, session_id: str) -> bool:
        """Whether a row's conversation is running as a background agent — under
        its own id, or under the id its /bg fork runs as. A pending detach
        counts: assume the /bg worked until the confirmation watch says
        otherwise (the service's watch: service.bgagents)."""
        return bool(self._background_of(session_id))

    def _detaching_now(self, session_id: str) -> bool:
        """Whether a /bg was fed for this row's conversation and hasn't been
        confirmed yet — the window in which the row stays disabled (its
        item's `backgrounding`, the service's)."""
        return any(item.backgrounding for item in self._items_for(session_id))

    def _row_status(self, row_id: str) -> str:
        page = self._page_for(row_id)
        if page is None:
            # No tab — but the session may still be running detached (/bg).
            return "background" if self._is_detached(row_id) else ""
        return "attention" if page.get_needs_attention() else "open"

    def _sync_status(self, session_id: str, detached: bool = False) -> None:
        """Recompute the status of every row this session shows up as: its own,
        plus any row standing in for it as a /bg fork with no row of its own.
        *detached*: its tab is going away and the session runs on in the
        service, so what the tab was flagged with still waits there."""
        for row_id in self.store.rows_representing(session_id):
            status = self._row_status(row_id)
            log.debug("status: %s -> %s", row_id, status or "(none)")
            self.store.set_status(row_id, status)
            # Unread means "something waits in this session" — a row whose
            # tab was closed, or handed to the background, has nothing to
            # return to, so the pulsing flag must not outlive the tab. A
            # detached one (every switch to another session is a detach) does:
            # it runs on, and its message is still unread in the history.
            if status not in ("open", "attention") and (status == "background" or not detached):
                self.store.set_unread(row_id, False)
        self.sidebar.update_footer()
        self._refresh_header_buttons()
        # A placeholder's tab going away can take the header's pole with it.
        self._sync_working_pole()
        # A tab appearing or going away moves everything the item shows:
        # whether it is Active at all, its tooltip, and its menu.
        self._notify_tray()

    # -- "the agent is working right now" ------------------------------------

    def _stop_watchers(self) -> None:
        """Drop every timer that would outlive the window: the launch's PR
        sweep holds a callback into a window that is going away (the detach
        poller and the activity polls are the service's)."""
        if self._launch_sweep_source is not None:
            GLib.source_remove(self._launch_sweep_source)
            self._launch_sweep_source = None

    def has_working_session(self) -> bool:
        """Whether any session with a tab in this window is working right
        now — what puts a barber pole on a row's guide line, archived
        sessions left out.

        Read live by Caffeine Mode's "while sessions are working" and by
        nothing else (see the app's _sessions_working), beside the store's
        rows, which speak for every session that has one: what this adds is
        a tab with no row to be counted by, a new thread's placeholder. An
        archived session is skipped here and not in _busy_sessions, which the
        header's pole reads too (beside every listed row).

        What counts as working is entirely the pole's business, which is what
        keeps the two honest: the service's tracker and its plumbing
        baseline (service.tracking) mean a session's own MCP servers don't
        hold the machine awake, while a dev server it left running still does.
        """
        return any(not self.store.row_out_of_sight(sid) for sid in self._busy_sessions())

    def _busy_sessions(self) -> set[str]:
        """The sessions this window's tabs run that the service calls busy:
        the rows' items, and the placeholders' own flags."""
        busy = {sid for sid in self._pages if (item := self.store.get_item(sid)) is not None and item.busy}
        busy |= {pid for pid in self._placeholder_pages.values() if self.sidebar.placeholder_busy(pid)}
        return busy

    def _sync_working_pole(self) -> None:
        """Run the sidebar header's barber pole while any session is working:
        one with a row, tab or no tab (a window shows one session and the
        rest run on in the service), or a tab with no row to carry the flag
        yet. The header says for the whole list what each row's pole says for
        its own, so it moves when the working row is scrolled out of sight or
        in a folded project."""
        working = any(item.busy for item in self.store.items_unordered()) or bool(self._busy_sessions())
        self.sidebar.set_sessions_working(working)

    def _on_row_busy_changed(self, _store, session_id: str, _busy: bool) -> None:
        """A row's busy flag moved (the service's verdict, on its item):
        the header's pole and the tray follow."""
        self._announce_owed.discard(session_id)
        self._sync_working_pole()
        self._notify_tray()  # the item's menu marks a working session

    def _on_tab_activity_changed(self, _tab: TerminalTab, busy: bool, page: Adw.TabPage) -> None:
        """The service's busy verdict for a tab's session, by its handle:
        what a placeholder row (no item to carry a flag) shows."""
        placeholder_id = self._placeholder_pages.get(page)
        if placeholder_id is not None:
            self._on_activity_changed(placeholder_id, busy)

    def _on_activity_changed(self, session_id: str, busy: bool) -> None:
        """A placeholder's busy edge (a resolved session's is its item's)."""
        log.debug("activity: %s -> %s", session_id, "busy" if busy else "idle")
        if self.sidebar.has_placeholder(session_id):
            # A "New Thread" row has no session item to hang the flag on.
            self.sidebar.set_placeholder_busy(session_id, busy)
            # The pole edge is the green's other edge: a flagged placeholder
            # counts only while it isn't working (the store's busy-changed
            # does this for real rows; see App._sync_green).
            self._sync_placeholder_green(session_id)
        # After the flag: both read it (_busy_sessions).
        self._sync_working_pole()
        self._notify_tray()  # the item's menu marks a working session

    def _on_tab_run_finished(self, tab: TerminalTab, page: Adw.TabPage) -> None:
        """The service counted a finish for a tab's session before it had a
        row (its handle's edge): the placeholder's flag, as the window's own
        verdict always set it. A resolved session's finish reaches the
        window through the app (`run_finished`)."""
        placeholder_id = self._placeholder_pages.get(page)
        if placeholder_id is not None:
            self._on_session_finished(placeholder_id)

    def run_finished(self, session_id: str) -> bool:
        """The service counted a finish for *session_id* (judged against its
        transcript there: service.finish; App._on_run_finished): if this
        window holds its tab, re-read the pull requests the run was working
        on and mark the rows' greens as owed an announcement — the service
        flags them unread next, and the announcement runs off that edge
        (App._sync_green → _announce_finished), exactly as it did off the
        window's own verdict. Returns whether this window had the tab."""
        page = self._page_for(session_id)
        if page is None:
            return False
        tab = page.get_child()
        if isinstance(tab, TerminalTab):
            tab.note_run_finished()
        for row_id in self.store.rows_representing(session_id):
            self._announce_owed.add(row_id)
        return True

    def run_finished_unshown(self, session_id: str) -> None:
        """`run_finished` for a session no window has a tab for, which the
        app asks of its main window: the rows' greens are owed their
        announcement here. Its pull requests are the service's to re-read
        (`SessionRecord.run_finished`), as a tab's are the tab's."""
        for row_id in self.store.rows_representing(session_id):
            self._announce_owed.add(row_id)

    def _on_session_finished(self, session_id: str) -> None:
        """A run's output stopped coming on its own: flag its rows unread, and
        re-read what GitHub says about the pull requests it was working on.

        The selected tab's row is flagged like any other — a finish is a
        finish whether or not the user was looking, and they may not have
        been — and its flag falls to the next keystroke or click into its
        terminal, or to leaving the tab and coming back (all through
        _clear_unread). Every other row's falls to selecting its tab.

        The PR refresh rides the same edge for the same reason the flag does:
        this is the moment the session has something to say. What it costs is
        the tab's business (see TerminalTab.note_run_finished), and a run that
        is only being handed to the background — or whose conversation is
        still going under another of its ids — is skipped here exactly as its
        flag is (see _land_finish).

        Not every edge is a run ending, though. The CLI repaints part of its
        idle screen every so often, and a repaint read as output lands here
        as a finish minutes after the real one — so the edge is judged first
        against the session's transcript (_judge_finish, activity.
        FinishLedger): only one whose transcript has moved since the last
        counted finish counts; one that finds it unchanged is held for the
        transcript's word (_hold_finish) and dropped when none comes.
        """
        if self.sidebar.has_placeholder(session_id):
            # No bound transcript to judge by: the edge passes as it
            # always has.
            with self._owing_announcement(session_id):
                self._set_placeholder_unread(session_id, True)

    @contextlib.contextmanager
    def _owing_announcement(self, key: str):
        """Mark *key*'s green, should it come up inside the block, as owed an
        announcement (see _announce_finished). Scoped to the block because
        the raise is synchronous — set_unread emits, the app's listener puts
        the row up, the announcement runs — and a mark that outlived it would
        be spent by the next re-raise a busy blip causes."""
        self._announce_owed.add(key)
        try:
            yield
        finally:
            self._announce_owed.discard(key)

    def announce_finished(self, session_id: str) -> bool:
        """A synthetic row just came up under *session_id* (App._sync_green
        saw the store's edge): announce it from the tab it stands for, if
        this window holds one. Returns whether it did, so the app can stop
        at the window that has the tab."""
        page = self._page_for(session_id)
        if page is None:
            return False
        self._announce_finished(page, session_id)
        return True

    def announce_finished_unshown(self, session_id: str) -> None:
        """`announce_finished` for a session no window has a tab for, which
        the app asks of its main window."""
        self._announce_finished(None, session_id)

    def _announce_finished(self, page: Adw.TabPage | None, key: str) -> None:
        """The synthetic row under *key* is up, standing for *page*'s tab,
        or with no page for a session that runs without one (its row was
        named from the store's item): send it out. With the *Announce
        finished runs* setting on, that is the way a `notify_user`
        message goes — a card and the sound while the user is elsewhere
        in Collins, a desktop notification while no window is active,
        nothing at all for the selected tab (see notifycenter.delivery
        with announce_finished_runs). Off, which is the default, this is
        nothing: the row's flag and the synthetic row in the history are
        the whole of a finish, and the docs promise
        nothing is guessed from a quiet terminal.

        This is the synthetic row's own edge, from wherever the green was
        decided (App._sync_green for a real row, _sync_placeholder_green for
        a placeholder's), so the row is always in the center to show and the
        card's click always lands on it; the finish edge that flagged the
        row (_on_session_finished) announces nothing itself. The exception
        is the placeholder → real-row handoff, which re-raises a green under
        the session's key that was announced already under the placeholder's
        (_reraise_green): only the desktop banner goes out again then — the
        placeholder's was withdrawn (its click carried no session id) and
        this one has the tab behind it — never a second card or chime.
        """
        if not self.state.get_setting("announce_finished_runs"):
            return
        if key not in self._announce_owed and key not in self._reraised_greens:
            # The green came back for some other reason than a finish being
            # counted — a busy blip hid it and the blip ended (App._sync_green
            # never shows unread *and* working). The finish it stands for was
            # announced when it was counted; the row re-enters the center so
            # the badge and the history keep their meaning, and that is all.
            return
        # A mark the service's finish put down (_on_tab_run_finished) is
        # spent by the edge it was for.
        self._announce_owed.discard(key)
        row = self.notify_center.get(notifycenter.green_id(key))
        if row is None:
            return
        deliveries = notifycenter.delivery(
            notifycenter.KIND_FINISHED, self._focus_state(page), announce_finished_runs=True
        )
        if key in self._reraised_greens:
            # The in-app switch has its say first (as _deliver would give
            # it), so a placeholder's finish that went to the desktop for
            # want of cards is re-sent there too.
            if not self.state.get_setting("inapp_notifications"):
                deliveries = notifycenter.without_cards(deliveries)
            deliveries &= {notifycenter.DELIVER_DESKTOP}
        self._deliver(page, notifycenter.KIND_FINISHED, row.body, deliveries, notification=row)

    def _flag_unread(self, page: Adw.TabPage) -> None:
        """Flag every row standing for this tab unread, whatever its session is
        doing right now.

        The forced counterpart of _clear_unread, and the `notify_user` tool's
        lasting in-app trace: the bell-flash is over in a second, so without
        this a user who comes back to the app a few minutes later has nothing
        in the window telling them which session called for them. The flag now
        speaks for the desktop notification too — the banner is withdrawn when
        the flag comes off (see App._on_unread_changed), so the two halves
        of one request end together.

        Unlike the finish edge (_on_session_finished) this skips nothing. An
        agent that notifies mid-turn is still running by definition — waiting
        on the user is exactly when it asks — and a run being handed to the
        background is no reason to swallow a request it made while it still had
        a tab. From here the flag lives by the ordinary rules: the first
        keystroke, click or return to the tab reads it, and _sync_status takes
        it off a row whose tab is closed (not one that is detached).

        The pulse itself waits for the pole: a busy row's guide line is the
        barber pole, which outranks the green (see the .unread CSS in app.py),
        so a mid-turn notification's flag surfaces the moment the turn ends —
        which is the moment the row has nothing else to say.
        """
        placeholder_id = self._placeholder_pages.get(page)
        if placeholder_id is not None:
            # A placeholder's flag lives in the sidebar, not the store, so the
            # store's unread-changed signal never speaks for it.
            with self._owing_announcement(placeholder_id):
                self._set_placeholder_unread(placeholder_id, True)
        session_id = self._session_id_of(page)
        if session_id:
            for row_id in self.store.rows_representing(session_id):
                with self._owing_announcement(row_id):
                    self.store.set_unread(row_id, True)

    def _clear_unread(self, page: Adw.TabPage) -> None:
        """The user is at this tab (selected it, or typed into it): whatever
        finished in it has been seen, on every row standing for it — and so
        has everything the session said. Its rows in the notification
        history are marked read (notifycenter.mark_session_read: visiting
        the session is reading) and any card still up for it, in any
        window, comes down. The desktop notification it may have left
        standing goes with the rows: the app withdraws a session's the
        moment its last unread row leaves (App._on_notifications_changed),
        this path's included — and one whose rows were read from the sheet
        earlier came down then, so nothing here has to remember. This runs
        on every keystroke into the terminal; what it does is a flag check
        and a walk over at most three cards per window."""
        placeholder_id = self._placeholder_pages.get(page)
        if placeholder_id is not None:
            self._set_placeholder_unread(placeholder_id, False)
        session_id = self._session_id_of(page)
        if session_id:
            for row_id in self.store.rows_representing(session_id):
                self.store.set_unread(row_id, False)
        for key in (placeholder_id, session_id):
            if not key:
                continue
            self.notify_center.mark_session_read(key)
            for window in self._main_windows():
                window.notify_cards.dismiss_session(key)

    def _update_active_row(self) -> None:
        """Tell the sidebar which session (or new-session placeholder) the
        selected tab is showing. A tab keeps its placeholder highlighted even
        after resolving, until the store discovers the session's real row."""
        page = self.tab_view.get_selected_page()
        row_id = None
        if page is not None:
            row_id = self._placeholder_pages.get(page)
            if row_id is None and (session_id := self._session_id_of(page)):
                # A tab attached to a /bg fork runs under an id the sidebar has
                # no row for; the row it forked from is the one to highlight.
                rows = self.store.rows_representing(session_id)
                row_id = rows[0] if rows else session_id
        self.sidebar.set_active_session(row_id)

    def _session_id_of(self, page: Adw.TabPage) -> str | None:
        tab = page.get_child()
        if isinstance(tab, TerminalTab) and tab.session_id and not tab.fork:
            return tab.session_id
        return None

    def _on_terminal_key_pressed(
        self, _controller, keyval: int, _keycode: int, state: Gdk.ModifierType, page: Adw.TabPage
    ) -> bool:
        """A keystroke into the terminal is presence: whatever finished in
        this tab has been seen (see _clear_unread). The pole's pre-emptive
        start on the Enter that sends a prompt is the service's, off the
        input frame the key becomes (service.tracking.on_input)."""
        # Any real keystroke: the user is typing at this tab, so a finished
        # run it was flagged with has been seen.
        if keyval not in _MODIFIER_KEYVALS:
            self._clear_unread(page)
        return Gdk.EVENT_PROPAGATE

    def _on_terminal_click(
        self, _gesture, _n_press: int, _x: float, _y: float, page: Adw.TabPage
    ) -> None:
        """A click into the terminal — or the empty gutter beside it — is
        presence, same as a keystroke: whatever finished in this tab has been
        seen (see _on_terminal_key_pressed). Only the selected tab's terminal
        is on screen to be clicked, so this can only ever clear the flag the
        user is looking at."""
        self._clear_unread(page)

    def _on_terminal_output(self, terminal, page: Adw.TabPage) -> None:
        # Whether a redraw is the session working is the service's verdict
        # (service.tracking, off the pty's output through the echo gate, the
        # spinner's second opinion and the agent's own turn-end). Unread
        # output is the question here, and only an unselected tab can have
        # any: its page's attention mark, which its row's status shows.
        if self.tab_view.get_selected_page() is page:
            return
        if not page.get_needs_attention():
            page.set_needs_attention(True)
            session_id = self._session_id_of(page)
            if session_id:
                self._sync_status(session_id)

    # -- terminal panel ------------------------------------------------------

    def _update_close_buttons(self, page: Adw.TabPage | None) -> None:
        """The header's exit button acts on the focused session, so it shows
        only while a session tab is selected."""
        tab = page.get_child() if page is not None else None
        is_session = isinstance(tab, TerminalTab)
        self.exit_btn.set_visible(is_session)

    def _refresh_header_buttons(self) -> None:
        """Re-evaluate the header's exit button."""
        self._update_close_buttons(self.tab_view.get_selected_page())

    def _current_terminal_tab(self) -> TerminalTab | None:
        page = self.tab_view.get_selected_page()
        tab = page.get_child() if page is not None else None
        return tab if isinstance(tab, TerminalTab) else None

    def _toggle_panel(self) -> None:
        """Show or hide this tab's panel terminal — Ctrl+J and the footer
        button, which mean the same plain thing. One terminal, the one the
        shortcut opened (see PanelDock.panel_terminal): it never shows or
        hides anything else that happens to share a tab row with it.
        Moving the panel around is Ctrl+; (_rotate_panel_page), which acts
        on one tab of any kind."""
        tab = self._current_terminal_tab()
        if tab is not None:
            # Freshly opened: last-used mode.
            tab.toggle_panel(self.state.get_setting("panel_position"))

    def _rotate_panel_page(self) -> None:
        """Ctrl+;: send the focused — or most recently opened — panel tab
        to the dock's other axis, the keyboard's way to the rotate button
        every strip's tab row carries."""
        tab = self._current_terminal_tab()
        if tab is not None:
            tab.rotate_recent_panel_page()

    def _swap_panel(self) -> None:
        tab = self._current_terminal_tab()
        if tab is not None:  # remember the choice as the default for new tabs
            self.state.set_setting("panel_position", tab.swap_panel())

    def _clear_panel(self) -> None:
        tab = self._current_terminal_tab()
        if tab is not None:
            tab.clear_panel_history()

    def _toggle_composer(self) -> None:
        """Ctrl+period: raise this tab's composer with the cursor already in
        it, or — pressed while the cursor is in it — lower it, the draft
        going back into the agent's own input box exactly as the panel's
        close button leaves it.

        The toggle turns on focus rather than mere visibility: a docked
        composer sitting in a collapsed strip, or behind another panel
        page, is one the press was asking to *see*, so it comes forward
        instead of closing."""
        tab = self._current_terminal_tab()
        if tab is None:
            return
        if tab.composer_focused():
            tab.close_composer()
        else:
            tab.open_composer()

    def _toggle_attachments(self) -> None:
        """Ctrl+apostrophe: raise this tab's gallery of the images the session
        has been shown over the terminal, or lower one already up — the slim
        handle on the terminal's right edge, from the keyboard.

        Docked as a panel tab it is fronted rather than lowered, exactly as
        the handle leaves it (see `TerminalTab.toggle_attachments`): a panel
        behind another page, or in a strip that is hidden, is one the press
        was asking to *see*. Closing that one stays where closing a panel tab
        lives, on the tab itself."""
        tab = self._current_terminal_tab()
        if tab is not None:
            tab.toggle_attachments()

    def _toggle_git(self) -> None:
        """F6: raise this tab's git page — the diff of the session's working
        tree, index or branch — or, pressed while the cursor is in it, lower
        it. As with the composer, the toggle turns on focus: a page behind
        another panel tab or in a hidden strip is one the press was asking
        to *see*, so it comes forward instead of closing.

        Outside a git repository there is nothing to show, and the tab says
        so in the terminal (the F7 precedent): a shortcut that silently does
        nothing is indistinguishable from one that was never installed.
        A service with no `git` has no such page at all (D5)."""
        tab = self._current_terminal_tab()
        if tab is None or not apilink.has(protocol.CAP_GIT):
            return
        if not tab.toggle_git_page():
            tab.feed_message(_("This session isn't in a git repository"))

    def _open_pr_page(self) -> None:
        """F7: open — or front — the page for the pull request this session
        linked most recently, joining F8 and F9 as the third surface the
        window can put in front of you.

        Deliberately not a toggle, unlike those two: a PR page is a panel tab
        carrying a fetch of its own, and one press should never be able to
        throw away the diff you were half way through reading."""
        tab = self._current_terminal_tab()
        if tab is None or not apilink.has(protocol.CAP_PRS):
            return
        if not tab.open_latest_pr_page():
            tab.feed_message(_("No pull request is linked to this session yet"))

    def _move_panel_page(self) -> None:
        """Cycle the focused panel page to the next strip; a dock with one
        strip (or none focused) has nowhere to cycle to and no-ops."""
        tab = self._current_terminal_tab()
        if tab is not None:
            tab.move_focused_panel_page()

    def _toggle_editor(self) -> None:
        tab = self._current_terminal_tab()
        if tab is None:
            return
        win = self._editor_windows.get(tab)
        if win is not None:
            win.dock_back()  # (a) popped out: bring it back as an open panel
            return
        if not tab.editor_visible and self._editor_opens_popped_out():
            self._pop_out_editor(tab)  # (b) on a small screen: open undocked
            return
        tab.toggle_editor()  # (b)/(c) open or close the in-tab panel

    def _editor_save(self) -> None:
        tab = self._current_terminal_tab()
        if tab is not None:
            tab.editor_save()

    def _focus_editor(self) -> None:
        tab = self._current_terminal_tab()
        if tab is None:
            return
        win = self._editor_windows.get(tab)
        if win is not None:
            win.present()  # the editor lives in its own window right now
        elif not tab.editor_visible:
            if self._editor_opens_popped_out():
                self._pop_out_editor(tab)
            else:
                tab.show_editor()
        tab.focus_editor()

    def _quick_open_file(self) -> None:
        """Ctrl+Shift+O: fuzzy-find a file in the current tab's project and
        open it in that tab's editor."""
        if self._quickopen is not None:  # already open — don't stack another
            return
        tab = self._current_terminal_tab()
        if tab is None:
            return
        self._quickopen = QuickOpenDialog(
            tab.editor_root,
            lambda path: self.open_in_tab_editor(tab, path),
            show_hidden=bool(self.state.get_setting("editor_show_hidden_files")),
        )
        self._quickopen.connect("closed", lambda *_: setattr(self, "_quickopen", None))
        self._quickopen.present(self)

    def _on_open_in_editor(self, _action, param: GLib.Variant) -> None:
        path, line, col = param.unpack()
        self._open_in_editor(path, [line - 1, col] if line > 0 else None)

    def _on_view_in_editor(self, _action, param: GLib.Variant) -> None:
        path, line, col = param.unpack()
        self._open_in_editor(path, [line - 1, col] if line > 0 else None, read_only_fallback=True)

    def _on_git_option(self, _action, param: GLib.Variant) -> None:
        """win.git-option(key, value): the git page's `0` `1` `2` `l` `w`
        keys and its header menu writing Preferences → Git's layout, line
        numbers, wrap or hide-whitespace. The key must be one of those
        four and the value of its setting's type; anything else is
        dropped."""
        key, value = param.unpack()
        if key == "git_layout":
            if value not in gitloads.LAYOUTS:
                return
        elif key in ("git_line_numbers", "git_wrap_lines", "git_hide_whitespace"):
            if not isinstance(value, bool):
                return
        else:
            return
        self.state.set_setting(key, value)
        self.apply_preferences()

    def _open_in_editor(
        self, path: str, cursor: list | None = None, read_only_fallback: bool = False
    ) -> None:
        """win.open-in-editor(path, line, col): the current terminal tab's
        editor when the file belongs to its project, else whichever tab's
        project it does belong to (chat tabs have no editor, but their tool
        chips fire this). Nowhere to open it → quietly nothing, like the
        other editor actions, unless *read_only_fallback* (win.view-in-editor,
        a remote window's clicked link): then the current tab's editor shows
        it read-only. Which project the file belongs to is the
        service's answer (`fs.stat`'s `inside` of each tab's editor root,
        PR-2.4), asked off the main loop in order — the current tab first —
        and acted on when it lands."""
        current = self._current_terminal_tab()
        candidates: list[TerminalTab] = [current] if current is not None else []
        for i in range(self.tab_view.get_n_pages()):
            candidate = self.tab_view.get_nth_page(i).get_child()
            if isinstance(candidate, TerminalTab) and candidate is not current:
                candidates.append(candidate)
        if not candidates:
            return
        roots = [tab.editor_root for tab in candidates]

        def work() -> int | None:
            for index, root in enumerate(roots):
                if remotefiles.stat_path(str(path), root).inside:
                    return index
            return None

        def landed(kind: str, index) -> None:
            if kind != "ok":
                return
            if index is None:
                if read_only_fallback and current is not None and current.get_root() is self:
                    self.open_in_tab_editor(current, path, cursor, read_only=True)
                return
            tab = candidates[index]
            if tab.get_root() is not self:
                return  # closed, or moved to another window, while the service answered
            if tab is not self._current_terminal_tab():
                self.tab_view.set_selected_page(self.tab_view.get_page(tab))
            self.open_in_tab_editor(tab, path, cursor)

        remotefiles.off_main(work, landed, name="window-open-in-editor")

    def open_in_tab_editor(
        self, tab: TerminalTab, path: str, cursor: list | None = None, read_only: bool = False
    ) -> None:
        """Open *path* in *tab*'s editor specifically, wherever that editor
        lives right now (docked panel, popped-out window, or about to pop out
        on a small screen). Public for the session MCP tools: an agent's
        `open_in_editor` call must land in the calling session's own tab, so
        the window-level `_open_in_editor` — which picks a tab by project
        membership and may switch tabs — is the wrong door for it."""
        win = self._editor_windows.get(tab)
        if win is not None:
            win.present()  # the pane lives in its own window right now
        elif not tab.editor_visible and self._editor_opens_popped_out():
            self._pop_out_editor(tab)
        tab.open_in_editor(path, cursor, read_only=read_only)

    # -- popped-out editor windows --------------------------------------------

    def _editor_opens_popped_out(self) -> bool:
        """Whether opening the editor right now should skip the docked panel
        and go straight to its own window: the monitor this window is on at
        this moment is at most `editor_pop_out_screen_width` scaled px
        wide. Small screens don't fit a useful terminal-plus-editor split."""
        limit = int(self.state.get_setting("editor_pop_out_screen_width") or 0)
        return editor_pops_out(_monitor_logical_width(self), limit)

    def _pop_out_editor(self, tab: TerminalTab) -> None:
        """Reparent the tab's live editor pane into its own window (the pane's
        detach button got clicked). Buffers, cursors and dirty state ride
        along — the widget moves, nothing is serialized."""
        existing = self._editor_windows.get(tab)
        if existing is not None:
            existing.present()
            return
        pane = tab.detach_editor()
        if pane is None:
            return
        win = EditorWindow(
            application=self.get_application(),
            pane=pane,
            state=self.state,
            title=pane.root.name,
            icon_name=self.get_icon_name(),
            on_dock_back=lambda _pane, show_panel: self._dock_editor_back(tab, show_panel),
        )
        self._editor_windows[tab] = win
        win.present()

    def _dock_editor_back(self, tab: TerminalTab, show_panel: bool = True) -> None:
        """The EditorWindow released its pane (its close-request, or a forced
        release below): put it back in the tab, open at its old width — or
        closed, when the window was simply closed rather than docked back."""
        self._editor_windows.pop(tab, None)
        tab.reattach_editor(show=show_panel)

    def _release_editor_window(self, tab: TerminalTab) -> None:
        """Force a tab's popped-out editor home without going through the WM:
        used when the tab (or this whole window) is closing, so no orphan
        editor window outlives its tab and keeps the app running."""
        win = self._editor_windows.pop(tab, None)
        if win is not None:
            win.release_pane()  # docks the pane back via _dock_editor_back
            win.destroy()

    def _release_all_editor_windows(self) -> None:
        for tab in list(self._editor_windows):
            self._release_editor_window(tab)

    def _on_selected_page_changed(self, view: Adw.TabView, _pspec) -> None:
        page = view.get_selected_page()
        self._update_active_row()
        # Whether its project directory is still there, asked now so the
        # next new session started from this tab knows (PR-3.0 item 9).
        self._refresh_visible_project_dir()
        self._update_close_buttons(page)
        self._sync_window_title()
        if page is None:
            return
        self._clear_unread(page)  # switching here is what reads a finished run
        if page.get_needs_attention():
            page.set_needs_attention(False)
            session_id = self._session_id_of(page)
            if session_id:
                self._sync_status(session_id)
        if isinstance(page.get_child(), TerminalTab):
            page.get_child().refresh_pr_statuses()  # its chips may have gone stale unwatched
            # The keyboard follows the tab — unless the notification sheet is
            # open over it: a row click that switched here leaves the user in
            # the sheet, triaging, and a terminal that took the focus under the
            # scrim would eat the Escape that closes it. The sheet hands the
            # keyboard to the selected tab when it closes (see
            # _on_notify_sheet_toggled).
            if not self._notify_sheet_shown():
                self._focus_terminal_soon(page.get_child())
        self._open_tabs_changed()  # which one is selected is part of the record
        self._schedule_make_room()

    def _on_is_active_changed(self, *_args) -> None:
        """Window (re)focused: re-check the selected tab's PR statuses.

        Coming back to the app is the moment a mark that went stale while the
        user worked elsewhere gets looked at. Only the selected tab — the
        others get the same treatment from _on_selected_page_changed when
        they're switched to, and refreshing a tab nobody is looking at is a
        `gh` call for nothing.

        Going the other way, the window losing focus is a blur: a draft
        still waiting on the state mirror's debounce goes to the service
        (remotestate.flush_drafts).
        """
        if not self.is_active():
            self.state.flush_drafts()
            return
        page = self.tab_view.get_selected_page()
        if page is not None and isinstance(page.get_child(), TerminalTab):
            page.get_child().refresh_pr_statuses()

    # -- session notifications -----------------------------------------------

    def notify_session(self, tab: TerminalTab, message: str) -> frozenset[str] | None:
        """Tell the user *tab*'s session has something to say — the
        `notify_user` tool's surface — and return what was done, in the
        delivery table's names (notifycenter.DELIVER_*), so the tool can
        tell the agent where the message went. None when the tab isn't in
        this window's view, which the tool reports rather than claiming a
        notification the user never got.

        Focus-aware, but never silent: the agent asked for the user, so the
        message always goes *somewhere* — no quiet period to guess at, no
        setting to second-guess the request. Where is the table's answer
        (notifycenter.delivery), by where the user is relative to the tab
        (_focus_state), and _deliver does the rest:

        - In Collins, looking at another tab: a card in the active window
          (see notifyoverlay) with the notification sound, a flag on the
          session's row and the flash. With the in-app cards switched off,
          the desktop notification below instead — as before there were
          cards.
        - No Collins window active: a desktop notification titled with the
          session, so several notified sessions read apart. Clicking it
          lands on the tab through app.focus-session, whichever window has
          it. Its id is the session id, so a session that notifies twice
          replaces its own notification instead of stacking a queue nobody
          reads — and so the app can take it down again when the unread
          flag posted alongside comes off (App._on_unread_changed): a banner
          the user has answered in-app is one a desktop that counts standing
          notifications would otherwise badge us for forever. It wears the
          project's icon where the project ships one (_notification_icon),
          so a glance says which project is asking before the title is read.
        - Looking at this very tab: the flash, and a history row already
          marked read. Nothing banners the user about the terminal in front
          of them, and nothing is lost — the tool's reply says the message
          is in the history.

        Every case lands a row in the notification history, so the sheet
        keeps what a banner said after the banner is gone. The flash says
        "this session" for the second it lasts; the flag says it until
        someone looks, which is the point of a notification the user was
        away for — and visiting the tab reads the rows too (_clear_unread).

        A tab still waiting on its session id notifies under the placeholder
        id the sidebar knows it by: refusing because Collins is mid-scan
        would defeat the point. Its flag goes on the placeholder row and
        hands over to the real row when the store's scan lands
        (_apply_resolved_sessions), and its history rows are re-filed under
        the session id in the same breath (_rekey_notifications); its card
        holds the page besides, so a click finds the tab even before that
        (see notifyoverlay.NotificationCard); its desktop notification's
        click lands on a Collins window rather than the tab, which for the
        first seconds of a brand-new tab beats no notification at all — and
        the handoff sends it again with the tab behind it if it is still
        unread then.
        """
        page = self.tab_view.get_page(tab)
        if page is None:
            self._flash_session(None)
            return None
        deliveries = notifycenter.delivery(notifycenter.KIND_MESSAGE, self._focus_state(page))
        return self._deliver(page, notifycenter.KIND_MESSAGE, message, deliveries)

    def _focus_state(self, page: Adw.TabPage | None) -> str:
        """Where the user is relative to *page* — notifycenter.focus_state's
        answer: `selected` when this window is the active one and the page
        is its selected tab, `elsewhere` when some Collins window is active
        but that isn't so, `unfocused` when none is. "Active" is
        Gtk.Window.is_active on every main window the app has — hidden
        windows included, which are never active, so a tab in one is
        `elsewhere` while another window has the focus and `unfocused`
        otherwise. With no page (a session no window has a tab for) nobody
        can be looking at it: never `selected`."""
        any_active = any(window.is_active() for window in self._main_windows())
        if page is None:
            return notifycenter.focus_state(any_active, False, False)
        return notifycenter.focus_state(
            any_active, self.is_active(), self.tab_view.get_selected_page() is page
        )

    def announce_posted(self, row: Notification) -> None:
        """The service posted *row* for a session no window has a tab for (a
        `notify_user` message it answered itself, or a bell off the
        session's pty), or for none (the web interface's): send it out the
        way a tab's own goes. The row is in the history already, and a
        message's session flagged; with *Bells from other sessions* off a
        bell is that row and nothing more."""
        if row.kind == notifycenter.KIND_BELL and not self.state.get_setting("bell_notifications"):
            return
        deliveries = notifycenter.delivery(row.kind, self._focus_state(None))
        self._deliver(None, row.kind, row.body, deliveries, notification=row)

    def _main_windows(self) -> list[MainWindow]:
        """Every main window the app has, this one first — or just this
        one, for a window with no App behind it (an e2e harness)."""
        app = self.get_application()
        windows = [w for w in (app.get_windows() if app is not None else []) if isinstance(w, MainWindow)]
        if self in windows:
            windows.remove(self)
        return [self, *windows]

    def _deliver(
        self,
        page: Adw.TabPage | None,
        kind: str,
        body: str,
        deliveries: frozenset[str],
        *,
        notification: Notification | None = None,
        msgid: str = "",
    ) -> frozenset[str]:
        """Do what the delivery table asked for a notification of *kind*
        from *page*'s tab, and return what was done — the set itself, after
        the *In-app notifications* switch has had its say (off, a card
        becomes a desktop notification, the sound staying:
        notifycenter.without_cards).

        One act per name. The flash and the beep need no page (a bell from
        a tab this window doesn't hold flashes the header and nothing else).
        A session with no tab has no page either, and its *notification* row
        stands in for one (`announce_posted`, `_announce_finished`): the row
        was flagged by the service, the card and the desktop notification
        are named and keyed by the row, and a click on either opens the
        session (`_open_card`, App.focus_session_id). With neither a page
        nor a row there is nothing left to say after the flash and the beep.
        The row goes into the center first, so the card that follows holds
        the row the center will find when it is clicked — unless the caller
        hands the row in as *notification*: a `finished` run's synthetic
        row, which set_green already owns and which is announced from its
        own edge (_announce_finished), so it is there to show and none is
        posted for it. Given a row, the desktop notification is keyed by the
        row's session — the key the app withdraws it under when the row
        goes (App._on_notifications_changed). The card goes to the *active*
        window, whichever window the tab lives in. The sound plays beside
        the card and the desktop notification alike (GNOME never sounds a
        Gio.Notification of ours, see notifycenter.delivery), debounced and
        single-flight in notifysound.
        """
        if not self.state.get_setting("inapp_notifications"):
            deliveries = notifycenter.without_cards(deliveries)
        deliveries = frozenset(deliveries)
        if notifycenter.DELIVER_FLASH in deliveries:
            self._flash_session(page)
        if notifycenter.DELIVER_BEEP in deliveries:
            display = self.get_display()
            if display is not None:
                display.beep()
        if page is None and notification is None:
            return deliveries
        if page is None:
            # The words of a card with no title, for a session the service
            # had not discovered yet.
            key, title, project = "", _("Untitled session"), ""
        else:
            if notifycenter.DELIVER_FLAG in deliveries:
                self._flag_unread(page)
            key, title, project = self._notification_identity(page)
        if notification is not None:
            key, title = notification.session_id or key, notification.title or title
        elif deliveries & {notifycenter.DELIVER_ROW, notifycenter.DELIVER_ROW_READ}:
            # The row is the service's (notify.post); its text crosses as a
            # msgid (§3.14): Collins' own words, or the agent's as theirs.
            notification = self.notify_center.make(kind, key, title, project, body, msgid=msgid or body)
            notification.read = notifycenter.DELIVER_ROW_READ in deliveries
            notification = self.notify_center.post(notification)
        if notifycenter.DELIVER_CARD in deliveries and notification is not None:
            self._card_window().notify_cards.show(notification, page=page)
        if notifycenter.DELIVER_SOUND in deliveries:
            notifysound.play(self.state.get_setting(notifypanel.SOUND_SETTING))
        if notifycenter.DELIVER_DESKTOP in deliveries:
            # The web interface's rows have no session to be keyed by. Each
            # is one of its own: a later one must not take a pairing down.
            web = notification is not None and notification.kind == notifycenter.KIND_WEB
            self._send_desktop_notification(page, key, title, body, sent_as=notification.id if web else "")
        return deliveries

    def _notification_identity(self, page: Adw.TabPage) -> tuple[str, str, str]:
        """What a notification from *page*'s tab is filed under and shown
        as: the key (the session id, else the placeholder id the sidebar
        knows the tab by, else ""), the title (the row's name where the
        store has a row, the page's otherwise) and the project's name."""
        session_id = self._session_id_of(page) or ""
        placeholder_id = self._placeholder_pages.get(page) or ""
        item = self.store.get_item(session_id) if session_id else None
        if item is not None:
            return session_id, item.display_name or page.get_title(), item.session.project_name
        if placeholder_id:
            return placeholder_id, page.get_title(), self.sidebar.placeholder_project(placeholder_id)
        tab = page.get_child()
        cwd = tab.current_agent_cwd() if isinstance(tab, TerminalTab) else None
        return session_id, page.get_title(), project_name_for_cwd(cwd) if cwd else ""

    def _card_window(self) -> MainWindow:
        """Where a card shows: the active main window, whichever window the
        session lives in — the card is for the user, who is there. This
        window when none is active (a card is only ever asked for while one
        is, but the check is cheap and the answer never wrong)."""
        return next((w for w in self._main_windows() if w.is_active()), self)

    def _send_desktop_notification(
        self, page: Adw.TabPage | None, key: str, title: str, body: str, sent_as: str = ""
    ) -> None:
        """The desktop notification of old (see notify_session for what its
        id, action and icon are for). With no *page*, *key* is the id of the
        session it is about, which its click opens. Its own id is *sent_as*,
        else the key, else the title. Nothing without an
        application to send through — a window under test."""
        app = self.get_application()
        if app is None:
            return
        session_id = key if page is None else self._session_id_of(page) or ""
        notification = Gio.Notification.new(title)
        notification.set_body(body)
        notification.set_icon(
            self._notification_icon(page.get_child() if page is not None else None, session_id)
        )
        notification.set_default_action_and_target(
            "app.focus-session", GLib.Variant("s", session_id)
        )
        sent_as = sent_as or key or title
        self._desktop_keys.add(sent_as)
        app.send_notification(sent_as, notification)

    def _open_card(self, card: notifyoverlay.NotificationCard) -> None:
        """A card was clicked: go to its session, and mark the row read.

        The card's page comes first — a tab that spoke under a placeholder
        id may have resolved since, and while the row is re-filed under the
        session id then (_rekey_notifications), the page is the tab itself
        and needs no lookup. The window holding the page is presented and
        the tab selected, which clears the flag and reads the rows
        (_clear_unread). A page no window holds any more falls back to the
        row's key, the sheet's way (_open_notification). A finished run's
        row is the green flag's to remove: it is marked read only when the
        click reached the tab, the sheet's rule
        (NotificationSheet._on_row_activated).
        """
        notification = card.notification
        card.slide_out()
        opened = False
        if card.page is not None:
            owner = next((w for w in self._main_windows() if w._holds_page(card.page)), None)
            if owner is not None:
                if owner is not self:
                    owner.present()
                owner.tab_view.set_selected_page(card.page)
                owner._clear_unread(card.page)  # already-selected tabs emit no switch
                opened = True
        if not opened:
            opened = self._open_notification(notification)
        if notification.kind != notifycenter.KIND_FINISHED or opened:
            self.notify_center.mark_read(notification.id)

    def _holds_page(self, page: Adw.TabPage) -> bool:
        """Whether *page* is one of this window's tabs right now."""
        return any(self.tab_view.get_nth_page(i) is page for i in range(self.tab_view.get_n_pages()))

    def _notification_icon(self, tab: Gtk.Widget | None, session_id: str) -> Gio.Icon:
        """The icon a session's notification wears: the project's own
        project-icon.svg where it ships one, else the app icon.

        Resolved exactly like the sidebar's project header — the service's
        icon of the repository root (`remoteicons`, PR-2.7: what is held
        now; the sidebar has asked for every project's by then), so a session running in a worktree wears its
        project's icon rather than none — so the banner and the row a click
        lands on can't show different artwork for the same project. A session
        the store hasn't discovered yet is asked where it is running instead,
        which is the case the notification is most useful in: a brand-new tab
        the user walked away from.

        The vetted bytes go over as a GBytesIcon rather than a path as a
        GFileIcon. The notification's icon is rendered by whatever daemon
        shows the banner, not by us, and `usable_icon_bytes` (applied on the
        service and again on landing) is the gate that keeps repo-controlled
        artwork from reaching an image loader unread.

        The app icon is named explicitly rather than left to the daemon's
        desktop-file lookup: a demo or debug instance runs under its own
        application id, which resolves to a desktop file that isn't installed
        and so to a generic icon. _app_icon_name already knows which of the
        two icons that instance wears.
        """
        session = self.store.get_session(session_id) if session_id else None
        if session is not None:
            cwd = session.cwd
        else:
            cwd = tab.current_agent_cwd() if isinstance(tab, TerminalTab) else None
        data = remoteicons.icon_bytes(worktree_project_root(cwd) or cwd) if cwd else None
        if data is not None:
            return Gio.BytesIcon.new(GLib.Bytes.new(data))
        return Gio.ThemedIcon.new(_app_icon_name(self))

    def has_session_tab(self, session_id: str) -> bool:
        """Whether this window is the one holding this session's tab — asked
        across windows by session_window()."""
        return self._page_for(session_id) is not None

    # -- the bell and the history sheet --------------------------------------

    def _notification_center(self) -> NotificationCenter:
        """The app's center — one list for every window — or, for a window
        with no App behind it (an e2e harness), an empty one of its own, so
        the bell and the sheet exist and behave and simply have nothing to
        show."""
        center = getattr(self.get_application(), "notification_center", None)
        return center if center is not None else NotificationCenter()

    def _on_notifications_changed(self) -> None:
        """The center moved: the bell shows the new count at once — a label
        change, cheap and flicker-free — and the sheet rebuilds on an idle,
        so the handoff's two back-to-back calls cost one rebuild."""
        self.notify_bell.set_unread(self.notify_center.unread_count())
        self.notify_sheet.schedule_refresh()

    def _on_notify_sheet_toggled(self, split: Adw.OverlaySplitView, _pspec) -> None:
        """The sheet opened or closed: put the keyboard where it belongs.

        Open, the first row takes the focus — so the arrow keys walk the
        list and Escape reaches the split that closes it; the scrim keeps
        the pointer out of the content but does nothing for the keyboard,
        and a terminal that kept the focus would eat Escape (VTE consumes
        every key it is given). Closed, the focus goes back to the selected
        tab's terminal, where a keystroke is expected to land. Both on an
        idle: the sheet's rows are rebuilt on one too, and the split's
        transition has only just started.
        """
        if split.get_show_sidebar():
            GLib.idle_add(self.notify_sheet.take_focus, priority=GLib.PRIORITY_DEFAULT)
            return
        page = self.tab_view.get_selected_page()
        if page is not None and isinstance(page.get_child(), TerminalTab):
            self._focus_terminal_soon(page.get_child())

    def _notify_sheet_shown(self) -> bool:
        """Whether the notification history is open over this window's
        content. Asked from the tab switch, which can run before the split
        exists (a page appended while the window is still being built)."""
        split = getattr(self, "notify_split", None)
        return split is not None and split.get_show_sidebar()

    def _open_notification(self, notification: Notification) -> bool:
        """A row was clicked: go where it points. The sheet stays open —
        the user may be triaging — and whether the row is marked read is the
        sheet's call, made on what this returns: True when something was
        opened, False when the click went nowhere.

        A session id takes the road a desktop notification's click takes
        (App.focus_session_id): the window its tab is in is presented, and a
        session with no tab is opened. An archived session's click, or one
        for an id nothing knows any more, lands on the window alone.
        A synthetic row for a tab still waiting on its id is keyed by the
        placeholder the sidebar knows it by (see notifycenter.Notification),
        and every window's sheet shows the one list, so the tab may be in
        another window: the window holding the page takes the sidebar's own
        open-placeholder path and is presented; a draft id with no page
        anywhere reopens its kept draft here, if the draft still exists. An
        empty id (a message from such a tab, once those are posted) lands on
        the window, as the desktop notification's click does today. An
        update row (a newer Collins, see updatecheck) has no session to go
        to: its click opens the release's page in the browser, and counts
        as opened. A web row (the web interface) has none either, and lands
        on the window. Nor has the row about archived sessions that run on: its
        click asks whether to stop them.
        """
        if notification.kind == notifycenter.KIND_UPDATE:
            open_uri(self, notification.url or updatecheck.RELEASES_URL)
            return True
        if notification.kind == notifycenter.KIND_ARCHIVED_RUNNING:
            self._stop_archived_running()
            return True
        session_id = notification.session_id
        app = self.get_application()
        windows = self._main_windows()
        if session_id:
            owner = next((w for w in windows if w._placeholder_page(session_id) is not None), None)
            if owner is not None:
                if owner is not self:
                    owner.present()
                return owner._open_placeholder(session_id)
            if newchat.is_draft_id(session_id):
                return self._open_placeholder(session_id)
        if app is None:
            return bool(session_id) and self.focus_session(session_id)
        return app.focus_session_id(session_id)

    def _notification_texture(self, notification: Notification, size: int = 16) -> Gdk.Texture | None:
        """The project icon a row (or a card's tile) wears: the same
        project-icon.svg the sidebar's group header draws, rasterized at
        *size* — the sheet row's 16px, the card tile's 20 — found as the
        desktop notification finds its own (see _notification_icon): the
        session's cwd mapped back to the repository, or, for a tab still on
        its placeholder id, the directory the sidebar filed the placeholder
        under. What it lacks against that path is the live tab's own answer
        — a bare Notification carries no tab to ask where it is running.
        None — the generic app icon — for a row whose session the store no
        longer lists, whose project ships no icon, or whose bytes the loader
        won't take."""
        key = notification.session_id
        session = self.store.get_session(key) if key else None
        cwd = session.cwd if session is not None else ""
        if not cwd and key:
            for window in self._main_windows():
                # A window still being built (its own sheet's first refresh,
                # with rows persisted from the last run) has no sidebar yet.
                sidebar = getattr(window, "sidebar", None)
                if sidebar is not None and sidebar.has_placeholder(key):
                    cwd = sidebar.placeholder_cwd(key)
                    break
        if not cwd:
            return None
        # The service's icon (PR-2.7): what is held now; a fetch that brings
        # a different answer redraws the sheet.
        data = remoteicons.icon_bytes(
            worktree_project_root(cwd) or cwd, lambda _data: self.notify_sheet.schedule_refresh()
        )
        return svg_texture(data, size)

    # -- what the status icon shows ------------------------------------------

    def _notify_tray(self) -> None:
        """Something the item shows has moved: tabs, unread, or a run starting
        or stopping. The app coalesces the repaint, so calling this from every
        edge costs one idle callback per burst, not one per edge.

        Asked for by name rather than held as a reference: the app has no
        status icon at all on a desktop with no host for one, or with the
        setting off, and a window under an e2e harness has no App at all.
        """
        app = self.get_application()
        refresh = getattr(app, "refresh_status_icon", None)
        if refresh is not None:
            refresh()

    def tray_sessions(self) -> list[TraySession]:
        """This window's open session tabs, as the status icon reads them,
        and in the main window the sessions running with no tab in any.

        The app asks every window in turn (see App.tray_view), so the
        sessions nobody shows are one window's to add
        (traymodel.tabless_sessions says which those are). A tab whose session
        the store hasn't got a row for yet is skipped rather than guessed at —
        it has no name to show and no busy or unread flag to carry. An
        archived session's tab is skipped too: with the archive hidden it has
        no row, and showing the archive must not bring it into the menu.

        The badge is not counted here. It is the notification center's number
        (see App._sync_green), counted per green *row* rather than per tab,
        so a tab skipped here — one attached to a /bg fork the store never
        discovered — still badges through the row standing in for it.
        """
        sessions = [
            session_entry(item)
            for sid in self._pages
            if (item := self.store.get_item(sid)) is not None and not self.store.row_out_of_sight(sid)
        ]
        main_window = getattr(self.get_application(), "_main_window", None)
        if main_window is not None and main_window() is self:
            sessions += tabless_sessions(
                self.store.row_items(),
                self.store.unresolved_ptys(),
                shown=self._session_shown_on_device,
                pty_shown=self._pty_shown_on_device,
                archived=self.store.row_out_of_sight,
                project_of=self._project_label_of,
            )
        return sessions

    @staticmethod
    def _project_label_of(cwd: str) -> str:
        """The name of the sidebar header a running "New session" row in *cwd*
        sits under; the service's home for a pty with no folder, where its
        spawn landed (SessionSidebar._unshown_ptys)."""
        cwd = cwd or apilink.service_home() or ""
        return _("Chats") if chats.is_chat_cwd(cwd) else project_name_for_cwd(cwd)

    def _session_shown_on_device(self, session_id: str) -> bool:
        """Whether some window has a tab for this session, asked by its id and
        by its pty: a sandboxed fork's tab is bound to neither conversation's
        id (see _on_fork_resolved), and one opened under an older id of the
        forward chain is bound to that one."""
        if session_window(self.get_application(), session_id) is not None:
            return True
        pty = self.store.pty_to_open(session_id)
        return pty is not None and self._pty_shown_on_device(pty)

    def tray_placeholders(self) -> int:
        """How many of this window's tabs are still waiting for a session id.

        A count, never a list: there is no id to jump to until it resolves.
        Their unread flags reach the badge by the same road a real row's do —
        the notification center's synthetic row (see _sync_placeholder_green)
        — so the icon needs nothing more from them than that they are open.
        """
        return self.sidebar.placeholder_count()

    def focus_session(self, session_id: str) -> bool:
        """Raise this session's tab, and this window with it: the caller may be
        another window handing the session over. False if no tab here."""
        page = self._page_for(session_id)
        if page is None:
            return False
        self.tab_view.set_selected_page(page)
        self._clear_unread(page)  # already-selected tabs emit no switch; see open_session
        self.present()
        return True

    # -- handing a live tab to another window --------------------------------

    def _owner_window(self, session_id: str) -> MainWindow | None:
        """The window whose tab this session is running in — this one first,
        since the sidebar asking is usually the one holding it."""
        if self._page_for(session_id) is not None:
            return self
        return session_window(self.get_application(), session_id, skip=self)

    def _page_settling(self, page: Adw.TabPage) -> bool:
        """Whether a page is mid-close: the agent is being asked about, exiting
        gracefully. All of that
        is tracked per page *in this window*, so such a page must stay put."""
        return (
            page in self._closing_pages
            or page in self._close_asking
        )

    def can_move_session_to_new_window(self, session_id: str) -> bool:
        """Whether "Move to new window" has anything to do for this session: it
        is running in a tab somewhere, that tab isn't already draining, and the
        window holding it has other tabs — moving a window's only tab would
        just swap one window for an identical one and leave an empty shell."""
        owner = self._owner_window(session_id)
        if owner is None:
            return False
        page = owner._page_for(session_id)
        return owner.tab_view.get_n_pages() > 1 and not owner._page_settling(page)

    def move_session_to_new_window(self, session_id: str) -> MainWindow | None:
        """Lift this session's live tab out into a window of its own. The
        terminal (and the agent under it) is reparented, never restarted.

        Asks again, at the click, exactly what the menu asked before offering
        the item — the answer can change in between. The tab may have started
        closing, and it may have become this window's *last* tab, because the
        sibling it was offered beside exited on its own (an idle agent's exit
        closes its tab without asking). Moving then would empty this window
        into an identical one, which is the case the menu leaves out.
        """
        page = self._page_for(session_id)
        if page is None or not self.can_move_session_to_new_window(session_id):
            return None
        window = self.get_application().open_new_window()
        self.hand_over_page(page, window)
        return window

    def hand_over_page(self, page: Adw.TabPage, target: MainWindow) -> None:
        """Move an open page — the running terminal and everything hanging off
        it — from this window to *target*.

        The widget is reparented by `Adw.TabView.transfer_page`, so the PTY
        never learns it happened (and nothing here is `TerminalTab.retire`,
        which is for a tab that goes for good). What has to be redone is the *bookkeeping*:
        the tab's signals are bound to this window's handlers and its watches
        are keyed per page here, so this window unwires and forgets the page,
        the destination adopts the watches as they stand and wires the tab up
        to itself. Sidebar status is left to the destination alone — the row
        never stops being "open", and this window recomputing it after the
        detach would blank the row (and its unread flag) mid-handover.
        """
        tab = page.get_child()
        session_id = self._session_id_of(page)
        carried = _CarriedPage(
            base_title=self._base_titles.pop(page, None),
            local_title=page in self._local_titles,
            pending_resolved=self._pending_resolved.pop(page, None),
            archive_on_close=self._archive_on_close.pop(page, None),
            worktree_deletion=self._worktree_deletions.pop(session_id, None) if session_id else None,
        )
        # A popped-out editor window is held by *this* window, and docks back
        # through a callback that closes over it. Bring the pane home before
        # the tab leaves, and let the destination pop it out again — the pane
        # (buffers, cursors, dirty state) rides along inside the tab either way.
        popped_out = isinstance(tab, TerminalTab) and tab in self._editor_windows
        if popped_out:
            self._release_editor_window(tab)
        self._unwire_tab(page)
        self._local_titles.discard(page)
        self._confirmed_closes.discard(page)
        self._close_ok.discard(page)
        self._remove_placeholder(page)  # the destination's sidebar shows the real row
        if self._menu_page is page:
            self._menu_page = None
        if session_id and self._pages.get(session_id) is page:
            self._pages.pop(session_id)
        self._take_keyboard_from(page)
        self.tab_view.transfer_page(page, target.tab_view, target.tab_view.get_n_pages())
        # _on_page_detached ran on the way out: the per-page watches are gone
        # from here, the polls are resized, and the sidebar's own trackers are
        # done. All that's left is the window itself, which may be empty now.
        if self.tab_view.get_n_pages() == 0:
            self.content_stack.set_visible_child_name("empty")
        self._refresh_header_buttons()
        self._sync_window_title()
        target._adopt_page(page, carried, pop_out_editor=popped_out)

    def _take_keyboard_from(self, page: Adw.TabPage) -> None:
        """*page* is about to leave its tab view: libadwaita's (1.9.1) keeps
        for good the child of a page that was transferred, or closed as the
        selected one, with the window's focus in it, here the tab with its
        terminal's scrollback. Never before a close that may be called off. The
        page that comes forward gets the keyboard as every page does
        (`_focus_terminal_soon`)."""
        if holds_focus(page.get_child()):
            self.set_focus(None)

    def _adopt_page(
        self, page: Adw.TabPage, carried: _CarriedPage, pop_out_editor: bool = False
    ) -> None:
        """Take over a page another window just transferred here (see
        hand_over_page): its watches carry on where they left off, and the tab
        is wired to this window as if it had been opened in it."""
        tab = page.get_child()
        if isinstance(tab, TerminalTab):
            tab.moved_to_window()
        if carried.base_title is not None:
            self._base_titles[page] = carried.base_title
        if carried.local_title:
            self._local_titles.add(page)
        if carried.pending_resolved is not None:
            self._pending_resolved[page] = carried.pending_resolved
        if carried.archive_on_close:
            self._archive_on_close[page] = carried.archive_on_close
            if carried.worktree_deletion is not None:
                self._worktree_deletions[carried.archive_on_close] = carried.worktree_deletion
        self._wire_tab(tab, page)
        session_id = self._session_id_of(page)
        if session_id:
            self._pages[session_id] = page
        self.content_stack.set_visible_child_name("tabs")
        self.tab_view.set_selected_page(page)
        self._sort_tabs()
        if session_id:
            self._sync_status(session_id)  # the row's tab lives here now
        self._apply_resolved_sessions()  # a tab still waiting for its row keeps waiting, here
        self._update_active_row()
        self._refresh_header_buttons()
        self._sync_window_title()
        self.present()
        if pop_out_editor and isinstance(tab, TerminalTab):
            self._pop_out_editor(tab)
        if isinstance(tab, TerminalTab):
            self._focus_terminal_soon(tab)

    # -- tab rename / menu ---------------------------------------------------

    def _on_tab_setup_menu(self, _view: Adw.TabView, page: Adw.TabPage | None) -> None:
        if page is not None:
            self._menu_page = page
            self._sync_tab_menu()

    def _rename_tab(self) -> None:
        page = self._menu_page or self.tab_view.get_selected_page()
        if page is None:
            return
        session_id = self._session_id_of(page)
        if session_id:  # real session tab → rename the session (syncs sidebar)
            session = self.store.get_session(session_id)
            if session is not None:
                self._prompt_rename_session(session)
            return
        # fork / new-session tab → local title rename only
        dialogs.rename_dialog(
            self,
            _("Tab name"),
            page.get_title(),
            lambda name: page.set_title(name.strip() or page.get_title()),
        )

    def _set_tab_emoji(self) -> None:
        page = self._menu_page or self.tab_view.get_selected_page()
        if page is None:
            return
        session_id = self._session_id_of(page)
        if session_id:
            current = self.state.get_emoji(session_id) or ""

            def save(emoji: str) -> None:
                self.state.set_emoji(session_id, emoji.strip())
                session = self.store.get_session(session_id)
                if session is not None:
                    page.set_title(self._tab_title(session))

            dialogs.emoji_dialog(self, current, save)
        else:  # fork / new tab: no persisted session, set a local prefix
            base = self._base_titles.get(page, page.get_title())
            self._base_titles[page] = base

            def save(emoji: str) -> None:
                emoji = emoji.strip()
                page.set_title(f"{emoji} {base}" if emoji else base)

            dialogs.emoji_dialog(self, "", save)

    def _toggle_tab_emoji(self) -> None:
        """Ctrl+Shift+E: toggle a 😊 marker on the current tab — no menu."""
        page = self.tab_view.get_selected_page()
        if page is None:
            return
        smile = "😊"
        session_id = self._session_id_of(page)
        if session_id:
            current = self.state.get_emoji(session_id) or ""
            self.state.set_emoji(session_id, "" if current == smile else smile)
            session = self.store.get_session(session_id)
            if session is not None:
                page.set_title(self._tab_title(session))
        else:  # fork / new tab: toggle a local title prefix
            base = self._base_titles.get(page, page.get_title())
            self._base_titles[page] = base
            page.set_title(base if page.get_title() != base else f"{smile} {base}")

    def _show_tab_environment(self) -> None:
        page = self._menu_page or self.tab_view.get_selected_page()
        session_id = self._session_id_of(page) if page is not None else None
        if session_id:
            self._show_environment(session_id)

    def _show_environment(self, session_id: str) -> None:
        """The dialog over *session_id*'s own variables (envdialog)."""
        session = self.store.get_session(session_id)
        if session is None or not apilink.has(protocol.CAP_ENV):
            return
        envdialog.EnvironmentDialog(session_id, self.store.display_name(session)).present(self)

    def _copy_tab_session_id(self) -> None:
        page = self._menu_page or self.tab_view.get_selected_page()
        if page is None:
            return
        tab = page.get_child()
        if isinstance(tab, TerminalTab) and tab.session_id:
            self.get_clipboard().set(tab.session_id)

    def detach_page(self, page: Adw.TabPage) -> bool:
        """Close *page* and leave its session running in the Collins service
        (§3.21, D12): no question about the session — nothing of it ends —
        and its row stays, a running row. Unsaved editor buffers still get
        their Save Changes? first; the panel shells run on with the session
        (`TerminalTab.detach_panel_ptys`), their history written as on a
        close. False when there is nothing running to leave (a new-chat
        screen, a session that has ended)."""
        tab = page.get_child()
        if not isinstance(tab, TerminalTab) or tab.is_new_chat or tab.pty_id is None:
            return False
        if self._page_settling(page):
            # Mid-close (a graceful exit, a /bg handoff): the close runs to
            # its end; a Detach now would leave its keystrokes going into a
            # pty the person was told keeps running (PR-1.12c review).
            return False
        if tab.cli_exited():
            # The CLI has exited and the shell sits there alone: nothing to
            # leave running. The page closes as it would (nothing to ask).
            # Not `has_running_command`: that is False too until an attach's
            # first facts land, and a close there would end the session.
            self.tab_view.close_page(page)
            return False

        def go() -> None:
            if self.tab_view.get_page(tab) is None or self._page_settling(page):
                return  # closed, or a close began, meanwhile
            self._detached_pages.add(page)
            self.tab_view.close_page(page)

        self._ask_save_editors([tab], go)
        return True

    def _schedule_make_room(self) -> None:
        """A tab was selected: put the window's others away from the main
        loop. Never inline, since the open that moved the selection is still
        wiring its page."""
        if not self.SINGLE_SESSION_TAB or self._make_room_source:
            return
        self._make_room_source = GLib.idle_add(
            self._make_room, priority=GLib.PRIORITY_DEFAULT
        )

    def _make_room(self) -> bool:
        """A window shows one session: every tab but the selected one
        detaches, or closes when it has nothing running, with no question
        (`quitrules.switch_fate`). A tab holding what the switch would end
        stays open, said once in a toast until it is selected again."""
        self._make_room_source = 0
        selected = self.tab_view.get_selected_page()
        if selected is None or self._quitting or self.closed_for_good:
            return GLib.SOURCE_REMOVE
        for page in [self.tab_view.get_nth_page(i) for i in range(self.tab_view.get_n_pages())]:
            if page is selected:
                self._kept_told.discard(page)
                continue
            tab = page.get_child()
            terminal = isinstance(tab, TerminalTab)
            editor_dirty = terminal and bool(tab.editor_dirty_count())
            panel_busy = terminal and tab.panel_has_running_command()
            unsent = terminal and tab.unsent_text()
            fate = quitrules.switch_fate(
                terminal=terminal,
                settling=(
                    self._page_settling(page)
                    or page in self._new_chat_sends_held
                    or (terminal and tab.prompt_owed())
                ),
                new_chat=terminal and tab.is_new_chat,
                has_pty=terminal and tab.pty_id is not None,
                cli_exited=terminal and tab.cli_exited(),
                editor_dirty=editor_dirty,
                panel_busy=panel_busy,
                unsent=unsent,
                untouched=terminal and tab.untouched(),
                keeps_shells=terminal and tab.keeps_panel_commands(),
            )
            if fate == quitrules.KEEP:
                if editor_dirty:
                    reason = _("“{title}” stays open: its editor has unsaved changes")
                elif panel_busy:
                    reason = _("“{title}” stays open: a command is running in its terminal panel")
                elif unsent:
                    reason = _("“{title}” stays open: it has text you have not sent")
                else:
                    continue  # settling: it goes by itself
                if page not in self._kept_told:
                    self._kept_told.add(page)
                    title = self._base_titles.get(page) or page.get_title()
                    self.show_toast(reason.format(title=title))
                continue
            if fate == quitrules.DETACH:
                self._detached_pages.add(page)
            elif terminal:
                self._confirmed_closes.add(page)
            self.tab_view.close_page(page)
        return GLib.SOURCE_REMOVE

    def detach_all_tabs(self) -> None:
        """A switch of connections (§3.24, D2: `App.switch_connection`):
        every tab closes with no question and its session keeps running on
        the service it belongs to — the quit's `do_detach` without the quit.
        A page mid-close drains as it would; an unstarted New Thread or a
        shell left after its CLI ends with the tab (quitrules). The app has
        recorded and frozen `open_tabs` before this, so the closes write
        nothing over the list that brings these tabs back."""
        pages = [self.tab_view.get_nth_page(i) for i in range(self.tab_view.get_n_pages())]
        for page in pages:
            tab = page.get_child()
            if not isinstance(tab, TerminalTab):
                self._close_ok.add(page)
                continue
            # A page mid-close (a graceful exit draining, a /bg handoff, a
            # close dialog open) leaves too: its close belonged to the old
            # service and can never finish here, and a page kept would
            # re-attach its old pty id on the new service (S2 of PR 623's
            # review). Its session is left running, never ended: the
            # settling state is dropped and the page detaches like the
            # rest; a close dialog still open finds its page gone
            # (`_page_alive`) and does nothing.
            self._closing_pages.discard(page)
            self._close_asking.discard(page)
            self._close_ok.add(page)
            fate = self._quit_fate(tab, "detach")
            if fate == quitrules.DETACH:
                self._detached_pages.add(page)
            else:  # RELEASE, or no pty at all: closes as a plain close would, with no ask
                self._confirmed_closes.add(page)
        for page in pages:
            self.tab_view.close_page(page)
        # An archive one of them carried, or one already sliding, is the old
        # service's: it lands now, on its link, not after the switch.
        self._flush_landing_archives()

    def _open_connect_dialog(self) -> None:
        app = self.get_application()
        if not hasattr(app, "switch_connection"):
            return
        connectdialog.ConnectDialog(app).present(self)

    def _ask_restart_service(self) -> None:
        """*Restart service* (§3.21): the blast radius first — the sessions
        the service runs, how many of them are working, and the /bg agents
        that outlive it — then a restart now, or once none is busy. With
        a keeper (`service.status`'s `keeper`, PR-3.6) every session runs
        on through the restart and each open tab shows its own again;
        without one every foreground session ends with the service and
        each open tab resumes its own once it is back, as a quit and a
        relaunch did before the service. Nothing on a service with no
        `internal`, which serves no `service.restart` (D5: its menu item is
        hidden too), though a pre-family Collins service serves it without
        listing it, and its banner's button comes here (D18). The CLI's
        background daemon and
        its agents run on either way (D52)."""
        if not apilink.serves_restart():
            return
        app = self.get_application()
        link = getattr(app, "_service_link", None)
        try:
            status = link.call({"t": "service.status"}) if link is not None else {}
        except RequestRefused as refusal:
            dialogs.error_dialog(self, _("The Collins service did not answer"), _(refusal.msgid))
            return
        sessions = len(self.store.agent_ptys())
        busy = int(status.get("busy") or 0)
        pid = status.get("pid")
        # The rows running as /bg agents survive the restart (D52): the
        # CLI's daemon is no child of the service's stop. Counted by row,
        # as the sidebar shows them (a fork's stub is its old row).
        model = self.store.model
        background = sum(
            1 for i in range(model.get_n_items()) if (model.get_item(i).background or "")
        )
        # With a keeper (PR-3.6) the sessions run on through the restart:
        # the dialog says so, and *Restart Now* is no longer destructive.
        keeper = bool(status.get("keeper"))
        body = quitrules.restart_body(
            sessions=sessions, busy=busy, background=background, keeper=keeper,
            unkept=int(status.get("unkept") or 0),
            mismatch=max(int(status.get("keeper_mismatch") or 0), int(status.get("keeper_held") or 0)),
        )
        choices = []
        if busy:
            choices.append(("idle", _("Restart When Idle"), ""))
        destructive = bool(sessions) and not keeper
        choices.append(("now", _("Restart Now"), "destructive" if destructive else "suggested"))

        def answered(response: str) -> None:
            if response in ("now", "idle") and hasattr(app, "restart_service"):
                app.restart_service(response, pid)

        dialogs.answer_dialog(
            self,
            _("Restart the Collins service?"),
            body,
            choices,
            answered,
            default_response="idle" if busy else "now",
        )

    def _close_menu_tab(self) -> None:
        page = self._menu_page or self.tab_view.get_selected_page()
        if page is not None:
            self.tab_view.close_page(page)

    def _on_process_exited(self, _tab: TerminalTab, _status: int, page: Adw.TabPage) -> None:
        self.tab_view.close_page(page)

    def _on_close_page(self, view: Adw.TabView, page: Adw.TabPage) -> bool:
        tab = page.get_child()
        detaching = page in self._detached_pages
        if isinstance(tab, TerminalTab) and page not in self._confirmed_closes and not detaching:
            agent_busy = tab.has_running_command()
            panel_busy = tab.panel_has_running_command()
            editor_dirty = tab.editor_dirty_count()
            if page in self._closing_pages and agent_busy:
                # A graceful exit is already in flight; keep the tab open
                # until the shell drains.
                view.close_page_finish(page, False)
                return True
            # A New Thread that never got its first prompt has nothing to
            # lose: don't ask about it, just let the agent exit cleanly below.
            needs_confirm = (
                (agent_busy and not tab.unstarted_thread()) or panel_busy or editor_dirty
            )
            if needs_confirm and page not in self._close_ok:
                # The agent session and/or the panel shell is busy, or the
                # editor has unsaved changes: ask before losing any of it.
                view.close_page_finish(page, False)  # keep the tab while we ask
                if page not in self._close_asking:
                    self._ask_editor_then_tab_close(page, tab)
                return True
            # Every ask that could still cancel this close is behind us: a
            # close carrying an archive greys its row out here, not under a
            # dialog that might yet keep the session.
            self._archive_confirmed(page)
            if agent_busy:  # confirmed: start a graceful exit in the background
                self._graceful_close(page)
                view.close_page_finish(page, False)  # keep the tab until it exits cleanly
                return True
        self._confirmed_closes.discard(page)
        self._closing_pages.discard(page)
        self._detached_pages.discard(page)
        if isinstance(tab, TerminalTab) and not detaching:
            app = self.get_application()
            if hasattr(app, "forget_kept_tab"):
                app.forget_kept_tab(tab.session_id, tab.pty_id)
        if isinstance(tab, TerminalTab):
            if detaching:
                tab.detach_pty()  # the pty runs on in the service (§3.21)
            else:
                tab.session.end_close()  # its close poll, if one was running, ends here
                tab.release_pty()  # the tab's pty goes with it
        self._close_asking.discard(page)
        self._close_ok.discard(page)
        # A no-op for the closes that came through the gate above, and the
        # backstop for any that skipped it (a pre-confirmed re-entry).
        self._archive_confirmed(page)
        archive_session_id = self._archive_on_close.pop(page, None)
        if archive_session_id and not detaching:
            # The tab is closing and the session has stopped: only now does
            # its row slide out.
            self._land_archive(archive_session_id, stopped=True)
        self._base_titles.pop(page, None)
        self._pending_resolved.pop(page, None)
        if isinstance(tab, TerminalTab):
            # Before the placeholder goes: the draft is filed under the id it
            # carries. What is kept keeps its sidebar row (see the sidebar's
            # remove_placeholder); an empty screen, or one closed at the
            # sidebar's trash button, leaves nothing behind.
            self._save_new_chat_draft(tab, page)
            self._discarding_drafts.discard(page)
        self._remove_placeholder(page)
        self._local_titles.discard(page)
        if isinstance(tab, TerminalTab):
            # A popped-out editor dies with its tab: dock the pane back first
            # so the state captured below reflects it (and the app doesn't
            # stay alive on an orphan editor window).
            self._release_editor_window(tab)
            tab.settle_front()  # into the layout saved below
            tab.save_panel_history()  # before the widget (and its VTE buffer) is destroyed
            self._save_panel_layout(tab)
            self._save_editor_state(tab)
            self._save_composer_draft(tab)
            # The panel shells run on with a session that was detached, and
            # end with any other tab (its session was stopped, has exited, or
            # never was one), after the service has written their history from
            # their models. The editor's file watches end either way.
            if detaching:
                tab.detach_panel_ptys()
            else:
                tab.release_panel_ptys()
            tab.retire()  # last: everything above still asks the tab something
        session_id = self._session_id_of(page)
        if session_id:
            # Only if this page is the one actually bound to the session.
            # _on_session_resolved refuses to rebind an id another tab already
            # owns, but the losing tab keeps the id on itself — popping
            # unconditionally handed the winner's mapping away as the loser
            # closed, leaving a live tab its row could no longer reach.
            if self._pages.get(session_id) is page:
                self._pages.pop(session_id)
            # The row's line, from the service's word on the agent list; the
            # service re-reads that list itself when the session's pty exits
            # while the list still names it (bgagents.session_ended).
            self._sync_status(session_id, detached=detaching)
        self._take_keyboard_from(page)
        view.close_page_finish(page, True)
        if archive_session_id and detaching:
            # Detached with an archive on the way (a switch of connections, or
            # an earlier question of the tab's own answered so): the session
            # is still to be stopped.
            self._stop_then_archive(archive_session_id)
        app = self.get_application()
        if detaching and hasattr(app, "withdraw_put_away"):
            # Its tab may have been the last place that showed an archived
            # session, which runs on.
            app.withdraw_put_away()
        self._refresh_header_buttons()
        if view.get_n_pages() == 0:
            self.content_stack.set_visible_child_name("empty")
            # Last tab drained — finish the window close.
            if self._quitting:
                GLib.idle_add(self.close)
        return True  # we handled it

    # -- per-session actions ---------------------------------------------------

    def _session_for(self, param: GLib.Variant) -> Session | None:
        return self.store.get_session(param.get_string())

    def _on_open_action(self, _action, param: GLib.Variant) -> None:
        session = self._session_for(param)
        if session:
            self.open_session(session)

    def _on_open_new_window(self, _action, param: GLib.Variant) -> None:
        # A fresh window for this session, rather than a tab here. The menu only
        # offers this for a session with no tab, but its status can flip to open
        # between the menu opening and the click: if some window now holds it,
        # jump there rather than spawn a new window that open_session would just
        # redirect out of, stranding it empty.
        session = self._session_for(param)
        if session is None:
            return
        app = self.get_application()
        other = session_window(app, session.session_id)
        if other is not None:
            other.focus_session(session.session_id)
            return
        app.open_new_window().open_session(session)

    def _on_move_session_new_window(self, _action, param: GLib.Variant) -> None:
        # The session's live tab, lifted into a window of its own. The menu
        # only offers this where it means something, but what it means can
        # change between the menu opening and the click — move_session_to_new_
        # window asks again, and a move that no longer applies simply doesn't
        # happen, rather than spawning a window to strand.
        session_id = param.get_string()
        owner = self._owner_window(session_id)
        if owner is not None:
            owner.move_session_to_new_window(session_id)

    def _on_new_session_new_window(self, _action, param: GLib.Variant) -> None:
        cwd = param.get_string()
        window = self.get_application().open_new_window()
        window._start_new_session(cwd)

    def _on_fork_action(self, _action, param: GLib.Variant) -> None:
        session = self._session_for(param)
        if session:
            self.open_session(session, fork=True)

    def _on_open_ghostty(self, _action, param: GLib.Variant) -> None:
        if not apilink.is_local():
            # A local extra (§3.12): Ghostty would open on this device, at a
            # path of the service's. The sidebar hides the item too.
            return
        session = self._session_for(param)
        if session is None or _GHOSTTY is None:
            return
        provider = get_provider(session.provider)
        if shutil.which(provider.cli) is None:
            return
        cwd = session.resume_at  # the service's answer (PR-3.0 item 3)
        cwd = cwd if cwd and Path(cwd).is_dir() else str(Path.home())
        subprocess.Popen(
            [_GHOSTTY, f"--working-directory={cwd}", "-e",
             provider.cli, "--resume", session.session_id],
            start_new_session=True,
        )

    def _on_rename_action(self, _action, param: GLib.Variant) -> None:
        session = self._session_for(param)
        if session is not None:
            self._prompt_rename_session(session)

    def _on_rename_to_pr(self, _action, param: GLib.Variant) -> None:
        """Name a session after the newest PR it has open, on demand.

        Into the manual slot, not the generated one pr_title_sessions writes:
        somebody asked for this name by hand, so it outranks anything the
        title generator would come up with later, exactly as typing the same
        title into the rename dialog would. A session with no titled PR saved
        is a no-op — the sidebar only offers the item when there is one, and
        by the time the click lands the list is the same one it read.
        """
        session_id = param.get_string()
        title = newest_title(self.store.pr_store.records(session_id))
        if title:
            self.rename_session_tab(session_id, title)

    def _on_state_name_changed(self, key: str, entry: str | None, reverted: bool) -> None:
        if key == "new_chat_drafts":
            # One this window didn't write: a prompt the service could not
            # send, another client's screen, a phone's. Or one of its own that
            # did not reach the service: a screen it was written from has
            # stated nothing then, and writes it again.
            if reverted:
                for page, draft_id in self._placeholder_pages.items():
                    if entry in (None, draft_id) and isinstance(page.get_child(), TerminalTab):
                        page.get_child().draft_stated = None
            if not self.closed_for_good:  # a closed window can live on, and hear this
                self.sidebar.sync_drafts()
            return
        if key == "session_drafts" and entry and not reverted:
            page = self._page_for(entry)
            if page is not None and not self.state.get_session_draft(entry):
                page.get_child().draft_spent_elsewhere()
            return
        if key != "names" or not entry:
            return
        page = self._page_for(entry)
        session = self.store.get_session(entry) if page is not None else None
        if page is not None and session is not None:
            page.set_title(self._tab_title(session))

    def rename_session_tab(self, session_id: str, title: str) -> None:
        """Rename a session and retitle its open tab — the rename dialog's
        save path, callable without the dialog. The session MCP tools use it
        for `set_session_title`: the rename lands in the manual-name slot,
        so it permanently stops auto-titling for the session, exactly as a
        hand rename does (a session naming itself has strictly better
        information than TitleGenerator guessing from the first prompt)."""
        self.store.rename(session_id, title)
        session = self.store.get_session(session_id)
        page = self._page_for(session_id)
        if session is not None and page is not None:
            page.set_title(self._tab_title(session))

    def _prompt_rename_session(self, session: Session) -> None:
        # Prefilled with the name the session goes by right now, whoever wrote
        # it — a manual rename, an auto-title, the first words of the prompt —
        # so a rename that only fixes a word doesn't start by retyping the
        # rest. Saving an auto-title back untouched is the one case that gets
        # dropped: it would copy the title into the manual slot, which is the
        # slot that stops the session ever re-titling itself.
        current = self.store.display_name(session)

        def save(name: str) -> None:
            if name.strip() == current and not self.state.get_name(session.session_id):
                return
            self.store.rename(session.session_id, name)
            page = self._page_for(session.session_id)
            if page is not None:
                page.set_title(self._tab_title(session))

        dialogs.rename_dialog(
            self,
            session.preview or session.session_id,
            current,
            save,
        )

    def _on_open_folder(self, _action, param: GLib.Variant) -> None:
        """Show the folder in the desktop's file manager. FileLauncher is the
        fallback: it goes through the portal, which finds a handler even when
        nothing has registered for inode/directory."""
        if not apilink.is_local():
            return  # a local extra (§3.12): its menu items are hidden too
        folder = param.get_string()
        info = openwith.default_file_manager()
        if info is not None:
            footerapps.launch_app(info, folder)
            return
        Gtk.FileLauncher.new(Gio.File.new_for_path(folder)).launch(self, None, None)

    def _on_open_folder_terminal(self, _action, param: GLib.Variant) -> None:
        """Open the folder in the desktop's own terminal emulator.

        The sidebar only offers this when one was found; the tab footer's
        terminal button offers it on every right-click, so a desktop with no
        terminal at all says so rather than swallowing the click.
        """
        if not apilink.is_local():
            return  # a local extra (§3.12): its menu items are hidden too
        info = openwith.default_terminal()
        if info is None:
            dialogs.error_dialog(
                self,
                _("No terminal application found"),
                _("Set $TERMINAL, or install a terminal emulator, to open folders here."),
            )
            return
        openwith.launch_terminal(info, param.get_string())

    def _on_open_github(self, _action, param: GLib.Variant) -> None:
        """Open the project folder's repository page on GitHub.

        What the action carries is the folder, not the page: the URL is built
        here, from the owner and repo gitinfo read out of the repository's
        config, so nothing a checkout has written in there can reach a browser
        as anything but `https://github.com/owner/repo`. A folder whose remote
        went away between the menu opening and the click resolves to nothing,
        which open_uri does nothing with.
        """
        open_uri(self, github_url(param.get_string()))

    def _on_git_pull(self, _action, param: GLib.Variant) -> None:
        """The project row's "Git pull (branch)": fetch and merge in the
        project root the action carries.

        Through _run_git, with the outcome marshalled back to the main loop: a
        sidebar toast carrying git's own summary line when it lands, an error
        dialog with git's words when it doesn't (a detached HEAD, a merge
        conflict, no upstream). The editor a non-fast-forward merge would open
        for its commit message is skipped with --no-edit (_run_git backstops
        any other editor git finds a reason to launch).
        """
        cwd = param.get_string()
        project = project_name_for_cwd(cwd)

        def done(stdout: str) -> None:
            # git's last stdout line is the one worth repeating: the
            # shortstat of a fast-forward, or "Already up to date."
            lines = stdout.strip().splitlines()
            self._git_pull_done(project, lines[-1].strip() if lines else "")

        self._run_git(cwd, gitops.pull_argv(), _("Git pull failed"), done)

    def _on_git_checkout(self, _action, param: GLib.Variant) -> None:
        """The project row's "Checkout main": switch the project root the
        action carries to the branch it names — the repository's trunk, read
        when the menu was built (gitinfo.default_branch).

        Through _run_git like the pull: a toast when the branch is checked
        out, git's own words in an error dialog when it refuses — local
        changes the switch would overwrite, the branch checked out in another
        worktree, a branch that no longer exists. Nothing here stashes or
        forces: what a session left in the tree is its business.
        """
        cwd, branch = param.unpack()
        if not branch:
            return
        project = project_name_for_cwd(cwd)
        try:
            argv = gitops.checkout_branch_argv(branch)
        except ValueError as err:
            # A name git would read as an option or a range: the builder's
            # refusal shown where git's own would be (nit 9 of PR 608's
            # review: a silent return showed nothing).
            dialogs.error_dialog(self, _("Git checkout failed"), str(err))
            return
        self._run_git(
            cwd,
            argv,
            _("Git checkout failed"),
            lambda _stdout: self.sidebar.toast_overlay.add_toast(
                Adw.Toast(
                    title=_("Checked out {branch} in {project}").format(
                        branch=branch, project=project
                    )
                )
            ),
        )

    def _run_git(
        self, cwd: str, args: list[str], failed_title: str, done: Callable[[str], None]
    ) -> None:
        """Run `git *args*` in *cwd* on a worker thread — the pull talks to
        the network, and a checkout of a large tree isn't instant either —
        and hand the outcome back to the main loop: *done* with git's stdout
        on success, an error dialog titled *failed_title* with git's stderr
        (or stdout, or "git failed", whichever has words) otherwise. The run
        goes through gitops.run_git, like every other git call — over the
        API, on the service's git (PR-2.1): *args* is a builder's argv
        (pull_argv, checkout_branch_argv), and a service with no git
        answers unreachable with the reason, which the dialog shows.

        Anything interactive is cut off up front: there is no terminal here
        to answer a username prompt, so GIT_TERMINAL_PROMPT=0 turns one into
        a fast failure instead of a hang the timeout would otherwise sit out,
        and GIT_EDITOR=true does the same for any editor git finds a reason to
        launch.
        """

        def work() -> None:
            result = gitops.run_git(
                cwd,
                args,
                timeout=_GIT_TIMEOUT_S,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true"},
            )
            if result.ok:
                GLib.idle_add(done, result.stdout)
            else:
                # A git that couldn't be run carries the reason in stderr.
                detail = result.stderr.strip() or result.stdout.strip() or _("git failed")
                GLib.idle_add(dialogs.error_dialog, self, failed_title, detail)

        threading.Thread(target=work, daemon=True).start()

    def _install_desktop_entry(self) -> None:
        """The sidebar menu's "Install desktop icon".

        Writes the launcher, app icon and metainfo under XDG_DATA_HOME — what
        `collins --install-desktop` does, and what data/install.sh does for a
        checkout. The item is only in the menu when nothing has put Collins in
        the app grid yet (see desktopentry.can_offer_install), which in
        practice means a pip or pipx install: those run no post-install script.

        On a worker thread, because refreshing the desktop database and the
        icon cache means two subprocesses that walk directories, and this is
        the main loop. The offer comes out of *every* window's menu on the way
        back, not just this one's: it was never about this window, and a second
        window still advertising it would install the same three files again.
        """

        def work() -> None:
            try:
                desktopentry.install()
            except OSError as err:
                GLib.idle_add(
                    dialogs.error_dialog,
                    self,
                    _("Couldn't install the desktop icon"),
                    str(err),
                )
                return
            GLib.idle_add(self._install_desktop_done)

        threading.Thread(target=work, daemon=True).start()

    def _add_package_repo(self) -> None:
        """The sidebar menu's "Add the Ubuntu PPA…" (pkgrepos names the channel).

        A confirmation first, because what follows asks for a sudo password:
        the dialog shows the exact commands (click-to-copy, for anyone who
        would rather run them in a terminal of their own) and "Run in
        Terminal" types them into an idle panel shell of the current session
        — a new one when none is idle — where sudo can prompt and the user
        can watch apt work. The same path the run_in_terminal MCP tool takes,
        except the shell is focused: this is the user's own keystroke, and
        the next thing it wants is their password.

        Without a session tab to hold a shell there is nothing to type into,
        so the dialog offers only the copyable commands. Nothing here takes
        the item out of the menu: this window can't see the commands finish
        (a sudo prompt may be cancelled, apt may fail), so the sidebar asks
        pkgrepos again each time its menu opens and the item goes when the
        repository is really there (SessionSidebar._refresh_package_repo_item).
        """
        channel = pkgrepos.offer()
        if channel is None:
            # Added between the menu opening and the click. The next open
            # drops the item; there is nothing to run.
            return
        shell, tab = self._idle_panel_shell()
        heading, body = self._package_repo_text(channel, tab is not None)
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.set_extra_child(command_row(channel.commands))
        dialog.add_response("cancel", _("Cancel"))
        if tab is not None:
            dialog.add_response("run", _("Run in Terminal"))
            dialog.set_response_appearance("run", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_default_response("run")
        dialog.set_close_response("cancel")

        def respond(_dialog, response: str) -> None:
            if response != "run" or tab is None:
                return
            self._run_package_repo_commands(tab, shell, channel)

        dialog.connect("response", respond)
        dialog.present(self)

    def _idle_panel_shell(self):
        """A panel shell with nothing running, and the tab it belongs to —
        the current session's first, then any other session tab's — or
        (None, tab) when every shell is busy and a new one must be opened in
        *tab*, or (None, None) with no session tab to open one in."""
        tabs = [
            tab
            for i in range(self.tab_view.get_n_pages())
            if isinstance(tab := self.tab_view.get_nth_page(i).get_child(), TerminalTab)
        ]
        current = self._current_terminal_tab()
        if current is not None:
            tabs.remove(current)
            tabs.insert(0, current)
        for tab in tabs:
            for shell in tab.panel_shells():
                if not shell.has_running_command():
                    return shell, tab
        return None, (tabs[0] if tabs else None)

    @staticmethod
    def _package_repo_text(channel: pkgrepos.Channel, can_run: bool) -> tuple[str, str]:
        if channel.id == "ubuntu-ppa":
            heading = _("Add the Ubuntu PPA?")
            body = _(
                "Collins isn't installed from ppa:episode6/stable yet. The PPA "
                "keeps it updated with the rest of the system: apt upgrade "
                "and the software updater both pick up new releases."
            )
        elif channel.id == "fedora-copr":
            heading = _("Add the Fedora COPR?")
            body = _(
                "Collins isn't installed from the episode6/stable COPR yet. The "
                "COPR keeps it updated with the rest of the system: dnf upgrade "
                "and the software updater both pick up new releases."
            )
        else:
            heading = package_repo_label(channel).rstrip("…")
            body = _("Collins isn't installed from its package repository yet.")
        body += "\n\n" + (
            _("These commands ask for your password; they run in a terminal in this session.")
            if can_run
            else _("Run these in a terminal — they ask for your password.")
        )
        return heading, body

    def _run_package_repo_commands(
        self, tab: TerminalTab, shell, channel: pkgrepos.Channel
    ) -> None:
        page = self.tab_view.get_page(tab)
        if self.tab_view.get_selected_page() is not page:
            self.tab_view.set_selected_page(page)
        # The shell found when the dialog opened may have gone busy (or away)
        # while it was up; re-pick on the same rule before typing into it.
        if shell is None or shell.has_running_command() or shell not in tab.panel_shells():
            shell = next((s for s in tab.panel_shells() if not s.has_running_command()), None)
        if shell is None:
            shell = tab.open_panel_shell()
        if shell is None:
            dialogs.error_dialog(
                self,
                _("Couldn't open a terminal"),
                _("Run the commands in a terminal of your own instead."),
            )
            return
        tab.reveal_panel_shell(shell)
        shell.run_command(channel.commands)
        GLib.idle_add(shell.grab_page_focus)

    def _install_desktop_done(self) -> None:
        for window in self.get_application().get_windows():
            if isinstance(window, MainWindow):
                window.sidebar.drop_install_desktop_item()
        self.sidebar.toast_overlay.add_toast(
            Adw.Toast(title=_("Collins is in your applications now"))
        )

    def _git_pull_done(self, project: str, summary: str) -> None:
        title = (
            _("Pulled {project} — {summary}").format(project=project, summary=summary)
            if summary
            else _("Pulled {project}").format(project=project)
        )
        self.sidebar.toast_overlay.add_toast(Adw.Toast(title=title))

    def _on_open_folder_app(self, _action, param: GLib.Variant) -> None:
        if not apilink.is_local():
            return  # a local extra (§3.12): its menu items are hidden too
        app_id, folder = param.unpack()
        info = footerapps.resolve_app(app_id)
        if info is not None:
            footerapps.launch_app(info, folder)

    def _on_reveal_transcript(self, _action, param: GLib.Variant) -> None:
        if not apilink.is_local():
            return  # a local extra (§3.12): its menu items are hidden too
        session = self._session_for(param)
        if session is None:
            return
        launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(str(session.jsonl_path)))
        launcher.open_containing_folder(self, None, None)

    def _on_export_session(self, _action, param: GLib.Variant) -> None:
        session = self._session_for(param)
        if session is None:
            return
        title = self.store.display_name(session)
        safe = "".join(c if c.isalnum() or c in " -_" else "_" for c in title).strip() or "session"
        dialog = Gtk.FileDialog(title=_("Export session as Markdown"), initial_name=f"{safe}.md")
        dialog.save(self, None, lambda d, r: self._on_export_save(d, r, session))

    def _on_export_save(self, dialog: Gtk.FileDialog, result, session: Session) -> None:
        """Write the session as Markdown where the chooser said. The file
        is this device's; the transcript is the service's, which reads and
        renders it (`store.transcript-export`, §3.23): the window opens no
        transcript. Off the main loop both ways; a refusal or a failed
        write is the same dialog."""
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error:
            return  # cancelled
        dest = gfile.get_path()
        if not dest:
            return  # a place with no path on this device: nothing to write to
        session_id = session.session_id

        def work() -> None:
            error = None
            try:
                text = transcript_export(session_id)
                Path(dest).write_text(text, encoding="utf-8")
            except RequestRefused as refused:
                error = translate(refused.msgid, refused.details)
            except OSError as err:
                error = str(err)
            if error:
                GLib.idle_add(
                    dialogs.error_dialog, self, _("Export failed"), error, priority=GLib.PRIORITY_DEFAULT
                )

        threading.Thread(target=work, daemon=True, name="transcript-export").start()

    def _on_session_details(self, _action, param: GLib.Variant) -> None:
        session = self._session_for(param)
        if session is not None:
            dialogs.details_dialog(self, session, self.store.display_name(session))

    def _on_archive_session(self, _action, param: GLib.Variant) -> None:
        self._archive_session(param.get_string())

    def _archive_current_session(self) -> None:
        page = self.tab_view.get_selected_page()
        tab = page.get_child() if page is not None else None
        if isinstance(tab, TerminalTab) and tab.session_id:
            self._archive_session(tab.session_id)

    def _archive_confirmed(self, page: Adw.TabPage) -> None:
        """The archive riding this close is certain now — every ask that could
        still have cancelled it is behind us — even though the archive itself
        only lands once the tab really closes.

        A running session gets a graceful exit first, which takes seconds —
        longer for an agent that won't drain. The row stays in the list for
        all of it, greyed out: it slides away only once the session has
        stopped (_land_archive), so a row that is gone means a session that
        is. The unread flag comes off now, the person being done with it.

        Idempotent — the close flow re-enters _on_close_page while a graceful
        exit drains, and both the row and the flag ignore a second ask.
        """
        session_id = self._archive_on_close.get(page)
        if session_id is None:
            return
        tab = page.get_child()
        if isinstance(tab, TerminalTab) and tab.has_running_command() and not tab.unstarted_thread():
            self._archive_stops.add(session_id)
        self.store.set_unread(session_id, False)
        self.sidebar.hold_for_archive(session_id)

    def _stop_then_archive(self, session_id: str, settled: set | None = None) -> None:
        """Archive a session this window has no tab of, stopping it first when
        the service runs it. Its row stays, greyed out, until the session has
        gone (a row that is gone means a session that is), looked for on every
        move of the pty table and on a timer. Past `ARCHIVE_STOP_WAIT_S` the
        archive lands all the same and the service ends what is left. A tab
        another window has of it asks its questions there, unless they were
        with the agent's (*settled*: see `_archive_past_agent`): until they are
        answered nothing counts down, and a Cancel cancels the archive."""
        if self._quitting or self.store.pty_for(session_id) is None:
            if settled is not None:
                self._close_settled_elsewhere([session_id], settled)
            self._land_archive(session_id)
            return
        waiting = _StoppingArchive()
        self._stopping_archives[session_id] = waiting
        self._archive_stops.add(session_id)
        self.store.set_unread(session_id, False)
        self.sidebar.hold_for_archive(session_id)

        def over() -> bool:
            """Whether this wait is still the one under way; ends it if so."""
            if self._stopping_archives.get(session_id) is not waiting:
                return False
            del self._stopping_archives[session_id]
            GLib.source_remove(waiting.source)
            self.store.disconnect(waiting.handler)
            return True

        def land(stopped: bool) -> None:
            if over():
                self._land_archive(session_id, stopped=stopped)

        def look() -> None:
            if self.store.pty_for(session_id) is None:
                land(True)
            elif waiting.deadline is not None and time.monotonic() >= waiting.deadline:
                log.warning("session %s: still running; archived, the service ends it", session_id)
                land(False)

        def look_on_timer() -> bool:
            look()
            return self._stopping_archives.get(session_id) is waiting

        def look_soon(*_args) -> None:
            # Never inside the signal: a reconnect empties the table and has it
            # whole again before the main loop turns.
            GLib.idle_add(lambda: look() or GLib.SOURCE_REMOVE, priority=GLib.PRIORITY_DEFAULT)

        def going() -> None:
            waiting.deadline = time.monotonic() + ARCHIVE_STOP_WAIT_S

        def cancelled() -> None:
            if over():
                self._archive_called_off(session_id)

        waiting.land = land
        waiting.source = GLib.timeout_add(_ARCHIVE_STOP_LOOK_MS, look_on_timer)
        waiting.handler = self.store.connect("running-changed", look_soon)
        self._stop_session(session_id, going, cancelled, settled)

    def _archive_called_off(self, session_id: str) -> None:
        """An archive was declined: the row is an ordinary one again, and the
        answer about the session's worktree is forgotten with it."""
        self.sidebar.clear_archiving(session_id)
        self._archive_stops.discard(session_id)
        self._worktree_deletions.pop(session_id, None)

    def _land_archive(self, session_id: str, stopped: bool = False) -> None:
        """Archive a session that has nothing left to wait for: its row
        slides out, and the archive itself lands when the slide has played —
        landing it now would rebuild the list right over the animation's
        first frames. The row is insensitive meanwhile, so nothing can
        double-book it. At once, with no slide, when the row is to stay
        ("show archived") or the window is quitting and won't be there.

        *stopped* says the session has just been seen to go (see
        _settle_archived_worktree)."""
        if session_id in self._landing_archives:
            return

        def land() -> bool:
            self._landing_archives.pop(session_id, None)
            self.sidebar.release_archive_hold(session_id)
            ran = session_id in self._archive_stops
            self._archive_stops.discard(session_id)
            self.store.set_archived(session_id, True)
            self._offer_undo([session_id], [session_id] if ran else [])
            self._settle_archived_worktree(session_id, stopped=stopped)
            return GLib.SOURCE_REMOVE

        if self.store.show_archived or self._quitting:
            land()
            return
        self.sidebar.begin_archiving(session_id)
        self._landing_archives[session_id] = (GLib.timeout_add(ARCHIVE_GHOST_MS, land), land)

    def _flush_landing_archives(self) -> None:
        """The window is going: land what still waits, on its session to stop
        (the service stops it) or on its row's slide."""
        for waiting in list(self._stopping_archives.values()):
            waiting.land(False)
        for source, land in list(self._landing_archives.values()):
            GLib.source_remove(source)
            land()

    def _archive_cancelled(self, page: Adw.TabPage) -> None:
        """A close that was carrying an archive got declined: forget the
        archive and bring the session's ghosted row back (see the sidebar's
        begin_archiving). A close carrying a draft discard likewise forgets
        the discard: the draft stays, as the tab does."""
        self._discarding_drafts.discard(page)
        session_id = self._archive_on_close.pop(page, None)
        if session_id is not None:
            self._archive_called_off(session_id)

    def archive_session(self, session_id: str) -> None:
        """Archive *session_id*, whatever it is now.

        The half of `_archive_session` that only ever puts a session away, for
        the callers that mean archiving rather than the sidebar button's
        toggle — the PR page's "Merge and archive" (see practions), which has
        just merged a pull request and must not answer that by *un*archiving
        a session somebody is looking at with "Show archived" on.
        """
        self._set_archived(session_id, True)

    def _archive_session(self, session_id: str) -> None:
        """The sidebar's toggle: archive a visible session, restore an
        archived one."""
        self._set_archived(session_id, not self.state.is_archived(session_id))

    def _set_archived(self, session_id: str, archived: bool) -> None:
        if archived and self._archive_under_way(session_id):
            return  # its session is still stopping, or its row sliding out
        if not archived:
            self._archive_now(session_id, False)
            return

        def agent_settled(stopped: bool, asked: bool) -> None:
            if stopped:
                self._archive_stops.add(session_id)
            pages = [*self._put_away_pages([session_id], []), *self._pages_elsewhere([session_id])]
            self._archive_past_agent(session_id, self._unsaved(pages) if asked else None)

        self._stop_agent_first(session_id, _("Stop and Archive"), True, agent_settled)

    def _archive_past_agent(self, session_id: str, settled: set | None) -> None:
        """Archive a session once nothing is left to ask about a background
        agent that runs it. *settled* is not None when one was asked about: the
        questions of its tab, in whichever window, went with that, and it is
        the unsaved files the person said to lose."""
        if self.state.get_setting("archive_worktree") == "ask":
            # The worktree question comes first: it has a Cancel, and a
            # cancelled archive must leave the session exactly where it is —
            # tab open, row in place. The deletion itself still waits for
            # the archive to land (see _settle_archived_worktree).
            if session_id in self._worktree_asking:
                return  # the dialog is already up for this session
            self._ask_worktree_then_archive(session_id, settled)
            return
        self._archive_now(session_id, True, settled)

    def _archive_under_way(self, session_id: str) -> bool:
        """Whether an archive of this session is past every question and only
        waits for the session to stop, or for its row's slide; or has its
        question about stopping up."""
        return (
            session_id in self._landing_archives
            or session_id in self._stopping_archives
            or session_id in self._archive_asking
            or any(
                sid == session_id and page in self._closing_pages
                for page, sid in self._archive_on_close.items()
            )
        )

    def _ask_worktree_then_archive(self, session_id: str, settled: set | None) -> None:
        """The archive_worktree setting is "ask": before anything is put away,
        read the transcript off the main loop for the worktree the session
        still occupies (sessions.removable_worktree) and, if there is one
        nobody else is working in, ask what should become of it. Keep and
        Trash both archive the session — Trash also records the worktree
        for _settle_archived_worktree, which moves it to the trash once the
        session has stopped; Cancel archives nothing. A session with nothing
        to ask about (no worktree, or one another tab or background agent
        shares, or one this session runs on in as a background agent)
        archives right away.
        """
        session = self.store.get_session(session_id)
        if session is None or self._is_detached(session_id):
            self._archive_now(session_id, True, settled)
            return
        own_page = self._page_for(session_id)
        self._worktree_asking.add(session_id)

        def land(state: dict | None, shares: bool) -> bool:
            if self.state.is_archived(session_id):
                self._worktree_asking.discard(session_id)
                return GLib.SOURCE_REMOVE  # archived some other way meanwhile
            if (
                state is None
                or shares
                or self._worktree_in_use(str(state["worktreePath"]), except_page=own_page)
            ):
                self._worktree_asking.discard(session_id)
                self._archive_now(session_id, True, settled)
                return GLib.SOURCE_REMOVE

            # The session stays in _worktree_asking until the dialog is
            # answered: a second archive click while it is up must not
            # raise a second one.
            def answered(then=None) -> None:
                self._worktree_asking.discard(session_id)
                if then is not None:
                    then()

            def delete() -> None:
                self._worktree_deletions[session_id] = state
                self._archive_now(session_id, True, settled)

            dialogs.confirm_dialog(
                self,
                _("Trash the session's worktree?"),
                _(
                    "{path}\n\nArchiving the session leaves its worktree behind "
                    "unless it is moved to the trash with it. The trash keeps "
                    "the worktree whole, uncommitted changes included, and Undo "
                    "brings it back with the session; its branch stays. Cancel "
                    "leaves the session where it is."
                ).format(path=str(state["worktreePath"])),
                _("Trash Worktree"),
                lambda: answered(delete),
                on_dismiss=lambda: answered(lambda: self._archive_called_off(session_id)),
                extra_label=_("Keep Worktree"),
                on_extra=lambda: answered(lambda: self._archive_now(session_id, True, settled)),
                default_response="extra",
                keys={"t": "confirm", "k": "extra"},
            )
            return GLib.SOURCE_REMOVE

        self._worktree_check(session_id, land)

    @staticmethod
    def _worktree_check(session_id: str, then) -> None:
        """The service's read of the worktree a session's transcript still
        records (the ``worktree.check`` job, PR-1.12d: the transcript is its
        machine's, read on the job's thread), and whether a background
        agent shares it there: *then(state, shares)* on the main loop once
        the job ends (``(None, False)`` when it failed)."""

        def landed(event: jobclient.JobEvent) -> None:
            if not event.finished:
                return
            if not event.ok:
                log.info("worktree check of %s: %s", session_id, event.text)
                then(None, False)
                return
            state = event.result.get("removable")
            if not isinstance(state, dict) or not isinstance(state.get("worktreePath"), str):
                state = None
            then(state, bool(event.result.get("shares")))

        jobclient.start("worktree.check", {"session": session_id}, landed)

    def _archive_now(self, session_id: str, archived: bool, settled: set | None = None) -> None:
        """Past the questions about an agent and a worktree. *settled*: see
        `_archive_past_agent`."""
        if not archived:
            self.store.set_archived(session_id, False)
            # Restored by hand: whatever Undo still held for this session is
            # already done, and offering to "undo" it again would be noise.
            self._drop_undo([session_id])
            return
        page = self._row_page(session_id)
        if page is not None:
            # Close the tab through the normal close flow, so its questions are
            # asked — and archive the session only once the tab really closes:
            # cancelling keeps it visible. The row's slide-out waits for the
            # same moment (see _land_archive): until the session has stopped
            # the row stays, greyed out once no ask can cancel the close any
            # more (_archive_confirmed).
            self._archive_on_close[page] = session_id
            tab = page.get_child()
            if page in self._closing_pages:
                self._archive_confirmed(page)  # it is leaving already
            elif page in self._close_asking:
                pass  # rides on the answer to the question that is up
            elif settled is not None and self._unsaved([page]) <= settled:
                self._close_settled(page)
            elif isinstance(tab, TerminalTab):
                self._ask_editor_then_tab_close(page, tab)
            else:
                self.tab_view.close_page(page)
            return
        if (
            settled is not None
            or not self._row_working(session_id)
            or self.state.get_setting("archive_running_session") != "ask"
        ):
            self._stop_then_archive(session_id, settled)
            return
        self._archive_asking.add(session_id)

        def stop() -> None:
            self._archive_asking.discard(session_id)
            self._stop_then_archive(session_id)

        def dismissed() -> None:
            self._archive_asking.discard(session_id)
            self._archive_called_off(session_id)

        dialogs.confirm_dialog(
            self,
            _("Stop and archive this session?"),
            self._working_sentence(session_id),
            _("Stop and Archive"),
            stop,
            on_dismiss=dismissed,
            default_response="confirm",
        )

    def _settle_archived_worktree(self, session_id: str, stopped: bool = False) -> None:
        """An archive of one session just landed: what the archive_worktree
        setting says happens to the git worktree the session still occupies.

        "never" leaves it. "ask" already asked, before the archive began
        (_ask_worktree_then_archive): the answer was Trash if this session
        has a record in _worktree_deletions, and that worktree goes to the
        trash now. "always" reads the transcript off the main loop for the
        worktree it records (sessions.removable_worktree — nothing when the
        session never had one, left it, or the CLI already reaped it on
        exit) and trashes it. Either way the archive's Undo brings the
        worktree back (_trashed_worktrees). Neither while the session runs
        on as a background agent, nor while another tab or background agent
        is working in that worktree: a session that shares one — a fork, a
        /bg handoff still listed — hasn't stopped using it. *stopped* is for
        a session just seen to go. Without it, one the service still runs keeps
        its worktree, and a toast says so when it was to be trashed.

        Only single archives come here: bulk archives (select mode, a whole
        project) would ask once per worktree, and leave them all alone
        instead.
        """
        policy = self.state.get_setting("archive_worktree")
        # Popped before the policy check on purpose: a Delete answer parked
        # under "ask" must not outlive this archive, even if the setting
        # changed to "never" between the dialog and the archive landing.
        decided = self._worktree_deletions.pop(session_id, None)
        if policy not in ("ask", "always"):
            return
        session = self.store.get_session(session_id)
        if session is None or self._is_detached(session_id):
            return
        if not stopped and self.store.pty_for(session_id) is not None:

            def left(state: dict | None, shares: bool) -> None:
                if state is not None and not shares:
                    self.show_toast(_("The session was still stopping; its worktree was left"))

            if policy == "always":
                self._worktree_check(session_id, left)
            else:
                left(decided, False)
            return

        def land(state: dict) -> bool:
            path = str(state["worktreePath"])
            # Undo (or a restore) may have beaten the read: the session is
            # back in the list and may be resumed into its worktree any moment.
            if not self.state.is_archived(session_id) or self._worktree_in_use(path):
                return GLib.SOURCE_REMOVE
            self._trash_worktree(session_id, state)
            return GLib.SOURCE_REMOVE

        if policy == "ask":
            if decided is not None:
                land(decided)
            return

        def checked(state: dict | None, shares: bool) -> None:
            if state is not None and not shares:
                land(state)

        self._worktree_check(session_id, checked)

    def _worktree_in_use(self, path: str, except_page: Adw.TabPage | None = None) -> bool:
        """Whether an open tab in any window is working in *path* or
        somewhere under it (a background agent working there is the
        service's to say: the ``worktree.check`` job's ``shares``).
        *except_page* is a tab not to count: the session being archived,
        asked about while its own tab is still open."""
        app = self.get_application()
        windows = [w for w in (app.get_windows() if app is not None else [self]) if isinstance(w, MainWindow)]
        for window in windows:
            for page in window._pages.values():
                if page is except_page:
                    continue
                tab = page.get_child()
                if isinstance(tab, TerminalTab) and tab.start_cwd and path_within(path, tab.start_cwd):
                    return True
        return False

    def _trash_worktree(self, session_id: str, state: dict) -> None:
        """Move a stopped session's worktree to the trash: the service's
        ``worktree.trash`` job (sessions.trash_worktree on its machine); a
        toast when it is there, the error's words in a dialog when it
        isn't. The record is kept in _trashed_worktrees so the archive's
        Undo restores the worktree too — or, when Undo (or a restore by
        hand) beat the move, restored right away."""
        path = str(state["worktreePath"])

        def landed(event: jobclient.JobEvent) -> None:
            if event.finished:
                done(event.text if not event.ok else "")

        def done(error: str) -> bool:
            if error:
                dialogs.error_dialog(self, _("Moving the worktree to the trash failed"), error)
                return GLib.SOURCE_REMOVE
            if not self.state.is_archived(session_id):
                self._restore_worktree(state)
                return GLib.SOURCE_REMOVE
            if session_id in self._undo_archive:
                self._trashed_worktrees[session_id] = state
            self.sidebar.toast_overlay.add_toast(
                Adw.Toast(title=_("Moved worktree {name} to the trash").format(name=Path(path).name))
            )
            return GLib.SOURCE_REMOVE

        jobclient.start("worktree.trash", {"state": dict(state)}, landed)

    def _restore_worktree(self, state: dict) -> None:
        """Bring a trashed worktree back: the service's ``worktree.restore``
        job (sessions.restore_worktree): a toast when it is back, the
        trouble's words in a dialog otherwise — the directory may still be
        in the trash then, and the dialog says so."""
        path = str(state["worktreePath"])

        def landed(event: jobclient.JobEvent) -> None:
            if event.finished:
                done(event.text if not event.ok else "")

        def done(error: str) -> bool:
            if error:
                dialogs.error_dialog(
                    self,
                    _("Restoring the worktree failed"),
                    _(
                        "{error}\n\nWhatever the trash still holds of {path} can be "
                        "restored from there by hand."
                    ).format(error=error, path=path),
                )
            else:
                self.sidebar.toast_overlay.add_toast(
                    Adw.Toast(title=_("Restored worktree {name}").format(name=Path(path).name))
                )
            return GLib.SOURCE_REMOVE

        jobclient.start("worktree.restore", {"state": dict(state)}, landed)

    def _offer_undo(self, session_ids: list[str], stopped: list[str]) -> None:
        """An archive just landed: arm Undo with it — replacing whatever the
        previous archive armed — and float the snackbar that says so, and how
        many of them it *stopped*, over the bottom of the sessions panel."""
        self._undo_archive = list(session_ids)
        self._undo_stopped = set(stopped)
        # The worktrees the previous archive trashed stay in the trash: their
        # sessions can no longer be undone from here.
        self._trashed_worktrees = {
            sid: state for sid, state in self._trashed_worktrees.items() if sid in self._undo_archive
        }
        # One snackbar at a time: a fresh archive's toast replaces the last
        # one instead of queueing behind it (the overlay's default), which
        # would show it seconds after the archive it speaks for.
        if self._undo_toast is not None:
            self._undo_toast.dismiss()
        toast = Adw.Toast(
            title=self._undo_toast_title(session_ids),
            button_label=_("Undo"),
            timeout=_UNDO_TOAST_SECONDS,
        )
        toast.set_action_name("win.undo-archive")
        toast.connect("dismissed", self._on_undo_toast_dismissed)
        self._undo_toast = toast
        self.sidebar.toast_overlay.add_toast(toast)

    def _undo_toast_title(self, session_ids: list[str]) -> str:
        return archiverules.archived_title(
            len(session_ids),
            len(self._undo_stopped.intersection(session_ids)),
            # An Adw.Toast's title is markup by default; session names are not.
            GLib.markup_escape_text(self._name_of_one(session_ids)),
        )

    def _name_of_one(self, session_ids: list[str]) -> str:
        """The name a toast about one session carries, "" about several."""
        if len(session_ids) != 1:
            return ""
        session = self.store.get_session(session_ids[0])
        return self.store.display_name(session) if session else session_ids[0][:8]

    def _on_undo_toast_dismissed(self, toast: Adw.Toast) -> None:
        # Only the toast goes: the undo it advertised stays valid (see
        # _undo_archive) — this just stops a later archive from dismissing a
        # toast the overlay already dropped.
        if self._undo_toast is toast:
            self._undo_toast = None

    def _drop_undo(self, session_ids: list[str]) -> None:
        """Sessions Undo can no longer bring back — restored by hand, or
        trashed or deleted outright: forget them, take the snackbar down once
        nothing armed is left, and retitle it while something is — a batch
        toast still advertising the sessions that just left would be lying
        about what Undo restores."""
        gone = set(session_ids)
        remaining = [sid for sid in self._undo_archive if sid not in gone]
        if remaining == self._undo_archive:
            return
        self._undo_archive = remaining
        for sid in gone:
            self._trashed_worktrees.pop(sid, None)
        if self._undo_toast is None:
            return
        if remaining:
            self._undo_toast.set_title(self._undo_toast_title(remaining))
        else:
            self._undo_toast.dismiss()

    def _undo_archive_now(self) -> None:
        """The snackbar's Undo button, and Ctrl+Shift+Z: bring back what the
        last archive took. A quiet no-op with nothing armed — the shortcut
        always lands here (see _install_actions)."""
        session_ids, self._undo_archive = self._undo_archive, []
        if self._undo_toast is not None:
            self._undo_toast.dismiss()
        if not session_ids:
            return
        if not self.store.show_archived:
            # The rows are coming back into the list: have them slide in from
            # above rather than pop, the archive's own exit played backwards.
            # With "show archived" on they never left, and nothing animates.
            for session_id in session_ids:
                self.sidebar.begin_arrival(session_id)
        self.store.restore_many(session_ids)
        # The worktrees the archive moved to the trash come back with their
        # sessions. One still on its way there (the trash runs on a thread)
        # has no record yet: _trash_worktree sees the session restored when
        # it lands and turns straight around.
        for session_id in session_ids:
            state = self._trashed_worktrees.pop(session_id, None)
            if state is not None:
                self._restore_worktree(state)

    def _on_archive_project(self, _action, param: GLib.Variant) -> None:
        name = param.get_string()
        if self.state.is_project_archived(name):
            self.store.set_project_archived(name, False)
            return
        ptys = self.store.project_ptys(name)
        session_ids = [
            item.session_id
            for item in self.store.row_items()
            if item.session.project_name == name and not self.state.is_archived(item.session_id)
        ]
        of_rows = {self.store.pty_for(session_id) for session_id in session_ids}
        # What runs in the project with no row yet is ended with it.
        others = [pty for pty in ptys if pty not in of_rows]

        def archive(_session_ids: list[str], stopped: list[str]) -> None:
            self.store.set_project_archived(name, True)
            count = len(stopped) + len(others)
            if count:
                one = "" if others else self._name_of_one(session_ids)
                self.show_toast(archiverules.archived_title(len(session_ids) + len(others), count, one))

        self._archive_several(
            _("Archive project “{name}”?").format(name=name), session_ids, others, archive, whole=True
        )

    def _stop_archived_running(self) -> None:
        """What the notification about archived sessions that run on asks:
        whether to stop them. Of what runs *now*, whatever it named."""
        self.store.page_archived_again()
        archived = [
            session
            for session in self.store.known_sessions.values()
            if self.state.is_archived(session.session_id)
            or self.state.is_project_archived(session.project_name)
        ]
        names = {session.session_id: self.store.display_name(session) for session in archived}

        def checked(agents: dict[str, archiverules.Agent]) -> None:
            left = self._agents_left(agents)
            stopping = {sid: agent for sid, agent in agents.items() if sid not in left}
            ends = [
                sid
                for sid in names
                if sid in stopping or (sid not in left and self.store.pty_for(sid) is not None)
            ]
            if not ends and not left:
                self.show_toast(_("No archived session is running any more"))
                center = self._notification_center()
                for row in center.rows():
                    if row.kind == notifycenter.KIND_ARCHIVED_RUNNING:
                        center.remove(row.id)
                return
            pages = [
                page for window in self._main_windows() for page in window._put_away_pages(ends, [])
            ]
            heading = _("Archived sessions still running")
            body = "\n\n".join(
                filter(
                    None,
                    [
                        archiverules.names_list([names[sid] for sid in ends]),
                        archiverules.agents_sentence(stopping.values()),
                        self._reasons(left),
                        self._panel_sentence(pages),
                    ],
                )
            )
            if not ends:
                dialogs.info_dialog(self, heading, body, close_label=_("Close"))
                return

            # The command in a panel is in the question above, whosever it is.
            of_agents = [*self._put_away_pages(list(stopping), []), *self._pages_elsewhere(stopping)]

            def stop() -> None:
                self._stop_agents(stopping, self._unsaved(of_agents), of_agents, stopped)

            def stopped(over: list[str], failed: dict[str, archiverules.Agent]) -> None:
                settled = self._unsaved(self._still_open(of_agents))
                self._stop_put_away([sid for sid in ends if sid not in failed], over, settled)
                if failed:
                    dialogs.error_dialog(self, heading, self._reasons(self._agents_left(failed)))

            dialogs.confirm_dialog(
                self,
                heading,
                body,
                _("Stop Them"),
                lambda: self._ask_every_window(stopping, of_agents, stop),
                cancel_label=_("Close"),
            )

        self._check_agents(list(names), checked)

    def _stop_put_away(
        self, session_ids: list[str], agents: list[str], settled: set[tuple[Adw.TabPage, str]]
    ) -> None:
        """*Stop Them*: stop each of these that still runs, as its row's stop
        button does, and say so once they have gone, or what still runs after
        `ARCHIVE_STOP_WAIT_S`. The background agents of those in *agents* have
        been stopped already, and *settled* is the unsaved files their tabs may
        lose. Nothing is archived: one that is out of sight
        only because its project is would stay hidden when the project comes
        back."""
        ptys = {sid: pty for sid in session_ids if (pty := self.store.pty_for(sid)) is not None}
        for session_id in ptys:
            self._stop_session(session_id, settled=settled if session_id in agents else None)
        count = len({*ptys, *agents})
        if not count:
            return
        deadline = time.monotonic() + ARCHIVE_STOP_WAIT_S

        def look() -> bool:
            running = sum(map(self.store.pty_running, ptys.values()))
            if running and time.monotonic() < deadline:
                return GLib.SOURCE_CONTINUE
            if self.get_application() is not None:  # else the window has gone meanwhile
                self.show_toast(archiverules.stopped_title(count - running, running))
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(_ARCHIVE_STOP_LOOK_MS, look)

    def _on_generate_icon(self, _action, param: GLib.Variant) -> None:
        if not apilink.has(protocol.CAP_JOBS) or not apilink.has(protocol.CAP_USAGE):
            return  # its menu item is hidden then (D5)
        cwd = param.get_string()
        dialogs.generate_icon_dialog(
            self,
            cwd,
            project_name_for_cwd(cwd),
            # Row construction bakes project icons in, so the new icon only
            # shows after the same rescan the sidebar's refresh button runs.
            on_saved=lambda: self.store.refresh(force_rebuild=True),
        )

    def _on_show_archived(self, action: Gio.SimpleAction, value: GLib.Variant) -> None:
        action.set_state(value)
        self.store.set_show_archived(value.get_boolean())

    def _on_select_sessions(self, action: Gio.SimpleAction, value: GLib.Variant) -> None:
        action.set_state(value)
        self.sidebar.set_selection_mode(value.get_boolean())

    def _sync_trash_archived_action(self) -> None:
        # The count rides on every refresh (store.has_archived): the
        # archived sessions themselves are only paged in for the delete.
        self._trash_archived_action.set_enabled(self.store.has_archived())

    def _trash_archived(self) -> None:
        """Sidebar menu → trash every session the sidebar keeps out of sight:
        the ones archived individually plus everything inside an archived
        project."""
        self.store.page_archived_again()
        sessions = self.store.archived_sessions()
        if not sessions:
            return

        names = {s.session_id: self.store.display_name(s) for s in sessions}

        def done(errors: dict[str, str]) -> None:
            for session_id in names:
                if session_id not in errors:
                    # The row is gone for good — don't leave its id in the
                    # archived set forever. An archived *project* stays archived:
                    # new sessions started there should still land out of sight.
                    self.state.set_archived(session_id, False)
            self._show_remove_errors(names, errors)

        self._ask_remove(
            names,
            _("Delete {n} archived session(s)?").format(n=len(sessions)),
            blast_radius_body(len(sessions), self.store.archived_breakdown()),
            _("Move to Trash"),
            self._keep_projects_check(list(names)),
            self.store.trash_many,
            done,
        )

    def _keep_projects_check(self, session_ids: list[str]) -> _KeepProjects | None:
        """A check button for the projects that lose *every* session they have
        when `session_ids` go, so they can stay in the sidebar as empty headers
        instead of vanishing with their sessions. None when no project empties
        out. Checked by default: losing a project you never removed is the
        surprise, and an empty header costs nothing."""
        emptied = emptied_projects(self.store.sessions.values(), set(session_ids))
        if not emptied:
            return None
        return _KeepProjects(
            Gtk.CheckButton(
                label=_("Keep the {p} emptied project(s) in the sidebar").format(p=len(emptied)),
                active=True,
                halign=Gtk.Align.CENTER,
            ),
            emptied,
        )

    def _apply_keep_projects(self, keep: _KeepProjects | None) -> None:
        """Act on the check button — call before the transcripts go, while the
        projects still have sessions to take their folder from."""
        if keep is not None and keep.check.get_active():
            self.store.keep_projects(keep.projects)

    def _forget_transcript(self, session_id: str) -> None:
        """Drop everything kept for a session whose transcript just went
        away: its tab, its panel and editor layout and the prompt it was in
        the middle of writing here, and on the service (`store.forget`,
        PR-1.12d) its panel scrollback, its PRs, the images it was shown and
        its sandbox box with what the box was allowed. Waits for the reply:
        a caller reads the state right after."""
        self._forget_on_device(session_id)
        # The mirror's debounced draft goes now, so a pending one is never
        # sent after the service dropped it.
        self.state.set_session_draft(session_id, "")
        self.state.flush_drafts(session_id)
        try:
            apilink.call({"t": "store.forget", "session": session_id})
        except RequestRefused as refusal:
            log.info("store.forget %s refused: %s", session_id, refusal.msgid)

    def _forget_on_device(self, session_id: str) -> None:
        """This device's half of a forgotten session: its tab closed, its
        panel and editor layout dropped, Undo no longer offering it. Also
        what the service's own forget (the archive sweep's `forgotten`)
        asks of every client."""
        page = self._pages.get(session_id)
        if page is not None:
            self.tab_view.close_page(page)
        self.state.set_panel_layout(session_id, None)
        self.state.set_editor_state(session_id, None)
        memory = getattr(self.get_application(), "reach_memory", None)
        if memory is not None:
            memory.forget_session(session_id)  # the network it was lent
        self._drop_undo([session_id])
        self._sync_trash_archived_action()

    def _on_trash_session(self, _action, param: GLib.Variant) -> None:
        session = self._session_for(param)
        if session is None:
            return
        session_id, name = session.session_id, self.store.display_name(session)
        self._ask_remove(
            {session_id: name},
            _("Move transcript to trash?"),
            _("“{name}” will be removed from Claude's history.").format(name=name)
            + "\n"
            + _("The file is moved to the trash and can be restored."),
            _("Move to Trash"),
            self._keep_projects_check([session_id]),
            self.store.trash_many,
            lambda errors: errors
            and dialogs.error_dialog(self, _("Could not trash transcript"), "\n".join(errors.values())),
        )

    def _on_delete_session(self, _action, param: GLib.Variant) -> None:
        session = self._session_for(param)
        if session is None:
            return
        session_id, name = session.session_id, self.store.display_name(session)
        self._ask_remove(
            {session_id: name},
            _("Delete session permanently?"),
            _("“{name}” and its transcript file will be permanently deleted. "
              "This cannot be undone.").format(name=name),
            _("Delete permanently"),
            self._keep_projects_check([session_id]),
            lambda _ids, then: self.store.delete(
                session_id, lambda error: then({session_id: error} if error else {})
            ),
            lambda errors: errors
            and dialogs.error_dialog(self, _("Could not delete transcript"), "\n".join(errors.values())),
            _("Stop and Delete"),
        )

    # -- open transcript from file -----------------------------------------

    def _open_session_file(self) -> None:
        dialog = Gtk.FileDialog(title=_("Open session transcript"))
        jsonl_filter = Gtk.FileFilter()
        jsonl_filter.set_name(_("Session transcripts (*.jsonl)"))
        jsonl_filter.add_pattern("*.jsonl")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(jsonl_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(jsonl_filter)
        claude_dir = Path.home() / ".claude"
        # The native chooser is a `local` client's (§3.11): only then is
        # this device's ~/.claude the service's.
        if apilink.is_local() and claude_dir.is_dir():
            dialog.set_initial_folder(Gio.File.new_for_path(str(claude_dir)))
        dialog.open(self, None, self._on_session_file_chosen)

    def _on_session_file_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return  # cancelled
        session = session_from_file(Path(gfile.get_path()))
        if session is None:
            dialogs.error_dialog(
                self,
                _("Could not open transcript"),
                _("The file couldn't be read as a session transcript."),
            )
            return
        self._open_replay(session)

    # -- preferences / about -------------------------------------------------

    def _show_about(self) -> None:
        about = Adw.AboutDialog(
            application_name="Collins",
            application_icon=_app_icon_name(self),
            developer_name="episode6, Inc.",
            version=__version__,
            license_type=Gtk.License.GPL_3_0,
            comments=(
                _("Manage and resume your AI coding agent sessions.\n\n"
                "Unofficial community tool — not affiliated with or endorsed by Anthropic.")
            ),
            website="https://github.com/episode6/collins",
            issue_url="https://github.com/episode6/collins/issues",
        )
        # The debug build says which checkout it is running: commit, branch,
        # and whether the tree was dirty — as captured at launch (buildinfo).
        # The version chip on the front page carries the compact form; the
        # commit title and branch read as a comments paragraph one tap in,
        # on the Details page where AdwAboutDialog puts comments.
        info = buildinfo.captured()
        if info is not None:
            about.set_version(__version__ + info.chip())
            about.set_comments(about.get_comments() + "\n\n" + info.describe())
        # Third-party notices live in THIRD_PARTY_LICENSES.md; each of its
        # headings becomes a section under the dialog's own Legal page.
        for title, markup in legal_sections():
            about.add_legal_section(title, None, Gtk.License.CUSTOM, markup)
        about.present(self)

    def _quick_switch(self) -> None:
        if self._switcher is not None:  # already open — don't stack another
            return
        self._switcher = QuickSwitcher(self.store, lambda item: self.open_session(item.session))
        self._switcher.connect("closed", lambda *_: setattr(self, "_switcher", None))
        self._switcher.present(self)

    def _show_preferences(self, group: str | None = None) -> None:
        """Open Preferences — on one group, when a caller names one the
        dialog has (see PreferencesDialog.show_group); on the whole page
        otherwise, which is also what a group that isn't built yet gets."""
        dialog = PreferencesDialog(self.state, self.apply_preferences)
        self._preferences = dialog
        dialog.connect("closed", self._on_preferences_closed)
        dialog.present(self)
        if group is not None:
            dialog.show_group(group)

    def _on_preferences_closed(self, dialog: PreferencesDialog) -> None:
        if self._preferences is dialog:
            self._preferences = None

    def _show_welcome(self) -> None:
        """The first-launch welcome again, on demand — the debug menu's
        "Show NUX (debug)". Seen or not, and with nothing waiting on it
        (see welcome.show)."""
        welcome.show(self, self.state, self.store)

    def apply_preferences(self) -> None:
        """Push freshly written settings where they take effect: the
        preferences dialog's on_change, and the welcome dialog's (its rows
        are the same ones)."""
        self._apply_settings_to_tabs()
        app = self.get_application()
        if hasattr(app, "refresh_caffeine_inhibit"):
            # Keep-the-screen-on may have flipped under a running Caffeine Mode.
            app.refresh_caffeine_inhibit()
        if hasattr(app, "apply_status_icon_setting"):
            # The status icon registers or unregisters where the switch was
            # flipped — never at the next launch.
            app.apply_status_icon_setting()
        self.sidebar.refresh_folder_path()
        self.sidebar.refresh_usage_panel()
        self.sidebar.refresh_project_icon_size()
        # The sheet's footer names the sound; the picker may have moved it.
        self.notify_sheet.schedule_refresh()
        # The cards' own light/dark; any card standing changes with it.
        self.notify_cards.apply_settings(self.state.settings)
        self.store.apply_pr_titles()
        self.store.apply_cli_titles()

    def _apply_settings_to_tabs(self) -> None:
        for i in range(self.tab_view.get_n_pages()):
            tab = self.tab_view.get_nth_page(i).get_child()
            if isinstance(tab, TerminalTab):
                tab.apply_settings(self.state.settings)
