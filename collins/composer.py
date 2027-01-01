# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The composer: a GUI prompt box for the agent's terminal.

A `ComposerView` is an optionally spell-checked multi-line text box under
a button row that reads left to right as close (floating only), dock, then
attach and Send — chrome at one end, composing at the other — everything
the CLI's own input box isn't when a prompt outgrows one line. It owns no
terminal plumbing at all: it
announces ``send-requested`` / ``close-requested`` and its host
(terminal.py's overlay or a dock panel page) decides what those mean — cut
text out of the CLI's box on the way in, type it back or submit it on the
way out. It is also a drop target in its own right — files and raw images
land as mentions, and images earn a strip of preview thumbnails over the
text — and a paste of the same two payloads (an image copied off a
screenshot tool or a browser, files copied in a file manager) lands the
same way; both through injected provider callbacks, so the view itself
stays host-agnostic.

libspelling is optional — unlike GtkSourceView (which the spell-check
adapter is built for, and which stays a hard dependency): without the
typelib — or with a typelib whose shared library is missing — the composer
still works, just without squiggles or the spell-check context menu. The
`.deb` and the AUR package recommend it, so in practice only a
deliberately slimmed install runs without it.

The box matches the terminal's font on purpose: the text is going to *be*
terminal text a moment later, and a composer drawn in the UI font would read
as a different place rather than a better view of the same one.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

try:
    gi.require_version("Spelling", "1")
    from gi.repository import Spelling
except (ValueError, ImportError):
    Spelling = None

from . import (  # noqa: E402
    animatedimage,
    apilink,
    composerkeys,
    dropimages,
    editorfiles,
    growbox,
    pictures,
    remoteuploads,
    weakly,
)
from .api import protocol  # noqa: E402
from .editor import GtkSource  # noqa: E402
from .i18n import _, ngettext  # noqa: E402
from .lightbox import show_image  # noqa: E402

# The prview composer's "grows with the text, then scrolls" bounds, a little
# taller: prompts run longer than PR comments.
_MIN_CONTENT_HEIGHT = 64
_MAX_CONTENT_HEIGHT = 240

_ESCAPE_KEYVAL = 0xFF1B  # GDK_KEY_Escape

# Preview thumbnails: small enough that a handful sit in one row over the
# text view, big enough to tell two screenshots apart.
_THUMB_SIZE = 64


class ComposerView(Gtk.Box):
    """The composer widget itself, host-agnostic (see module docstring).

    *pick_attach* is the attach button's click, injected by the host because
    picking a file needs the session's cwd and provider — the pick lands
    back here through `insert_mention`.

    *file_reference* names a path the way the session's provider would
    mention it (None for a name it refuses), and *notify* is where drop
    problems are reported (the terminal's feed_message) — both injected for
    the same reason as *pick_attach*: the view is a drop target of its own
    (it doesn't sit over the terminal once docked), but stays GTK-only with
    no provider knowledge.

    *model_popover* is the model menu (modelmenu), shown on a button in the
    send row; None — a provider with no model to choose — leaves the row
    without one. Over a running session it is the switch menu, wired by the
    host to post the switch to the chat, and the button names the session's
    current model when the host pushes it (`set_model_name`, off the same
    transcript read as the footer's label); on the new-chat screen it is the
    launch picker, and the label is the pick. *model_tooltip* is the
    button's tooltip, the switch menu's wording by default.

    *effort_popover* and *effort_tooltip* are the same pair for the effort
    menu, on a button right after the model's: the level the session last
    answered at (`set_effort_name`) over a running session, the launch pick
    on the new-chat screen. None leaves the row without one.
    """

    __gsignals__ = {
        "send-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "close-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # The chrome's dock/float toggle; what docking means is the host's
        # business, like every other signal here.
        "dock-toggle-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # The buffer changed — typed into, pasted, seeded, emptied. What a
        # host that keeps the draft on disk (the new-chat screen) listens
        # to; the terminal's overlay never needs it and never connects.
        "text-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # The same, for a change a person made: a key, a paste, a drop, a
        # correction. Not one the window makes by itself (`_own_edit`).
        "edited": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(
        self,
        pick_attach: Callable[[], None],
        file_reference: Callable[[str], str | None],
        notify: Callable[[str], None],
        model_popover: Gtk.Popover | None = None,
        chrome: bool = True,
        model_tooltip: str | None = None,
        effort_popover: Gtk.Popover | None = None,
        effort_tooltip: str | None = None,
        upload_session: Callable[[], str | None] = lambda: None,
        image_session: Callable[[], str] = lambda: "",
        toast: Callable[[str], None] | None = None,
    ) -> None:
        """*upload_session* names the session a drop or paste is uploaded
        for (None: no id yet, the service's pending directory, D37), and
        *image_session* the one a preview's blob is asked for (D38): the
        host's, read at each drop (PR-2.7). *toast* is where a drop a service
        that takes no upload refuses is said (D5); *notify* when None.

        *chrome* is the close and dock/float pair at the row's left — the
        stand-in's controls, for a composer raised over a terminal it can
        lower itself back into. False leaves them out: on the new-chat
        screen the composer *is* the page, with nothing to close into or
        dock beside, and Escape means nothing there either."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class("composer-panel")
        self._enter_sends = True
        self._spell_click = True
        self._chrome = bool(chrome)
        self._font_provider: Gtk.CssProvider | None = None
        self._file_reference = file_reference
        self._toast = toast or notify
        self._notify = notify
        self._upload_session = upload_session
        self._image_session = image_session

        self._buffer = GtkSource.Buffer()
        self._own_edits = 0  # programmatic sets under way (`_own_edit`)
        weakly.connect(self._buffer, "changed", self._on_changed, drop=True)
        # No language, no brackets: this is prose bound for a prompt, and
        # the one GtkSource behavior wanted from the buffer is that
        # libspelling's adapter is built for it.
        self._buffer.set_highlight_matching_brackets(False)
        # No style scheme either. A GtkSource.Buffer starts out on "classic",
        # a light scheme, and the view paints its own text from it — black
        # glyphs on a dark card, in dark mode, whatever the app's colors say.
        # A scheme is for code the buffer is highlighting; with none set the
        # box takes the theme's own view colors like every other text box in
        # the app, which is what a prompt should be drawn in. Spell-check
        # squiggles don't come from the scheme, so they survive it.
        self._buffer.set_style_scheme(None)
        self._view = GtkSource.View(buffer=self._buffer)
        self._view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._view.set_monospace(True)
        self._view.set_top_margin(6)
        self._view.set_bottom_margin(6)
        self._view.set_left_margin(8)
        self._view.set_right_margin(8)
        self._view.set_accepts_tab(False)

        self._adapter = None
        if Spelling is not None:
            try:
                adapter = Spelling.TextBufferAdapter.new(
                    self._buffer, Spelling.Checker.get_default()
                )
            except GLib.Error:
                # The typelib can be installed without the shared library it
                # references (GitHub's ubuntu runners ship exactly that), and
                # nothing loads the library until this first call. Same
                # degrade as no typelib at all: a plain text box.
                pass
            else:
                self._adapter = adapter
                self._view.set_extra_menu(adapter.get_menu_model())
                self._view.insert_action_group("spelling", adapter)
                adapter.set_enabled(True)
                # The corrections menu follows the insertion cursor, which a
                # right-click doesn't move -- so aim it by hand, in the
                # CAPTURE phase, before the text view claims the press and
                # pops the menu it has already built.
                #
                # Only where the adapter can be told to rebuild on the spot,
                # though. update_corrections() arrived in libspelling 0.4;
                # 0.2 (Ubuntu 24.04, which the PPA builds for) has only the
                # 100ms timeout off "cursor-moved", which lands after the
                # menu is already up. Moving the caret there would leave the
                # menu stale rather than merely mis-aimed -- worse than the
                # bug -- so those installs keep the behavior they have.
                if hasattr(adapter, "update_corrections"):
                    secondary = Gtk.GestureClick()
                    secondary.set_button(Gdk.BUTTON_SECONDARY)
                    secondary.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
                    weakly.connect(secondary, "pressed", self._on_secondary_press)
                    self._view.add_controller(secondary)

        keys = Gtk.EventControllerKey()
        weakly.connect(keys, "key-pressed", self._on_key)
        self._view.add_controller(keys)
        # Every way of pasting — Ctrl+V, Shift+Insert, the context menu —
        # arrives as this one signal, ahead of the view's own text-only
        # handler (see _on_paste).
        weakly.connect(self._view, "paste-clipboard", self._on_paste)

        # Image previews ride above the text view: a row of square thumbs
        # for dropped images, hidden until the first one lands. Their own
        # scroller so a long run of drops slides sideways instead of
        # stretching the width-clamped overlay.
        self._thumb_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._thumb_box.add_css_class("composer-thumbs")
        self._thumb_scroller = Gtk.ScrolledWindow(child=self._thumb_box)
        self._thumb_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self._thumb_scroller.set_visible(False)
        self.append(self._thumb_scroller)

        scroller = Gtk.ScrolledWindow(child=self._view)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_has_frame(True)
        scroller.set_min_content_height(_MIN_CONTENT_HEIGHT)
        scroller.set_max_content_height(_MAX_CONTENT_HEIGHT)
        scroller.set_propagate_natural_height(True)
        self._scroller = scroller
        # A restored draft grows the box on the frame it lands, not when
        # GTK's own layout gets round to it (growbox).
        self._height_hold = growbox.HeightHold(
            self._view, scroller, _MIN_CONTENT_HEIGHT, _MAX_CONTENT_HEIGHT
        )
        self.append(scroller)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        close = Gtk.Button(
            icon_name="window-close-symbolic",
            tooltip_text=_("Close composer and keep the text in the terminal"),
        )
        close.add_css_class("flat")
        weakly.connect_fn(close, "clicked", self, lambda view, _btn: view.emit("close-requested"))
        self._close_btn = close
        row.append(close)
        self._dock_btn = Gtk.Button()
        self._dock_btn.add_css_class("flat")
        weakly.connect_fn(
            self._dock_btn, "clicked", self, lambda view, _btn: view.emit("dock-toggle-requested")
        )
        self._dock_btn.set_visible(self._chrome)
        row.append(self._dock_btn)
        self._spacer = Gtk.Box(hexpand=True)
        row.append(self._spacer)
        self._row = row
        # Where the next add_row_option lands: after the chrome, then after
        # the option before it, so options read in the order they were added.
        self._last_option: Gtk.Widget = self._dock_btn
        # The model picker sits with the composing half of the row: choosing
        # what answers the prompt is part of writing it. The button wears the
        # session's current model as its label (set_model_name).
        self._model_btn: Gtk.MenuButton | None = None
        if model_popover is not None:
            self._model_btn = Gtk.MenuButton(popover=model_popover)
            self._model_btn.set_always_show_arrow(True)
            self._model_btn.add_css_class("flat")
            self._model_btn.set_tooltip_text(
                model_tooltip or _("Switch the model for this session")
            )
            row.append(self._model_btn)
            self.set_model_name(None)
        # The effort picker rides right after it: the two dials on what
        # answers the prompt, side by side, as the footer shows them.
        self._effort_btn: Gtk.MenuButton | None = None
        if effort_popover is not None:
            self._effort_btn = Gtk.MenuButton(popover=effort_popover)
            self._effort_btn.set_always_show_arrow(True)
            self._effort_btn.add_css_class("flat")
            self._effort_btn.set_tooltip_text(
                effort_tooltip or _("Switch the effort level for this session")
            )
            row.append(self._effort_btn)
            self.set_effort_name(None)
        attach = Gtk.Button(
            icon_name="mail-attachment-symbolic",
            tooltip_text=_("Attach file"),
        )
        attach.add_css_class("flat")
        attach.connect("clicked", lambda *_a: pick_attach())
        row.append(attach)
        send = Gtk.Button(label=_("Send"))
        send.add_css_class("suggested-action")
        weakly.connect_fn(
            send, "clicked", self, lambda view, _btn: view.emit("send-requested", view.peek_text())
        )
        row.append(send)
        self._send = send
        self.append(row)
        self._docked = False
        self.set_docked(False)
        self._setup_drop()

    def add_row_option(self, widget: Gtk.Widget) -> None:
        """Seat a host's own control at the left of the Send row, before
        the spacer that pushes the picker, attach and Send to the right
        (after the chrome, when there is any), and after any option seated
        earlier — e.g. the new-chat screen's worktree checkbox. A setting
        for the prompt rides on the row that sends it rather than on a line
        of its own."""
        self._row.insert_child_after(widget, self._last_option)
        self._last_option = widget

    def set_send_label(self, label: str, tooltip: str | None = None) -> None:
        """Rename the Send button, with a tooltip or none. The button does
        the same thing under any name — announce the box's text — and the
        host says what that means: the new-chat screen calls an empty box's
        Send *Empty Session*, a launch with no first prompt (newchatview)."""
        self._send.set_label(label)
        self._send.set_tooltip_text(tooltip)

    def send_label(self) -> str:
        """What the Send button reads right now."""
        return self._send.get_label() or ""

    # -- text ------------------------------------------------------------------

    def _on_changed(self) -> None:
        self.emit("text-changed")
        if not self._own_edits:
            self.emit("edited")

    @contextlib.contextmanager
    def _own_edit(self):
        """Around a set of the window's own, which nobody wrote: a restored
        draft, the cut's seed, the emptying of a close or a send. Told by who
        sets and not by a key, so that whatever a person has for putting text
        in counts as theirs."""
        self._own_edits += 1
        try:
            yield
        finally:
            self._own_edits -= 1

    def set_text(self, text: str) -> None:
        """Seed the box (the cut CLI prompt on open), cursor at the end.
        Whole-buffer writes retire the preview strip too: the mentions the
        thumbs annotated just went with the old text."""
        with self._own_edit():
            self._buffer.set_text(text)
        self._buffer.place_cursor(self._buffer.get_end_iter())
        self._clear_previews()

    def seed_text(self, text: str) -> None:
        """Put the cut CLI prompt in at the end, cursor after it.

        Not `set_text`: the cut lands a beat after the composer opens (the
        screen it is read off has to settle first — terminal._begin_cut),
        so it can find a box that already holds something — a restored
        draft, a keystroke. Every way into the composer appends and leaves
        the cursor at the end (`insert_typed` too), so whatever the box
        held is above, and typing carries on from what was just cut. An
        empty box — the ordinary case — makes this a plain seeding.
        """
        with self._own_edit():
            self._buffer.insert(self._buffer.get_end_iter(), text)
        self._buffer.place_cursor(self._buffer.get_end_iter())
        self._view.scroll_to_mark(self._buffer.get_insert(), 0.0, False, 0.0, 0.0)

    def peek_text(self) -> str:
        return self._buffer.get_text(
            self._buffer.get_start_iter(), self._buffer.get_end_iter(), True
        )

    def take_text(self) -> str:
        """Read and clear the box — closing and sending both empty it —
        and the preview strip with it (see set_text)."""
        text = self.peek_text()
        with self._own_edit():
            self._buffer.set_text("")
        self._clear_previews()
        return text

    def insert_typed(self, text: str) -> None:
        """Type *text* in at the end, exactly as given, cursor after it.

        The keystroke that opened the composer, handed over by the terminal
        (see TerminalTab.type_into_composer). Not `insert_mention`: a
        character the user just pressed carries none of a mention's spacing
        rules — it is only ever what typing it into the CLI's box would
        have put there. At the end, not the cursor: text typed at the
        terminal continues whatever the composer holds — a restored draft,
        a docked box left mid-edit — the same way the cut does
        (`seed_text`)."""
        self._buffer.place_cursor(self._buffer.get_end_iter())
        self._buffer.insert_at_cursor(text)

    def insert_mention(self, text: str) -> None:
        """Insert mention token(s) at the cursor, spaced off a half-written
        word the same way the terminal's drop path is (dropimages)."""
        cursor = self._buffer.get_iter_at_mark(self._buffer.get_insert())
        line_start = cursor.copy()
        line_start.set_line_offset(0)
        before = self._buffer.get_text(line_start, cursor, True)
        space = dropimages.leading_space(before, dropimages.cell_width(before))
        self._buffer.insert_at_cursor(space + text)
        self.focus_view()

    # -- drag & drop + previews ------------------------------------------------

    def _setup_drop(self) -> None:
        """The composer is a drop target of its own: overlaid it happens to
        sit inside the terminal's, but docked as a panel page nothing else
        would catch a drop. Same two payloads as the terminal's target
        (_setup_image_drop is the model): Gdk.Texture listed first so a
        browser drag offering URL and pixels resolves to the pixels.
        Capture phase, because the text view underneath has drop handling
        of its own that would win the innermost-widget contest and paste
        file:// URIs as text; plain text drags don't match our formats and
        still fall through to it."""
        # Constructed bare + set_gtypes, as PyGObject demands (see terminal).
        drop = Gtk.DropTarget(actions=Gdk.DragAction.COPY)
        drop.set_gtypes([Gdk.Texture, Gdk.FileList])
        drop.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        weakly.connect(drop, "accept", self._accept_drop)
        weakly.connect(drop, "drop", self._on_drop)
        self.add_controller(drop)

    def _accept_drop(self, target: Gtk.DropTarget, drop: Gdk.Drop) -> bool:
        """Claim the drag when the payload is one of ours and the provider
        has a mention syntax at all (probed the way the terminal's accept
        does). No agent-running gate here, unlike the terminal's: a mention
        lands in this buffer as draft text, not in a shell."""
        if not drop.get_formats().match(target.get_formats()):
            return False
        return self._file_reference("image.png") is not None

    def _on_drop(self, _target: Gtk.DropTarget, value, _x: float, _y: float) -> bool:
        if isinstance(value, Gdk.Texture):
            return self._attach_texture(
                value, dropimages.DROP_PREFIX, _("couldn't save a copy of the dropped image")
            )
        if isinstance(value, Gdk.FileList):
            return self._mention_files(value.get_files())
        return False

    def _mention_files(self, files: list[Gio.File]) -> bool:
        """A file list, dropped or pasted: mention every local one — by its
        own path when this client shares the service's machine (`local`),
        else by the copy each is uploaded to (PR-2.7). The rest (a remote
        URI has no path) are counted, not echoed — the URIs are untrusted
        bytes (the terminal's _drop_files says why)."""
        local = [f for f in files if f.get_path() is not None]
        skipped = len(files) - len(local)
        if skipped:
            self._notify(
                ngettext(
                    "skipped {n} item that isn't a local file",
                    "skipped {n} items that aren't local files",
                    skipped,
                ).format(n=skipped)
            )
        if remoteuploads.is_local():
            return self._mention_dropped([f.get_path() for f in local])
        if not local:
            return False
        if not apilink.has(protocol.CAP_TOOLS):
            self._toast(_("This service does not take dropped files"))
            return False

        def uploaded(paths: list[str], errors: list[str]) -> None:
            if errors:
                self._notify(_("couldn't send a dropped file: {reason}").format(reason=errors[0]))
            if paths:
                self._mention_dropped(paths)

        remoteuploads.upload_files(local, self._upload_session(), uploaded)
        return True

    def _attach_texture(self, texture: Gdk.Texture, prefix: str, failure: str) -> bool:
        """Raw image data, dropped or pasted: upload a PNG copy to the
        service (dropimages says why it is a copy) and mention the copy once
        it is written. *prefix* names how it arrived in the file name;
        *failure* is what the host hears when the copy can't be made."""
        if not apilink.has(protocol.CAP_TOOLS):
            self._toast(_("This service does not take dropped files"))
            return False
        try:
            data = bytes(texture.save_to_png_bytes().get_data())
        except GLib.Error:
            self._notify(failure)
            return False

        def uploaded(path: str | None, error: str | None) -> None:
            if path is None:
                self._notify(f"{failure}: {error}" if error else failure)
                return
            self._mention_dropped([path])

        remoteuploads.upload_png(data, prefix, self._upload_session(), uploaded)
        return True

    def _mention_dropped(self, paths: list[str]) -> bool:
        """Mention every path the provider will name, and thumbnail the
        ones that decode as images. mention_tokens keeps path and
        reference paired, so the provider is asked once per path — the
        mention text and its thumbnail come from the same answer."""
        pairs, failed = dropimages.mention_tokens(paths, self._file_reference)
        if failed:
            self._notify(
                ngettext(
                    "couldn't reference {n} dropped file name",
                    "couldn't reference {n} dropped file names",
                    failed,
                ).format(n=failed)
            )
        if not pairs:
            return False
        self.insert_mention("".join(reference + " " for _path, reference in pairs))
        for path, reference in pairs:
            self._add_preview(path, reference)
        return True

    def _add_preview(self, path: str, reference: str) -> None:
        """A square thumbnail in the strip for *path*, if it's an image
        (anything else simply doesn't preview — the mention already tells
        the whole story for a text file). Click opens the lightbox; a
        hover-revealed corner button discards the thumb and takes the
        mention with it when that's trivially safe (dropimages.
        remove_mention refuses to guess otherwise, and the thumb alone
        goes).

        The picture is the service's blob (`GET /api/blob?kind=file`,
        PR-2.7): the thumb goes up empty in the drop's order and fills
        when the blob lands, and goes again when it isn't an image after
        all."""
        if not editorfiles.is_image_path(path):
            return
        picture = Gtk.Picture()
        picture.set_can_shrink(True)
        picture.set_content_fit(Gtk.ContentFit.COVER)
        picture.set_size_request(_THUMB_SIZE, _THUMB_SIZE)
        picture.set_tooltip_text(GLib.path_get_basename(path))
        picture.set_cursor(Gdk.Cursor.new_from_name("pointer", None))
        click = Gtk.GestureClick()
        weakly.connect_fn(
            click,
            "pressed",
            self,
            lambda view, _gesture, _n, _x, _y: show_image(view, path, session=view._image_session()),
        )
        picture.add_controller(click)
        thumb = Gtk.Overlay(child=picture)
        thumb.add_css_class("composer-thumb")
        remove = Gtk.Button(
            icon_name="window-close-symbolic",
            tooltip_text=_("Remove image"),
            halign=Gtk.Align.END,
            valign=Gtk.Align.START,
        )
        remove.add_css_class("circular")
        remove.add_css_class("osd")
        remove.add_css_class("composer-thumb-remove")
        weakly.connect_fn(
            remove, "clicked", self, lambda view, btn: view._remove_preview(btn.get_parent(), reference)
        )
        thumb.add_overlay(remove)
        self._thumb_box.append(thumb)
        self._thumb_scroller.set_visible(True)

        thumb_ref = weakly.ref(thumb)

        def landed(view: ComposerView, file, _error) -> None:
            paintable = animatedimage.load(file) if file is not None else None
            thumb = thumb_ref()
            if thumb is None or thumb.get_parent() is None:
                return  # discarded (or the strip cleared) while it was fetched
            if paintable is None:
                view._thumb_box.remove(thumb)
                if view._thumb_box.get_first_child() is None:
                    view._thumb_scroller.set_visible(False)
                return
            thumb.get_child().set_paintable(paintable)

        pictures.fetch(path, weakly.fn(self, landed), session=self._image_session())

    def _remove_preview(self, thumb: Gtk.Overlay, reference: str) -> None:
        self._thumb_box.remove(thumb)
        if self._thumb_box.get_first_child() is None:
            self._thumb_scroller.set_visible(False)
        trimmed = dropimages.remove_mention(self.peek_text(), reference)
        if trimmed is not None:
            # Straight to the buffer: set_text would clear the other thumbs.
            self._buffer.set_text(trimmed)
            self._buffer.place_cursor(self._buffer.get_end_iter())
        self.focus_view()

    def _clear_previews(self) -> None:
        while (child := self._thumb_box.get_first_child()) is not None:
            self._thumb_box.remove(child)
        self._thumb_scroller.set_visible(False)

    # -- paste -----------------------------------------------------------------

    def _on_paste(self, view: Gtk.TextView) -> None:
        """Take a paste over when the clipboard holds one of the drop
        target's two payloads; leave every other one to the view.

        The text view's own paste-clipboard handler reads text and nothing
        else, so an image on the clipboard — a screenshot tool's copy, a
        browser's "Copy image" — pasted nothing at all. Now it lands the
        way the same image dropped does: uploaded as a PNG copy to the
        service (a ``paste-…`` file beside the drop copies), its mention
        typed at the cursor, a thumbnail in the strip. Copied files (a
        file manager's Copy) are mentioned in place (uploaded for a client
        that is not `local`), likewise as dropped.
        The image reading wins over a file list, and both win over text,
        in the order the drop target lists its formats and for the same
        reason: a browser's "Copy image" offers the pixels with an HTML
        stand-in beside them, and the pixels are what was copied.

        The advertised formats are the whole decision, and it is made
        here, synchronously: the data itself comes across later (another
        process owns the clipboard) and the signal has to be stopped now
        or the default handler pastes whatever text rides along. A read
        that then comes back with nothing — an owner that advertised a
        format and failed to hand it over — does the text paste the view
        would have done, by hand. Both payloads are read as the drop target
        delivers them, so a file list goes through the same accounting
        (_mention_files): what isn't local is counted and reported, not
        silently thinned.
        """
        if self._file_reference("image.png") is None:
            return  # no mention syntax to type: only text can land
        clipboard = view.get_clipboard()
        # A foreign clipboard advertises mime types; the GTypes GDK can
        # deserialize those into — image/png to Gdk.Texture, text/uri-list
        # to Gdk.FileList — are what the drop target's formats match on.
        formats = clipboard.get_formats().union_deserialize_gtypes()
        if formats.contain_gtype(Gdk.Texture):
            view.stop_emission_by_name("paste-clipboard")
            clipboard.read_texture_async(None, self._on_pasted_texture)
        elif formats.contain_gtype(Gdk.FileList):
            view.stop_emission_by_name("paste-clipboard")
            clipboard.read_value_async(
                Gdk.FileList.__gtype__, GLib.PRIORITY_DEFAULT, None, self._on_pasted_files
            )

    def _on_pasted_texture(self, clipboard: Gdk.Clipboard, result) -> None:
        try:
            texture = clipboard.read_texture_finish(result)
        except GLib.Error:
            texture = None
        if texture is None:
            self._paste_text(clipboard)
            return
        self._attach_texture(
            texture, dropimages.PASTE_PREFIX, _("couldn't save a copy of the pasted image")
        )

    def _on_pasted_files(self, clipboard: Gdk.Clipboard, result) -> None:
        try:
            value = clipboard.read_value_finish(result)
        except GLib.Error:
            value = None
        files = value.get_files() if isinstance(value, Gdk.FileList) else []
        if not files:
            self._paste_text(clipboard)
            return
        self._mention_files(files)

    def _paste_text(self, clipboard: Gdk.Clipboard) -> None:
        """The paste the view's own handler would have done — its text, if
        it has any — for a payload this view claimed and then couldn't
        read (see _on_paste)."""
        self._buffer.paste_clipboard(clipboard, None, self._view.get_editable())
        self._view.scroll_to_mark(self._buffer.get_insert(), 0.0, False, 0.0, 0.0)

    # -- behavior --------------------------------------------------------------

    def set_model_name(self, name: str | None) -> None:
        """Name the model on the picker button — the one the session last
        answered with, pushed by the host — or the generic word before the
        first reply says which that is."""
        if self._model_btn is not None:
            self._model_btn.set_label(name or _("Model"))

    def set_effort_name(self, name: str | None) -> None:
        """Name the effort level on its picker button — the one the session
        last answered at, pushed by the host — or the generic word before
        the first reply says which that is."""
        if self._effort_btn is not None:
            self._effort_btn.set_label(name or _("Effort"))

    def set_enter_sends(self, enter_sends: bool) -> None:
        self._enter_sends = bool(enter_sends)

    def set_spell_click(self, spell_click: bool) -> None:
        """Whether a right-click aims the spell-check menu at the word under
        it (the composer_spell_click setting). Read on the click rather than
        wired into the gesture, so flipping it in Preferences takes hold in
        an open composer instead of the next one."""
        self._spell_click = bool(spell_click)

    def set_docked(self, docked: bool) -> None:
        """Dress the widget for its host: docked (a panel page below the
        terminal) drops the floating card's rounded top and grows the text
        view to fill the page, since a panel tab has real height to give
        where the overlay only borrowed the terminal's bottom edge. The
        chrome's toggle button swaps meaning with the mode, and its close
        button only shows floating (the tab's X covers docked)."""
        self._docked = bool(docked)
        # Docked, the panel tab's own X already closes the composer, so the
        # chrome's close button would be a second one an inch away.
        self._close_btn.set_visible(self._chrome and not self._docked)
        # Docked, the box fills its pane rather than growing with the text.
        self._height_hold.set_enabled(not self._docked)
        if self._docked:
            self.add_css_class("docked")
            self._scroller.set_max_content_height(-1)
            self._scroller.set_vexpand(True)
            # The bottom-edge halves of the attachments panel's dock pair
            # (see AttachmentsView.set_docked): dock fills the frame's
            # bottom pane, undock raises it as a detached card.
            self._dock_btn.set_icon_name("undock-bottom-symbolic")
            self._dock_btn.set_tooltip_text(_("Float the composer over the terminal"))
        else:
            self.remove_css_class("docked")
            self._scroller.set_max_content_height(_MAX_CONTENT_HEIGHT)
            self._scroller.set_vexpand(False)
            self._dock_btn.set_icon_name("dock-bottom-symbolic")
            self._dock_btn.set_tooltip_text(_("Dock the composer below the terminal"))

    def set_font(self, font: str) -> None:
        """Match the terminal's font setting; "" (VTE's default) falls back
        to the view's own monospace flag. The editor's per-view CSS provider
        pattern (editor._apply_font)."""
        if self._font_provider is not None:
            self._view.get_style_context().remove_provider(self._font_provider)
            self._font_provider = None
        if not font:
            return
        desc = Pango.FontDescription.from_string(font)
        size = desc.get_size() / Pango.SCALE
        unit = "pt" if not desc.get_size_is_absolute() else "px"
        css = f'textview {{ font-family: "{desc.get_family()}"; font-size: {size}{unit}; }}'
        provider = Gtk.CssProvider()
        provider.load_from_string(css)
        self._view.get_style_context().add_provider(
            provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self._font_provider = provider

    def focus_view(self) -> None:
        self._view.grab_focus()

    def has_focus_within(self) -> bool:
        root = self.get_root()
        focus = root.get_focus() if root else None
        return focus is not None and (focus is self or focus.is_ancestor(self))

    def _on_secondary_press(self, _gesture, n_press: int, x: float, y: float) -> None:
        """Point the spell-check menu at the word that was right-clicked.

        GTK4's text view pops its context menu without moving the insertion
        cursor, and libspelling builds its corrections from that cursor and
        nothing else -- so left alone the menu answers about wherever the
        caret happened to sit. gspell, the GTK3 checker this one replaced,
        aimed the menu the same way we do here, down to leaving the press
        unclaimed; its GTK4 rewrite dropped the machinery, not the need.
        Move the caret first, then rebuild the corrections synchronously:
        the adapter's own refresh is a 100ms timeout off "cursor-moved",
        which lands well after the menu is on screen.

        Only a squiggle earns the move. The caret is also where a Paste
        from this same menu lands, so shifting it on every right-click
        would change more than spelling; gated on the misspelling tag, a
        click anywhere else behaves exactly as it did before this existed.
        """
        if n_press != 1 or not self._spell_click or self._adapter is None:
            return
        bx, by = self._view.window_to_buffer_coords(
            Gtk.TextWindowType.WIDGET, int(x), int(y)
        )
        found, pos = self._view.get_iter_at_location(bx, by)
        if not found:
            return
        # libspelling's own notion of "misspelled", rather than our guess at
        # where a word starts and ends. Untagged means there is nothing to
        # offer and nothing to move for: correct, not checked yet, or the
        # word the caret already sits in -- libspelling lifts the squiggle
        # off that one so you aren't underlined mid-word, and corrections
        # for it are right already, being read from that same caret.
        if not pos.has_tag(self._adapter.get_tag()):
            return
        # Empty tuple when nothing is selected, (start, end) when something is.
        bounds = self._buffer.get_selection_bounds()
        selection = (
            (bounds[0].get_offset(), bounds[1].get_offset()) if bounds else None
        )
        if composerkeys.spell_click_moves_caret(pos.get_offset(), selection):
            self._buffer.place_cursor(pos)
        self._adapter.update_corrections()

    def _on_key(self, _controller, keyval: int, _keycode: int, state) -> bool:
        if keyval == _ESCAPE_KEYVAL:
            if not self._chrome:
                return False  # nothing to close into (see __init__)
            self.emit("close-requested")
            return True
        action = composerkeys.enter_action(int(keyval), int(state), self._enter_sends)
        if action == composerkeys.SEND:
            self.emit("send-requested", self.peek_text())
            return True
        if action == composerkeys.NEWLINE:
            # Inserted by hand for every newline chord: the view would take
            # a bare Enter itself, but Ctrl+Enter it ignores and Shift+Enter
            # it treats as a bare one — one path keeps the three identical.
            self._buffer.insert_at_cursor("\n")
            self._view.scroll_to_mark(self._buffer.get_insert(), 0.0, False, 0.0, 0.0)
            return True
        return False


class ComposerPage(Adw.Bin):
    """The composer as a dock panel page (panelstrip's PanelPage protocol).

    A thin wrapper around the one *live* `ComposerView` — docking reparents
    the view between the overlay revealer and this bin, never rebuilds it,
    so text, cursor and undo history ride along. `page_state` persists the
    placement only: a restored layout gets a fresh empty composer, drafts
    are not written to disk.

    *on_closed(page)* fires when the page's tab really closes (the strip's
    `page_closed` hook — an X, a bulk close), while the view is still
    inside: the host rescues it back to the overlay and applies paste-back
    semantics there.
    """

    page_kind = "composer"

    def __init__(self, view: ComposerView, on_closed: Callable[[ComposerPage], None]) -> None:
        super().__init__()
        self._on_closed = on_closed
        self.set_child(view)

    def take_view(self) -> ComposerView:
        """Detach and return the live view (undock, or close-time rescue)."""
        view = self.get_child()
        self.set_child(None)
        return view

    # -- PanelPage protocol ----------------------------------------------------

    def page_title(self) -> str:
        return _("Composer")

    def page_icon(self) -> str | None:
        return "document-edit-symbolic"

    def grab_page_focus(self) -> None:
        view = self.get_child()
        if view is not None:
            view.focus_view()

    def page_busy(self) -> bool:
        # An unsent draft is deliberately not "busy": closing doesn't lose
        # it — page_closed pastes it back into the agent's input box, the
        # same road the overlay's close takes — so no confirm is owed.
        return False

    def apply_settings(self, settings: dict) -> None:
        # No-op where n/a, per the protocol: the child is the tab's one live
        # ComposerView, and TerminalTab.apply_settings pushes font and
        # enter-sends straight to it whether it floats or docks. Forwarding
        # here would apply the same values a second time.
        pass

    def page_state(self) -> dict:
        return {"kind": "composer"}

    def page_closed(self) -> None:
        self._on_closed(self)
