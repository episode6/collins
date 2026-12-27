# Modified from the original agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
# fork. Last modified: 2026-12-27. Full change history: git log for this file.

"""Session sidebar: search, project accordion, favorites, selection mode.

Rows bind to SessionItem properties, so renames/stars/status changes update
in place; the list is only rebuilt when the store reports an order change.

Emits:
  open-session     (SessionItem, bool fork)
  open-many        (list[SessionItem])
  trash-many       (list[SessionItem])
  archive-many     (list[SessionItem])
  open-placeholder  (str placeholder id)
  close-placeholder (str placeholder id)
"""

from __future__ import annotations

import logging
import shutil
import threading
from collections.abc import Callable
from functools import partial

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gtk  # noqa: E402

from . import (
    apilink,
    checkouts,
    connections,
    contextmenu,
    desktopentry,
    footerapps,
    modelcatalog,
    newchat,
    openwith,
    openwithrows,
    pkgrepos,
    prmenu,
    reachchip,
    reachstatus,
    remoteicons,
    remoteprs,
    sandboxstatus,
    weakly,
)
from .api import protocol
from .chats import is_chat_cwd
from .flash import FLASH_MS, flash
from .formatting import display_path, format_size
from .gitinfo import current_branch, default_branch, github_url
from .i18n import _
from .models import CHATS_GROUP, FAV_GROUP, SessionItem
from .providers import get_provider
from .prstatus import (
    PullRequest,
    describe_all,
    from_records,
    known,
    newest_titled,
)
from .remotecli import default_provider
from .remotestore import RemoteStore
from .scrolling import offset_into_view
from .sessions import Session, project_name_for_cwd, worktree_project_root
from .state import merge_project_order
from .svgtexture import svg_texture
from .titles import regenerate_name_label
from .usagepanel import UsagePanel


def package_repo_label(channel: pkgrepos.Channel) -> str:
    """The hamburger-menu item for a package channel this machine isn't on.

    One label per channel id, translated here rather than in pkgrepos so that
    module stays free of the UI's gettext; an id without a label (a channel
    added there and not here) falls back to the generic wording instead of
    failing the menu build.
    """
    return {
        "ubuntu-ppa": _("Add the Ubuntu PPA…"),
        "fedora-copr": _("Add the Fedora COPR…"),
    }.get(channel.id, _("Add the package repository…"))

log = logging.getLogger(__name__)

_GHOSTTY = shutil.which("ghostty")
_ELLIPSIZE_END = 3  # Pango.EllipsizeMode.END
_ELLIPSIZE_START = 1  # Pango.EllipsizeMode.START
_LENT_ICON_PX = 12  # the client access mark's, the size it has in the footer; the terminal mark's too

# Row treatment per session status: every running session wears one class (see
# row.session-child.running in app.py), read or unread, in a tab or with none
# ("background": a /bg agent, and see _on_status_changed for a session the
# service runs). Its title reads at full strength while every other row's dims,
# and its guide line is the card's grey until one of the classes below colors it.
_STATUS_CSS = {
    "open": "running",
    "attention": "running",
    "background": "running",
}
# The statuses that mean "this session has a tab open right now".
_IN_TAB_STATUSES = ("open", "attention")
# Set while the agent is producing output (see activity.py), on top of the
# status class: it is `.running.busy` that turns the guide line into a moving
# barber pole, so a stale flag on a row that is no longer running paints
# nothing. A /bg agent with no tab has no activity source and keeps its still
# grey line.
_BUSY_CSS = "busy"
# A finished run nobody has looked at yet: sets the guide line pulsing slowly
# in green until the user returns to the session's tab (see
# SessionItem.unread).
# window._sync_status drops the flag from a row whose tab is closed, and keeps
# it through a detach; a run the service sees finish flags a row with no tab
# too (never a /bg agent's: service.tracking). The busy pole outranks it, so a
# session that starts a new turn unread moves again and goes back to pulsing
# when that turn also runs out.
_UNREAD_CSS = "unread"
# The user stopped Claude mid-task and nothing has happened since (see
# sessions.py's transcript scan): paints the guide line red, the same channel
# the busy and unread colors use. The busy pole outranks it too, so a
# resumed session moves instead of sitting on a stale interruption.
_INTERRUPTED_CSS = "interrupted"

# When SessionRow.begin_archiving hands a row its second act — collapsing the
# slot the slide-out emptied — relative to the slide's start. A shade past the
# 250ms transform/opacity transition (see row.session-child.archiving in
# app.py), so the slide finishes before the ground moves under it.
_ARCHIVE_COLLAPSE_MS = 260
# ...and when the whole ghost-out has played: the collapse above plus its
# 200ms min-height/border transition. What the window waits before landing an
# archive (see _land_archive there): one landing sooner rebuilds the list
# right over the animation's first frames.
ARCHIVE_GHOST_MS = _ARCHIVE_COLLAPSE_MS + 200

# How long an arriving row takes to slide down out from behind the row above
# it — a new thread's placeholder, or a session Undo just un-archived (see
# _slide_row_in). The archive's own slide, read backwards: a row leaves in
# 250ms, so a row arrives in 250ms too.
_ARRIVE_MS = 250

# How far a project header's icon sits from the row's own left edge: the
# theme's sidebar-row padding (8px in Adwaita) plus .group-header's own 10px.
_HEADER_ICON_OFFSET = 18

# How long the row of a draft that is being typed waits after its last save
# (window._NEW_CHAT_SAVE_MS after the last key) before it reads the new first
# line (SessionSidebar.sync_drafts): over the pauses inside a sentence.
_DRAFT_REST_MS = 2000


def _session_child_indent(icon_size: int) -> int:
    """Left margin for a session row, so its card starts right where the icon
    of the project header above it ends.

    A widget margin, added on top of the margin the theme gives every sidebar
    row — that part is shared with the header, so it cancels out and only the
    header's icon offset plus the icon's width has to be matched.
    """
    return _HEADER_ICON_OFFSET + icon_size


def _abbreviate_path(path: str | None) -> str:
    """Show the folder path with the service's home collapsed to ~ for
    compactness (`formatting.display_path`: the paths are the service's,
    PR-3.0 item 3)."""
    if not path:
        return ""
    return display_path(path)


def _draft_labels(drafts: dict[str, dict]) -> dict[str, str]:
    """What the row of each kept draft reads, by draft id: all that moves in
    a row while its draft is kept (the project and the agent stay)."""
    return {draft_id: newchat.draft_label(record["text"], "") for draft_id, record in drafts.items()}


def _group_state_key(group_key: tuple) -> str:
    """Stable string identity for a sidebar group, for persisted state."""
    return f"{group_key[0]}:{group_key[1]}"


class GroupHeaderRow(Gtk.ListBoxRow):
    """A real row acting as a group header, so it stays visible when the
    group's session rows are filtered out (collapsed).

    The row is two targets. Everything before the title — the row's edge,
    its padding, the icon, the gap after it, full-bleed top to bottom — is
    the group's collapse toggle: the caret the icon turns into while the
    pointer is in that zone is the hint, and a click there folds or unfolds
    the group and goes no further (the press is claimed, so the list never
    sees a row activation). From the title on, the row does what its +
    button does — starts a session in the project (see the sidebar's
    _on_row_activated) — so a project reads as one wide "new session" target
    with a fold handle at its head, the same way its empty-group NewThreadRow
    does. Favorites has no folder to start in, so its whole row still folds —
    and the caret hint follows the fold target in both cases. From the
    keyboard, Left and Right on the focused row fold and unfold.
    """

    def __init__(
        self,
        group_key: tuple,
        group_label: str,
        count: int,
        collapsed: bool,
        cwd: str | None = None,
        sidebar: SessionSidebar | None = None,
        icon_size: int = 16,
    ) -> None:
        super().__init__()
        self.group_key = group_key
        self.cwd = cwd
        self.set_selectable(False)
        self.add_css_class("group-header-row")

        if sidebar is not None and group_key != FAV_GROUP:
            right_click = Gtk.GestureClick(button=3)
            weakly.connect_fn(
                right_click, "pressed", self, lambda self, _g, _n, x, y: sidebar.show_group_menu(self, x, y)
            )
            self.add_controller(right_click)

            # Project headers can be dragged to rearrange the sidebar order
            # (favorites and the virtual Chats group stay pinned first).
            if group_key[0] == "proj":
                drag = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
                weakly.connect(drag, "prepare", self._on_drag_prepare)
                weakly.connect(drag, "drag-begin", self._on_drag_begin)
                self.add_controller(drag)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.add_css_class("group-header")

        # One image doubles as project icon and collapse caret: the icon at
        # rest, the caret while the pointer is over the row. The icon is the
        # service's (`kind=icon`, PR-2.7): what is held for the project now,
        # and the row re-draws when a fetch brings a different answer.
        if group_key == FAV_GROUP:
            self._fallback_icon_name = "starred-symbolic"
        elif group_key == CHATS_GROUP:
            self._fallback_icon_name = "chat-bubble-symbolic"
        else:
            self._fallback_icon_name = "folder-symbolic"
        self._icon_svg = (
            remoteicons.icon_bytes(cwd, weakly.callback(self._on_icon_bytes))
            if group_key[0] == "proj"
            else None
        )
        self._texture = svg_texture(self._icon_svg, icon_size)
        if self._texture is None:
            self._icon_svg = None  # unrenderable — stay on the fallback
        icon = Gtk.Image(valign=Gtk.Align.CENTER)
        icon.set_pixel_size(icon_size)
        self._icon = icon
        box.append(icon)

        self._hovered = False
        self._collapsed = collapsed
        # The caret shows wherever a click folds the group: within the fold
        # zone before the title when the rest of the row starts a session,
        # over the whole row when all of it folds (Favorites).
        hover = Gtk.EventControllerMotion()
        weakly.connect(hover, "enter", self._on_hover_enter)
        weakly.connect(hover, "motion", self._on_hover_motion)
        weakly.connect(hover, "leave", self._on_hover_leave)
        self.add_controller(hover)
        if sidebar is not None:
            if self.starts_session:
                fold = Gtk.GestureClick(button=1)
                weakly.connect(fold, "pressed", self._on_fold_pressed, sidebar)
                self.add_controller(fold)
            # The keyboard's fold: Left and Right on the focused row, the
            # convention tree expanders follow — Enter is taken by the row
            # activation (start a session), and the fold zone can't take
            # focus of its own.
            keys = Gtk.EventControllerKey()
            weakly.connect(keys, "key-pressed", self._on_key_pressed, sidebar)
            self.add_controller(keys)

        label = Gtk.Label(label=group_label.upper(), xalign=0.0, hexpand=True, valign=Gtk.Align.CENTER)
        label.add_css_class("caption-heading")
        label.add_css_class("dim-label")
        label.set_ellipsize(_ELLIPSIZE_END)
        self._label = label
        box.append(label)

        count_label = Gtk.Label(label=str(count))
        count_label.add_css_class("count-badge")
        count_label.add_css_class("dim-label")
        count_label.set_visible(count > 0)
        box.append(count_label)

        if group_key == CHATS_GROUP:
            # Chats has no fixed folder: every new chat gets a fresh
            # throwaway directory of its own.
            new_btn = Gtk.Button(icon_name="list-add-symbolic", valign=Gtk.Align.CENTER)
            new_btn.add_css_class("flat")
            new_btn.set_tooltip_text(_("New chat"))
            weakly.connect(new_btn, "clicked", self.start_session, drop=True)
            new_btn.set_visible(apilink.has(protocol.CAP_JOBS))  # a chat's folder is a job's (D5)
            box.append(new_btn)
        elif cwd:
            new_btn = Gtk.Button(icon_name="list-add-symbolic", valign=Gtk.Align.CENTER)
            new_btn.add_css_class("flat")
            new_btn.set_tooltip_text(
                _("New session in {path}").format(path=_abbreviate_path(cwd))
            )
            weakly.connect(new_btn, "clicked", self.start_session, drop=True)
            box.append(new_btn)

        self.set_child(box)
        self.set_collapsed(collapsed)
        if self.starts_session:
            self._session_tooltip = (
                _("New chat")
                if group_key == CHATS_GROUP
                else _("New session in {path}").format(path=_abbreviate_path(cwd))
            )
            # One row, two tooltips: which one depends on where the pointer
            # is, so they go through query-tooltip rather than a fixed text.
            self.set_has_tooltip(True)
            weakly.connect(self, "query-tooltip", self._on_query_tooltip)

    @property
    def starts_session(self) -> bool:
        """Whether a click on the row (off its icon) starts a session — every
        group that has somewhere to start one, i.e. all but Favorites."""
        return self.group_key == CHATS_GROUP or bool(self.cwd)

    def start_session(self) -> None:
        """Do what the + button on this row does."""
        if self.group_key == CHATS_GROUP:
            self.activate_action("win.new-session-in-chats", None)
        elif self.cwd:
            self.activate_action("win.new-session-in", GLib.Variant("s", self.cwd))

    def _in_fold_zone(self, x: float) -> bool:
        """Whether row-x is in the fold zone: anywhere on the icon's side of
        the title, edge to edge (in RTL the icon's side is the right one)."""
        ok_label, label = self._label.compute_bounds(self)
        ok_icon, icon = self._icon.compute_bounds(self)
        if not ok_label or not ok_icon:
            return False
        if icon.origin.x <= label.origin.x:
            return x < label.origin.x
        return x > label.origin.x + label.size.width

    def _on_fold_pressed(
        self, gesture: Gtk.GestureClick, _n: int, x: float, _y: float, sidebar: SessionSidebar
    ) -> None:
        if not self._in_fold_zone(x):
            return  # not ours: the press goes on to activate the row
        # Claimed, so the list's own click gesture (an ancestor's, in the same
        # bubble phase) is denied the sequence and the row is not activated.
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        sidebar.toggle_group(self.group_key)

    def _tooltip_text_at(self, x: float) -> str:
        if self._in_fold_zone(x):
            return _("Expand") if self._collapsed else _("Collapse")
        return self._session_tooltip

    def _on_query_tooltip(self, _w, x: int, _y: int, keyboard: bool, tooltip) -> bool:
        tooltip.set_text(self._session_tooltip if keyboard else self._tooltip_text_at(x))
        return True

    def _on_key_pressed(
        self, _ctrl: Gtk.EventControllerKey, keyval: int, _code: int, state, sidebar: SessionSidebar
    ) -> bool:
        if state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK):
            return False
        if keyval == Gdk.KEY_Left and not self._collapsed:
            sidebar.toggle_group(self.group_key)
            return True
        if keyval == Gdk.KEY_Right and self._collapsed:
            sidebar.toggle_group(self.group_key)
            return True
        return False

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = collapsed
        self._update_icon()

    def set_icon_size(self, size: int) -> None:
        self._icon.set_pixel_size(size)
        # A custom icon's texture was rasterized at the old size; re-render
        # it so it stays sharp instead of scaling.
        texture = svg_texture(self._icon_svg, size)
        if texture is not None:
            self._texture = texture
        self._update_icon()

    def _on_icon_bytes(self, data: bytes | None) -> None:
        """The project's icon arrived (or went): re-render it at the row's
        size, the fallback when there is none or it won't render."""
        self._icon_svg = data
        self._texture = svg_texture(data, self._icon.get_pixel_size())
        if self._texture is None:
            self._icon_svg = None
        self._update_icon()

    def _update_icon(self) -> None:
        if self._hovered:
            self._icon.set_from_icon_name(
                "pan-end-symbolic" if self._collapsed else "pan-down-symbolic"
            )
            self._icon.add_css_class("dim-label")
        elif self._texture is not None:
            # The project ships its own icon; shown at the same size as the
            # symbolic icons, but in its own colors — no dim-label recoloring.
            self._icon.set_from_paintable(self._texture)
            self._icon.remove_css_class("dim-label")
        else:
            self._icon.set_from_icon_name(self._fallback_icon_name)
            self._icon.add_css_class("dim-label")

    def _set_hovered(self, hovered: bool) -> None:
        if hovered != self._hovered:
            self._hovered = hovered
            self._update_icon()

    def _on_hover_enter(self, _ctrl: Gtk.EventControllerMotion, x: float, _y: float) -> None:
        self._set_hovered(self._in_fold_zone(x) if self.starts_session else True)

    def _on_hover_motion(self, _ctrl: Gtk.EventControllerMotion, x: float, _y: float) -> None:
        if self.starts_session:
            self._set_hovered(self._in_fold_zone(x))

    def _on_hover_leave(self, _ctrl: Gtk.EventControllerMotion) -> None:
        self._set_hovered(False)

    def _on_drag_prepare(self, _source: Gtk.DragSource, _x: float, _y: float) -> Gdk.ContentProvider:
        value = GObject.Value(GObject.TYPE_STRING, self.group_key[1])
        return Gdk.ContentProvider.new_for_value(value)

    def _on_drag_begin(self, source: Gtk.DragSource, _drag: Gdk.Drag) -> None:
        source.set_icon(Gtk.WidgetPaintable.new(self), 0, 0)


def _arrive_by_slide(row: Gtk.ListBoxRow, body: Gtk.Widget) -> None:
    """Give `row` an arrival: instead of appearing, it grows out from under
    the row above it, `body` sliding down as if it had been behind that row
    all along. What a new thread's placeholder plays as it is added, and a
    session row restored by Undo plays on its way back from the archive.

    The body goes into a revealer with nothing revealed, which measures zero
    and clips what is sliding through it — the whole trick: neither a widget
    margin (negative ones do nothing in GTK4) nor a CSS transform would take
    the content out of the row's height, so the slot would stand open at full
    height while the text slid into it. The row gives up its own min-height
    for the duration too (.arriving, in app.py), so the slot grows with the
    revealer instead of standing open at full height from the first frame,
    and the rows below slide down ahead of the arrival rather than after it.
    With the desktop's animations off the revealer snaps and child-revealed
    lands at once, so nothing here needs a reduced-motion branch of its own.
    """
    revealer = Gtk.Revealer(
        transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
        transition_duration=_ARRIVE_MS,
        reveal_child=False,
    )
    revealer.set_child(body)
    row.set_child(revealer)
    row.add_css_class("arriving")

    def on_arrived(row: Gtk.ListBoxRow, rev: Gtk.Revealer, _pspec) -> None:
        # The slide done, hand the row's height back to its own min-height —
        # a no-op in pixels, the body inside carrying the same height (see
        # row.session-child > revealer > box in app.py), so the row doesn't
        # jump as the class comes off.
        if rev.get_child_revealed():
            row.remove_css_class("arriving")

    weakly.connect_fn(revealer, "notify::child-revealed", row, on_arrived)

    def start() -> bool:
        revealer.set_reveal_child(True)
        return GLib.SOURCE_REMOVE

    # An idle later, so the row is mapped by the time the reveal starts: a
    # revealer told to open before it is on screen has nowhere to animate
    # and simply appears open.
    GLib.idle_add(start)


class LentMark(Gtk.Image):
    """A row's word that this device lends its session something (client
    reach): the footer chip's icon, in the chip's colours. It is what says so
    while no tab shows the session, so it stands for as long as access does."""

    def __init__(self, tooltip: Callable[[], str]) -> None:
        super().__init__(icon_name=reachchip.ICON, visible=False, valign=Gtk.Align.CENTER)
        self.set_pixel_size(_LENT_ICON_PX)
        self.set_margin_start(4)
        self.set_has_tooltip(True)
        self._words = tooltip
        weakly.connect(self, "query-tooltip", self._on_query_tooltip)

    def show_word(self, word: str) -> None:
        """*word* is `SessionItem.lent`: "exec", "net" or ""."""
        for name, css in reachstatus.LENT_CLASSES.items():
            if name == word:
                self.add_css_class(css)
            else:
                self.remove_css_class(css)
        self.set_visible(bool(word))

    def _on_query_tooltip(self, _image, _x, _y, _keyboard, tooltip: Gtk.Tooltip) -> bool:
        text = self._words()
        tooltip.set_text(text)
        return bool(text)


class ShellMark(Gtk.Image):
    """A row's word that a command runs in its session's terminal panel while
    no window shows the session: the footer's terminal button's icon, dim
    beside the coloured marks. Up while `SessionItem.unseen_command` holds."""

    def __init__(self) -> None:
        super().__init__(icon_name="utilities-terminal-symbolic", visible=False, valign=Gtk.Align.CENTER)
        self.set_pixel_size(_LENT_ICON_PX)
        self.set_margin_start(4)
        self.add_css_class("dim-label")
        self.set_tooltip_text(_("A command is running in this session's terminal"))


class PlaceholderRow(Gtk.ListBoxRow):
    """Transient stand-in for a just-opened tab whose session id is still
    unknown (no transcript on disk yet). Swapped for a real SessionRow once
    the store discovers the session.

    Also the row a *new-chat draft* gets (see newchat): a screen the user
    typed on, or opened a terminal beside, and hasn't sent yet. `label` is
    then the draft's first line rather than "New Thread", and `live` says
    whether a tab is open on it right now — a kept draft with no tab reads
    like every row without one (dimmed, no outline), and its trailing
    button discards the draft instead of closing a tab. With a tab open,
    the button does both: the screen closes and its draft is forgotten.

    The row leads with a mark in the column a SessionRow's agent mark
    takes: `icon_name`, the agent the tab is (or will be) running — the
    same promise the group's offer row makes (see NewThreadRow) — or, for
    a draft with something written on it (`written`), a pencil: the row
    stands for the user's writing rather than a session.

    `arriving` plays the row in rather than having it appear: see
    _arrive_by_slide.
    """

    def __init__(
        self,
        placeholder_id: str,
        group_key: tuple,
        sidebar: SessionSidebar,
        icon_name: str,
        arriving: bool = False,
        label: str | None = None,
        live: bool = True,
        draft: bool = False,
        written: bool = False,
        running: bool = False,
    ) -> None:
        super().__init__()
        self.placeholder_id = placeholder_id
        self.group_key = group_key
        self.add_css_class("session-child")
        if live:
            self.add_css_class(_STATUS_CSS["open"])  # it stands for a live tab
        elif running:
            # A fresh session the Collins service runs with no tab here and
            # no id yet (§3.21): a running row, opened by attaching.
            self.add_css_class(_STATUS_CSS["background"])

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        box.set_valign(Gtk.Align.CENTER)  # match SessionRow in a taller row
        box.set_margin_top(4)  # match SessionRow: the flat button fills the row
        box.set_margin_bottom(4)
        # The mark, in the slot a SessionRow leads with (the agent mark's
        # column, see .agent-mark in app.py): the agent's own icon -- a
        # fresh screen with nothing typed yet, a draft kept only for the
        # terminal beside it, and a tab whose session is still resolving
        # all stand for a session of that agent -- or the pencil for a
        # draft with writing on it.
        mark = Gtk.Image.new_from_icon_name(
            "document-edit-symbolic" if written else icon_name
        )
        mark.set_pixel_size(prmenu.ROW_ICON_PX)
        mark.set_valign(Gtk.Align.CENTER)
        mark.add_css_class("agent-mark")
        mark.add_css_class("dim-label")
        box.append(mark)

        title = Gtk.Label(label=label or _("New Thread"), xalign=0.0, hexpand=True)
        # Full strength, like every running row: dimming means "not running",
        # and a live placeholder is standing in for one that is starting.
        title.add_css_class("session-title")
        title.set_ellipsize(_ELLIPSIZE_END)
        box.append(title)
        if draft and label:
            self.set_tooltip_text(label)
        # A session running with no id yet can be lent something too, one a
        # lent session started above all: marked, and stoppable, here.
        self.lent_mark = LentMark(
            weakly.fn(sidebar, lambda sidebar: sidebar.lent_tooltip(placeholder_id), dead="")
        )
        box.append(self.lent_mark)
        if running:
            self.lent_mark.show_word(sidebar.store.lent_word(placeholder_id))
            right_click = Gtk.GestureClick(button=3)
            weakly.connect_fn(
                right_click,
                "pressed",
                self,
                lambda self, _g, _n, x, y: sidebar.show_running_pty_menu(self, x, y),
            )
            self.add_controller(right_click)

        # There is no session to archive yet, so the slot the archive button
        # occupies closes the tab instead (through the usual busy-tab
        # confirmation flow), forgetting the tab's draft with it -- and, for
        # a kept draft with no tab open on it, discards the draft. The
        # button says which it is about to lose: the close cross until
        # something is written, the trash can once the row stands for the
        # user's writing (the pencil above), since the click then throws
        # that writing away.
        if running:
            # No tab to close and no draft to discard: the session runs on
            # the service, and the button stops it, as a SessionRow's does.
            trailing = Gtk.Button(
                icon_name="media-playback-stop-symbolic", valign=Gtk.Align.CENTER
            )
            trailing.set_tooltip_text(_("Exit Session"))
        elif live and not written:
            trailing = Gtk.Button(icon_name="tab-close-symbolic", valign=Gtk.Align.CENTER)
            trailing.set_tooltip_text(_("Close tab"))
        else:
            trailing = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER)
            trailing.set_tooltip_text(
                _("Discard draft and close tab") if live else _("Discard draft")
            )
        trailing.add_css_class("flat")
        weakly.connect_fn(
            trailing,
            "clicked",
            sidebar,
            lambda sidebar, _b: sidebar.emit("close-placeholder", placeholder_id),
        )
        box.append(trailing)

        if arriving:
            _arrive_by_slide(self, box)
        else:
            self.set_child(box)


class NewThreadRow(Gtk.ListBoxRow):
    """The row an empty project would have if it had a session: clicking it
    starts one, exactly as the header's + button does.

    A project with nothing under it is all header and no list, and the one
    thing to do there is start a thread — so the space where its first session
    will go says so. It stands for no session, so it reads like every row
    that isn't running, and gets that for free from the two rules keyed on the
    status classes it never carries (both in app.py): dimmed, through
    row.session-child:not(.running) .session-title, and without the card
    outline a running row is drawn in, through
    row.session-child:not(.running) — the group is empty, and
    an outlined row there would say otherwise.

    `arriving` plays the row in rather than having it appear — what the offer
    gets when the group's last visible row was just archived away, taking the
    emptied slot over as the ghost-out finishes: see _arrive_by_slide.
    """

    def __init__(
        self, group_key: tuple, cwd: str | None, arriving: bool = False
    ) -> None:
        super().__init__()
        self.group_key = group_key
        self.cwd = cwd
        self.set_selectable(False)
        self.add_css_class("session-child")  # a real row's metrics and indent

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        box.set_valign(Gtk.Align.CENTER)  # match SessionRow in a taller row
        box.set_margin_top(4)
        box.set_margin_bottom(4)

        # The agent the row would start, in the slot a real row leads with (see
        # SessionRow's agent mark): the offer is for a session with the same
        # icon, so it lands in the same column, and the title beside it starts
        # where every title in the group does. .agent-mark carries the inset
        # this row used to fake with a 6px margin of its own.
        # Read from default_provider(), which is what start_session() below
        # ends up launching -- the icon is a promise about the session this row
        # makes, so it has to come from the same place the launch does.
        agent_mark = Gtk.Image.new_from_icon_name(default_provider().icon_name)
        agent_mark.set_pixel_size(prmenu.ROW_ICON_PX)
        agent_mark.set_valign(Gtk.Align.CENTER)
        agent_mark.add_css_class("agent-mark")
        agent_mark.add_css_class("dim-label")
        box.append(agent_mark)

        label = Gtk.Label(label=_("New Thread"), xalign=0.0, hexpand=True)
        label.add_css_class("session-title")
        label.set_ellipsize(_ELLIPSIZE_END)
        box.append(label)

        if arriving:
            _arrive_by_slide(self, box)
        else:
            self.set_child(box)
        self.set_tooltip_text(
            _("New chat")
            if group_key == CHATS_GROUP
            else _("New session in {path}").format(path=_abbreviate_path(cwd))
        )

    def start_session(self) -> None:
        """Do what the + button on this row's project header does."""
        if self.group_key == CHATS_GROUP:
            self.activate_action("win.new-session-in-chats", None)
        elif self.cwd:
            self.activate_action("win.new-session-in", GLib.Variant("s", self.cwd))


class _PrFetches:
    """Which of a row's PR fetches counts: the last one begun. An object of its
    own, since a fetch can outlive the row that asked for it."""

    def __init__(self) -> None:
        self.last = 0

    def begin(self) -> int:
        self.last += 1
        return self.last


def _fetch_prs(
    hub,
    session_id: str,
    asked: list[PullRequest],
    row_ref: Callable[[], SessionRow | None],
    fetches: _PrFetches,
) -> None:
    """Fetch the titles and statuses of *asked* on a thread of its own, and
    land them (`_prs_fetched`). The thread has the row's reference and never
    the row: a rebuild may drop the row while `gh` runs, and what a worker is
    the last to hold, GTK would finalize off the main thread."""
    token = fetches.begin()

    def work() -> None:
        prs = remoteprs.resync(asked)
        GLib.idle_add(
            _prs_fetched,
            hub,
            session_id,
            row_ref,
            fetches,
            token,
            asked,
            prs,
            priority=GLib.PRIORITY_DEFAULT,
        )

    threading.Thread(target=work, name="pr-menu", daemon=True).start()


def _prs_fetched(
    hub,
    session_id: str,
    row_ref: Callable[[], SessionRow | None],
    fetches: _PrFetches,
    token: int,
    asked: list[PullRequest],
    prs: list[PullRequest],
) -> bool:
    """Land a fetch: into the hub, and on the row that asked. With that one gone
    the hub is enough, which tells the row that took its place.

    Saved whether or not anyone is still reading the menu it was fetched for: a
    title learned here is worth keeping, and it is what the next opening (and
    the footer, if the session is opened in a tab) starts from. A fetch overtaken
    by a later one is dropped whole: that one has its own on the way.
    """
    if token != fetches.last:
        return GLib.SOURCE_REMOVE
    # Through the hub, so every other surface showing these PRs — the session's
    # open tab, its docked PR pages — hears about the write. Laid over the list
    # as it is now: a PR can have joined during the fetch.
    hub.refresh(session_id, asked, prs)
    if (row := row_ref()) is not None:
        row._show_refreshed_prs(hub.prs(session_id))
    return GLib.SOURCE_REMOVE


def _refresh_after_action(
    hub, item: SessionItem, row_ref: Callable[[], SessionRow | None], fetches: _PrFetches
) -> None:
    """`ActionHost.refresh` of a row's menu: what a merge changed is read again
    whether or not its row is still there."""
    row = row_ref()
    if row is not None:
        row._refresh_prs()
    else:
        _fetch_prs(hub, item.session_id, hub.prs(item.session_id), row_ref, fetches)


class SessionRow(Gtk.ListBoxRow):
    """`arriving` plays the row in rather than having it appear — what a
    session restored by Undo gets, coming back from the archive it just left:
    see _arrive_by_slide.

    A rebuild drops every row, and a dropped row is freed there and then: all
    of its handlers, and what its PR menu calls, are `weakly`'s. Its
    `_sidebar` is a plain reference, since the sidebar outlives its rows."""

    def __init__(
        self, item: SessionItem, sidebar: SessionSidebar, arriving: bool = False
    ) -> None:
        super().__init__()
        self.item = item
        self._sidebar = sidebar
        self.add_css_class("session-child")  # indented, with a left guide line

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        box.set_valign(Gtk.Align.CENTER)  # the row is taller than its content
        box.set_margin_top(4)
        box.set_margin_bottom(4)
        # No inset of its own: the mark's own left padding is where the gap to
        # the guide line is kept (see menubutton.pr-mark in app.py), on top of
        # the row's 4px padding and the 4px of badge overhang the mark carries
        # (see prmenu._mark, where the overhang scales with the badge -- 4px at
        # the sizes the row asks for, ROW_ICON_PX and ROW_BADGE_PX). A margin
        # here would push the title out with the mark instead of standing the
        # mark off the line, so the gap is spent there rather than here.
        box.set_margin_start(0)
        box.set_margin_end(0)  # theme row padding + the flat button's inset suffice

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)

        self.check = Gtk.CheckButton(valign=Gtk.Align.CENTER, visible=False)
        weakly.connect_fn(
            self.check,
            "toggled",
            self,
            lambda self, check: self._sidebar.on_row_check_toggled(self, check.get_active()),
        )
        top.append(self.check)

        # Leading the title: everything this session's pull requests amount to,
        # as one mark (see prmenu.combined_icon). It is the row's only color,
        # and it is a button — clicking it opens the same list the tab footer's
        # ellipsis shows, from a row whose tab needn't be open (or exist) to
        # read it, and consumes the click that would otherwise open the session.
        # A session with no PRs shows the agent's own mark there instead (see
        # below). A right-click always opens that list; a plain click opens it
        # only for a session with no tab to jump to, and otherwise goes to the
        # newest PR's page in the tab itself (see _on_column_release, which is
        # where both clicks are decided).
        self._pr_menu = prmenu.new_popover(Gtk.PositionType.BOTTOM)
        pr_btn = Gtk.MenuButton(valign=Gtk.Align.CENTER, popover=self._pr_menu)
        pr_btn.add_css_class("flat")
        # Built rather than set, so the hint tracks a tab that opened or closed
        # since the mark was last rebuilt (see _on_pr_tooltip).
        pr_btn.set_has_tooltip(True)
        weakly.connect(pr_btn, "query-tooltip", self._on_pr_tooltip)
        # .pr-mark trades a button's even padding for the placement a mark in a
        # line of text wants: tucked in against the guide line, held off the
        # title (see app.py, which styles the button node inside this one).
        pr_btn.add_css_class("pr-mark")
        pr_btn.set_create_popup_func(weakly.callback(self._fill_pr_menu))
        self._pr_btn = pr_btn
        top.append(pr_btn)

        # The same slot when there are no pull requests to fill it: the agent
        # running the session, at the mark's size and inset (see .agent-mark in
        # app.py) so the two swap in place rather than shifting the title. Dim
        # and not a button — it says what the row is, where the mark would say
        # what there is to do about it, and every row would carry the same one.
        agent_mark = Gtk.Image.new_from_icon_name(item.provider_icon)
        agent_mark.set_pixel_size(prmenu.ROW_ICON_PX)
        agent_mark.set_valign(Gtk.Align.CENTER)
        agent_mark.add_css_class("agent-mark")
        agent_mark.add_css_class("dim-label")
        self._agent_mark = agent_mark
        top.append(agent_mark)

        name_label = Gtk.Label(xalign=0.0, hexpand=True)
        # The title is what carries "this session has a tab open": app.py dims
        # it on every row that doesn't (see row.session-child:not(.running)).
        name_label.add_css_class("session-title")
        name_label.set_ellipsize(_ELLIPSIZE_END)
        top.append(name_label)
        self._name_label = name_label

        self._shell_mark = ShellMark()
        top.append(self._shell_mark)
        self._lent_mark = LentMark(
            weakly.fn(sidebar, lambda sidebar: sidebar.lent_tooltip(item.session_id), dead="")
        )
        top.append(self._lent_mark)

        time_label = Gtk.Label(valign=Gtk.Align.CENTER)
        time_label.set_margin_start(8)  # keep the timestamp off a long title
        time_label.add_css_class("dim-label")
        time_label.add_css_class("caption")

        # Stop exits the session this row runs, in a tab or with none, for a
        # row that isn't necessarily the focused tab. Hidden unless the
        # session runs (see _on_status_changed, which words its tooltip too).
        # A stop square, not an X: exiting a session isn't deleting anything,
        # and the close-style X read like it was.
        stop_btn = Gtk.Button(
            icon_name="media-playback-stop-symbolic", valign=Gtk.Align.CENTER
        )
        stop_btn.add_css_class("flat")
        weakly.connect(stop_btn, "clicked", self._on_stop_clicked)
        self._stop_btn = stop_btn

        # Archive, or Restore for a row listed by "Show archived sessions".
        # Its face is read off the live state (_sync_archive_btn) each time
        # the pointer enters the row: a restore or an archive with that
        # switch on leaves the row in place, with no rebuild to redraw it.
        archive_btn = Gtk.Button(valign=Gtk.Align.CENTER)
        archive_btn.add_css_class("flat")
        weakly.connect(archive_btn, "clicked", self._on_archive_clicked)
        self._archive_btn = archive_btn
        self._sync_archive_btn()
        # An archive is on its way: the row takes no clicks (set_archive_held).
        self._archive_held = False
        # Timeout for the ghost-out's second phase (see begin_archiving).
        self._archive_collapse: int | None = None

        self._prs: list[PullRequest] = []
        self._pr_fetches = _PrFetches()  # a slow fetch can't land on a later opening
        # What a PR's actions need of the session behind them. From a row, the
        # session is only reachable through the window — which is also the only
        # thing holding the tab whose prompt they would go to.
        self._pr_host = prmenu.ActionHost(
            # Asked of the window and of nothing else: it looks the session's
            # tab up and asks that tab. The row's own status property says the
            # same thing a beat later (it is set from the same lookup), and
            # testing it here as well only ever subtracted — a row whose status
            # hadn't caught up dropped every prompt action from its menu while
            # the tab sat there ready for one.
            prompt_block=weakly.fn(
                self, lambda self: self._sidebar.prompt_block(self.item.session_id), dead=""
            ),
            has_changes=weakly.fn(
                self, lambda self: self._sidebar.has_changes(self.item.session_id), dead=False
            ),
            send_prompt=weakly.callback(self._send_prompt),
            # The one a menu can still ask for with the row gone: an action
            # takes seconds, and a rebuild in them is ordinary.
            refresh=partial(
                _refresh_after_action, sidebar.store.pr_store, item, weakly.ref(self), self._pr_fetches
            ),
            # The native page needs the session's tab; the window owns those,
            # and opens the session first when the row's tab isn't up.
            view_pr=weakly.callback(self._view_pr, False),
            view_unresolved=weakly.callback(self._view_pr, True),
            # Straight off the app's state, on the click: a row's menu is built
            # long before it is opened, and Preferences may have been visited
            # in between (see practions.confirmation).
            confirm_merges=weakly.fn(
                self,
                lambda self: bool(self._sidebar.store.state.get_setting("confirm_merges")),
                dead=True,
            ),
        )
        self.sync_prs()
        # The PR hub is what keeps the mark honest between sweeps: any fetch
        # anywhere (a tab's poll, a PR page's load, another row's menu) that
        # changes a PR this row lists redraws the mark, and any rewrite of
        # this session's saved list re-reads it. Disconnected in do_unroot
        # like the item handlers — the hub outlives every row.
        pr_hub = sidebar.store.pr_store
        self._hub_status_handler = weakly.connect(pr_hub, "status-changed", self._on_hub_status_changed)
        self._hub_session_handler = weakly.connect(pr_hub, "session-changed", self._on_hub_session_changed)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        actions.append(stop_btn)
        actions.append(archive_btn)  # rightmost: the one action every row has

        # Timestamp and row actions share one slot, so the row reads as either
        # "when" or "what can I do here", never both: at rest the timestamp
        # sits flush right and the title gets the freed width, on hover the
        # buttons take the slot over. A stack (rather than set_visible on each
        # side) keeps the taller of the two heights reserved — otherwise the
        # row grows on hover and the list below it jumps. None of the actions
        # are pointer-only: archiving is in the row's context menu, and
        # stopping/backgrounding are in the header of the session's own tab.
        self._action_stack = Gtk.Stack(hhomogeneous=False, vhomogeneous=True)
        self._action_stack.add_named(time_label, "rest")
        self._action_stack.add_named(actions, "hover")
        top.append(self._action_stack)

        hover = Gtk.EventControllerMotion()
        weakly.connect(hover, "enter", self._on_hover_enter)
        weakly.connect(hover, "leave", self._on_hover_leave)
        self.add_controller(hover)

        # Ellipsised text is recoverable on hover: the row answers tooltip
        # queries with the full title (and folder path, when shown), but only
        # for labels that are actually truncated — repeating fully visible
        # text would be noise. On the row, not the labels, so the whole row
        # width is a hover target; the action buttons' own tooltips still win
        # while the pointer is on them.
        self.set_has_tooltip(True)
        weakly.connect(self, "query-tooltip", self._on_query_tooltip)
        box.append(top)

        path_label = Gtk.Label(xalign=0.0)
        path_label.set_ellipsize(_ELLIPSIZE_START)  # keep the tail (the leaf dir) visible
        path_label.add_css_class("dim-label")
        path_label.add_css_class("caption")
        path_label.set_label(_abbreviate_path(item.session.cwd))
        # Chat sessions live in throwaway directories — the path is noise.
        path_label.set_visible(
            sidebar.show_folder_path
            and bool(item.session.cwd)
            and not is_chat_cwd(item.session.cwd)
        )
        self._path_label = path_label
        box.append(path_label)

        if arriving:
            _arrive_by_slide(self, box)
        else:
            self.set_child(box)

        # Property bindings: released automatically when either side is finalized.
        flags = GObject.BindingFlags.SYNC_CREATE
        item.bind_property("display-name", name_label, "label", flags)
        item.bind_property("subtitle", time_label, "label", flags)
        # A session mid-/bg-handoff stays visible but disabled, so it can't
        # be opened into a stale state: either its legacy fork isn't scanned
        # yet ("syncing") or the detach isn't confirmed yet ("backgrounding").
        self._syncing_handler = weakly.connect(item, "notify::syncing", self._on_sensitive_changed)
        self._backgrounding_handler = weakly.connect(
            item, "notify::backgrounding", self._on_sensitive_changed
        )
        self._on_sensitive_changed(item, None)
        # Status highlight, busy pole and interrupted state need CSS-class
        # updates: plain signals, detached on unroot.
        self._status_handler = weakly.connect(item, "notify::status", self._on_status_changed)
        self._state_handler = weakly.connect(item, "notify::state", self._on_state_changed)
        self._busy_handler = weakly.connect(item, "notify::busy", self._on_busy_changed)
        self._running_handler = weakly.connect(item, "notify::running", self._on_status_changed)
        self._unread_handler = weakly.connect(item, "notify::unread", self._on_unread_changed)
        self._lent_handler = weakly.connect(item, "notify::lent", self._on_lent_changed)
        self._on_lent_changed(item, None)
        self._unseen_command_handler = weakly.connect(
            item, "notify::unseen-command", self._on_unseen_command_changed
        )
        self._on_unseen_command_changed(item, None)
        self._on_status_changed(item, None)
        self._on_state_changed(item, None)
        self._on_busy_changed(item, None)
        self._on_unread_changed(item, None)

        right_click = Gtk.GestureClick(button=3)
        weakly.connect(right_click, "pressed", self._on_right_click)
        self.add_controller(right_click)

        # The buttons above are ~20px targets centered in a 34px row, and GTK
        # hit-testing stops at a widget's allocation — the strips above and
        # below each button fall through to the row and open the session, which
        # is the worst possible near-miss for "stop" or "archive". The row owns
        # that height, so it redirects: a press in a button's column but off
        # the button itself is claimed here (capture phase, so the ListBox
        # never activates the row) and delivered to the button on release,
        # release-in-column, like a real button press. Presses on the button
        # proper are left alone — its own :active feedback and popup handling
        # are better than a re-dispatch.
        self._press_target: Gtk.Widget | None = None
        column_click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
        column_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        weakly.connect(column_click, "pressed", self._on_column_press)
        weakly.connect(column_click, "released", self._on_column_release)
        self.add_controller(column_click)

    def sync_prs(self) -> None:
        """Re-read the session's saved PRs; the mark is only there with one.

        Called as the row is built and again whenever the hub says this
        session's list changed, so a session that opens its first PR grows
        the mark without waiting for the sidebar to be rebuilt around it.

        The hub reads the saved list with the status it was saved with (see
        prstatus.to_record) and puts anything this run has since fetched over
        the top of it — a dictionary lookup, no file and no `gh`, safe on the
        main loop. So a mark reads as the last thing anything knew rather
        than as "nothing known".
        """
        self._prs = self._sidebar.store.pr_store.prs(self.item.session_id)
        self._sync_pr_mark()

    def _on_hub_session_changed(self, _hub, session_id: str) -> None:
        """This session's saved list was rewritten — by its tab's poll, the
        sweep, the first-prompt attacher, whoever: re-read it. A menu fetch
        already in flight is dropped (the generation bump); what it would
        land is a fetch of the list this write just replaced."""
        if session_id != self.item.session_id:
            return
        self._pr_fetches.begin()
        self.sync_prs()
        if self._pr_menu.get_visible():
            prmenu.update(self._pr_menu, self._prs, self._pr_host)

    def _on_hub_status_changed(self, _hub, url: str) -> None:
        """A PR this row lists was fetched somewhere — a tab's poll, a PR
        page's load, the sweep: redraw the mark from what just landed. Any
        other URL is somebody else's news."""
        if all(pr.url != url for pr in self._prs):
            return
        self._prs = [known(pr) for pr in self._prs]
        self._sync_pr_mark()
        if self._pr_menu.get_visible():
            prmenu.update(self._pr_menu, self._prs, self._pr_host)

    def _sync_pr_mark(self) -> None:
        """Rebuild the leading mark from the row's current list.

        Rebuilt rather than patched, like the footer's chips: which icons a
        mark is made of depends on the state it shows, and rows are cheap.

        The slot is never empty: with nothing known about any pull request the
        agent's mark stands there instead, and it steps aside the moment one
        turns up (a provider with no icon of its own leaves the slot empty, as
        it did before there was anything to put in it).
        """
        self._pr_btn.set_visible(bool(self._prs))
        self._agent_mark.set_visible(not self._prs and bool(self.item.provider_icon))
        if not self._prs:
            return
        self._pr_btn.set_child(prmenu.combined_icon(self._prs))

    def _fill_pr_menu(self, _button: Gtk.MenuButton) -> None:
        """Put the saved list up at once, and refresh it behind a spinner.

        The footer's copy of this menu is filled from a poll that is already
        keeping it current. This one has no poll behind it: what it starts from
        is the saved list plus whatever this run has fetched, which may be
        yesterday's answer. So opening the menu is what fetches — the rows go
        up immediately, since the titles and numbers are the readable part,
        with a spinner in the column each status will land in.

        A session with a single PR skips the list entirely and opens that PR's
        actions, the way a footer chip does: a list of one asks which of one,
        and the answer is a click that only ever leads to the same place. There
        is no way back from it because there is nothing behind it, and the
        refresh lands in the actions themselves (see prmenu.update).
        """
        if len(self._prs) == 1:
            prmenu.show_actions(self._pr_menu, self._prs[0], self._pr_host)
        else:
            prmenu.fill(self._pr_menu, self._prs, loading=True, host=self._pr_host)
        self._refresh_prs()

    def _refresh_prs(self) -> None:
        """Fetch every PR's title and status, and land them (see below).

        Called as the menu opens, and again after an action changed one of
        them on GitHub — a merge from the submenu is the one case where what
        the list says goes stale the moment it is read.
        """
        hub = self._sidebar.store.pr_store
        _fetch_prs(hub, self.item.session_id, list(self._prs), weakly.ref(self), self._pr_fetches)

    def _show_refreshed_prs(self, prs: list[PullRequest]) -> None:
        """A fetch of this row's landed (`_prs_fetched`): into its mark, and
        into the menu if it is still up."""
        self._prs = prs
        self._sync_pr_mark()  # the status the menu just fetched is the row's too
        if self._pr_menu.get_visible():
            prmenu.update(self._pr_menu, prs, self._pr_host)

    def _on_query_tooltip(
        self, _row: Gtk.Widget, _x: int, _y: int, _keyboard: bool, tooltip: Gtk.Tooltip
    ) -> bool:
        lines = [
            label.get_label()
            for label in (self._name_label, self._path_label)
            if label.get_visible() and label.get_layout().is_ellipsized()
        ]
        if not lines:
            return False
        tooltip.set_text("\n".join(lines))
        return True

    def _column_target(self, x: float, y: float, off_button: bool) -> Gtk.Widget | None:
        """The button whose full-height column the point is in.

        With `off_button`, a point on a button itself answers None: that press
        belongs to the button. Only buttons that are mapped (the action
        stack's hover page is up) and sensitive take redirects — a press over
        a greyed-out button should open the session, not silently
        vanish.
        """
        if not 0 <= y <= self.get_height():
            return None  # dragged off the row: no click
        for btn in (self._pr_btn, self._stop_btn, self._archive_btn):
            if not btn.get_mapped() or not btn.get_sensitive():
                continue
            hit, bounds = btn.compute_bounds(self)
            if not hit:
                continue
            x0, x1 = bounds.origin.x, bounds.origin.x + bounds.size.width
            if btn is self._pr_btn and not self.check.get_mapped():
                # The mark is the row's leftmost widget, so its column can
                # also grow sideways where the other buttons are hemmed in:
                # left across the row's own padding to the guide line (unless
                # selection mode has put the check there), and right through
                # the title box's 2px spacing to the first letter.
                x0, x1 = 0.0, x1 + 2.0
            if not x0 <= x <= x1:
                continue
            on_button = (
                bounds.origin.x <= x <= bounds.origin.x + bounds.size.width
                and bounds.origin.y <= y <= bounds.origin.y + bounds.size.height
            )
            return None if on_button and off_button else btn
        return None

    def _on_column_press(self, gesture: Gtk.GestureClick, _n: int, x: float, y: float) -> None:
        target = self._column_target(x, y, off_button=True)
        # The mark proper is claimed too, but only when its click is the jump
        # to the session's tab: a GtkMenuButton pops its popover on the press,
        # which is before the release that decides a click happened at all.
        # Left unclaimed the rest of the time, so the menu keeps opening on the
        # press the way every other menu in the app does.
        if target is None and self._pr_jumps() and self._on_pr_mark(x, y):
            target = self._pr_btn
        self._press_target = target
        if target is not None:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_column_release(self, _gesture: Gtk.GestureClick, _n: int, x: float, y: float) -> None:
        target, self._press_target = self._press_target, None
        # Same rule as a plain button: releasing elsewhere abandons the click.
        # "Elsewhere" means outside the button's extended column — a release
        # anywhere in it counts, including on the button proper, since the
        # claimed press means the button will never see this sequence itself.
        if target is None or self._column_target(x, y, off_button=False) is not target:
            return
        # A claimed press on the mark is only ever the jump (see above), and a
        # redirect from its column is the same click arriving from beside it.
        if target is self._pr_btn and self._pr_jumps():
            self._view_newest_pr()
            return
        target.activate()

    def _on_hover_enter(self, *_args) -> None:
        self._sync_archive_btn()
        self._action_stack.set_visible_child_name("hover")

    def _on_hover_leave(self, *_args) -> None:
        # Opening the PR menu grabs the pointer, which arrives here as a leave;
        # that costs the row its hover buttons and nothing more. The menu hangs
        # off the mark ahead of the title, which is always shown — a popover
        # goes down with the widget it is attached to, and the buttons in this
        # stack are no longer that widget.
        self._action_stack.set_visible_child_name("rest")

    def update_folder_path(self, show: bool) -> None:
        self._path_label.set_visible(
            show and bool(self.item.session.cwd) and not is_chat_cwd(self.item.session.cwd)
        )

    def do_unroot(self) -> None:
        if self._status_handler is not None:
            self.item.disconnect(self._status_handler)
            self._status_handler = None
        if self._state_handler is not None:
            self.item.disconnect(self._state_handler)
            self._state_handler = None
        if self._busy_handler is not None:
            self.item.disconnect(self._busy_handler)
            self._busy_handler = None
        if self._running_handler is not None:
            self.item.disconnect(self._running_handler)
            self._running_handler = None
        if self._unread_handler is not None:
            self.item.disconnect(self._unread_handler)
            self._unread_handler = None
        if self._lent_handler is not None:
            self.item.disconnect(self._lent_handler)
            self._lent_handler = None
        if self._unseen_command_handler is not None:
            self.item.disconnect(self._unseen_command_handler)
            self._unseen_command_handler = None
        if self._syncing_handler is not None:
            self.item.disconnect(self._syncing_handler)
            self._syncing_handler = None
        if self._backgrounding_handler is not None:
            self.item.disconnect(self._backgrounding_handler)
            self._backgrounding_handler = None
        pr_hub = self._sidebar.store.pr_store
        if self._hub_status_handler is not None:
            pr_hub.disconnect(self._hub_status_handler)
            self._hub_status_handler = None
        if self._hub_session_handler is not None:
            pr_hub.disconnect(self._hub_session_handler)
            self._hub_session_handler = None
        Gtk.ListBoxRow.do_unroot(self)

    def _sync_archive_btn(self) -> None:
        """Give the archive button the face the session's live state asks for.

        A row a /bg fork replaced isn't archived — it's out of sight because
        the fork's row stands in for it — so neither archiving nor restoring
        it would change anything the user can see: no button.
        """
        sidebar = self._sidebar
        archived = sidebar.store.state.is_archived(self.item.session_id)
        btn = self._archive_btn
        btn.set_icon_name("unarchive-symbolic" if archived else "archive-symbolic")
        btn.set_tooltip_text(_("Restore session") if archived else _("Archive session"))
        btn.set_visible(sidebar.store.forward_state(self.item.session) != "moved")

    def _on_archive_clicked(self, button: Gtk.Button) -> None:
        # Read before the toggle: the store's mirror flips the state at once.
        restoring = self._sidebar.store.state.is_archived(self.item.session_id)
        self.activate_action("win.archive-session", GLib.Variant("s", self.item.session_id))
        # Restoring leaves the row where it is (it was listed because
        # "Show archived sessions" is on, and it is still in its group once
        # restored), so nothing else on screen says the click landed: the
        # button goes, and the next hover brings it back as Archive (or as
        # Restore again, if the service refused).
        if restoring:
            button.set_visible(False)

    def _on_sensitive_changed(self, item: SessionItem, _pspec) -> None:
        self.set_sensitive(not (self._archive_held or item.syncing or item.backgrounding))

    def set_archive_held(self, held: bool) -> None:
        """Grey the row out while the session it is archiving still shuts
        down: it stays in the list until the session has stopped, and must
        not answer clicks meanwhile."""
        self._archive_held = held
        self._on_sensitive_changed(self.item, None)

    def begin_archiving(self, settled: bool = False) -> None:
        """Ghost the row out just ahead of its archive landing.

        The session has stopped by now (a row waits for that greyed out, see
        set_archive_held): the row slides out
        of the panel (the .archiving class, a CSS transition), and once the
        slide has finished the emptied slot closes up (.archiving-gone plus
        hiding the content box, so the row's height is all animatable
        min-height and border). The zero-height row then waits in the list for
        the rebuild that really removes it — or for restore_archiving.

        `settled` is for a rebuild that lands mid-wait (see _rebuild_rows): the
        replacement widget takes both classes before it is ever mapped, so it
        starts collapsed instead of replaying the animation.
        """
        if self._archive_collapse is not None or self.has_css_class("archiving"):
            return
        self.add_css_class("archiving")
        # An invisible row shouldn't answer clicks or offer tooltips.
        self.set_archive_held(True)
        if settled:
            self._collapse_archiving()
        else:
            self._archive_collapse = GLib.timeout_add(
                _ARCHIVE_COLLAPSE_MS, self._collapse_archiving
            )

    def _collapse_archiving(self) -> bool:
        self._archive_collapse = None
        self.add_css_class("archiving-gone")
        self.get_child().set_visible(False)
        return GLib.SOURCE_REMOVE

    def restore_archiving(self) -> None:
        """Bring back a row whose archive was cancelled: an instant snap on
        purpose — the classes leave with their transitions, so nothing slides
        back in slow motion under a user who just said "keep it"."""
        if self._archive_collapse is not None:
            GLib.source_remove(self._archive_collapse)
            self._archive_collapse = None
        self.remove_css_class("archiving")
        self.remove_css_class("archiving-gone")
        self.get_child().set_visible(True)
        self.set_archive_held(False)

    def _on_status_changed(self, item: SessionItem, _pspec) -> None:
        # The row itself carries the status: a running session keeps its title
        # at full strength (the class the dimming rule tests for) and wears
        # the card with its grey guide line, the blue pole while it works — in
        # a tab, as a /bg agent, or run by the Collins service with no tab
        # here (`running`, §3.21).
        for css in _STATUS_CSS.values():
            self.remove_css_class(css)
        status_css = _STATUS_CSS.get(item.status)
        if status_css is None and item.running:
            status_css = _STATUS_CSS["background"]
        if status_css is not None:
            self.add_css_class(status_css)

        # Whatever a tab holds or the service runs can be stopped from here.
        # The CLI's own /bg agent (`background` with nothing `running`) has
        # no pty on the service to end, so its row offers no stop.
        in_tab = item.status in _IN_TAB_STATUSES
        self._stop_btn.set_visible(in_tab or item.running)
        self._stop_btn.set_tooltip_text(
            _("Exit session and close tab") if in_tab else _("Exit Session")
        )

    def _on_busy_changed(self, item: SessionItem, _pspec) -> None:
        # Only the class goes on and off here: whether a busy row poles is the
        # status class's business (`.running.busy`), so a session detached
        # mid-turn keeps moving.
        if item.busy:
            self.add_css_class(_BUSY_CSS)
        else:
            self.remove_css_class(_BUSY_CSS)

    def _on_unread_changed(self, item: SessionItem, _pspec) -> None:
        if item.unread:
            self.add_css_class(_UNREAD_CSS)
        else:
            self.remove_css_class(_UNREAD_CSS)

    def _on_state_changed(self, item: SessionItem, _pspec) -> None:
        # Interrupted is a status, so it speaks through the guide line like the
        # other statuses that color it (busy, unread).
        if item.state == "interrupted":
            self.add_css_class(_INTERRUPTED_CSS)
        else:
            self.remove_css_class(_INTERRUPTED_CSS)

    def _on_lent_changed(self, item: SessionItem, _pspec) -> None:
        self._lent_mark.show_word(item.lent)

    def _on_unseen_command_changed(self, item: SessionItem, _pspec) -> None:
        self._shell_mark.set_visible(item.unseen_command)

    def _on_right_click(self, _gesture, _n_press: int, x: float, y: float) -> None:
        """The session's menu — unless the click was on the PR mark, which
        answers with its own.

        The mark's list is what a right-click there always gets, whatever the
        plain click is doing for that row: a context menu that changed places
        with the thing it is a menu of would be no context menu at all. The
        row's own gesture is what opens it, because it is what receives the
        click — GtkMenuButton listens for the primary button only, so a
        secondary click on the mark reaches the row regardless.
        """
        if self._prs and self._on_pr_mark(x, y):
            self._pr_btn.popup()  # runs _fill_pr_menu first, as a plain click does
            return
        self._sidebar.show_row_menu(self, x, y)

    def _pr_jumps(self) -> bool:
        """Whether a plain click on the mark has a tab to jump to.

        Asked at click time, not built into the row: a session's tab opens and
        closes under a sidebar that is not rebuilt for either.
        """
        return bool(self._prs) and self._sidebar.has_tab(self.item.session_id)

    def _view_newest_pr(self) -> None:
        """Open the newest PR's page in the session's tab, raising both.

        The newest because a saved list is oldest-first and the last one opened
        is the one being worked on — the same PR the mark's own color leads
        with. The window sees to the rest, including the tab being in another
        window (see MainWindow.view_pr).
        """
        self._view_pr(self._prs[-1], False)

    def _view_pr(self, pr: PullRequest, unresolved: bool) -> None:
        """*pr*'s page, at its first unresolved thread with *unresolved*."""
        self.activate_action(
            "win.view-pr", GLib.Variant("(ssb)", (self.item.session_id, pr.url, unresolved))
        )

    def _send_prompt(self, prompt: str) -> None:
        self.activate_action("win.send-prompt", GLib.Variant("(ss)", (self.item.session_id, prompt)))

    def _on_stop_clicked(self, _button: Gtk.Button) -> None:
        self.activate_action("win.stop-session", GLib.Variant("s", self.item.session_id))

    def _on_pr_tooltip(
        self, _btn: Gtk.Widget, _x: int, _y: int, _keyboard: bool, tooltip: Gtk.Tooltip
    ) -> bool:
        """What the mark says on hover: its PRs, then what its clicks do.

        The plain click is only named while there is a tab to jump to, and
        names which PR it would land on when the mark stands for several —
        the tooltip has just listed them, so the hint points into that list.
        With no tab both buttons open the same menu, and a hint saying so twice
        would be noise.
        """
        if not self._prs:
            return False
        lines = [describe_all(self._prs)]
        if self._pr_jumps():
            lines.append(
                _("Click to view in Collins")
                if len(self._prs) == 1
                else _("Click to view #{number} in Collins").format(
                    number=self._prs[-1].number
                )
            )
        lines.append(_("Right-click for actions"))
        tooltip.set_text("\n".join(lines))
        return True

    def _on_pr_mark(self, x: float, y: float) -> bool:
        """Is (*x*, *y*), in row coordinates, on the PR mark?

        Picked rather than measured: the mark is covered by its own icon, so
        unlike a row (which is mostly its own padding) there is a widget under
        every pixel of it to find.
        """
        widget = self.pick(x, y, Gtk.PickFlags.DEFAULT)
        while widget is not None and widget is not self:
            if widget is self._pr_btn:
                return True
            widget = widget.get_parent()
        return False


class SessionSidebar(Gtk.Box):
    """AdwToolbarView is a final type, so we wrap one instead of subclassing."""

    __gsignals__ = {
        "open-session": (GObject.SignalFlags.RUN_FIRST, None, (object, bool)),
        "open-many": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "trash-many": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "archive-many": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "open-placeholder": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "close-placeholder": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # The rows were rebuilt, so row_order() may read differently: the tab
        # bar follows the list, and this is what tells it to catch up.
        "rows-reordered": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, store: RemoteStore) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.store = store
        self._view = Adw.ToolbarView(vexpand=True)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        inner.append(self._view)
        # Claude subscription usage readout, tucked under the session list.
        # What the rows read as they were built (apply_families).
        self._families_built = getattr(apilink.current(), "families", None)
        self.usage_panel = UsagePanel(store.state)
        self._sync_usage_panel()
        inner.append(self.usage_panel)
        # Where the window's "session archived" snackbar floats: over the
        # panel's own bottom edge — usage panel included — rather than the
        # window's, so the toast reads as the list acknowledging what it just
        # did instead of as an app-wide banner.
        self.toast_overlay = Adw.ToastOverlay(child=inner, vexpand=True)
        self.append(self.toast_overlay)
        self._collapsed: set[tuple] = set()
        self._selection_mode = False
        self._selected: set[str] = set()
        # Sessions mid-archive whose rows are ghosted out (see begin_archiving):
        # deliberately in-memory only — a refresh restoring a ghost early is an
        # accepted cosmetic miss, not state worth persisting.
        self._archiving: set[str] = set()
        # Sessions whose archive waits for them to stop: rows still in place,
        # greyed out (see hold_for_archive).
        self._archive_held: set[str] = set()
        self._rows: dict[str, SessionRow] = {}
        # The right-click menu that is up and what it is about (_popup_menu).
        self._row_menu: tuple[Gtk.Popover, tuple] | None = None
        self._group_menu_asked = 0  # the newest project-header right-click's ask (`show_group_menu`)
        self._header_rows: dict[tuple, GroupHeaderRow] = {}
        # The stand-in row under each group that has nothing else in it.
        self._new_thread_rows: dict[tuple, NewThreadRow] = {}
        self._placeholders: dict[str, str] = {}  # placeholder id -> cwd
        self._placeholder_icons: dict[str, str] = {}  # placeholder id -> agent icon
        self._placeholder_rows: dict[str, PlaceholderRow] = {}
        self._row_order: list[str] = []  # session/placeholder ids, top to bottom
        # Placeholders whose tab is producing output right now. Kept here
        # rather than on the row, which any rebuild throws away — a new thread
        # printing its first turn is exactly when rows come and go.
        self._busy_placeholders: set[str] = set()
        # Placeholders whose tab finished a run nobody has looked at, on the
        # same terms (see SessionItem.unread for the flag's meaning).
        self._unread_placeholders: set[str] = set()
        # Placeholders whose row hasn't played its arrival yet: set as the
        # placeholder is added and spent by the rebuild that first builds its
        # row (see add_placeholder), so the slide happens once. A rebuild
        # landing mid-slide replaces the row with one that is simply there —
        # the same trade the archive ghost makes in reverse, and the window a
        # rebuild would have to hit is a quarter of a second wide.
        self._arriving_placeholders: set[str] = set()
        # Sessions whose row should play the same arrival when it next gets
        # built — the ones Undo is bringing back from the archive: set just
        # before the un-archive lands (see begin_arrival) and spent by the
        # rebuild that follows it, on the placeholder set's terms above.
        self._arriving_sessions: set[str] = set()
        self._active_session_id: str | None = None
        # "Why can't this session be sent a prompt right now?", for a row's PR
        # actions (see SessionRow._pr_host) — the empty string when it can.
        # Only the window can answer — the tab is its — so it replaces this the
        # moment it builds the sidebar; until then, nothing can be sent
        # anywhere.
        self.prompt_block: Callable[[str], str] = lambda _session_id: _(
            "This session has no tab open."
        )
        # "Does this session's terminal have uncommitted work in front of it?",
        # for the same rows' "Open pull request". Replaced by the window on the
        # same terms, and no for as long as it hasn't been.
        self.has_changes: Callable[[str], bool] = lambda _session_id: False
        # "Where is this session's terminal right now?", for a row's
        # "Open In…" — the live answer only an open tab can give. Replaced by
        # the window on the same terms; None means no tab, and the transcript
        # answers instead (see _session_cwd).
        self.live_cwd: Callable[[str], str | None] = lambda _session_id: None
        # "Is this session open in a tab, anywhere?" — what a row's PR mark
        # asks to know whether a plain click has somewhere to jump to. Replaced
        # by the window on the same terms as the callables above; until then no
        # session is open in anything, so the mark's click stays a menu.
        self.has_tab: Callable[[str], bool] = lambda _session_id: False
        # "Is this agent pty shown in a tab on this device?" — what decides
        # whether a fresh session the service runs with no id yet gets a
        # running "New session" row (§3.21). Replaced by the window.
        self.pty_shown: Callable[[int], bool] = lambda _pty: False
        # What a row's client access mark says, by row id (set by the window).
        self.lent_tooltip: Callable[[str], str] = lambda _row_id: ""
        # The running rows of the last rebuild: "pty:<id>" -> cwd.
        self._running_ptys: dict[str, str] = {}
        self._listed_drafts: dict[str, str] = {}  # the kept drafts the rows were built from, as they read
        self._draft_wait: int | None = None  # the pending source of sync_drafts
        # Whether a PR sweep is running (see refresh_pull_requests): one click
        # of the refresh button at a time, however long gh takes.
        self._pr_sweep = False
        # Scrolling the list is deferred to an idle callback (see
        # _schedule_scroll): the offset to restore and the row to reveal when
        # it runs, plus the id of the pending source.
        self._pending_offset: float | None = None
        self._pending_row: str | None = None
        self._scroll_source: int | None = None
        self._activated_row_id: str | None = None
        # The row mid-bell-flash and when its flash expires (monotonic µs).
        # Kept here rather than on the row, which any rebuild throws away —
        # and a bell often rides in with the very state change that triggers
        # one (see _rebuild_rows, which re-flashes the replacement row).
        self._flashing_row: tuple[str, int] | None = None
        self.show_folder_path = bool(store.state.get_setting("show_folder_path"))

        # The group menu's "New sessions use a worktree" checkbox. Gio renders
        # a checkbox only for a stateful boolean action, and those can't carry
        # a per-project target (string-param + state renders as radios) — but
        # only one group menu is ever open, so show_group_menu re-arms this
        # one action with the project it is about before each popup.
        self._worktree_menu_project = ""
        self._project_worktree_action = Gio.SimpleAction.new_stateful(
            "project-worktree", None, GLib.Variant.new_boolean(False)
        )
        weakly.connect(self._project_worktree_action, "change-state", self._on_project_worktree)
        # …and its "New sessions are sandboxed" twin, armed the same way.
        self._sandbox_menu_project = ""
        self._project_sandbox_action = Gio.SimpleAction.new_stateful(
            "project-sandbox", None, GLib.Variant.new_boolean(False)
        )
        weakly.connect(self._project_sandbox_action, "change-state", self._on_project_sandbox)
        actions = Gio.SimpleActionGroup()
        actions.add_action(self._project_worktree_action)
        actions.add_action(self._project_sandbox_action)
        self.insert_action_group("sidebar", actions)

        weakly.connect(store, "refreshed", self._on_store_refreshed)

        # -- header ---------------------------------------------------------
        header = Adw.HeaderBar()
        # The content header (right pane) carries the window controls; without
        # AdwOverlaySplitView coordinating the two bars, hide them here so they
        # aren't duplicated at the pane boundary.
        header.set_show_end_title_buttons(False)
        # "Something in this panel is working" — the header's answer for a list
        # scrolled away from whichever row is carrying the barber pole, or
        # folded shut over it. It says so in the pole's own paint: the same two
        # blues climbing at the same cadence (see .working-pole in app.py), so
        # the header and the row read as one signal in two places rather than
        # as two unrelated ones.
        #
        # It rides in the title widget, immediately left of the server
        # switcher (the service's name), and
        # keeps that slot whether or not anything is working — only the paint
        # comes and goes (see set_sessions_working). Hiding the widget instead
        # would re-centre the title every time a turn starts or stops, and
        # this header watches every session in the window.
        self._working_pole = Gtk.Box(valign=Gtk.Align.CENTER)
        self._working_pole.add_css_class("working-pole")
        # The pole sits beside what the header is showing rather than inside
        # it, so opening search (which swaps title for entry, see
        # _set_search_active) doesn't take the window's one "something is
        # working" light away with it. No spacing on the box: the flat
        # switcher button brings its own horizontal padding, which is the gap the pole wants,
        # and the entry has a frame of its own to sit off.
        # Neither expanding nor horizontally homogeneous, so the title box
        # sits at the width of whichever child is showing and the header
        # centres it as a unit — which is what keeps the pole against the
        # title rather than stranded out by the search button, an entry's
        # natural width away from it. Search turns the expansion on (see
        # _set_search_active), because an entry that doesn't fill the bar
        # looks like a mistake.
        self._title_stack = Gtk.Stack(hhomogeneous=False)
        # The title is the quick switcher between Collins services: it names
        # the one this window shows (*This computer*, or a remote
        # connection's name) and drops down every known connection, then
        # *Connect to…* for the rest (adding, editing). The menu is rebuilt
        # each time it opens, so a connection the dialog added shows at once.
        self._server_action = Gio.SimpleAction.new_stateful(
            "server", GLib.VariantType("s"), GLib.Variant.new_string(connections.LOCAL_ID)
        )
        weakly.connect(self._server_action, "change-state", self._on_server_chosen)
        actions.add_action(self._server_action)
        self._server_menu = Gio.Menu()
        self._server_label = Gtk.Label(
            label=_("This computer"), ellipsize=_ELLIPSIZE_END, max_width_chars=24
        )
        self._server_label.add_css_class("heading")
        server_content = Gtk.Box(spacing=4)
        server_content.append(self._server_label)
        server_content.append(Gtk.Image(icon_name="pan-down-symbolic"))
        self._server_btn = Gtk.MenuButton(child=server_content, menu_model=self._server_menu)
        self._server_btn.add_css_class("flat")
        self._server_btn.set_tooltip_text(_("Switch Collins service"))
        self._server_btn.set_create_popup_func(weakly.callback(self._fill_server_menu))
        self._title_stack.add_named(self._server_btn, "title")
        # A window's sidebar learns its app only once it is in the window.
        weakly.connect(self, "map", self.sync_server_title, drop=True)
        # Centred, not filled: a title widget that fills gets the whole bar
        # between the buttons, and the pole would ride its far-left edge while
        # the switcher centred its words half a header away. Centring the
        # box is what puts the pole against the title. Search fills again (see
        # _set_search_active).
        self._title_box = Gtk.Box(halign=Gtk.Align.CENTER)
        self._title_box.append(self._working_pole)
        self._title_box.append(self._title_stack)
        header.set_title_widget(self._title_box)

        # Search is folded away behind a button: it costs the list a whole row
        # when it sits there permanently, and it is reached a handful of times
        # a session. Opening it hands the entry everything between the header's
        # buttons (see _set_search_active).
        self.search_entry = Gtk.SearchEntry(placeholder_text=_("Search sessions…"), hexpand=True)
        weakly.connect(self.search_entry, "search-changed", self._invalidate, drop=True)
        weakly.connect_fn(
            self.search_entry, "stop-search", self, lambda self, _e: self.search_btn.set_active(False)
        )
        self._title_stack.add_named(self.search_entry, "search")

        menu = Gio.Menu()
        menu.append(_("Select multiple sessions"), "win.select-sessions")
        menu.append(_("Open session file…"), "win.open-session-file")
        menu.append(_("Show archived sessions"), "win.show-archived")
        menu.append(_("Delete archived sessions…"), "win.trash-archived")
        menu.append(_("MCP servers"), "win.mcp-servers")
        # Which Collins service this window shows: this machine's, or one
        # reached over ssh (split-service spec §3.24).
        menu.append(_("Connect to…"), "win.connect-to")
        # *Restart service* (§3.21): the window's action existed since
        # PR-1.12c, with no menu item appending it until PR-3.1 (ruled under
        # §5: the spec, the guide and the skills all place it here). Only on
        # a service that serves it (`_sync_restart_item`, below).
        menu.append(_("Keyboard Bindings"), "win.keyboard-bindings")
        menu.append(_("Preferences"), "win.preferences")
        # Only when nothing has put Collins in the app grid yet: a pip or pipx
        # install runs no post-install script, so it is the one way in that
        # arrives without a launcher (`collins --install-desktop` is the same
        # thing from a terminal). Decided once, at launch — the answer only
        # changes when someone installs one, and the window that does drops
        # the item from every menu itself (see drop_install_desktop_item).
        self._menu = menu
        self._sync_restart_item()
        if desktopentry.can_offer_install():
            menu.append(_("Install desktop icon"), "win.install-desktop")
        # Same shape, for the package channel: on a distro Collins has a
        # repository for, and only while this machine isn't on it. Not
        # decided at launch, though — re-asked every time the menu opens
        # (see _refresh_package_repo_item). pkgrepos names the channel: the
        # Ubuntu PPA or the Fedora COPR.
        self._refresh_package_repo_item()
        menu.append(_("About Collins"), "win.about")
        # Last, and app-scoped: it closes every window, not this one. The
        # status icon's menu offers the same item, and this is where someone
        # looks for it when a window is on screen.
        menu.append(_("Quit"), "app.quit")
        # Menu and search hold the left end; the title carries two buttons on
        # its left and three on its right.
        self._menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu)
        weakly.connect(self._menu_btn, "notify::active", self._on_menu_toggled)
        header.pack_start(self._menu_btn)

        self.search_btn = Gtk.ToggleButton(icon_name="system-search-symbolic")
        self.search_btn.set_tooltip_text(_("Search sessions"))
        weakly.connect_fn(
            self.search_btn, "toggled", self, lambda self, btn: self._set_search_active(btn.get_active())
        )
        header.pack_start(self.search_btn)

        # Packed at the end first, so the additive action sits furthest right,
        # past the refresh button. Two ways in: a folder already on disk, or
        # a repository cloned first (clonedialog.py).
        self._add_menu = Gio.Menu()
        self._add_project_btn = Gtk.MenuButton(
            icon_name="folder-new-symbolic", menu_model=self._add_menu
        )
        self._add_project_btn.set_tooltip_text(_("Add project"))
        self._sync_add_menu()
        header.pack_end(self._add_project_btn)

        self._refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic")
        self._refresh_btn.set_tooltip_text(_("Refresh session list and pull requests"))
        self._refresh_btn.set_action_name("win.refresh")
        header.pack_end(self._refresh_btn)

        # One button for both directions: it folds every group away, and once
        # nothing is left expanded it opens them all again.
        self._collapse_btn = Gtk.Button()
        weakly.connect_fn(
            self._collapse_btn,
            "clicked",
            self,
            lambda self, _b: self._set_all_collapsed(not self._all_collapsed()),
        )
        header.pack_end(self._collapse_btn)
        self._update_collapse_button()
        self._view.add_top_bar(header)

        # -- list ------------------------------------------------------------
        self.list = Gtk.ListBox()
        self.list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.list.add_css_class("navigation-sidebar")
        weakly.connect(self.list, "row-activated", self._on_row_activated)
        self.list.set_filter_func(self._filter_row)

        # Accept project headers dragged to a new position in the list.
        self._indicator_row: Gtk.ListBoxRow | None = None
        drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        weakly.connect(drop, "motion", self._on_drop_motion, dead=Gdk.DragAction(0))
        weakly.connect(drop, "leave", self._set_drop_indicator, None, True, drop=True)
        weakly.connect(drop, "drop", self._on_drop)
        self.list.add_controller(drop)

        scrolled = Gtk.ScrolledWindow(child=self.list)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        # Only this list's scrollbar sits flush against the panel border (see
        # .sidebar-scroll in app.py); every other scroller keeps stock spacing.
        scrolled.add_css_class("sidebar-scroll")
        self._scrolled = scrolled

        # No "no sessions yet" status page: the permanent Chats header means
        # the list is never empty.
        self._view.set_content(scrolled)

        self._view.add_bottom_bar(self._build_action_bar())

        # -- status footer ----------------------------------------------------
        self.footer = Gtk.Label()
        self.footer.add_css_class("dim-label")
        self.footer.add_css_class("caption")
        self.footer.set_margin_top(4)
        self.footer.set_margin_bottom(6)
        self.footer.set_ellipsize(_ELLIPSIZE_END)
        self._view.add_bottom_bar(self.footer)

        # Populate from whatever the shared store already holds: the
        # subscribe snapshot lands before any window exists. Built from the
        # first `rows` even when it names no session, or a store with none
        # would leave the list blank, without even the Chats header.
        if store.applied:
            self._on_store_refreshed(store, True)

    # -- store sync ------------------------------------------------------------

    def _on_store_refreshed(self, store: RemoteStore, order_changed: bool) -> None:
        # The sessions the client holds (every row among them): reading
        # `store.sessions` would page the archived ones in on every refresh.
        self._selected &= set(store.known_sessions)
        if order_changed:
            self._rebuild_rows()
        self._update_selection_label()
        self._invalidate()
        self.update_footer()

    def update_footer(self) -> None:
        # Every session, archived ones too: the counts the service sends
        # with each refresh (store.summary), so drawing the footer never
        # pages the archive in.
        summary = self.store.summary()
        # Kept projects have no sessions to count them, but they are projects.
        # All chat sessions together count as one pseudo-project.
        projects = set(summary["projects"]) | {
            label for _key, label, _cwd in self.store.empty_groups
        }
        if summary["chats"]:
            projects.add("Chats")
        open_tabs = sum(
            1
            for sid in self.store.row_ids()
            if (item := self.store.get_item(sid)) and item.status in _IN_TAB_STATUSES
        )
        parts = [
            _("{n} sessions").format(n=summary["total"]),
            _("{n} projects").format(n=len(projects)),
            format_size(summary["size"]),
        ]
        if open_tabs:
            parts.append(_("{n} open").format(n=open_tabs))
        self.footer.set_label(" · ".join(parts))

    def refresh_folder_path(self) -> None:
        """Re-read the 'show folder path' setting and update existing rows."""
        self.show_folder_path = bool(self.store.state.get_setting("show_folder_path"))
        for row in self._rows.values():
            row.update_folder_path(self.show_folder_path)

    def refresh_usage_panel(self) -> None:
        """Re-read the 'show usage panel' setting. Hiding unmaps the panel,
        which stops its poll timer on the next tick."""
        self._sync_usage_panel()

    def _sync_usage_panel(self) -> None:
        """No panel at all on a service with no `usage` (D5)."""
        self.usage_panel.set_visible(
            bool(self.store.state.get_setting("show_usage_panel")) and apilink.has(protocol.CAP_USAGE)
        )

    def apply_families(self) -> None:
        """A hello listed the service's families: the panel and the menu items
        built from the last one's follow (`MainWindow.apply_families`), and so
        do the rows when the families moved: the Chats header
        is read as the rows are built, and a refresh rebuilds
        them only when the order changed, which a restart under the same rows
        does not. Every other menu here is built as it opens, and asks then."""
        self._sync_usage_panel()
        self._sync_add_menu()
        self._sync_restart_item()
        self._refresh_package_repo_item()
        families = getattr(apilink.current(), "families", None)
        if families != self._families_built:
            self._families_built = families
            self._rebuild_rows()

    def _sync_add_menu(self) -> None:
        """The ways to add a project, as the last hello lists the service
        (D5): *Clone repository…* is a job (the list and the clone)."""
        menu = self._add_menu
        menu.remove_all()
        menu.append(_("Open folder…"), "win.add-project")
        if apilink.has(protocol.CAP_JOBS):
            menu.append(_("Clone repository…"), "win.clone-project")

    def _sync_restart_item(self) -> None:
        """*Restart service* is `service.restart`, which only a service that
        lists `internal` serves (D5). It sits right before Keyboard Bindings."""
        present = self._menu_index("win.restart-service")
        wanted = apilink.has(protocol.CAP_INTERNAL)
        if present is not None and not wanted:
            self._menu.remove(present)
        elif present is None and wanted:
            before = self._menu_index("win.keyboard-bindings")
            item = Gio.MenuItem.new(_("Restart service"), "win.restart-service")
            if before is None:
                self._menu.append_item(item)
            else:
                self._menu.insert_item(before, item)

    def refresh_project_icon_size(self) -> None:
        """Re-read the 'project icon size' setting and resize existing
        header icons in place; session rows re-indent to stay aligned just
        past the new icon width."""
        size = self._project_icon_size()
        for header in self._header_rows.values():
            header.set_icon_size(size)
        indent = _session_child_indent(size)
        for child in (
            *self._rows.values(),
            *self._placeholder_rows.values(),
            *self._new_thread_rows.values(),
        ):
            child.set_margin_start(indent)

    def _project_icon_size(self) -> int:
        return int(self.store.state.get_setting("project_icon_size") or 16)

    def _rebuild_rows(self) -> None:
        self._remember_scroll()
        # Groups whose slots held session or placeholder rows in the build
        # being torn down: a "New Thread" offer built into one of them now is
        # taking over a slot the group's last row just vacated (the archive of
        # a project's last visible session), so it slides in where an ordinary
        # rebuild would snap it into place.
        vacated_groups = {row.item.group_key for row in self._rows.values()}
        vacated_groups.update(row.group_key for row in self._placeholder_rows.values())
        self.list.remove_all()
        self._indicator_row = None  # it was one of them; the next motion marks its successor
        self._rows = {}
        self._header_rows = {}
        self._new_thread_rows = {}
        self._placeholder_rows = {}
        self._row_order = []

        # Directory per project group (from its most recent session with a
        # cwd), so headers can offer a "new session here" button. Favorites
        # mixes projects, so it never gets one. A worktree session answers
        # with its repository, not the worktree (matches store.project_cwd).
        items_by_group: dict[tuple, list[SessionItem]] = {}
        group_cwds: dict[tuple, str] = {}
        for i in range(self.store.model.get_n_items()):
            item = self.store.model.get_item(i)
            key = item.group_key
            items_by_group.setdefault(key, []).append(item)
            if key != FAV_GROUP and key not in group_cwds and item.session.cwd:
                group_cwds[key] = (
                    worktree_project_root(item.session.cwd) or item.session.cwd
                )

        # Transient "New Thread" rows for tabs whose session isn't resolved
        # yet, grouped under the project of their working directory. A project
        # with no sessions on disk still needs a header to hang them from.
        # Kept new-chat drafts (read straight off the state, so every window's
        # sidebar lists the same ones) take the same rows: a draft with a tab
        # open on it is a live placeholder too, and is listed once.
        drafts = self.store.state.get_new_chat_drafts()
        self._listed_drafts = _draft_labels(drafts)
        placeholder_cwds = {pid: record["cwd"] for pid, record in drafts.items()}
        # Fresh sessions the Collins service runs with no tab on this device
        # and no id yet: a running "New session" row each, under the project
        # of the directory they run in (§3.21).
        self._running_ptys = self._unshown_ptys()
        placeholder_cwds.update(self._running_ptys)
        placeholder_cwds.update(self._placeholders)
        placeholders_by_group: dict[tuple, list[str]] = {}
        for pid, cwd in placeholder_cwds.items():
            placeholders_by_group.setdefault(self._placeholder_group_key(cwd), []).append(pid)
        live_groups = {self._placeholder_group_key(cwd) for cwd in self._placeholders.values()}

        # Every header in display order: favorites pinned first, then all
        # projects — with or without visible session rows (empty ones keep
        # their "new session" button reachable) — in the user's order. A
        # project that exists only as a placeholder is merged into that order
        # exactly as the store will merge it once its first session is
        # discovered, so its header doesn't move when that happens.
        headers: list[tuple[tuple, str, str | None]] = []
        if FAV_GROUP in items_by_group:
            headers.append((FAV_GROUP, _("Favorites"), None))
        # The virtual Chats project is always there — it's where "start a
        # session without picking a folder" lives, sessions or not. Only on
        # a service that can make a chat's folder (a job, D5); one that can't
        # still lists the chats it has.
        if apilink.has(protocol.CAP_JOBS) or CHATS_GROUP in items_by_group:
            headers.append((CHATS_GROUP, _("Chats"), None))
        empty_by_key = {key: (label, cwd) for key, label, cwd in self.store.empty_groups}
        known_names = set(self.store.resolved_project_order)
        display_order = merge_project_order(
            self.store.state.get_project_order(),
            self.store.resolved_project_order
            + [
                key[1]
                for key in placeholders_by_group
                if key[0] == "proj" and key[1] not in known_names
            ],
        )
        for name in display_order:
            key = ("proj", name)
            if key in items_by_group:
                headers.append((key, name, group_cwds.get(key)))
            elif key in empty_by_key:
                headers.append((key, *empty_by_key[key]))
            elif key in placeholders_by_group:
                ph_cwd = placeholder_cwds[placeholders_by_group[key][0]]
                headers.append((key, name, worktree_project_root(ph_cwd) or ph_cwd))

        # Expansion is persisted per group; unknown groups start collapsed.
        self._collapsed = {
            key
            for key, _label, _cwd in headers
            if not self.store.state.is_group_expanded(_group_state_key(key))
        }
        # Keep just-opened tabs visible: their groups ignore a collapsed state.
        # (A kept draft with no tab open is an ordinary row: it folds away
        # with its group like the sessions do.)
        self._collapsed -= live_groups

        icon_size = self._project_icon_size()
        child_indent = _session_child_indent(icon_size)
        for key, label, cwd in headers:
            header = GroupHeaderRow(
                key,
                label,
                self.store.group_counts.get(key, 0) + len(placeholders_by_group.get(key, ())),
                key in self._collapsed,
                cwd=cwd,
                sidebar=self,
                icon_size=icon_size,
            )
            self._header_rows[key] = header
            self.list.append(header)
            # A group with nothing under it gets the row that starts its first
            # session — but only where there is a session to start: Favorites
            # is a view onto other projects, and a virtual project whose folder
            # is unknown has nowhere to start one (both are exactly the groups
            # the header's + button skips).
            if (
                not items_by_group.get(key)
                and not placeholders_by_group.get(key)
                and (key == CHATS_GROUP or cwd)
            ):
                new_thread = NewThreadRow(key, cwd, arriving=key in vacated_groups)
                new_thread.set_margin_start(child_indent)
                self._new_thread_rows[key] = new_thread
                self.list.append(new_thread)
            for pid in placeholders_by_group.get(key, ()):
                arriving = pid in self._arriving_placeholders
                self._arriving_placeholders.discard(pid)
                record = drafts.get(pid)
                prow = PlaceholderRow(
                    pid,
                    key,
                    self,
                    icon_name=self._placeholder_icon(pid, record),
                    arriving=arriving,
                    label=(
                        newchat.draft_label(record["text"], _("Draft"))
                        if record is not None
                        else _("New session")
                        if pid in self._running_ptys and pid not in self._placeholders
                        else None
                    ),
                    live=pid in self._placeholders,
                    draft=record is not None,
                    written=record is not None and bool(record["text"].strip()),
                    running=pid in self._running_ptys and pid not in self._placeholders,
                )
                prow.set_margin_start(child_indent)
                if pid == self._active_session_id:
                    prow.add_css_class("active-tab")
                if pid in self._busy_placeholders:
                    prow.add_css_class(_BUSY_CSS)
                if pid in self._unread_placeholders:
                    prow.add_css_class(_UNREAD_CSS)
                self._placeholder_rows[pid] = prow
                self._row_order.append(pid)
                self.list.append(prow)
            for item in items_by_group.get(key, []):
                arriving = item.session_id in self._arriving_sessions
                self._arriving_sessions.discard(item.session_id)
                row = SessionRow(item, self, arriving=arriving)
                row.set_margin_start(child_indent)
                if item.session_id == self._active_session_id:
                    row.add_css_class("active-tab")
                self._rows[item.session_id] = row
                self._row_order.append(item.session_id)
                self.list.append(row)
        self._apply_selection_to_rows()
        self._drop_stale_menu()
        # Rows mid-archive stay ghosted across a rebuild — rebuilds happen for
        # unrelated reasons in the seconds an archive takes, and each one
        # replaces the ghost with a fresh, fully visible widget. Ids whose
        # archive has since landed drop out here: with "show archived" off the
        # row is gone from the list, and with it on the row should return as an
        # ordinary archived row rather than stay a ghost.
        self._archiving = {
            sid
            for sid in self._archiving
            if sid in self._rows and not self.store.state.is_archived(sid)
        }
        for sid in self._archiving:
            self._rows[sid].begin_archiving(settled=True)
        for sid in self._archive_held - self._archiving:
            if sid in self._rows:
                self._rows[sid].set_archive_held(True)
        self._update_collapse_button()
        # A rebuild inside the flash window replaced the flashing row with a
        # fresh widget that never got the CSS class — and bells often ride in
        # with the very state change (new session, archive, reorder) that
        # forces a rebuild. Give the replacement the flash still owed to it.
        if self._flashing_row is not None:
            row_id, deadline = self._flashing_row
            self._flashing_row = None
            if GLib.get_monotonic_time() < deadline:
                self.flash_row(row_id)
        self.emit("rows-reordered")

    def row_order(self) -> list[str]:
        """Every session and placeholder row's id, top to bottom.

        Rows a collapsed group or the search filter is hiding are in here too:
        this is what the list holds, not what is on screen. The tab bar orders
        itself by this, and a tab has no business moving because a group was
        folded away or a search narrowed the list.
        """
        return list(self._row_order)

    def _apply_selection_to_rows(self) -> None:
        for row in self._rows.values():
            row.check.set_visible(self._selection_mode)
            row.check.set_active(row.item.session_id in self._selected)

    # -- pull request sweep ----------------------------------------------------

    def refresh_pull_requests(self) -> None:
        """Re-read every listed session's pull requests, off the main thread.

        The other half of the header's refresh button (see window's "refresh"
        action): rescanning the sessions says which rows exist, this says what
        each of their marks should be showing. Every session the sidebar isn't
        keeping out of sight is asked about — archived ones, and sessions in an
        archived project, are not: a panel-wide sweep is `gh` calls, and rows
        nobody is looking at shouldn't cost any.

        A session with no PRs is still worth including: what the sweep does
        with its directory is look for one (see prstatus.sweep), which is the
        only way a PR opened by hand ever reaches a row whose transcript will
        never mention it.

        Only the live half of each session's directory is read here — asking
        its tab, which only the main loop may do. The fallback for a session
        with no tab is a transcript tail per session, and a panel's worth of
        those is not something to read between two frames, so it waits for the
        thread (see _sweep_prs).
        """
        if self._pr_sweep or not apilink.has(protocol.CAP_PRS):
            return
        targets = [
            (
                session_id,
                from_records(self.store.pr_store.records(session_id)),
                session,
                self.live_cwd(session_id),
            )
            for session_id, session in self.store.known_sessions.items()
            if not self.store.is_out_of_sight(session)
        ]
        if not targets:
            return
        self._pr_sweep = True
        self._set_refresh_busy(True)
        threading.Thread(
            target=self._sweep_prs, args=(targets,), name="pr-sweep", daemon=True
        ).start()

    def _sweep_prs(
        self, targets: list[tuple[str, list[PullRequest], Session, str | None]]
    ) -> None:
        """Run the sweep. Off the main loop — it is a `gh` call per directory
        (a session whose tab isn't open is swept in the directory the
        service says a resume starts in, `Session.resume_at`)."""
        try:
            swept = remoteprs.sweep(
                (session_id, prs, live or session.resume_at)
                for session_id, prs, session, live in targets
            )
        except Exception:
            log.debug("sidebar: PR sweep failed", exc_info=True)
            swept = {}
        asked = {session_id: prs for session_id, prs, _session, _live in targets}
        # Not the idle default: this lets the next sweep start, and a busy
        # frame clock starves a default idle for as long as it is busy.
        GLib.idle_add(self._prs_swept, asked, swept, priority=GLib.PRIORITY_DEFAULT)

    def _prs_swept(
        self, asked: dict[str, list[PullRequest]], swept: dict[str, list[PullRequest]]
    ) -> bool:
        """Land a sweep: one write per session, through the hub. Laid over the
        list as it is now, not written in its place: a PR that joined a
        session while `gh` ran would be dropped, and announced as new again
        when the session's next read brought it back.

        The hub's session-changed reaches everything a changed list is shown
        by — the session's row, its open tab, whoever else has subscribed —
        and the statuses the sweep fetched already went out one by one as it
        fetched them (every refresh that changes an answer fires the hub's
        status-changed), so a session whose *list* didn't move still had its
        mark and chips redrawn along the way. What used to be three hand-run
        deliveries from here is now none.
        """
        self._pr_sweep = False
        self._set_refresh_busy(False)
        for session_id, prs in swept.items():
            self.store.pr_store.refresh(session_id, asked.get(session_id, []), prs)
        return GLib.SOURCE_REMOVE

    def _set_refresh_busy(self, busy: bool) -> None:
        """Turn the header's refresh button into a spinner while it works.

        Rescanning sessions is over in a blink, so the button never used to say
        anything; a sweep is `gh` calls over a whole panel and takes seconds,
        which needs saying — and needs the second click that would run it all
        again to be impossible while it does.
        """
        if busy:
            self._refresh_btn.set_child(Gtk.Spinner(spinning=True))
            self._refresh_btn.set_tooltip_text(_("Refreshing pull requests…"))
        else:
            self._refresh_btn.set_icon_name("view-refresh-symbolic")
            self._refresh_btn.set_tooltip_text(_("Refresh session list and pull requests"))
        self._refresh_btn.set_sensitive(not busy)

    def _on_menu_toggled(self, button: Gtk.MenuButton, _pspec) -> None:
        if button.get_active():
            self._refresh_package_repo_item()

    def _refresh_package_repo_item(self) -> None:
        """Put "Add the Ubuntu PPA…" in the menu exactly while it applies.

        Asked again on every open of the menu rather than once at launch,
        unlike the desktop-icon item above it: the window that runs the
        commands can't see them finish (they run in a shell, behind a sudo
        prompt the user may cancel), so it can't be the one to drop the item.
        Reading two small apt directories per menu open is the whole cost,
        and it buys the right answer either way — the item is gone the next
        time the menu opens after apt succeeds, and still there after a
        cancelled prompt, a mistyped password, or a repository added outside
        Collins. The item sits just before "About Collins", in the slot the
        desktop-icon item also precedes.
        """
        # The commands run in a panel shell, so a service with none offers no
        # item (D5).
        channel = pkgrepos.offer() if apilink.has(protocol.CAP_SHELLS) else None
        present = self._menu_index("win.add-package-repo")
        if channel is None:
            if present is not None:
                self._menu.remove(present)
            return
        if present is not None:
            return
        about = self._menu_index("win.about")
        item = Gio.MenuItem.new(package_repo_label(channel), "win.add-package-repo")
        if about is None:
            self._menu.append_item(item)
        else:
            self._menu.insert_item(about, item)

    def _menu_index(self, action_name: str) -> int | None:
        for i in range(self._menu.get_n_items()):
            action = self._menu.get_item_attribute_value(i, Gio.MENU_ATTRIBUTE_ACTION, None)
            if action is not None and action.get_string() == action_name:
                return i
        return None

    def offer_debug_items(self) -> None:
        """Put the debug build's items in the menu, right after Preferences.

        The window calls this on a debug instance only (window._debug_build):
        the sidebar can't see which instance it is in, and the items are for
        whoever is developing Collins — so each says so in its label and,
        like buildinfo's About paragraph, is deliberately not translated.
        "Show NUX (debug)" reopens the first-launch welcome (welcome.show),
        which a release build shows once per install and never again.
        """
        prefs = self._menu_index("win.preferences")
        item = Gio.MenuItem.new("Show NUX (debug)", "win.show-welcome")
        if prefs is None:
            self._menu.append_item(item)
        else:
            self._menu.insert_item(prefs + 1, item)

    def drop_install_desktop_item(self) -> None:
        """Take "Install desktop icon" back out of the menu.

        Called on every window once one of them has installed a launcher, so
        the offer disappears everywhere rather than only where it was taken.
        """
        self.drop_menu_item("win.install-desktop")

    def drop_menu_item(self, action_name: str) -> None:
        """Take the item bound to *action_name* out of the hamburger menu.

        Matched by action rather than position: the optional items (the
        desktop icon, the package repository) have no constant index, and a
        menu that never carried one must not lose the item that happens to
        sit where it would have been.
        """
        if (index := self._menu_index(action_name)) is not None:
            self._menu.remove(index)

    def set_sessions_working(self, working: bool) -> None:
        """Run the header's barber pole while any session is
        working, and blank it again when none is.

        Which sessions count is the window's call, not this panel's (see
        MainWindow._sync_working_pole). The pole keeps its slot beside the title
        either way; what goes is the paint and the animation with it, so
        nothing is left moving behind a header with nothing to say. The
        tooltip goes too — an unpainted slot has nothing to explain.
        """
        if working:
            self._working_pole.add_css_class("working")
        else:
            self._working_pole.remove_css_class("working")
        self._working_pole.set_tooltip_text(_("A session is working") if working else None)

    def set_active_session(self, session_id: str | None) -> None:
        """Highlight the row of the session (or new-session placeholder)
        shown in the currently selected tab, and scroll it into view."""
        # A row activated here put the tab on screen itself, so it is already
        # visible; anything else — the tab bar, a shortcut, a closing tab
        # handing the selection on — may well have made a row active that sits
        # far outside the scrolled view.
        clicked_here = self._activated_row_id == session_id
        self._activated_row_id = None
        if session_id == self._active_session_id:
            return
        previous = self._row_for(self._active_session_id)
        if previous is not None:
            previous.remove_css_class("active-tab")
        self._active_session_id = session_id
        row = self._row_for(session_id)
        if row is not None:
            row.add_css_class("active-tab")
        if session_id is not None and not clicked_here:
            self._scroll_row_into_view(session_id)

    def begin_archiving(self, session_id: str) -> None:
        """Slide a session's row out just ahead of its archive landing.

        Called by the window once the session has stopped (see _land_archive
        there). The id is remembered so a rebuild while the slide plays
        re-ghosts the replacement row instead of popping it back.
        """
        row = self._rows.get(session_id)
        if row is None:
            return
        self._archiving.add(session_id)
        row.begin_archiving()

    def hold_for_archive(self, session_id: str) -> None:
        """Grey a session's row out while the session shuts down for its
        archive; it leaves the list with begin_archiving, once that is done.
        Remembered, so a rebuild meanwhile greys the replacement row too."""
        self._archive_held.add(session_id)
        row = self._rows.get(session_id)
        if row is not None:
            row.set_archive_held(True)

    def release_archive_hold(self, session_id: str) -> None:
        """The archive lands now. A row still in place ("show archived") is
        an ordinary one again; one that has slid out stays a ghost until the
        rebuild takes it."""
        self._archive_held.discard(session_id)
        row = self._rows.get(session_id)
        if row is not None and session_id not in self._archiving:
            row.set_archive_held(False)

    def clear_archiving(self, session_id: str) -> None:
        """The archive was cancelled (its tab-close dialog declined): whatever
        stage of ghosting the row reached, bring it back."""
        self._archiving.discard(session_id)
        self._archive_held.discard(session_id)
        row = self._rows.get(session_id)
        if row is not None:
            row.restore_archiving()

    def begin_arrival(self, session_id: str) -> None:
        """Have a session's row slide in from above when it is next built.

        Called by the window just before Undo lands an un-archive (see
        _undo_archive there): the restore reorders the store, and the rebuild
        that follows plays the returning row in instead of popping it into
        place."""
        self._arriving_sessions.add(session_id)

    def flash_row(self, row_id: str) -> None:
        """Visual bell relay: flash the row standing for a ringing session (or
        placeholder). Nothing to do when the search filter or an archive has
        taken the row out of the list."""
        row = self._row_for(row_id)
        if row is not None:
            flash(row)
            self._flashing_row = (row_id, GLib.get_monotonic_time() + FLASH_MS * 1000)

    def _row_for(self, row_id: str | None) -> Gtk.ListBoxRow | None:
        return self._rows.get(row_id) or self._placeholder_rows.get(row_id)

    # -- scrolling -------------------------------------------------------------

    def _scroll_row_into_view(self, row_id: str) -> None:
        """Ask for a row to be shown, whether or not it exists yet: a row that
        becomes active while the store is mid-refresh is only built by the
        rebuild that follows."""
        self._pending_row = row_id
        self._schedule_scroll()

    def _remember_scroll(self) -> None:
        """Note where the list stands, to be restored once it is rebuilt.

        A rebuild drops every row and re-adds it, and an empty list has
        nothing to scroll, so the offset would otherwise collapse to the top
        on every refresh that reorders the store — yanking the list away from
        whatever the user was looking at. Restoring the raw offset can still
        leave the active row half off the edge when the rebuild removes a row
        above it (exactly what archiving does), so an active row that is on
        screen now is asked for again afterwards; the ask costs nothing when
        it stayed put.
        """
        adjustment = self._scrolled.get_vadjustment()
        self._pending_offset = adjustment.get_value()
        if self._pending_row is None and self._row_on_screen(self._active_session_id):
            self._pending_row = self._active_session_id
        self._schedule_scroll()

    def _schedule_scroll(self) -> None:
        """Run _apply_scroll once the pending work settles.

        Below the frame clock's redraw priority, so rows appended in this turn
        of the loop have been laid out by the time their position is read.
        """
        if self._scroll_source is None:
            self._scroll_source = GLib.idle_add(self._apply_scroll, priority=GLib.PRIORITY_LOW)

    def _row_bounds(self, row_id: str | None) -> tuple[float, float] | None:
        """(top, height) of a row within the list, or None when it has no
        place on screen — unknown id, or filtered out by a collapsed group or
        the search entry."""
        row = self._row_for(row_id)
        if row is None or not row.get_child_visible():
            return None
        ok, bounds = row.compute_bounds(self.list)
        return (bounds.origin.y, bounds.size.height) if ok else None

    def _row_on_screen(self, row_id: str | None) -> bool:
        bounds = self._row_bounds(row_id)
        if bounds is None:
            return False
        adjustment = self._scrolled.get_vadjustment()
        top, height = bounds
        return (
            top + height > adjustment.get_value()
            and top < adjustment.get_value() + adjustment.get_page_size()
        )

    def _apply_scroll(self) -> bool:
        self._scroll_source = None
        adjustment = self._scrolled.get_vadjustment()
        if self._pending_offset is not None:
            # Where the list was before the rebuild; clamped for us if it has
            # since grown shorter than that.
            adjustment.set_value(self._pending_offset)
            self._pending_offset = None
        bounds = self._row_bounds(self._pending_row)
        self._pending_row = None
        if bounds is not None:
            top, height = bounds
            adjustment.set_value(
                offset_into_view(
                    top, height, adjustment.get_value(), adjustment.get_page_size()
                )
            )
        return GLib.SOURCE_REMOVE

    # -- new-session placeholders ---------------------------------------------

    def _placeholder_icon(self, placeholder_id: str, record: dict | None) -> str:
        """The mark a placeholder row leads with: the agent its live tab
        runs (recorded by add_placeholder), else the one its kept draft
        was opened for, else -- a live tab the window hasn't described,
        which shouldn't happen -- the agent a plain new session starts.
        Each answer is only computed when the one before it is missing:
        the last one asks what the service said of its CLI (see
        remotecli.default_provider)."""
        icon_name = self._placeholder_icons.get(placeholder_id)
        if icon_name:
            return icon_name
        if record is not None:
            return get_provider(record["provider"]).icon_name
        return default_provider().icon_name

    @staticmethod
    def _placeholder_group_key(cwd: str) -> tuple:
        """Group a placeholder the way the store's _group_key groups sessions."""
        if is_chat_cwd(cwd):
            return CHATS_GROUP
        return ("proj", project_name_for_cwd(cwd))

    def add_placeholder(self, placeholder_id: str, cwd: str, icon_name: str) -> None:
        """Show a transient "New Thread" row for a tab with no session yet,
        led by *icon_name*, the mark of the agent the tab runs.

        The row slides down out from behind its project header rather than
        appearing under it (see PlaceholderRow.slide_in) — the sidebar answers
        the click, and the new thread is where the eye already is.

        Except where the group's "New Thread" offer row (see NewThreadRow) is
        what it replaces: that row is already in the slot saying the same
        words, so there is nothing to announce, and the offer row leaving as
        the placeholder grew from nothing would jump every row below it up and
        back down again.
        """
        self._placeholders[placeholder_id] = cwd
        self._placeholder_icons[placeholder_id] = icon_name
        key = self._placeholder_group_key(cwd)
        if not self.store.state.is_group_expanded(_group_state_key(key)):
            # Starting a thread in a collapsed group expands it for real —
            # persistently, or the group would snap shut the moment the
            # session is discovered and the placeholder's temporary expansion
            # (see _rebuild_rows) stops applying. This also covers a project
            # the sidebar has never shown, which starts life collapsed like
            # any unknown group.
            self.store.state.set_group_expanded(_group_state_key(key), True)
        if key not in self._new_thread_rows:
            self._arriving_placeholders.add(placeholder_id)
        self._rebuild_rows()
        self._invalidate()

    def set_placeholder_busy(self, placeholder_id: str, busy: bool) -> None:
        """Pole a "New Thread" row while its tab is working.

        A placeholder stands for a session the store hasn't discovered yet, so
        it has no SessionItem to carry the flag the way every other row does —
        and printing its first turn is precisely when a new thread is working.
        """
        if busy:
            self._busy_placeholders.add(placeholder_id)
        else:
            self._busy_placeholders.discard(placeholder_id)
        row = self._placeholder_rows.get(placeholder_id)
        if row is None:
            return
        if busy:
            row.add_css_class(_BUSY_CSS)
        else:
            row.remove_css_class(_BUSY_CSS)

    def set_placeholder_unread(self, placeholder_id: str, unread: bool) -> None:
        """Flag (or clear) a "New Thread" row's finished-and-unseen state, the
        way set_placeholder_busy carries the busy flag: the row has no
        SessionItem yet, so the sidebar holds it across rebuilds."""
        if unread:
            self._unread_placeholders.add(placeholder_id)
        else:
            self._unread_placeholders.discard(placeholder_id)
        row = self._placeholder_rows.get(placeholder_id)
        if row is None:
            return
        if unread:
            row.add_css_class(_UNREAD_CSS)
        else:
            row.remove_css_class(_UNREAD_CSS)

    def has_placeholder(self, placeholder_id: str) -> bool:
        return placeholder_id in self._placeholders

    def placeholder_unread(self, placeholder_id: str) -> bool:
        return placeholder_id in self._unread_placeholders

    def placeholder_busy(self, placeholder_id: str) -> bool:
        """Whether a "New Thread" row is showing the barber pole. Read beside
        placeholder_unread by the window's green-row sync: a working
        placeholder's flag is under its pole, the way traymodel's
        session_marker leaves a working session out of the badge, and comes
        out again the moment the turn ends."""
        return placeholder_id in self._busy_placeholders

    def placeholder_project(self, placeholder_id: str) -> str:
        """The project name a placeholder row sits under, "" for none."""
        cwd = self._placeholders.get(placeholder_id)
        return project_name_for_cwd(cwd) if cwd else ""

    def placeholder_cwd(self, placeholder_id: str) -> str:
        """The directory a placeholder row was filed under, "" for none —
        what a notification card from that tab finds its project icon by."""
        return self._placeholders.get(placeholder_id) or ""

    def placeholder_count(self) -> int:
        """How many placeholder rows there are — what the status icon adds to
        the store's own session total (see traymodel). A count rather than a
        list because a placeholder has no session id to jump to: the whole
        reason its flags live here and not on a session item. Its unread flag
        reaches the badge by another road, the notification center's
        synthetic row (see MainWindow._sync_placeholder_green)."""
        return len(self._placeholders)

    def remove_placeholder(self, placeholder_id: str) -> None:
        """Drop a live placeholder. A new-chat draft's row outlives this —
        the rows for kept drafts are read off the state on every rebuild
        (see _rebuild_rows), so its tab closing merely leaves the row
        standing without one."""
        self._busy_placeholders.discard(placeholder_id)
        self._unread_placeholders.discard(placeholder_id)
        self._arriving_placeholders.discard(placeholder_id)
        self._placeholder_icons.pop(placeholder_id, None)
        if self._placeholders.pop(placeholder_id, None) is None:
            return
        self._rebuild_rows()
        self._invalidate()

    def _unshown_ptys(self) -> dict[str, str]:
        """The service's agent ptys with no session id yet and no tab on
        this device: ``"pty:<id>"`` -> the directory each runs in."""
        unresolved = getattr(self.store, "unresolved_ptys", None)
        if unresolved is None:
            return {}
        rows: dict[str, str] = {}
        for pty, cwd in sorted(unresolved().items()):
            try:
                if self.pty_shown(pty):
                    continue
            except Exception:
                log.exception("sidebar: pty_shown failed")
                continue
            # The service's home, where its spawn would land a pty with no
            # folder (PR-3.0 item 3).
            rows[f"pty:{pty}"] = cwd or apilink.service_home() or ""
        return rows

    def refresh_running_rows(self) -> None:
        """The service's agent ptys or this device's tabs moved: rebuild
        only when the running "New session" rows would change."""
        if self._unshown_ptys() != self._running_ptys:
            self._rebuild_rows()
            self._invalidate()

    def sync_lent(self) -> None:
        """What this device lends moved: the running "New session" rows say
        so by hand (a session's row hears its item)."""
        for pid in self._running_ptys:
            row = self._placeholder_rows.get(pid)
            if row is not None:
                row.lent_mark.show_word(self.store.lent_word(pid))

    def refresh_drafts(self) -> None:
        """Rebuild now if a kept new-chat draft came, went or reads
        differently from its row, so the rows say what the state says."""
        self.stop_draft_wait()
        if _draft_labels(self.store.state.get_new_chat_drafts()) != self._listed_drafts:
            self._rebuild_rows()
            self._invalidate()

    def sync_drafts(self) -> None:
        """The state's drafts moved, whoever wrote them. One that came or
        went is shown at once. One that only reads differently is being typed,
        here or elsewhere, and a rebuild holds up the typing: its row follows
        _DRAFT_REST_MS after the last save."""
        self.stop_draft_wait()
        now = _draft_labels(self.store.state.get_new_chat_drafts())
        if now.keys() != self._listed_drafts.keys():
            self.refresh_drafts()
        elif now != self._listed_drafts:
            ref = self.weak_ref()  # the wait keeps no sidebar, nor its window, alive

            def rested() -> bool:
                sidebar = ref()
                if sidebar is not None:
                    sidebar._draft_wait = None
                    sidebar.refresh_drafts()
                return GLib.SOURCE_REMOVE

            self._draft_wait = GLib.timeout_add(_DRAFT_REST_MS, rested)

    def stop_draft_wait(self) -> None:
        """Call off sync_drafts' wait: the rows are being seen to, or the
        window is going."""
        source, self._draft_wait = self._draft_wait, None
        if source is not None:
            GLib.source_remove(source)

    # -- search ------------------------------------------------------------------

    def _set_search_active(self, active: bool) -> None:
        """Swap the sidebar's title for the search entry, and back.

        The entry takes the title's place, so it stretches across everything
        between the header's buttons — those all stay put and reachable, and
        the X the search button turns into folds the entry away again. Both
        live in the title widget's stack, which leaves the working pole (the
        stack's neighbour) standing through the swap: searching shouldn't cost
        the window its one "something is working" light.
        """
        self.search_btn.set_icon_name(
            "window-close-symbolic" if active else "system-search-symbolic"
        )
        self.search_btn.set_tooltip_text(_("Close search") if active else _("Search sessions"))
        # The entry stretches across the bar; the title only takes the room it
        # needs, so that the pole stays beside it. And the pole holds the entry
        # off with a gap of its own, the title's padding having been the gap
        # on that side.
        self._title_box.set_halign(Gtk.Align.FILL if active else Gtk.Align.CENTER)
        self._title_stack.set_hexpand(active)
        self._working_pole.set_margin_end(6 if active else 0)
        if active:
            self._title_stack.set_visible_child_name("search")
            self.search_entry.grab_focus()
        else:
            self.search_entry.set_text("")  # closing search unfilters the list
            self._title_stack.set_visible_child_name("title")

    # -- the server switcher -----------------------------------------------

    def _app(self):
        root = self.get_root()
        return root.get_application() if isinstance(root, Gtk.Window) else None

    def sync_server_title(self) -> None:
        """Name the service this window shows in the header: *This
        computer* for the local one, else the connection's name. Called by
        the app when the connection changes and when the sidebar is shown."""
        app = self._app()
        current = getattr(app, "current_connection", None) or connections.LOCAL
        self._server_label.set_label(connections.display_name(current, _("This computer")))
        self._server_action.set_state(GLib.Variant.new_string(current.id))

    def _fill_server_menu(self, _button) -> None:
        """Fill the switcher's menu just before it pops up."""
        self.sync_server_title()
        app = self._app()
        known = getattr(app, "connections", None)
        rows = [connections.LOCAL, *(known.all() if known is not None else [])]
        self._server_menu.remove_all()
        choices = Gio.Menu()
        for connection in rows:
            item = Gio.MenuItem.new(
                connections.menu_label(connections.display_name(connection, _("This computer"))),
                None,
            )
            item.set_action_and_target_value(
                "sidebar.server", GLib.Variant.new_string(connection.id)
            )
            choices.append_item(item)
        self._server_menu.append_section(None, choices)
        manage = Gio.Menu()
        manage.append(_("Connect to…"), "win.connect-to")
        self._server_menu.append_section(None, manage)

    def _on_server_chosen(self, _action, value: GLib.Variant) -> None:
        app = self._app()
        known = getattr(app, "connections", None)
        if app is None or known is None or not hasattr(app, "switch_connection"):
            return
        wanted = value.get_string()
        connection = connections.LOCAL if wanted == connections.LOCAL_ID else next(
            (c for c in known.all() if c.id == wanted), None
        )
        if connection is None:
            return
        # The state follows the app, not the click: a switch can be
        # cancelled (an editor's Cancel), and the title must not claim it.
        app.switch_connection(connection)
        self.sync_server_title()

    def focus_search(self) -> None:
        """Open search if it is folded away, and put the cursor in it."""
        self.search_btn.set_active(True)
        self.search_entry.grab_focus()

    # -- filtering / grouping ----------------------------------------------------

    def _invalidate(self) -> None:
        self.list.invalidate_filter()

    def _group_has_match(self, group_key: tuple, query: str) -> bool:
        for i in range(self.store.model.get_n_items()):
            item = self.store.model.get_item(i)
            if item.group_key == group_key and query in item.search_text:
                return True
        return False

    def _filter_row(self, row: Gtk.ListBoxRow) -> bool:
        query = self.search_entry.get_text().strip().lower()
        if isinstance(row, GroupHeaderRow):
            # Headers stay visible when collapsed; during search, only for groups with matches.
            return self._group_has_match(row.group_key, query) if query else True
        if isinstance(row, PlaceholderRow):
            # Nothing to search yet; the group itself is never collapsed while
            # it holds a placeholder, but respect a collapse made afterwards.
            return not query and row.group_key not in self._collapsed
        if isinstance(row, NewThreadRow):
            # No session behind it to match a query against, and it folds away
            # with its group like the rows it stands in for.
            return not query and row.group_key not in self._collapsed
        if query:
            return query in row.item.search_text  # search ignores collapsed state
        return row.item.group_key not in self._collapsed

    def toggle_group(self, group_key: tuple) -> None:
        expanded = group_key in self._collapsed
        if expanded:
            self._collapsed.discard(group_key)
        else:
            self._collapsed.add(group_key)
        self.store.state.set_group_expanded(_group_state_key(group_key), expanded)
        header = self._header_rows.get(group_key)
        if header is not None:
            header.set_collapsed(group_key in self._collapsed)
        self._update_collapse_button()
        self._invalidate()

    def _set_all_collapsed(self, collapsed: bool) -> None:
        self._collapsed = set(self._header_rows) if collapsed else set()
        self.store.state.set_groups_expanded(
            [_group_state_key(key) for key in self._header_rows], not collapsed
        )
        for group_key, header in self._header_rows.items():
            header.set_collapsed(group_key in self._collapsed)
        self._update_collapse_button()
        self._invalidate()

    def _all_collapsed(self) -> bool:
        return bool(self._header_rows) and set(self._header_rows) <= self._collapsed

    def _update_collapse_button(self) -> None:
        """Point the accordion toggle at whichever move is left to make."""
        expands = self._all_collapsed()
        self._collapse_btn.set_icon_name("pan-down-symbolic" if expands else "pan-up-symbolic")
        self._collapse_btn.set_tooltip_text(
            _("Expand all groups") if expands else _("Collapse all groups")
        )

    # -- drag & drop project reordering ---------------------------------------

    def _project_headers(self) -> list[str]:
        """Project names in current display order (pinned groups excluded)."""
        return [key[1] for key in self._header_rows if key[0] == "proj"]

    def _last_visible_row(self) -> Gtk.ListBoxRow | None:
        child = self.list.get_last_child()
        while child is not None:
            if isinstance(child, Gtk.ListBoxRow) and self._filter_row(child):
                return child
            child = child.get_prev_sibling()
        return None

    def _drop_anchor(self, y: float) -> tuple[str | None, Gtk.ListBoxRow | None, bool]:
        """Where a project dragged to `y` would land.

        Returns (project to insert before — None means the end, row to draw
        the insertion indicator on, whether the indicator goes above it).
        """
        names = self._project_headers()
        if not names:
            return None, None, True
        row = self.list.get_row_at_y(int(y))
        if row is None:  # pointer below the last row
            return None, self._last_visible_row(), False
        key = row.item.group_key if isinstance(row, SessionRow) else row.group_key
        if key in (FAV_GROUP, CHATS_GROUP):  # pinned groups stay first
            return names[0], self._header_rows.get(("proj", names[0])), True
        name = key[1]
        if isinstance(row, GroupHeaderRow):
            ok, bounds = row.compute_bounds(self.list)
            if ok and y - bounds.origin.y < bounds.size.height / 2:
                return name, row, True
        # Bottom half of a header, or one of its session rows: after this group.
        index = names.index(name) + 1 if name in names else len(names)
        if index >= len(names):
            return None, self._last_visible_row(), False
        return names[index], self._header_rows.get(("proj", names[index])), True

    def _set_drop_indicator(self, row: Gtk.ListBoxRow | None, above: bool) -> None:
        if self._indicator_row is not None and self._indicator_row is not row:
            self._indicator_row.remove_css_class("drop-above")
            self._indicator_row.remove_css_class("drop-below")
        self._indicator_row = row
        if row is not None:
            row.add_css_class("drop-above" if above else "drop-below")
            row.remove_css_class("drop-below" if above else "drop-above")

    def _on_drop_motion(self, _target: Gtk.DropTarget, _x: float, y: float) -> Gdk.DragAction:
        _before, row, above = self._drop_anchor(y)
        self._set_drop_indicator(row, above)
        return Gdk.DragAction.MOVE

    def _on_drop(self, _target: Gtk.DropTarget, value, _x: float, y: float) -> bool:
        self._set_drop_indicator(None, True)
        name = str(value)
        if ("proj", name) not in self._header_rows:
            return False  # not one of our headers (e.g. stray text drag)
        before, _row, _above = self._drop_anchor(y)
        if before == name:
            return False
        self.store.move_project(name, before)
        return True

    # -- activation ----------------------------------------------------------

    def _on_row_activated(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        if isinstance(row, GroupHeaderRow):
            # A press on the icon never gets here (see GroupHeaderRow): the
            # rest of the row starts a session where there is one to start.
            # Selection mode is about the sessions already there, so the row
            # keeps folding for as long as it lasts; Favorites always does.
            if row.starts_session and not self._selection_mode:
                row.start_session()
            else:
                self.toggle_group(row.group_key)
            return
        if isinstance(row, PlaceholderRow):
            if not self._selection_mode:  # focus the still-unbound tab
                self._activated_row_id = row.placeholder_id
                self.emit("open-placeholder", row.placeholder_id)
            return
        if isinstance(row, NewThreadRow):
            if not self._selection_mode:  # there is no session here to select
                row.start_session()
            return
        if self._selection_mode:
            row.check.set_active(not row.check.get_active())
            return
        # Remembered until the tab selection comes back around, so
        # set_active_session can tell this row apart from one made active
        # somewhere else and leave the list where the click found it.
        self._activated_row_id = row.item.session_id
        self.emit("open-session", row.item, False)

    # -- context menu ------------------------------------------------------------

    def _can_move_to_new_window(self, session_id: str) -> bool:
        """Whether the session's tab can be handed to a window of its own.

        The window's call, not the sidebar's: tabs are per-window and the row
        only knows that *some* window has one. Asked through the root, with
        getattr, so a sidebar hosted anywhere else (a capture harness) simply
        doesn't offer the item.
        """
        can_move = getattr(self.get_root(), "can_move_session_to_new_window", None)
        return bool(can_move is not None and can_move(session_id))

    def show_row_menu(self, row: SessionRow, x: float, y: float) -> None:
        x, y = self._from_row(row, x, y)
        session_id = row.item.session_id
        variant = GLib.Variant("s", session_id)

        def item(label: str, action: str) -> Gio.MenuItem:
            menu_item = Gio.MenuItem.new(label, None)
            menu_item.set_action_and_target_value(f"win.{action}", variant)
            return menu_item

        provider = get_provider(row.item.session.provider)

        open_section = Gio.Menu()
        open_section.append_item(item(_("Open"), "open-session"))
        # Not for a session already open in a tab: opening it in a second
        # window would resume its transcript twice, and open_session would only
        # redirect back to the window that already holds it, leaving an empty
        # window behind. A detached background agent has no tab, so it gets the
        # item too — open_session attaches to the live agent, exactly as "Open"
        # already does for it.
        if row.item.status not in _IN_TAB_STATUSES:
            open_section.append_item(item(_("Open in new window"), "open-session-new-window"))
        elif self._can_move_to_new_window(session_id):
            # It *is* in a tab: the window it's running in can hand that tab
            # over to a fresh one instead — the agent keeps running, its
            # terminal is only reparented.
            open_section.append_item(item(_("Move to new window"), "move-session-new-window"))
        # What this device lends it, taken back from here with no tab open.
        if row.item.lent:
            open_section.append_item(item(_("Stop Client Access"), "stop-client-access"))
        # The local extras (§3.12): Ghostty, the "Open In…" apps and the
        # file manager's Reveal run on this device, on the service's paths.
        # A window that is not on the service's machine (`apilink.is_local`,
        # which is `app.local`) gets none of them: hidden, not greyed out.
        local = apilink.is_local()
        if _GHOSTTY and local:
            open_section.append_item(item(_("Open in Ghostty"), "open-ghostty"))
        if provider.supports_fork:
            open_section.append_item(item(_("Fork session"), "fork-session"))
        # Native chat runs on this device (D54 (3)): a local extra like the
        # two above, hidden for a client that is not local; slated for
        # removal.
        for cv in provider.chat_variants() if local else ():
            if cv.label:
                label = _("Continue in native chat ({mode}) (experimental)").format(mode=_(cv.label))
            else:
                label = _("Continue in native chat (experimental)")
            chat_item = Gio.MenuItem.new(label, None)
            chat_item.set_action_and_target_value(
                "win.resume-chat", GLib.Variant("s", f"{cv.key}:{session_id}")
            )
            open_section.append_item(chat_item)

        # The session's own working directory, not the project's: a session
        # running in a worktree or subdirectory hands that folder over. Chat
        # sessions live in throwaway directories nobody wants opened — but the
        # gate is on the *resolved* directory, so a chat that moved into a real
        # worktree (which a resume deliberately honors) still gets the menu.
        rows: list[Gtk.Widget] = []
        cwd = self._session_cwd(row.item.session)
        if local and cwd and not is_chat_cwd(cwd):
            open_section.append_submenu(_("Open In…"), self._open_with_menu(cwd, rows))

        edit_section = Gio.Menu()
        edit_section.append_item(item(_("Rename…"), "rename-session"))
        # Names the model the click would run — the explicit title model, or
        # the automatic Haiku under Default and None alike — so the ask is an
        # informed one. Built here, per open, so a preference changed a
        # moment ago shows in the next right-click; the cached catalog never
        # touches the network.
        edit_section.append_item(
            item(
                regenerate_name_label(
                    self.store.state.get_setting("title_model"), modelcatalog.cached_models()
                ),
                "regenerate-name",
            )
        )
        # Only for a session whose PR list has a title in it: the rename has
        # nothing to copy otherwise, and a PR nothing has been fetched for yet
        # is a row the menu would be promising a name it can't produce. The
        # pr_title_sessions setting does this by itself for every session; the
        # item is for the one session somebody wants named that way with the
        # setting off — or for putting the name back after a hand rename,
        # which pins the manual slot the setting never writes.
        saved_prs = self.store.pr_store.records(session_id)
        pr = newest_titled(saved_prs)
        if pr is not None:
            # Which PR the name would come from is worth naming when the
            # session has several. Not necessarily the one the mark's tooltip
            # offers to open, which is the newest saved PR whether or not it
            # has a title yet: a name can only come from a PR that has one, so
            # while the newest PR's title is still in flight these two point at
            # different numbers — each at the PR its own action would act on.
            pr_label = (
                _("Rename to match PR")
                if len(from_records(saved_prs)) == 1
                else _("Rename to match PR #{number}").format(number=pr.number)
            )
            edit_section.append_item(item(pr_label, "rename-to-pr"))
        fav_label = (
            _("Remove from favorites") if self.store.state.is_favorite(session_id) else _("Add to favorites")
        )
        edit_section.append_item(item(fav_label, "toggle-favorite"))
        # A row a server sent with no transcript has no transcript actions
        # (spec D6).
        has_transcript = row.item.session.has_transcript
        if has_transcript:
            edit_section.append_item(item(_("Details…"), "session-details"))
        if apilink.has(protocol.CAP_ENV):
            edit_section.append_item(item(_("Environment…"), "session-environment"))
        if has_transcript:
            edit_section.append_item(item(_("Replay…"), "replay-session"))
        edit_section.append_item(item(_("Copy session ID"), "copy-session-id"))
        if has_transcript:
            edit_section.append_item(item(_("Export as Markdown…"), "export-session"))
        if local and has_transcript:
            edit_section.append_item(item(_("Reveal transcript"), "reveal-transcript"))
        # Recovery for a row whose background agent it lost track of (e.g. a
        # /bg handoff the app never got to pair): find the agent and link it.
        # The service's job, about the service's background agents (D5).
        if apilink.has(protocol.CAP_JOBS) and apilink.has(protocol.CAP_BACKGROUND):
            edit_section.append_item(item(_("Repair session link"), "repair-session"))

        danger_section = Gio.Menu()
        # A row a /bg fork replaced is out of sight because the fork stands in
        # for it, not because it's archived — archiving/restoring it would be
        # a no-op, so the menu doesn't offer it (trash/delete still apply).
        if self.store.forward_state(row.item.session) != "moved":
            archive_label = (
                _("Restore session")
                if self.store.state.is_archived(session_id)
                else _("Archive session")
            )
            danger_section.append_item(item(archive_label, "archive-session"))
        if has_transcript:
            danger_section.append_item(item(_("Move transcript to trash…"), "trash-session"))
            danger_section.append_item(item(_("Delete permanently…"), "delete-session"))

        menu = Gio.Menu()
        menu.append_section(None, open_section)
        menu.append_section(None, edit_section)
        menu.append_section(None, danger_section)
        self._popup_menu(menu, row, x, y, rows)

    def show_running_pty_menu(self, row: PlaceholderRow, x: float, y: float) -> None:
        """A running session with no id yet has one thing to offer: the end
        of what this device lends it."""
        if not self.store.lent_word(row.placeholder_id):
            return
        x, y = self._from_row(row, x, y)
        stop = Gio.MenuItem.new(_("Stop Client Access"), None)
        stop.set_action_and_target_value(
            "win.stop-client-access", GLib.Variant("s", row.placeholder_id)
        )
        menu = Gio.Menu()
        menu.append_item(stop)
        self._popup_menu(menu, row, x, y)

    def show_group_menu(self, row: GroupHeaderRow, x: float, y: float) -> None:
        x, y = self._from_row(row, x, y)
        if row.group_key == CHATS_GROUP:
            # The Chats group is permanent: nothing to archive or remove.
            if apilink.has(protocol.CAP_JOBS):  # and no new one with no jobs (D5)
                menu = Gio.Menu()
                menu.append(_("New chat"), "win.new-session-in-chats")
                self._popup_menu(menu, row, x, y)
            return

        # Whether the project is a checkout is the service's answer
        # (`fs.stat` of its `.git`, off the main loop): the menu is built
        # when it lands, a few milliseconds after the click; a landing older
        # than the newest right-click (a stalled service answering late)
        # builds nothing.
        self._group_menu_asked += 1
        asked = self._group_menu_asked
        # The row's key, and the sidebar weakly: a worker carries this, and a
        # rebuild may drop the row meanwhile.
        key = row.group_key
        landed = weakly.fn(self, lambda self, is_git: self._show_group_menu(key, x, y, is_git, asked))
        checkouts.ask(row.cwd or "", landed)

    def _show_group_menu(
        self, group_key: tuple, x: float, y: float, is_git: bool, asked: int | None = None
    ) -> None:
        if asked is not None and asked != self._group_menu_asked:
            return  # a newer right-click's menu is the one wanted
        # A rebuild while the service answered replaced the row: the menu is
        # its successor's, unless the project left the list.
        row = self._header_rows.get(group_key)
        if row is None:
            return
        project_name = row.group_key[1]

        open_section = Gio.Menu()
        if row.cwd:
            new_item = Gio.MenuItem.new(_("New session here"), None)
            new_item.set_action_and_target_value(
                "win.new-session-in", GLib.Variant("s", row.cwd)
            )
            open_section.append_item(new_item)

            nw_item = Gio.MenuItem.new(_("New session in new window"), None)
            nw_item.set_action_and_target_value(
                "win.new-session-in-new-window", GLib.Variant("s", row.cwd)
            )
            open_section.append_item(nw_item)

        # One-off launch the other way around from the project's effective
        # worktree choice — for trying the other method without touching the
        # default or the project's pin.
        if is_git:
            alt_label = (
                _("New session here (no worktree)")
                if self.store.state.worktree_for_project(project_name)
                else _("New session here (in a worktree)")
            )
            alt_item = Gio.MenuItem.new(alt_label, None)
            alt_item.set_action_and_target_value(
                "win.new-session-in-inverted", GLib.Variant("s", row.cwd)
            )
            open_section.append_item(alt_item)

        # Worktree launches only mean something in a git checkout (`.git` is a
        # file in worktree checkouts, so either form counts) — elsewhere the
        # checkbox is omitted rather than left to silently do nothing. Whether
        # the project has sessions is beside the point: the pin is by name and
        # applies to the next launch, which is exactly what a project added to
        # the sidebar before its first session wants to set up front.
        if is_git:
            self._worktree_menu_project = project_name
            self._project_worktree_action.set_state(
                GLib.Variant.new_boolean(
                    self.store.state.worktree_for_project(project_name)
                )
            )
            open_section.append(_("New sessions use a worktree"), "sidebar.project-worktree")

        # The sandbox pin, on the same terms — offered only where a box can
        # be built (the service's verdict as last heard; Preferences says
        # why not). Not for the Chats project: a scratch directory is never
        # sandboxed.
        if sandboxstatus.probe_reason() == "" and not is_chat_cwd(row.cwd):
            self._sandbox_menu_project = project_name
            self._project_sandbox_action.set_state(
                GLib.Variant.new_boolean(self.store.state.sandbox_for_project(project_name))
            )
            open_section.append(_("New sessions are sandboxed"), "sidebar.project-sandbox")

        # Repository upkeep, its own section so it doesn't read as another way
        # to launch. Just the pull for now, run in the project root (row.cwd),
        # naming the branch it would pull so there's no guessing which checkout
        # state the click acts on. current_branch is a stat and a file read —
        # cheap enough for a right-click, per gitinfo — and hands back an
        # abbreviated commit hash on a detached HEAD, where the pull will
        # refuse; git's own words for that surface in the error dialog.
        repo_section = Gio.Menu()
        if is_git and apilink.has(protocol.CAP_GIT):
            branch = current_branch(row.cwd)
            pull_item = Gio.MenuItem.new(
                _("Git pull ({branch})").format(branch=branch) if branch else _("Git pull"),
                None,
            )
            pull_item.set_action_and_target_value(
                "win.git-pull", GLib.Variant("s", row.cwd)
            )
            repo_section.append_item(pull_item)

            # The way back to the trunk after a session left the checkout on
            # its feature branch. Always listed once the pull is, but only
            # live while it would change something: on the trunk already, it
            # sits disabled rather than vanishing, so the menu keeps its shape
            # and the state reads off it. A trunk that can't be named (no
            # remote HEAD, no main/master — see gitinfo.default_branch) shows
            # the generic label, disabled the same way. The enabled flag is
            # the window action's, armed here like the worktree checkbox
            # above: an item can't carry its own, and one menu is open at a
            # time.
            trunk = default_branch(row.cwd)
            checkout_item = Gio.MenuItem.new(
                _("Checkout {branch}").format(branch=trunk)
                if trunk
                else _("Checkout default branch"),
                None,
            )
            checkout_item.set_action_and_target_value(
                "win.git-checkout", GLib.Variant("(ss)", (row.cwd, trunk or ""))
            )
            self._set_window_action_enabled(
                "git-checkout", bool(trunk) and trunk != branch
            )
            repo_section.append_item(checkout_item)

        # Anything cosmetic about the project's row itself.
        looks_section = Gio.Menu()
        # A job, on the service's login, saved through `icon.save` (D5).
        if row.cwd and apilink.has(protocol.CAP_JOBS) and apilink.has(protocol.CAP_USAGE):
            icon_item = Gio.MenuItem.new(_("Generate Icon"), None)
            icon_item.set_action_and_target_value(
                "win.generate-icon", GLib.Variant("s", row.cwd)
            )
            looks_section.append_item(icon_item)

        danger_section = Gio.Menu()
        archive_label = (
            _("Restore project")
            if self.store.state.is_project_archived(project_name)
            else _("Archive project")
        )
        archive_item = Gio.MenuItem.new(archive_label, None)
        archive_item.set_action_and_target_value(
            "win.archive-project", GLib.Variant("s", project_name)
        )
        danger_section.append_item(archive_item)

        # A project kept after its last session went away has nothing left to
        # archive — dropping it is the only way it ever leaves the sidebar.
        if self.store.is_virtual_project(project_name):
            forget_item = Gio.MenuItem.new(_("Remove project from sidebar"), None)
            forget_item.set_action_and_target_value(
                "win.forget-project", GLib.Variant("s", project_name)
            )
            danger_section.append_item(forget_item)

        rows: list[Gtk.Widget] = []
        if row.cwd:
            # Only where there is a github.com remote to open (see
            # gitinfo.github_url, which reads `.git/config` and spawns
            # nothing): a checkout hosted elsewhere gets no item at all
            # rather than one that would go nowhere. GitHub's own mark on it,
            # the way the PR menu's row of the same name carries it.
            if github_url(row.cwd):
                openwithrows.add_icon_row(
                    open_section,
                    rows,
                    Gio.ThemedIcon.new("github-symbolic"),
                    _("Open on GitHub"),
                    "win.open-github",
                    GLib.Variant("s", row.cwd),
                )
            if apilink.is_local():  # a local extra (§3.12): hidden otherwise
                open_section.append_submenu(_("Open In…"), self._open_with_menu(row.cwd, rows))

        menu = Gio.Menu()
        menu.append_section(None, open_section)
        menu.append_section(None, repo_section)
        menu.append_section(None, looks_section)
        menu.append_section(None, danger_section)
        self._popup_menu(menu, row, x, y, rows)

    def _set_window_action_enabled(self, name: str, enabled: bool) -> None:
        """Arm a window ("win.") action's sensitivity for the menu about to
        open. Gio menu items have no enabled flag of their own — the action's
        is what a popover renders — so a per-item state has to be set on the
        action just before the popup, which is safe because only one of these
        menus is ever open. A no-op without a window root (a sidebar built on
        its own in a test)."""
        root = self.get_root()
        action = root.lookup_action(name) if isinstance(root, Gio.ActionMap) else None
        if action is not None:
            action.set_enabled(enabled)

    def _on_project_worktree(self, action: Gio.SimpleAction, value: GLib.Variant) -> None:
        """The group menu's checkbox: pin the choice for the project the menu
        was armed with (see __init__)."""
        action.set_state(value)
        if self._worktree_menu_project:
            self.store.state.set_project_worktree(
                self._worktree_menu_project, value.get_boolean()
            )

    def _on_project_sandbox(self, action: Gio.SimpleAction, value: GLib.Variant) -> None:
        """The group menu's sandbox checkbox, pinned the same way."""
        action.set_state(value)
        if self._sandbox_menu_project:
            self.store.state.set_project_sandbox(self._sandbox_menu_project, value.get_boolean())

    def _session_cwd(self, session: Session) -> str | None:
        """Where the session is working right now, for its row's "Open In…".

        The session's recorded cwd is only where it *started* — an agent that
        moved into a worktree or subdirectory left it behind long ago. An open
        tab knows its live directory (see live_cwd); for everything else the
        service read the last cwd the agent recorded off the transcript's tail
        (the `item`'s `resume_cwd`, `Session.resume_at`: PR-3.0 item 3), which
        is also what resuming and "Open in Ghostty" use.
        """
        return self.live_cwd(session.session_id) or session.resume_at

    def _open_with_menu(self, cwd: str, rows: list[Gtk.Widget]) -> Gio.Menu:
        """The "Open In…" submenu: ways to hand a folder — a project's, or a
        single session's working directory — to another app: the user's own
        picks (the footer apps, in their configured order), then the file
        manager and terminal the desktop hands out. Each entry is just the
        app's name; the submenu label already says what picking one does.

        Each is a custom widget rather than a menu item — see openwithrows —
        so it can show the app's own icon; the built widgets are appended to
        *rows* for _popup_menu to slot into the popover, in order.
        """
        section = Gio.Menu()

        def add(icon: Gio.Icon | None, label: str, action: str, target: GLib.Variant) -> None:
            openwithrows.add_icon_row(section, rows, icon, label, action, target)

        configured = set()
        for app_id, info in footerapps.resolve_apps(
            list(self.store.state.get_setting("footer_apps") or [])
        ):
            configured.add(app_id)
            add(
                info.get_icon(),
                info.get_display_name(),
                "win.open-folder-app",
                GLib.Variant("(ss)", (app_id, cwd)),
            )

        # Role labels rather than app names for these two: what you get is
        # whatever the desktop nominates, and the icon already says which.
        # Skipped when the user has added that very app themselves.
        manager = openwith.default_file_manager()
        if manager is None or manager.get_id() not in configured:
            icon = manager.get_icon() if manager else Gio.ThemedIcon.new("folder-symbolic")
            add(icon, _("File Manager"), "win.open-folder", GLib.Variant("s", cwd))

        terminal = openwith.default_terminal()
        if terminal is not None and terminal.get_id() not in configured:
            icon = terminal.get_icon() or Gio.ThemedIcon.new("utilities-terminal-symbolic")
            add(icon, _("Terminal"), "win.open-folder-terminal", GLib.Variant("s", cwd))
        return section

    def _from_row(self, row: Gtk.ListBoxRow, x: float, y: float) -> tuple[float, float]:
        """A click on *row* in the sidebar's own coordinates: read at the
        click, since a rebuild may replace the row before its menu is up."""
        ok, point = row.compute_point(self, Graphene.Point().init(x, y))
        return (point.x, point.y) if ok else (x, y)

    def _popup_menu(
        self,
        menu: Gio.Menu,
        row: SessionRow | PlaceholderRow | GroupHeaderRow,
        x: float,
        y: float,
        custom_rows: list[Gtk.Widget] | None = None,
    ) -> None:
        """Pop *row*'s menu up at (*x*, *y*), in the sidebar's coordinates.

        The sidebar is its parent, never the row: every rebuild throws the
        rows away, and a menu parented on one went with it, so an archive
        landing closed whatever menu had been opened since.
        """
        popover = Gtk.PopoverMenu.new_from_model(menu)
        openwithrows.slot_them(popover, list(custom_rows or ()))
        self._row_menu = (popover, self._menu_subject(row))
        weakly.connect(popover, "closed", self._on_row_menu_closed)
        contextmenu.popup_at(popover, self, x, y)

    def _menu_subject(self, row: SessionRow | PlaceholderRow | GroupHeaderRow) -> tuple:
        """What *row*'s menu is about: which kind of row, its key, and the
        states the menu's toggles were worded for (archived, favorite), or for
        a session with no id yet whether it is lent anything, which is all its
        menu is about."""
        state = self.store.state
        if isinstance(row, GroupHeaderRow):
            kind, name = row.group_key
            return ("group", row.group_key, kind == "proj" and state.is_project_archived(name))
        if isinstance(row, PlaceholderRow):
            return ("placeholder", row.placeholder_id, bool(self.store.lent_word(row.placeholder_id)))
        session_id = row.item.session_id
        return ("session", session_id, state.is_archived(session_id), state.is_favorite(session_id))

    def _on_row_menu_closed(self, popover: Gtk.Popover) -> None:
        if self._row_menu is not None and self._row_menu[0] is popover:
            self._row_menu = None

    def _drop_stale_menu(self) -> None:
        """After a rebuild: close the open row menu if what it is about left
        the list or one of its toggles now reads wrong; any other stays up."""
        if self._row_menu is None:
            return
        popover, subject = self._row_menu
        rows = {"group": self._header_rows, "placeholder": self._placeholder_rows}.get(subject[0], self._rows)
        row = rows.get(subject[1])
        if row is not None and self._menu_subject(row) == subject:
            return
        if popover.get_visible():
            popover.popdown()
        else:  # built this turn: with no parent, its pending popup does nothing
            self._row_menu = None
            popover.unparent()

    # -- selection mode ------------------------------------------------------------

    def _build_action_bar(self) -> Gtk.ActionBar:
        self.action_bar = Gtk.ActionBar()
        self.action_bar.set_revealed(False)

        self.sel_label = Gtk.Label(label="0 selected")
        self.sel_label.add_css_class("dim-label")
        self.action_bar.pack_start(self.sel_label)

        all_btn = Gtk.Button(label=_("All"))
        all_btn.add_css_class("flat")
        all_btn.set_tooltip_text(_("Select all (filtered) sessions"))
        weakly.connect(all_btn, "clicked", self._select_all, True, drop=True)
        self.action_bar.pack_start(all_btn)

        none_btn = Gtk.Button(label=_("None"))
        none_btn.add_css_class("flat")
        none_btn.set_tooltip_text(_("Clear selection"))
        weakly.connect(none_btn, "clicked", self._select_all, False, drop=True)
        self.action_bar.pack_start(none_btn)

        for icon, tooltip, method, *args in (
            ("user-trash-symbolic", _("Move selected transcripts to trash…"), self._bulk_trash),
            ("archive-symbolic", _("Archive selected"), self._bulk_archive),
            ("non-starred-symbolic", _("Remove selected from favorites"), self._bulk_favorite, False),
            ("starred-symbolic", _("Add selected to favorites"), self._bulk_favorite, True),
            ("tab-new-symbolic", _("Open selected"), self._bulk_open),
        ):
            button = Gtk.Button(icon_name=icon)
            button.add_css_class("flat")
            button.set_tooltip_text(tooltip)
            weakly.connect(button, "clicked", method, *args, drop=True)
            self.action_bar.pack_end(button)
        return self.action_bar

    def set_selection_mode(self, active: bool) -> None:
        """Show a checkbox on every row and reveal the bulk action bar. Driven
        by the window's "Select multiple sessions" menu item."""
        self._selection_mode = active
        if not active:
            self._selected.clear()
        self._apply_selection_to_rows()
        self.action_bar.set_revealed(active)
        self._update_selection_label()

    def on_row_check_toggled(self, row: SessionRow, active: bool) -> None:
        if active:
            self._selected.add(row.item.session_id)
        else:
            self._selected.discard(row.item.session_id)
        self._update_selection_label()

    def _update_selection_label(self) -> None:
        self.sel_label.set_label(f"{len(self._selected)} selected")

    def _select_all(self, selected: bool) -> None:
        for row in self._rows.values():
            if selected and not self._filter_row(row):
                continue  # respect the current search filter
            row.check.set_active(selected)

    def _selected_items(self) -> list[SessionItem]:
        return [
            item for sid in self._selected if (item := self.store.get_item(sid)) is not None
        ]

    def _bulk_open(self) -> None:
        self.emit("open-many", self._selected_items())

    def _bulk_favorite(self, favorite: bool) -> None:
        self.store.set_favorites([i.session_id for i in self._selected_items()], favorite)

    def _bulk_archive(self) -> None:
        self.emit("archive-many", self._selected_items())

    def _bulk_trash(self) -> None:
        items = self._selected_items()
        if items:
            self.emit("trash-many", items)
