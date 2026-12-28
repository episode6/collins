# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The attachments panel: every image a session has seen — and every file
it delivered — in one column.

`attachrecords` writes down each image a session puts on screen and each
file it hands over; this is where that list is finally shown — a narrow
column sliding in from the terminal's right edge, one row per attachment,
in the order the conversation beside it runs: oldest at the top, newest at
the bottom, the list parked at that bottom edge. It sits alongside a
terminal transcript that grows downward, and a column that grew the other
way would have the picture just shown at the far end from the message that
showed it. A picture's row is a preview; any other file's row is a
file-type icon beside the bare file name, its path held for the tooltip —
there is nothing to thumbnail in a zip. Clicking a picture opens the
lightbox it came out of, with the caption the agent gave it; clicking a
file opens it in the desktop's default app. Right-clicking offers either to
another app, to the file manager, or to the clipboard, and can strike a row
off the list. In a window that is not on the service's machine each row has a
save button beside it: the file is over there, and this is how it gets here.

Host-agnostic like `ComposerView`, and for the same reason: the one live
view is raised over the terminal or docked as a panel tab (`AttachmentsPage`,
below), moving between the two by reparenting, so it announces
`close-requested` / `dock-toggle-requested` and takes what it can't know —
whether the session could open a file in its editor, how to say something to
the terminal, what forgetting a record means — as injected callbacks.

A picture is a blob (split-service spec §3.23, PR-2.7): its preview is
fetched from the service — `GET /api/blob?kind=file` for a path on its
machine, `kind=remote` for a URL the service downloads — through
`pictures.fetch` into this device's blob cache, and decoded from there; the
lightbox fetches it the same way. *session_key* names the session asking
(its id, or its handle), which the service confines a path by (D38).

A row is a preview, and a preview is not a full-size decode: `pictures`
scales while decoding so a hundred screenshots cost a column's worth of
memory rather than a screenshot's worth each, and rows fill one at a time
from the idle loop so a panel opening on a long session appears at once and
fills newest-first instead of freezing on ninety-nine decodes.

The list is a record of what the session saw, not a claim about what is
still there. A file that has been deleted keeps its row and draws a stand-in
— that is the honest answer, and the path in the tooltip is often the whole
reason someone opened the panel.
"""

from __future__ import annotations

import os
import shutil
import threading
import uuid
from collections.abc import Callable
from pathlib import Path

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from . import apilink, blobcache, contextmenu, editorfiles, pictures, scrolling, weakly  # noqa: E402
from .attachrecords import Attachment, save_name  # noqa: E402
from .i18n import _  # noqa: E402

# How wide the panel rides over the terminal. Wide enough that a screenshot
# is recognizable, narrow enough to leave the terminal readable underneath.
# Docked it is a floor rather than a width — the strip's divider gives the
# page whatever it is dragged to, and a picture column narrower than this
# stops being one (the PR page's _MIN_PAGE_WIDTH plays the same part). The
# floor is the *view's* own size request, set by whoever builds it
# (TerminalTab._ensure_attachments_panel), and it rides the reparent into a
# page — AttachmentsPage asks for nothing on its own account, as ComposerPage
# doesn't either.
PANEL_WIDTH = 280
# The tallest a preview grows. A portrait phone screenshot would otherwise
# be a whole panel's worth of one picture.
_THUMB_HEIGHT = 200


class AttachmentsView(Gtk.Box):
    """The panel widget itself (see module docstring).

    *open_image(attachment, key, navigate)* shows one picture: the host has
    the lightbox's editor gating in hand, and *key* is the record's (a path
    on the service's machine or a URL), which the host's lightbox fetches. *navigate* is the
    arrow-key hook the lightbox drives with -1/+1 to walk this list's images
    (see `_navigate_from`). Only image rows go through it; a file row's
    activation stays in the panel, which launches the desktop's default
    handler (see `open`). *forget(key)* drops a
    record from the session's list, and *notify(message)* is where the
    things that can only be said in words go (the terminal's feed_message).
    *toast(message)* says a saved file has landed.
    """

    __gsignals__ = {
        "close-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # The chrome's dock/float toggle; what docking means is the host's
        # business, like every other signal here.
        "dock-toggle-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(
        self,
        open_image: Callable[[Attachment, str, Callable[[int], None]], None],
        forget: Callable[[str], None],
        notify: Callable[[str], None],
        session_key: Callable[[], str] = lambda: "",
        toast: Callable[[str], None] = lambda _message: None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("attachments-panel")
        self._open_image = open_image
        self.session_key = session_key
        self._forget = forget
        self._notify = notify
        self._toast = toast
        self._records: dict[str, Attachment] = {}
        self._rows: dict[str, _Row] = {}
        # Rows built but not yet decoded, oldest first, and the idle that
        # works through them (0 when none is armed).
        self._pending: list[_Row] = []
        self._fill_source = 0
        # Whether the list is following the bottom edge — true until someone
        # scrolls up off it, and true again when they come back down — and
        # the idle that re-parks it there (0 when none is armed).
        self._stuck = True
        self._pin_source = 0
        # The context menu last opened and the row it is for (`popup_menu`).
        self._menu_ref: Callable[[], Gtk.Popover | None] | None = None
        self._menu_key = ""

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.add_css_class("attachments-header")
        title = Gtk.Label(label=_("Attachments"), xalign=0.0, hexpand=True)
        title.add_css_class("heading")
        header.append(title)
        self._dock_btn = Gtk.Button()
        self._dock_btn.add_css_class("flat")
        weakly.connect_fn(
            self._dock_btn, "clicked", self, lambda view, _btn: view.emit("dock-toggle-requested")
        )
        header.append(self._dock_btn)
        close = Gtk.Button(
            icon_name="window-close-symbolic",
            tooltip_text=_("Close the attachments panel"),
        )
        close.add_css_class("flat")
        weakly.connect_fn(close, "clicked", self, lambda view, _btn: view.emit("close-requested"))
        header.append(close)
        self.append(header)

        self._list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._list.add_css_class("attachments-list")
        scroller = Gtk.ScrolledWindow(child=self._list, vexpand=True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scroller = scroller
        vadj = scroller.get_vadjustment()
        weakly.connect(vadj, "value-changed", self._on_scrolled)
        # The list grows two ways — a picture lands, or a row that was
        # waiting its turn finally decodes and stops being a caption's worth
        # of height — and both come through as a taller `upper`. Following
        # that rather than the appends alone is what keeps a panel filling in
        # the background from creeping off the bottom of itself.
        weakly.connect(vadj, "notify::upper", self._on_grown)
        self._stack = Gtk.Stack(vexpand=True)
        self._stack.add_named(scroller, "list")
        self._stack.add_named(_empty_state(), "empty")
        self._stack.set_visible_child_name("empty")
        self.append(self._stack)

        # One action group for the whole panel rather than one per row: a
        # context menu is built per right-click and names its row by key,
        # which is the one thing a record is identified by anyway.
        actions = Gio.SimpleActionGroup()
        for name, handler in (
            ("open-with", self._on_open_with),
            ("show-folder", self._on_show_folder),
            ("copy", self._on_copy),
            ("forget", self._on_forget),
        ):
            action = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            weakly.connect(action, "activate", handler)
            actions.add_action(action)
        self.insert_action_group("attachments", actions)

        # Escape closes it, the way it closes the composer — but only from
        # inside: opening the panel deliberately leaves the keyboard in the
        # terminal (a gallery is for looking at, and what is typed while it
        # is up was typed at the agent), so this is the exit for someone who
        # tabbed into the rows.
        keys = Gtk.EventControllerKey()
        weakly.connect(keys, "key-pressed", self._on_key)
        self.add_controller(keys)

        self._docked = False
        self.set_docked(False)

    def _on_key(self, _controller, keyval: int, _keycode: int, _state) -> bool:
        if keyval != Gdk.KEY_Escape:
            return False
        self.emit("close-requested")
        return True

    # -- host ------------------------------------------------------------------

    def set_docked(self, docked: bool) -> None:
        """Dress the panel for its host: docked as a panel tab it is a pane
        and not a card raised over the terminal, so the floating shape goes —
        the rounded left corners, the fence along that edge, and the sliver of
        terminal showing through, all three hung off this class (app.py's
        _CSS). What it is *made of* doesn't change with the host: the app's
        own surface either way, so a panel dropped into a strip reads as the
        same panel moved rather than one that repainted itself on the way in.
        """
        self._docked = bool(docked)
        # Both icons are pictures of where the press puts the panel: the
        # dock glyph fills the frame's right pane, the undock glyph raises
        # that pane as a detached card. The composer draws the same pair on
        # its own edge (dock/undock-bottom), so the two overlays stay a
        # matched set.
        if self._docked:
            self.add_css_class("docked")
            self._dock_btn.set_icon_name("undock-right-symbolic")
            self._dock_btn.set_tooltip_text(
                _("Float the attachments panel over the terminal")
            )
        else:
            self.remove_css_class("docked")
            self._dock_btn.set_icon_name("dock-right-symbolic")
            self._dock_btn.set_tooltip_text(
                _("Dock the attachments panel beside the terminal")
            )

    def focus_list(self) -> None:
        """Put the keyboard on the newest picture — the last row, since this
        list runs oldest-first: on its face, one Enter from the lightbox.
        An empty list has only its scroller to offer."""
        row = self._list.get_last_child()
        if isinstance(row, _Row):
            row.focus_face()
        else:
            self._scroller.grab_focus()

    def has_focus_within(self) -> bool:
        root = self.get_root()
        focus = root.get_focus() if root is not None else None
        return focus is not None and (focus is self or focus.is_ancestor(self))

    # -- the list --------------------------------------------------------------

    def set_records(self, attachments: list[Attachment]) -> None:
        """Show *attachments*, keeping the rows already up.

        They arrive newest-first (`attachrecords` ranks and caps them that
        way) and are hung the other way up, so the newest is the bottom row —
        see the module docstring for why.

        Called on every sighting, so it diffs rather than rebuilds: a row
        whose key is still in the list keeps its widget, its decoded preview
        and its place in the scroll, and only the order and the labels are
        brought into line. A rebuild would throw away the scroll position and
        re-decode every picture each time a new one landed.
        """
        self._records = {one.key: one for one in attachments}
        for key in [key for key in self._rows if key not in self._records]:
            row = self._rows.pop(key)
            if key == self._menu_key and self._menu_ref is not None:
                contextmenu.close(self._menu_ref())  # its place is going
            self._list.remove(row)
        fresh: list[_Row] = []
        previous: _Row | None = None
        for one in reversed(attachments):
            row = self._rows.get(one.key)
            if row is None:
                row = _Row(one, self)
                self._rows[one.key] = row
                self._list.append(row)
                if row.needs_decode:
                    # A file row is born complete; only pictures wait their
                    # turn in the fill loop.
                    fresh.append(row)
            else:
                row.update(one)
            if row.get_prev_sibling() is not previous:
                # None puts it at the head, the oldest end; the tail is where
                # a new sighting of an image seen before belongs.
                self._list.reorder_child_after(row, previous)
            previous = row
        if fresh:
            # Queued newest-first, against the oldest-first order they were
            # built in: the bottom of the column is what the panel opens on,
            # so those are the previews worth decoding first.
            self._pending.extend(reversed(fresh))
            self._schedule_fill()
        self._stack.set_visible_child_name("list" if attachments else "empty")

    # -- following the bottom edge ---------------------------------------------

    def _on_scrolled(self, adj: Gtk.Adjustment) -> None:
        self._stuck = scrolling.at_bottom(
            adj.get_value(), adj.get_upper(), adj.get_page_size()
        )

    def _on_grown(self, _adj: Gtk.Adjustment, _pspec) -> None:
        """The list got taller — follow it down, but not from in here.

        A taller `upper` is announced from inside the viewport's own size
        allocation, and a value set during that allocation is a value the
        scroller has already finished laying out against: the adjustment
        reads as parked at the bottom while the column is still drawn where
        it was, and the next attempt to park it is the no-op that setting an
        adjustment to the value it already holds always is. So this only
        marks the intent, and the idle below — which runs after the frame,
        not inside it — is what moves the list.
        """
        if self._stuck and self._pin_source == 0:
            self._pin_source = GLib.idle_add(weakly.callback(self._pin_bottom))

    def _pin_bottom(self) -> bool:
        """Park the list on its newest row (the idle `_on_grown` arms)."""
        self._pin_source = 0
        if self._stuck:
            adj = self._scroller.get_vadjustment()
            adj.set_value(scrolling.bottom(adj.get_upper(), adj.get_page_size()))
        return GLib.SOURCE_REMOVE

    def _schedule_fill(self) -> None:
        if self._fill_source == 0:
            self._fill_source = GLib.idle_add(weakly.callback(self._fill_next))

    def _fill_next(self) -> bool:
        """Decode one waiting row, then hand the loop back.

        A hundred decodes in one go is a frozen window; one per idle turn is
        a panel that paints immediately and fills from the newest picture
        back, which is the end anyone opened the panel for and the end it is
        parked at.
        """
        self._fill_source = 0
        while self._pending:
            row = self._pending.pop(0)
            if row.get_parent() is None:
                continue  # struck off the list while it waited its turn
            row.load()
            break
        if self._pending:
            self._schedule_fill()
        return GLib.SOURCE_REMOVE

    # -- opening ---------------------------------------------------------------

    def open(self, one: Attachment) -> None:
        """A row was activated: a picture goes to the lightbox; any other
        file goes to whatever the desktop opens it with — the panel has no
        way to show a spreadsheet, and the default handler is what a
        double-click on the file anywhere else would do. On the service's
        machine that is the file itself (a local extra, §3.12); anywhere
        else it is this device's cached copy (`_with_file`, D51), through
        the app chooser when the copy's name says nothing this device
        trusts (`blobcache.copy_opens_by_default`, read off the copy that
        landed, so the choice and the copy's suffix are one decision)."""
        if one.kind == "image":
            # The lightbox floats over the window, which this panel is part of.
            navigate = weakly.fn(self, lambda view, step: view._navigate_from(one, step))
            self._open_image(one, one.key, navigate)
        elif apilink.is_local():
            self._with_file(one, AttachmentsView._launch_default)
        else:
            self._with_file(one, AttachmentsView._launch_copy)

    def _launch_copy(self, path: str) -> None:
        """This device's cached copy of a file row (D51): the default app
        when its name kept a suffix, the app chooser when it did not."""
        if blobcache.copy_opens_by_default(path):
            self._launch_default(path)
        else:
            self._launch(path)

    def _navigate_from(self, one: Attachment, step: int) -> None:
        """Open the image *step* rows away from *one* (the lightbox's arrow
        keys, -1 for the previous picture, +1 for the next). The stepping
        rules — pictures only, ends don't wrap — live in the GTK-free
        `editorfiles.gallery_step`, so all this does is read the rows for
        their order and open whatever it names. `open` builds a fresh
        lightbox, which (being one-at-a-time) replaces the one the arrow was
        pressed in."""
        key = editorfiles.gallery_step(self._ordered_entries(), one.key, step)
        target = self._records.get(key) if key is not None else None
        if target is not None:
            self.open(target)

    def _ordered_entries(self) -> list[tuple[str, str]]:
        """Every row as a `(kind, key)` pair in the order they hang — oldest
        at the top, newest at the bottom — the raw material
        `editorfiles.gallery_step` walks. Read off the live rows, the
        authority on both order and which records are still listed."""
        entries: list[tuple[str, str]] = []
        row = self._list.get_first_child()
        while row is not None:
            if isinstance(row, _Row):
                entries.append((row.attachment.kind, row.attachment.key))
            row = row.get_next_sibling()
        return entries

    def _with_file(self, one: Attachment, then: Callable[[AttachmentsView, str], None]) -> None:
        """Hand *then*, a method of this class, a file of this device's for *one*:
        the file itself on the service's machine (`_with_local_file`), this
        device's cached copy anywhere else (`_with_cached_copy`, D51)."""
        if apilink.is_local():
            self._with_local_file(one, then)
        else:
            self._with_cached_copy(one, then)

    def _with_cached_copy(self, one: Attachment, then: Callable[[AttachmentsView, str], None]) -> None:
        """A client that is not `local` (D51): *one* fetched into the blob
        cache and *then* handed the copy, which is this device's own file.
        A picture is the blob the lightbox shows (`fetch_image`); any other
        file is asked for whole (`blobcache.fetch_file`: the service
        serves it only when this session's agent named it, and the copy
        goes to an app, never to a decoder). A file the service will not
        serve, or that is gone, is said out loud. Only a picture or a
        document goes to an app at all (`blobcache.hands_to_an_app`,
        PR-3.0 item 6): anything else is said out loud, and not fetched."""
        if not _copy_may_open(one):
            self._notify(_not_a_document(one))
            return

        def fetched(self: AttachmentsView, path: Path | None, error: str | None) -> None:
            if self.get_root() is None:
                return  # the panel went away while the fetch ran
            if path is None:
                self._notify(_not_fetched(one, error))
                return
            if not blobcache.hands_to_an_app(path):
                # A web image of a type the copy's name could not say
                # (`.img`): no app is handed a file it cannot tell.
                self._notify(_not_a_document(one))
                return
            then(self, str(path))

        self._fetch_copy(one, self.session_key(), weakly.fn(self, fetched))

    def _fetch_copy(
        self, one: Attachment, session: str, landed: Callable[[Path | None, str | None], None]
    ) -> None:
        """Fetch *one* into this device's blob cache and hand *landed* the
        copy, or why there is none.

        A fresh ask every time, as the lightbox and the editor's image page
        make: `pictures.fetch` answers from its table otherwise, so a file
        rewritten on the service would open as it was, and one refusal (a
        click before the service's scan had the record) would stand for
        the app's run. The blob's tag makes an unchanged file a 304."""
        pictures.forget(one.key)
        if one.kind == "image":
            pictures.fetch(one.key, landed, session=session)
        else:
            pictures.fetch(
                one.key, landed, fetcher=lambda: blobcache.fetch_file(one.key, session), session=session
            )

    # -- saving ----------------------------------------------------------------

    def save(self, one: Attachment, copy_suffix: str = "") -> None:
        """A row's save button: ask where on this device *one* goes, then
        download it there. Any kind of file, unlike Open With…: nothing is
        run or opened, and the person has named the place. *copy_suffix* is
        the type its preview turned out to be, for a web image whose address
        has none."""
        dialog = Gtk.FileDialog(title=_("Save attachment"), initial_name=save_name(one, copy_suffix))
        root = self.get_root()
        parent = root if isinstance(root, Gtk.Window) else None

        # Read now: the tab, which knows it, can go while the chooser is up.
        session = self.session_key()

        # Kept until the chooser answers, and `_save_to` until the file is
        # written: a download the person asked for outlives a closed panel.
        def picked(dialog: Gtk.FileDialog, result) -> None:
            try:
                dest = dialog.save_finish(result).get_path()
            except GLib.Error:
                return  # cancelled
            if dest is None:
                self._notify(_("couldn't save that file: that place isn't a folder on this computer"))
                return
            self._save_to(one, session, dest)

        dialog.save(parent, None, weakly.landing(picked))

    def _save_to(self, one: Attachment, session: str, dest: str) -> None:
        """Fetch *one* and write it at *dest*, a path of this device's."""

        def written(error: str | None) -> bool:
            if error is None:
                self._toast(_("Saved {name}").format(name=os.path.basename(dest)))
            else:
                self._notify(_("couldn't save that file: {reason}").format(reason=error))
            return GLib.SOURCE_REMOVE

        def fetched(path: Path | None, error: str | None) -> None:
            if path is None:
                self._notify(_not_fetched(one, error))
                return
            args = (path, dest, weakly.landing(written))
            threading.Thread(target=_write_copy, args=args, name="attachment-save", daemon=True).start()

        self._fetch_copy(one, session, weakly.landing(fetched))

    def _with_local_file(self, one: Attachment, then: Callable[[AttachmentsView, str], None]) -> None:
        """Hand *then* a real file for *one*, downloading it if it is remote.

        A record keeps the URL an image came from, never the cache copy it
        landed in (those are pruned after a day), so everything that wants a
        file — the lightbox, another app — comes through here and gets one
        that exists right now. A local file that has since been deleted, and
        a download that fails, are both said out loud: the row is still
        there, so silence would read as a click that did nothing.

        Only a `local` client comes here (every caller is a local extra,
        gated on `apilink.is_local`): the `isfile` below reads this device's
        disk for a path of the service's, which is the same file only then.
        """
        if not apilink.is_local():
            return
        if not one.remote:
            if not os.path.isfile(one.key):
                self._notify(_gone(one))
                return
            then(self, one.key)
            return

        def landed(self: AttachmentsView, path: Path | None, error: str | None) -> None:
            if self.get_root() is None:
                return  # the panel went away while the download ran
            if path is None:
                self._notify(
                    _("couldn't download that image: {reason}").format(
                        reason=error or one.key
                    )
                )
                return
            then(self, str(path))

        pictures.fetch(one.key, weakly.fn(self, landed))

    # -- the context menu ------------------------------------------------------

    def popup_menu(self, row: _Row, one: Attachment, x: float, y: float) -> None:
        """The right-click menu for *one*, pointing at where it was clicked."""
        menu = Gio.Menu()
        # Open With… is there for every client: the file itself on the
        # service's machine, this device's cached copy anywhere else (D51)
        # when it is a picture or a document (`blobcache.DOCUMENT_SUFFIXES`,
        # PR-3.0 item 6; anything else has no row, hidden, not greyed out).
        # The file manager is a local extra (§3.12): there is no folder on
        # this device to show, so the item is left out, not greyed out.
        if apilink.is_local() or _copy_may_open(one):
            menu.append_item(_item(_("Open With…"), "attachments.open-with", one.key))
        if apilink.is_local() and not one.remote:
            # A remote image's own folder is the download cache, which is
            # nobody's idea of where that picture lives.
            menu.append_item(_item(_("Show in Folder"), "attachments.show-folder", one.key))
        menu.append_item(
            _item(
                _("Copy Address") if one.remote else _("Copy Path"),
                "attachments.copy",
                one.key,
            )
        )
        removal = Gio.Menu()
        # No confirm: this drops one record from a list, never a file, and
        # the next time the session shows that picture it comes back.
        removal.append_item(_item(_("Remove From List"), "attachments.forget", one.key))
        menu.append_section(None, removal)

        popover = Gtk.PopoverMenu.new_from_model(menu)
        self._menu_ref, self._menu_key = weakly.ref(popover), one.key
        contextmenu.popup_at(popover, row, x, y)

    def _on_open_with(self, _action, target: GLib.Variant) -> None:
        one = self._records.get(target.get_string())
        if one is not None:
            self._with_file(one, AttachmentsView._launch)

    def _launch(self, path: str) -> None:
        launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(path))
        launcher.set_always_ask(True)  # "another app": always show the chooser
        launcher.launch(self.get_root(), None, _launched)

    def _launch_default(self, path: str) -> None:
        """Open *path* in the desktop's default handler (a file row's
        activation) — no chooser, unless nothing claims the type."""
        launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(path))
        launcher.launch(self.get_root(), None, _launched)

    def _on_show_folder(self, _action, target: GLib.Variant) -> None:
        one = self._records.get(target.get_string())
        if one is None or one.remote or not apilink.is_local():
            return
        if not os.path.exists(one.key):
            self._notify(_gone(one))
            return
        launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(one.key))
        launcher.open_containing_folder(self.get_root(), None, None)

    def _on_copy(self, _action, target: GLib.Variant) -> None:
        self.get_clipboard().set(target.get_string())

    def _on_forget(self, _action, target: GLib.Variant) -> None:
        self._forget(target.get_string())


class _Row(Gtk.Box):
    """One attachment in the list: a preview with its one-line label under
    it, or — for a file that isn't a picture — a file-type icon beside the
    bare file name, with the path kept for the tooltip.

    The face is a button, not a box with a click controller: a button is
    what gets the focus ring, the keyboard activation and the hover feedback
    for free. The right-click gesture is the whole row's — GtkButton only
    ever claims the primary one. Beside the face, in a window that is not on
    the service's machine, is the button that saves the file to this one.
    """

    __gtype_name__ = "CollinsAttachmentRow"

    def __init__(self, one: Attachment, view: AttachmentsView) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._face = Gtk.Button(hexpand=True)
        self._face.add_css_class("flat")
        self._face.add_css_class("attachment-row")
        self._copy_suffix = ""  # the preview's, once it has landed
        self._view_ref = weakly.ref(view)
        self._one = one
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._slot.add_css_class("attachment-thumb")
        # The slot wears a chip border once it has a face (.filled — a border
        # around a still-empty slot would draw as a stray hairline while the
        # row waits its turn to decode), and clips its child to the border's
        # rounded corners: a picture doesn't round itself. A chip hugs what
        # is in it rather than stretching to the row: previews decode at the
        # panel's floor width and a picture never upscales, so a stretched
        # slot frames its own margins the moment it has a border to show
        # where it ends.
        self._slot.set_halign(Gtk.Align.START)
        self._slot.set_overflow(Gtk.Overflow.HIDDEN)
        box.append(self._slot)
        self._label = Gtk.Label(xalign=0.0)
        self._label.set_ellipsize(Pango.EllipsizeMode.END)
        self._label.add_css_class("attachment-caption")
        box.append(self._label)
        self._face.set_child(box)
        self.append(self._face)
        self._save_btn = Gtk.Button(
            icon_name="document-save-symbolic",
            tooltip_text=_("Save to this computer"),
            valign=Gtk.Align.CENTER,
        )
        self._save_btn.add_css_class("flat")
        self.append(self._save_btn)
        if not self.needs_decode:
            # A file row's face is an icon and a name — built here rather
            # than in the fill loop, since there is nothing to decode and no
            # reason for the row to stand empty even one idle turn.
            self._slot.append(self._file_face(one))
            self._slot.add_css_class("filled")
        weakly.connect_fn(self._face, "clicked", self, lambda row, _btn: row._view.open(row._one))
        weakly.connect_fn(
            self._save_btn, "clicked", self, lambda row, _btn: row._view.save(row._one, row._copy_suffix)
        )
        right_click = Gtk.GestureClick(button=3)
        weakly.connect(right_click, "pressed", self._on_right_click)
        self.add_controller(right_click)
        self.update(one)

    @property
    def _view(self) -> AttachmentsView | None:
        return self._view_ref()

    @property
    def attachment(self) -> Attachment:
        """The record this row currently stands for (the panel reads it back
        to order the gallery for the lightbox's arrow keys)."""
        return self._one

    @property
    def needs_decode(self) -> bool:
        """Whether this row is waiting on the fill loop for its preview —
        only picture rows decode anything."""
        return self._one.kind == "image"

    def focus_face(self) -> None:
        self._face.grab_focus()

    def update(self, one: Attachment) -> None:
        """Re-label the row for a fresh sighting of the same attachment —
        the picture (or the file the icon names) is the same file, so the
        slot is left alone."""
        self._one = one
        # For the files of another machine. On the service's own there is no
        # button, a web image's row included: Show in Folder has the files,
        # and the image is on the web (Copy Address, Open With…).
        self._save_btn.set_visible(not apilink.is_local())
        if one.kind == "image":
            self._label.set_label(one.label)
            # The label is one ellipsized line, so the tooltip carries it
            # whole, over the path or URL it came from — which is half of
            # what anyone opens this panel to find. Plain text, never
            # markup: a caption is agent output and a path is whatever the
            # file system holds.
            self._face.set_tooltip_text(
                one.key if one.key == one.label else f"{one.label}\n{one.key}"
            )
            return
        # A file row already prints its name in the slot, so the label under
        # it is reserved for words somebody actually wrote — the delivery's
        # caption, or the line it was mentioned on — and stays out of the
        # layout when there are none. The tooltip's job here is the path
        # (the name alone doesn't say *which* report.pdf), plus the caption
        # whole when the one-line label may have cut it short.
        caption = one.caption or one.context
        self._label.set_label(caption or "")
        self._label.set_visible(bool(caption))
        self._face.set_tooltip_text(f"{caption}\n{one.key}" if caption else one.key)

    def _file_face(self, one: Attachment) -> Gtk.Widget:
        """The icon-and-name line a non-picture file shows in place of a
        preview. The icon comes from the name's content type — guessed, not
        sniffed: the row must draw the same whether the file still exists,
        and the shape is all it is here to say."""
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.add_css_class("attachment-file")
        content_type, _sure = Gio.content_type_guess(one.filename, None)
        icon = Gtk.Image.new_from_gicon(
            Gio.content_type_get_symbolic_icon(content_type)
        )
        box.append(icon)
        name = Gtk.Label(label=one.filename, xalign=0.0)
        # Middle, not end: a name's tail is its extension, which is the half
        # that says what kind of thing this is.
        name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        box.append(name)
        return box

    def load(self) -> None:
        """Decode the preview (see AttachmentsView._fill_next for the when).

        The blob is fetched from the service first (a URL downloaded by the
        service), and both halves may take a moment, so the row stands empty
        until it lands — its label is up from the start, which is what the
        row is mostly read for.
        """
        pictures.fetch(self._one.key, weakly.callback(self._landed), session=self._view.session_key())

    def _landed(self, path: Path | None, error: str | None) -> None:
        if self.get_parent() is None:
            return  # struck off the list while the download ran
        self._copy_suffix = path.suffix if path is not None else ""
        self._show(
            pictures.thumbnail(path, PANEL_WIDTH, _THUMB_HEIGHT)
            if path is not None
            else None,
            error=error,
        )

    def _show(self, paintable, error: str | None = None) -> None:
        """Put the decoded preview in the slot, or a stand-in in its place."""
        old = self._slot.get_first_child()
        while old is not None:
            self._slot.remove(old)
            old = self._slot.get_first_child()
        self._slot.add_css_class("filled")
        if paintable is None:
            self._slot.append(_missing(error, remote=self._one.remote))
            return
        picture = pictures.BoundedPicture(paintable, max_height=_THUMB_HEIGHT)
        self._slot.append(picture)

    def _on_right_click(self, gesture: Gtk.GestureClick, _n, x: float, y: float) -> None:
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._view.popup_menu(self, self._one, x, y)


class AttachmentsPage(Adw.Bin):
    """The attachments panel as a dock panel page (panelstrip's PanelPage).

    `ComposerPage` on the other axis, and thinner: a wrapper around the one
    *live* `AttachmentsView`, which docking reparents rather than rebuilds,
    so the previews already decoded and the place the list was scrolled to
    ride along. It lands beside the terminal by default, which is usually a
    strip a pull request is already open in — a session's pictures and the
    PR they are going into, side by side.

    `page_state` persists the placement and nothing else: the list itself is
    the session's (state.json), so a restored page is filled from there
    rather than from the layout.

    *on_closed(page)* fires when the tab really closes (the strip's
    `page_closed` hook — an X, a bulk close, the panel's own close button
    routed through the dock), while the view is still inside: the host takes
    it back to the overlay it was raised in, which is where the handle
    expects to find it.
    """

    page_kind = "attachments"

    def __init__(
        self, view: AttachmentsView, on_closed: Callable[[AttachmentsPage], None]
    ) -> None:
        super().__init__()
        self._on_closed = on_closed
        self.set_child(view)

    def take_view(self) -> AttachmentsView:
        """Detach and return the live view (undock, or close-time rescue)."""
        view = self.get_child()
        self.set_child(None)
        return view

    # -- PanelPage protocol ----------------------------------------------------

    def page_title(self) -> str:
        return _("Attachments")

    def page_icon(self) -> str | None:
        return "mail-attachment-symbolic"

    def grab_page_focus(self) -> None:
        view = self.get_child()
        if view is not None:
            view.focus_list()

    def page_busy(self) -> bool:
        # Closing loses nothing at all: the list belongs to the session, not
        # to the panel, and the handle raises the same one straight back.
        return False

    def apply_settings(self, settings: dict) -> None:
        # No-op where n/a, per the protocol. Nothing here is settings-driven:
        # the panel draws in the app font and in the terminal's own colors,
        # which reach it through the display-wide provider that sets them.
        pass

    def page_state(self) -> dict:
        return {"kind": "attachments"}

    def page_closed(self) -> None:
        self._on_closed(self)


def _copy_may_open(one: Attachment) -> bool:
    """Whether this device's cached copy of *one* may go to a desktop app
    (PR-3.0 item 6): a web image (its copy is named by its content type,
    checked again when it lands), or a file whose own suffix is on
    `blobcache.DOCUMENT_SUFFIXES`."""
    if one.remote:
        return one.kind == "image"
    return blobcache.hands_to_an_app(one.key)


def _write_copy(copy: Path, dest: str, landed: Callable[[str | None], bool]) -> None:
    """Copy the cache's *copy* to *dest* (a thread's work), then *landed*
    with what went wrong, or None. The bytes alone: the new file has this
    device's default mode, never an executable one. Written beside *dest*
    and moved into place, so a copy that fails leaves no half a file and
    whatever was there before."""
    error = None
    partial = os.path.join(os.path.dirname(dest), f".{uuid.uuid4().hex}.part")
    try:
        shutil.copyfile(copy, partial)
        os.replace(partial, dest)
    except OSError as err:
        error = str(err)
        try:
            os.unlink(partial)
        except OSError:
            pass
    GLib.idle_add(landed, error, priority=GLib.PRIORITY_DEFAULT)


def _not_fetched(one: Attachment, error: str | None) -> str:
    """What to say when the service did not hand *one* over."""
    words = (
        _("couldn't download that image: {reason}")
        if one.kind == "image"
        else _("couldn't fetch that file: {reason}")
    )
    return words.format(reason=error or one.key)


def _not_a_document(one: Attachment) -> str:
    """What to say when a file is no picture or document this device hands
    an app from another machine's (PR-3.0 item 6)."""
    return _("only pictures and plain documents open from the service's machine: {path}").format(
        path=one.key
    )


def _gone(one: Attachment) -> str:
    """What to say for a local record whose file has since been deleted —
    worded for what the row is, since "image" aimed at a report reads as
    the wrong row having been clicked."""
    if one.kind == "image":
        return _("that image isn't on disk any more: {path}").format(path=one.key)
    return _("that file isn't on disk any more: {path}").format(path=one.key)


def _missing(error: str | None, remote: bool) -> Gtk.Widget:
    """What stands in for a picture that isn't there: the record is a log of
    what the session saw, so the row stays and says why it can't show it."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    box.add_css_class("attachment-standin")
    icon = Gtk.Image.new_from_icon_name("image-missing-symbolic")
    icon.add_css_class("dim-label")
    box.append(icon)
    label = Gtk.Label(
        label=_("Couldn't be downloaded") if remote else _("No longer on disk"),
        xalign=0.0,
    )
    label.set_ellipsize(Pango.EllipsizeMode.END)
    label.add_css_class("dim-label")
    box.append(label)
    if error:
        box.set_tooltip_text(error)
    return box


def _empty_state() -> Gtk.Widget:
    """What a session that has shown nothing yet has to say for itself. The
    panel is offered before there is anything in it on purpose — a gallery
    nobody can find until it is already full is a gallery nobody finds."""
    box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=6,
        valign=Gtk.Align.CENTER,
        halign=Gtk.Align.CENTER,
    )
    box.add_css_class("attachments-empty")
    icon = Gtk.Image.new_from_icon_name("image-x-generic-symbolic")
    icon.set_pixel_size(32)
    icon.add_css_class("dim-label")
    box.append(icon)
    title = Gtk.Label(label=_("No attachments yet"))
    title.add_css_class("heading")
    box.append(title)
    subtitle = Gtk.Label(label=_("Pictures and files this session shares collect here."))
    subtitle.set_wrap(True)
    subtitle.set_justify(Gtk.Justification.CENTER)
    subtitle.add_css_class("dim-label")
    box.append(subtitle)
    return box


def _item(label: str, action: str, key: str) -> Gio.MenuItem:
    """A menu item aimed at one record. The key travels as a target value
    rather than in a detailed action string, which would have to be quoted
    around a path nobody here chose."""
    item = Gio.MenuItem.new(label, None)
    item.set_action_and_target_value(action, GLib.Variant("s", key))
    return item


def _launched(launcher: Gtk.FileLauncher, result) -> None:
    try:
        launcher.launch_finish(result)
    except GLib.Error:
        pass  # no handler, or the user dismissed the chooser
