# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The native diff view: a parsed `git diff` / `show` drawn as GTK widgets.

`DiffView` is the git page's review stream (spec:
~/specs/collins/native-diff-panel.md). It takes diffmodel's Files
and draws one `_FileSection` per file — a header (fold, icon, path, +/−
counts, what kind of change it is), a side-by-side picture for an image,
then `_GapRow`s and `_HunkSection`s in patch order — inside one vertical
scroller, with the header of the file the reader is scrolled into pinned
over the top. Every hunk is its own `GtkSource.View` (decision 2: the
header row is where the buttons go, a line selection is naturally
hunk-scoped, highlighting stays cheap and the gaps between hunks stay
expandable); the split layout is two views per hunk over diffmodel's
split_rows, padding cells and all, and under wrap a `_SplitPane` allocation
pass evens the two sides' row heights with `pixels-below-lines` tags.

The buffers hold the patch text without its signs; the signs and the two
line-number columns are `GtkSource.GutterRendererText` subclasses reading
per-line arrays (`_NumberRenderer`, `_SignRenderer`), plus a
`_MarkerRenderer` column for the notes and highlights (the glyph beside a
line carrying one). Row
backgrounds are `paragraph-background` tags, word emphasis a `background`
tag, both coloured by diffmodel.palette from the editor's style scheme
(decision 3: the diff follows `editor_style_scheme` and `editor_font`).
Syntax highlighting is the file's GtkSource language over the hunk's own
text; a gap expanded from a `context_reader` (the whole file on one side,
read on a thread) is drawn as more context, highlighted the same way.

Everything that arrives is foreign content: paths, patch text and gap text
go through `set_text` / `Gtk.TextBuffer.set_text`, never Pango markup (the
only markup here colours a sign with a hex the palette computed); sizes
are bounded upstream by diffmodel and here by MAX_EXPAND_ALL.

Public face — what the page and the e2e drive: `set_scheme`,
`set_options`, `load` (rebuilds by stable key so an untouched hunk keeps
its widget and, with it, the reader's place), `reveal`, `current`,
`filter`, `focus_hunk` / `focus_file` / `focus_annotated`,
`expand_gap_before_focus`, the find bar's `search` / `search_step` /
`search_position` / `search_clear` (plain-text, case-insensitive matches
over the shown hunks' rows, counted here so "3 of 12" is exact and
synchronous — a GtkSource.SearchContext per buffer only paints the
highlights), `apply_keybindings` (the `git.*` chords, a capture-phase
controller scoped to the view: bare letters must beat the text views and
never reach the agent's terminal), the notes and highlights — `notes` /
`highlights`, `add_notes` / `add_highlights` / `clear_marks` (the agent
tools' doors: a batch lands whole or not at all), `add_note_at_cursor`
(`c`), `edit_first_note` (`E`), `delete_note` (the card's *Delete*; its
*Edit* is the card's own), `set_agent_notes_shown` (`a`), `editing` — held in a
diffnotes.MarkStore for the tab's life and drawn as `_NoteCard`s under
their hunk with a glyph in the marker column (decision 5), the probes
`file_rows` / `hunk_rows` / `note_rows`, and the signals
`current-changed(path, hunk)`, `open-requested(path, line)`,
`context-requested(path, gap)`, `mutation-requested(request)`,
`notes-changed()`, `editing-changed(bool)`.

`DiffView(review=True)` is the read-only shape the PR page's Files view
uses: no stage / unstage / revert / discard buttons anywhere, a hunk's
right-click offers Copy and Add note alone (Expand context too when a
context reader was handed in), and a load with no context reader draws
no gap rows (nothing could fill them). The line selection, the notes and
the navigation keys are the git page's. `image_previewer` (a `load`
argument) builds a file's picture in place of the locator's, and
`file_footer(path)` is a box under each file's diff that a host hangs
its own widgets in (the PR's review threads), kept with the section.
Widget code: exercised by scripts/probe_diffview.py and the git page's e2e,
not the unit suite.
"""

from __future__ import annotations

import itertools
import logging
import re
import threading
import weakref
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gsk, Gtk, Pango  # noqa: E402

from . import (  # noqa: E402
    blobcache,
    contextmenu,
    diffmodel,
    diffnotes,
    editorfiles,
    filetypes,
    gitloads,
    gitpatch,
    imagediff,
    keybindings,
    keyedslots,
    keymap,
    prblobs,
    sourcegutter,
    weakly,
)
from .editor import GtkSource  # noqa: E402 — require_version + friendly exit live there
from .i18n import _  # noqa: E402

log = logging.getLogger(__name__)

# The layouts, gitloads' words: `auto` is split when the view is at least
# SPLIT_MIN_WIDTH wide (an Adw.Breakpoint on the view says which side of
# it we are on), else stack. [tune] — hunk picks split by terminal columns.
LAYOUT_AUTO, LAYOUT_SPLIT, LAYOUT_STACK = gitloads.LAYOUTS
SPLIT_MIN_WIDTH = 1000
# Tab stops in the hunk text. The editor has no tab-width setting to follow
# (state.DEFAULT_SETTINGS has none), so this is the diff's own default.
TAB_WIDTH = 4
# The most lines a gap draws per click — a gap of a hundred thousand
# unchanged lines is a file, not context; the row stays for the rest.
MAX_EXPAND_ALL = 10_000
# The most matches the find bar walks: a search for a single letter over a
# huge diff stops counting here and says so through the total.
MAX_SEARCH_MATCHES = 5_000
# How long after the last scroll movement the current file / pinned header
# is recomputed, and after an allocation the split rows are re-aligned.
_SCROLL_SETTLE_MS = 60
_ALIGN_SETTLE_MS = 40
# The buffer's word for a split layout's padding cell (a blank line would
# have nothing to hang the background tag on: tags apply to characters).
PAD = "pad"
_PAD_TEXT = " "
# The gap row's one button, the ⇕ glyph (bundled: the theme has no unfold
# icon), and the size it draws at.
_UNFOLD_ICON = "unfold-symbolic"
_FOLD_ICON = "fold-symbolic"  # the file header's "fold the expanded gaps" button
_GAP_ICON_PX = 12
# The action group each hunk section inserts on itself for its context
# menu (the popover finds it from its parent view, up the tree).
_HUNK_ACTIONS = "hunk"
# The same for a gap row's expanded context (Copy / Open in editor / Add
# note: no staging, nothing to expand).
_GAP_ACTIONS = "gap"
# The class on a file section's footer box (DiffView.file_footer): the
# keyboard inside one turns the chords off (DiffView.on_footer_focus).
_FOOTER_CLASS = "git-file-footer"
# The marker column's glyphs (bundled icons: the theme's may be absent
# under CI), and what a highlight of each tone paints its range with —
# Gtk.TextTag properties; `current` is the reverse-video stand-in.
_NOTE_ICON = "chat-bubble-symbolic"
_HIGHLIGHT_ICON = "circle-fill-symbolic"
_TONE_STYLES: dict[str, dict[str, str]] = {
    diffnotes.TONE_MATCH: {"background": "rgba(255,196,0,0.38)"},
    diffnotes.TONE_CURRENT: {"background": "#3584e4", "foreground": "#ffffff"},
    diffnotes.TONE_INFO: {"background": "rgba(53,132,228,0.30)"},
    diffnotes.TONE_WARNING: {"background": "rgba(255,120,0,0.35)"},
    diffnotes.TONE_ERROR: {"background": "rgba(224,27,36,0.35)"},
    diffnotes.TONE_DIM: {"foreground": "#8c8c8c"},
}
# The most pixels a note's editor grows to before it scrolls.
_NOTE_EDITOR_MAX_HEIGHT = 220
# How long a dropped note card stays in the tree, hidden, before it is
# unparented. A Gtk.TextView unrealized within a few milliseconds of its
# keyboard focus leaving segfaults GTK's Wayland input method (measured
# in scripts/probe_diffview.py --notes, split layout: the compositor's
# text-input reply lands after the widget is gone and the handler asks
# it for its display); with half a second in between it never has.
_CARD_REAP_MS = 500

ContextReader = Callable[[diffmodel.File, str], "bytes | None"]
# Where the blob GET reads one side of an image from: the `/api/blob` URL
# (remotegit.blob_url over gitops.side_blob), None for no such side.
ImageLocator = Callable[[diffmodel.File, str], "str | None"]


@dataclass(frozen=True)
class _Row:
    """One paragraph of a hunk view's buffer: what kind of line it draws
    (CONTEXT / ADD / DEL / PAD), its text, its number on each side, and
    the index of the patch line it shows in `hunk.lines` (None for a
    padding cell and for expanded context, which no selection counts)."""

    kind: str
    text: str
    old: int | None
    new: int | None
    line: int | None = None


# -- module-wide appearance ----------------------------------------------------

_font_provider: Gtk.CssProvider | None = None


def apply_font(font: str) -> None:
    """Give every diff view's text the editor's font (`editor_font`, a Pango
    description; "" for the system monospace). One display-level provider
    keyed on the view's class, since a widget-level provider styles one
    widget and the views are many."""
    global _font_provider
    display = Gdk.Display.get_default()
    if display is None:
        return
    if _font_provider is not None:
        Gtk.StyleContext.remove_provider_for_display(display, _font_provider)
        _font_provider = None
    if not font:
        return
    desc = Pango.FontDescription.from_string(font)
    family = (desc.get_family() or "").replace('"', "")
    size = desc.get_size() / Pango.SCALE
    unit = "px" if desc.get_size_is_absolute() else "pt"
    rules = []
    if family:
        rules.append(f'font-family: "{family}";')
    if size > 0:
        rules.append(f"font-size: {size:g}{unit};")
    if not rules:
        return
    provider = Gtk.CssProvider()
    provider.load_from_string(".git-diff textview { " + " ".join(rules) + " }")
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    _font_provider = provider


def palette_for(scheme: GtkSource.StyleScheme | None, dark: bool) -> diffmodel.DiffPalette:
    """diffmodel.palette fed from *scheme*: its `text` background and its
    `diff:added-line` / `diff:removed-line` foregrounds (a style that
    doesn't set one falls back to the Adwaita colours for *dark*)."""

    def colour(style_id: str, prop: str) -> str | None:
        if scheme is None:
            return None
        style = scheme.get_style(style_id)
        if style is None or not style.get_property(f"{prop}-set"):
            return None
        return style.get_property(prop)

    return diffmodel.palette(
        colour("text", "background"),
        colour("diff:added-line", "foreground"),
        colour("diff:removed-line", "foreground"),
        dark,
    )


def _language_for(path: str, first_line: str = "") -> GtkSource.Language | None:
    """The GtkSource language a file's hunks are highlighted with: guessed
    from the path's name (the same call the editor makes), else from the
    suffix / shebang table in editorfiles."""
    manager = GtkSource.LanguageManager.get_default()
    name = PurePosixPath(path).name
    language = manager.guess_language(name, None) if name else None
    if language is None:
        hint = editorfiles.guess_language_id(path, first_line)
        if hint:
            language = manager.get_language(hint)
    return language


def _selection_bounds(buffer: Gtk.TextBuffer) -> tuple[Gtk.TextIter, Gtk.TextIter] | None:
    """(start, end) of the buffer's selection, or None. PyGObject hands
    `get_selection_bounds` back as an empty tuple with no selection and
    as the two iters (sometimes behind the flag) with one."""
    if not buffer.get_has_selection():
        return None
    bounds = buffer.get_selection_bounds()
    if not bounds or len(bounds) < 2:
        return None
    start, end = bounds[-2], bounds[-1]
    return (start, end) if not start.equal(end) else None


def _decode_lines(data: bytes | None) -> list[str] | None:
    """A side's whole file as lines, for gap context: None for no file, a
    binary (a NUL in the first 8000 bytes, git's own sniff), or one over
    diffmodel's char cap."""
    if data is None or b"\x00" in data[:8000] or len(data) > diffmodel.MAX_PATCH_CHARS:
        return None
    text = data.decode("utf-8", errors="replace")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # the newline that ends the file, not an empty last line
    return [line[:-1] if line.endswith("\r") else line for line in lines]


# -- gutter renderers ---------------------------------------------------------


class _TextRenderer(GtkSource.GutterRendererText):
    """A GutterRendererText sized to its widest entry: the base class
    measures nothing but its padding, so a subclass reports the width of
    the widest text it will draw (measured through the renderer's own Pango
    context, once it has one)."""

    def __init__(self, widest: str = "") -> None:
        super().__init__()
        self._widest = widest
        self.set_xpad(4)

    def set_widest(self, widest: str) -> None:
        if widest != self._widest:
            self._widest = widest
            self.queue_resize()

    def do_measure(self, orientation: Gtk.Orientation, for_size: int) -> tuple:
        if orientation == Gtk.Orientation.HORIZONTAL:
            width, _height = self.measure(self._widest) if self._widest else (0, 0)
            width += 2 * self.get_xpad()
            return (width, width, -1, -1)
        return (0, 0, -1, -1)


class _NumberRenderer(_TextRenderer):
    """A line-number column reading a per-paragraph array (None draws
    nothing: the side the line is not on, a padding cell)."""

    def __init__(self) -> None:
        super().__init__()
        self._numbers: list[int | None] = []
        self._own = ""  # the widest of this view's own numbers
        self._floor = ""  # the file's widest (set_floor): every view of a file shares one gutter width
        self._cursor_bold = False
        self.set_xalign(1.0)

    def set_numbers(self, numbers: Sequence[int | None]) -> None:
        self._numbers = list(numbers)
        widest = max((n for n in self._numbers if n is not None), default=0)
        self._own = str(widest) if widest else ""
        self._resize()
        self.queue_draw()

    @property
    def widest_number(self) -> int:
        return max((n for n in self._numbers if n is not None), default=0)

    def set_floor(self, floor: str) -> None:
        """Size the column for *floor* at least: the file section hands
        every view the file's widest number, so a hunk's code lines up
        with the expanded context above and below it whatever numbers
        each view holds."""
        if floor != self._floor:
            self._floor = floor
            self._resize()

    def _resize(self) -> None:
        self.set_widest(self._floor if len(self._floor) > len(self._own) else self._own)

    def set_cursor_bold(self, bold: bool) -> None:
        """Whether the cursor line's number is drawn bold (GtkSourceView's
        `current-line-number` style). On while the view has the keyboard;
        off otherwise, or every unfocused hunk would show its first number
        bold for a cursor nobody put there."""
        if bold != self._cursor_bold:
            self._cursor_bold = bold
            self.queue_draw()

    def do_query_data(self, _lines, line: int) -> None:
        number = self._numbers[line] if line < len(self._numbers) else None
        if number is None:
            self.set_text("", -1)
        elif self._cursor_bold:
            self.set_text(str(number), -1)
        else:
            # A weight of its own outranks the scheme's bold (measured).
            self.set_markup(f'<span weight="normal">{number}</span>', -1)


class _SignRenderer(_TextRenderer):
    """The sign column: `+` in the added colour, `−` in the removed one,
    nothing on context and padding."""

    def __init__(self, palette: diffmodel.DiffPalette) -> None:
        super().__init__("+")
        self._kinds: list[str] = []
        self._palette = palette
        self.set_xalign(0.5)

    def set_kinds(self, kinds: Sequence[str]) -> None:
        self._kinds = list(kinds)
        self.queue_draw()

    def set_palette(self, palette: diffmodel.DiffPalette) -> None:
        self._palette = palette
        self.queue_draw()

    def do_query_data(self, _lines, line: int) -> None:
        kind = self._kinds[line] if line < len(self._kinds) else diffmodel.CONTEXT
        if kind == diffmodel.ADD:
            self.set_markup(f'<span foreground="{self._palette.added_fg}">+</span>', -1)
        elif kind == diffmodel.DEL:
            self.set_markup(f'<span foreground="{self._palette.removed_fg}">−</span>', -1)
        else:
            self.set_text("", -1)


class _MarkerRenderer(GtkSource.GutterRendererPixbuf):
    """The marker column: an icon beside a line carrying a note or a
    highlight. Empty until `set_marks` names one; sized to the
    icon only while it has any."""

    def __init__(self) -> None:
        super().__init__()
        self._icons: dict[int, str] = {}
        self.set_visible(False)

    def set_marks(self, icons: dict[int, str]) -> None:
        self._icons = dict(icons)
        self.set_visible(bool(self._icons))
        self.queue_draw()

    def do_query_data(self, _lines, line: int) -> None:
        icon = self._icons.get(line)
        if icon:
            self.set_icon_name(icon)
        else:
            try:
                self.set_paintable(None)
            except TypeError:  # an older binding that refuses NULL
                self.set_icon_name("")

    def do_measure(self, orientation: Gtk.Orientation, for_size: int) -> tuple:
        size = 16 if self._icons else 0
        return (size, size, -1, -1) if orientation == Gtk.Orientation.HORIZONTAL else (0, 0, -1, -1)


# -- one view -------------------------------------------------------------------


class _HunkView:
    """One `GtkSource.View` over a list of `_Row`s: a hunk's lines in the
    stack layout, one side of them in split, or a gap's context lines.

    Owns the buffer, its tags (row backgrounds by kind, the word emphasis,
    the pads the split alignment adds), the gutter renderers (the number
    columns *numbers* names — `old`, `new` or both — the sign, the marker),
    and the scroller the view sits in: horizontal when wrap is off, so a
    long line pans within its hunk while the page never scrolls sideways.

    A plain object, kept by the section or gap that built it: its handlers on
    the widgets it made are weak and stop with it.
    """

    def __init__(
        self,
        language: GtkSource.Language | None,
        scheme: GtkSource.StyleScheme | None,
        palette: diffmodel.DiffPalette,
        numbers: Sequence[str],
        sign: bool,
        line_numbers: bool,
        wrap: bool,
        on_selection: Callable[[_HunkView], None] | None = None,
    ) -> None:
        self.rows: list[_Row] = []
        self.marks: dict[int, str] = {}  # row index → marker icon (set_marks)
        # The highlights on this view's rows: (row, start, end, tone), and
        # one tag per tone, made as a tone first shows (set_highlights).
        self.highlights: list[tuple[int, int, int, str]] = []
        self._highlight_tags: dict[str, Gtk.TextTag] = {}
        self._pads: dict[int, int] = {}
        self._plain: frozenset[int] = frozenset()
        self._pad_tags: dict[int, Gtk.TextTag] = {}
        # The selection model (decision 4): the buffer's own selection,
        # snapped to whole paragraphs on every move of its two marks —
        # a drag in the text, Shift+arrows, a drag or click on the line
        # numbers (the gutter gesture below) all land in one select_range.
        # *on_selection* hears every settled move; _snapping guards the
        # re-entry the snap's own select_range causes.
        self._on_selection = on_selection
        self._snapping = False
        self._gutter_anchor: int | None = None
        # Whether the buffer's selection is a line selection of the
        # model's (snapped here) rather than the find bar's current match
        # (select_match, left as the characters it found): only the first
        # counts for the buttons and the keys.
        self._owned = False
        buffer = GtkSource.Buffer()
        buffer.set_highlight_syntax(True)
        buffer.set_highlight_matching_brackets(False)
        if language is not None:
            buffer.set_language(language)
        if scheme is not None:
            buffer.set_style_scheme(scheme)
        self.buffer = buffer
        view = GtkSource.View(buffer=buffer)
        view.set_editable(False)
        view.set_cursor_visible(False)
        view.set_monospace(True)
        view.set_tab_width(TAB_WIDTH)
        view.set_left_margin(6)
        view.set_right_margin(6)
        view.set_hexpand(True)
        view.set_vexpand(False)
        view.add_css_class("git-hunk-text")
        self.view = view
        self._tags = {
            diffmodel.ADD: buffer.create_tag("git-add", paragraph_background=palette.added_bg),
            diffmodel.DEL: buffer.create_tag("git-del", paragraph_background=palette.removed_bg),
            PAD: buffer.create_tag("git-pad", paragraph_background=palette.padding_bg),
        }
        self._emphasis = {
            diffmodel.ADD: buffer.create_tag("git-emph-add", background=palette.added_emphasis_bg),
            diffmodel.DEL: buffer.create_tag("git-emph-del", background=palette.removed_emphasis_bg),
        }
        # A conflict marker row of an unmerged file (set_rows with
        # conflict on): made after the row tags, so it outranks them.
        self._conflict_tag = buffer.create_tag(
            "git-conflict",
            paragraph_background=palette.conflict_bg,
            foreground=palette.conflict_fg,
            weight=Pango.Weight.BOLD,
        )
        gutter = view.get_gutter(Gtk.TextWindowType.LEFT)
        position = 0
        self._numbers: list[_NumberRenderer] = []
        self._number_sides = tuple(numbers)
        for _side in self._number_sides:
            renderer = _NumberRenderer()
            renderer.set_visible(line_numbers)
            gutter.insert(renderer, position)
            position += 1
            self._numbers.append(renderer)
        self._sign: _SignRenderer | None = None
        if sign:
            self._sign = _SignRenderer(palette)
            gutter.insert(self._sign, position)
            position += 1
        self._marker = _MarkerRenderer()
        gutter.insert(self._marker, position)
        if on_selection is not None:
            weakly.connect(buffer, "mark-set", self._on_mark_set)
            # Click, shift-click or drag on the line numbers: whole lines,
            # from the press to the pointer. The gutter is the LEFT text
            # window's widget, so its y is that window's.
            drag = Gtk.GestureDrag()
            weakly.connect(drag, "drag-begin", self._on_gutter_drag_begin)
            weakly.connect(drag, "drag-update", self._on_gutter_drag_update)
            gutter.add_controller(drag)
        sourcegutter.adopt(view)  # or a view drawn once is never freed
        scroller = Gtk.ScrolledWindow(child=view, hexpand=True)
        scroller.set_propagate_natural_height(True)
        scroller.set_overlay_scrolling(True)
        self.scroller = scroller
        # The text view validates its layout in an idle after it is first
        # allocated, and the height it then knows does not always reach the
        # scroller (measured: a one-line hunk laid out at 0 px until the
        # next resize). Its vadjustment's upper *is* the layout height, so a
        # move of it re-measures the scroller — under wrap too, where every
        # width change re-flows the lines. Deferred: the adjustment moves
        # from inside the view's own allocation, where a queue_resize on an
        # ancestor being allocated in the same pass is lost (measured).
        self._remeasure_source = 0
        self._height_source: Gtk.Adjustment | None = None
        self._height_handler = 0
        weakly.connect(scroller, "realize", self._watch_height)
        weakly.connect(scroller, "unrealize", self._unwatch_height)
        self.set_wrap(wrap)

    def _watch_height(self, _scroller: Gtk.ScrolledWindow) -> None:
        self._unwatch_height()
        self._height_source = self.view.get_vadjustment()
        self._height_handler = weakly.connect(self._height_source, "changed", self._on_layout_height_changed)

    def _unwatch_height(self, *_args) -> None:
        """The view is out of a window: dropped, or on its way to another
        strip. Its adjustment outlives it (GtkSourceView never frees one), so
        no handler stays there; a re-parented view watches again on realize.
        The idle it may hold is let go rather than run over a scroller nobody
        shows: the layout validates afresh on realize and re-arms it."""
        if self._height_source is not None:
            self._height_source.disconnect(self._height_handler)
            self._height_source = None
        self._cancel_remeasure()

    def _on_layout_height_changed(self, _adjustment: Gtk.Adjustment) -> None:
        if self._remeasure_source:
            return
        self._remeasure_source = GLib.idle_add(
            weakly.callback(self._remeasure), priority=GLib.PRIORITY_DEFAULT
        )

    def _cancel_remeasure(self) -> None:
        if self._remeasure_source:
            GLib.source_remove(self._remeasure_source)
            self._remeasure_source = 0

    def _remeasure(self) -> bool:
        self._remeasure_source = 0
        self.scroller.queue_resize()
        return GLib.SOURCE_REMOVE

    # -- content --

    def set_rows(
        self,
        rows: Sequence[_Row],
        emphasis: dict[int, tuple[tuple[int, int], ...]] | None = None,
        conflict: bool = False,
        plain: Collection[int] = (),
    ) -> None:
        """Fill the buffer with *rows* and tag them; *emphasis* maps a row
        index to the character spans of its text to emphasise. With
        *conflict* (an unmerged file's hunk) every conflict marker row
        (diffmodel.is_conflict_marker) wears the conflict tag over its
        own. *plain* names the row indexes drawn as context whatever their
        kind — no tint, no sign, no emphasis (the whitespace-only lines
        under Hide whitespace changes); the row itself keeps its kind, so
        the selection, the search and the patch see it as git does.

        The rows kept are what the buffer shows: a patch line's text put
        through diffmodel.display_text (a trailing CR dropped, a lone CR
        or U+2029 — which GtkTextBuffer would split a paragraph on, so
        paragraph i would no longer be row i — shown as a symbol), so the
        search's offsets over `rows` and the buffer agree; a span past a
        dropped CR is clamped to the line.
        """
        self.rows = [
            row
            if row.kind == PAD
            else _Row(row.kind, diffmodel.display_text(row.text), row.old, row.new, row.line)
            for row in rows
        ]
        self._pads = {}
        self._plain = frozenset(plain)
        buffer = self.buffer
        buffer.set_text("\n".join(_PAD_TEXT if row.kind == PAD else row.text for row in self.rows))
        for index, row in enumerate(self.rows):
            muted = index in self._plain and row.kind != PAD
            tag = None if muted else self._tags.get(row.kind)
            if tag is not None:
                start, end = self._paragraph(index)
                buffer.apply_tag(tag, start, end)
            if conflict and row.kind != PAD and diffmodel.is_conflict_marker(row.text):
                start, end = self._paragraph(index)
                buffer.apply_tag(self._conflict_tag, start, end)
            spans = emphasis.get(index) if emphasis else None
            emphasis_tag = None if muted else self._emphasis.get(row.kind)
            if spans and emphasis_tag is not None:
                width = len(row.text)
                for first, last in spans:
                    last = min(last, width)
                    if first >= last:
                        continue
                    ok_a, start = buffer.get_iter_at_line_offset(index, first)
                    ok_b, end = buffer.get_iter_at_line_offset(index, last)
                    if ok_a and ok_b and start.get_line() == index and end.get_line() == index:
                        buffer.apply_tag(emphasis_tag, start, end)
        for side, renderer in zip(self._number_sides, self._numbers, strict=True):
            renderer.set_numbers([row.old if side == diffmodel.OLD else row.new for row in self.rows])
        if self._sign is not None:
            self._sign.set_kinds(
                [
                    diffmodel.CONTEXT if index in self._plain and row.kind != PAD else row.kind
                    for index, row in enumerate(self.rows)
                ]
            )
        # A fresh buffer's cursor sits at its end; the reader's j/k start at
        # the top, and the current-line highlight (while focused) with them.
        buffer.place_cursor(buffer.get_start_iter())

    def renumber(self, rows: Sequence[_Row]) -> bool:
        """The hunk moved without changing: give every row of the buffer
        the numbers *rows* carry, the text and tags left alone. False —
        nothing changed — when *rows* are not this buffer's rows (another
        count, kind or patch line at any index), which a caller answers by
        drawing afresh."""
        if len(rows) != len(self.rows):
            return False
        if any((a.kind, a.line) != (b.kind, b.line) for a, b in zip(rows, self.rows, strict=True)):
            return False
        self.rows = [
            _Row(old.kind, old.text, new.old, new.new, old.line)
            for old, new in zip(self.rows, rows, strict=True)
        ]
        for side, renderer in zip(self._number_sides, self._numbers, strict=True):
            renderer.set_numbers([row.old if side == diffmodel.OLD else row.new for row in self.rows])
        return True

    def _paragraph(self, index: int) -> tuple[Gtk.TextIter, Gtk.TextIter]:
        """The whole paragraph *index* — its newline included, so an empty
        line still has a character to hang a tag on."""
        _ok, start = self.buffer.get_iter_at_line(index)
        end = start.copy()
        if not end.ends_line():
            end.forward_to_line_end()
        end.forward_char()  # the newline; a no-op on the last line
        return start, end

    # -- appearance --

    def set_palette(self, palette: diffmodel.DiffPalette) -> None:
        self._tags[diffmodel.ADD].set_property("paragraph-background", palette.added_bg)
        self._tags[diffmodel.DEL].set_property("paragraph-background", palette.removed_bg)
        self._tags[PAD].set_property("paragraph-background", palette.padding_bg)
        self._emphasis[diffmodel.ADD].set_property("background", palette.added_emphasis_bg)
        self._emphasis[diffmodel.DEL].set_property("background", palette.removed_emphasis_bg)
        self._conflict_tag.set_property("paragraph-background", palette.conflict_bg)
        self._conflict_tag.set_property("foreground", palette.conflict_fg)
        if self._sign is not None:
            self._sign.set_palette(palette)

    def set_scheme(self, scheme: GtkSource.StyleScheme | None) -> None:
        if scheme is not None:
            self.buffer.set_style_scheme(scheme)

    @property
    def widest_number(self) -> int:
        """The largest line number this view's gutters draw."""
        return max((r.widest_number for r in self._numbers), default=0)

    def set_number_floor(self, floor: str) -> None:
        """Width every number column reserves at least (the file's widest)."""
        for renderer in self._numbers:
            renderer.set_floor(floor)

    def set_line_numbers(self, shown: bool) -> None:
        for renderer in self._numbers:
            renderer.set_visible(shown)

    def set_focused(self, focused: bool) -> None:
        """The keyboard arrived (or left): a live cursor — Shift+arrows
        select only with one (measured: a hidden cursor moves nothing) —
        the current-line highlight, and the bold current line number."""
        self.view.set_cursor_visible(focused)
        self.view.set_highlight_current_line(focused)
        for renderer in self._numbers:
            renderer.set_cursor_bold(focused)

    def set_wrap(self, wrap: bool) -> None:
        self.view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR if wrap else Gtk.WrapMode.NONE)
        self.scroller.set_policy(
            Gtk.PolicyType.NEVER if wrap else Gtk.PolicyType.AUTOMATIC,
            Gtk.PolicyType.NEVER,
        )
        if not wrap:
            self.clear_pads()

    def set_marks(self, icons: dict[int, str]) -> None:
        self.marks = dict(icons)
        self._marker.set_marks(icons)

    def set_highlights(self, entries: Sequence[tuple[int, int, int, str]]) -> None:
        """Paint *entries* — (row, start, end, tone): code points [start,
        end) of paragraph *row* in the tone's tag (_TONE_STYLES) — in
        place of whatever was painted before. A span past the row's
        text (a dropped trailing CR) is clamped to it."""
        buffer = self.buffer
        if self._highlight_tags:
            start, end = buffer.get_bounds()
            for tag in self._highlight_tags.values():
                buffer.remove_tag(tag, start, end)
        self.highlights = []
        for row, first, last, tone in entries:
            style = _TONE_STYLES.get(tone)
            if style is None or not 0 <= row < len(self.rows):
                continue
            tag = self._highlight_tags.get(tone)
            if tag is None:
                tag = buffer.create_tag(f"git-hl-{tone}", **style)
                self._highlight_tags[tone] = tag
            width = len(self.rows[row].text)
            last = min(last, width)
            if first >= last:
                continue
            ok_a, a = buffer.get_iter_at_line_offset(row, first)
            ok_b, b = buffer.get_iter_at_line_offset(row, last)
            if ok_a and ok_b and a.get_line() == row and b.get_line() == row:
                buffer.apply_tag(tag, a, b)
                self.highlights.append((row, first, last, tone))

    # -- the split alignment's pads --

    def row_height(self, index: int) -> int:
        """Paragraph *index*'s height on screen, less any pad this view
        added to it — its natural height at the current width."""
        _ok, it = self.buffer.get_iter_at_line(index)
        _y, height = self.view.get_line_yrange(it)
        return max(0, height - self._pads.get(index, 0))

    def set_pad(self, index: int, pixels: int) -> None:
        """Put *pixels* under paragraph *index* (0 clears)."""
        current = self._pads.get(index, 0)
        if current == pixels:
            return
        start, end = self._paragraph(index)
        if current:
            self.buffer.remove_tag(self._pad_tags[current], start, end)
        if pixels:
            tag = self._pad_tags.get(pixels)
            if tag is None:
                tag = self.buffer.create_tag(f"git-pad-{pixels}", pixels_below_lines=pixels)
                self._pad_tags[pixels] = tag
            self.buffer.apply_tag(tag, start, end)
            self._pads[index] = pixels
        else:
            self._pads.pop(index, None)

    def clear_pads(self) -> None:
        for index in list(self._pads):
            self.set_pad(index, 0)

    # -- the cursor --

    def place_cursor(self, index: int) -> None:
        if 0 <= index < len(self.rows):
            _ok, it = self.buffer.get_iter_at_line(index)
            self.buffer.place_cursor(it)

    def cursor_row(self) -> int:
        """The row the insert mark is on — for a line selection, its last
        selected row whichever end the mark is on: the snap parks a
        downward drag's mark at the start of the line after, which is no
        row the user chose, and an upward drag's (Shift+Up, a drag that
        ends above where it started) at the first row. `c` and `e` speak
        of the selection's last line either way."""
        rows = self.selected_rows()
        if rows is not None:
            return rows[1]
        return self.buffer.get_iter_at_mark(self.buffer.get_insert()).get_line()

    # -- the selection --

    def _on_mark_set(self, buffer: Gtk.TextBuffer, _iter: Gtk.TextIter, mark: Gtk.TextMark) -> None:
        if self._snapping or mark.get_name() not in ("insert", "selection_bound"):
            return
        self._snapping = True
        try:
            self._snap()
            self._owned = _selection_bounds(buffer) is not None
        finally:
            self._snapping = False
        if self._on_selection is not None:
            self._on_selection(self)

    def select_match(self, row: int, start: int, end: int) -> bool:
        """Select the find bar's match — characters *start*..*end* of
        paragraph *row* — without it becoming a line selection: the snap
        stays out, and the buttons read the hunk as unselected."""
        ok_a, first = self.buffer.get_iter_at_line_offset(row, start)
        ok_b, last = self.buffer.get_iter_at_line_offset(row, end)
        if not (ok_a and ok_b):
            return False
        self._snapping = True
        try:
            self.buffer.select_range(first, last)
            self._owned = False
        finally:
            self._snapping = False
        if self._on_selection is not None:
            self._on_selection(self)
        return True

    def _snap(self) -> None:
        """Widen the buffer's selection to whole paragraphs — the start of
        its first line to the start of the line after its last (the
        newline included, so the highlight runs to the edge) — keeping
        which end the insert mark is on, so Shift+arrows keep extending
        from the same side. Nothing to do without a selection, or when
        it is already snapped (the re-entry from select_range)."""
        buffer = self.buffer
        bounds = _selection_bounds(buffer)
        if bounds is None:
            return
        start, end = bounds
        first = start.get_line()
        last = end.get_line()
        if last > first and end.get_line_offset() == 0:
            last -= 1  # the selection ends exactly on the newline of *last*
        _ok, a = buffer.get_iter_at_line(first)
        _ok, b = buffer.get_iter_at_line(last)
        if not b.ends_line():
            b.forward_to_line_end()
        b.forward_char()  # the newline; a no-op on the last line
        if start.equal(a) and end.equal(b):
            return
        insert = buffer.get_iter_at_mark(buffer.get_insert())
        if insert.equal(end):
            buffer.select_range(b, a)
        else:
            buffer.select_range(a, b)

    def selected_rows(self) -> tuple[int, int] | None:
        """The inclusive row span the buffer's (snapped) selection covers,
        or None — for the find bar's match too."""
        if not self._owned:
            return None
        bounds = _selection_bounds(self.buffer)
        if bounds is None:
            return None
        start, end = bounds
        first = start.get_line()
        last = end.get_line()
        if last > first and end.get_line_offset() == 0:
            last -= 1
        last = min(last, len(self.rows) - 1)
        if last < first:
            return None
        return first, last

    def select_rows(self, first: int, last: int) -> None:
        """Select rows *first*..*last* (inclusive, either order) as a drag
        would — the insert mark at the end, so Shift+Down extends it."""
        if not self.rows:
            return
        first, last = sorted((max(0, first), min(last, len(self.rows) - 1)))
        _ok, a = self.buffer.get_iter_at_line(first)
        _ok, b = self.buffer.get_iter_at_line(last)
        if not b.ends_line():
            b.forward_to_line_end()
        b.forward_char()
        self.buffer.select_range(b, a)

    def clear_selection(self) -> None:
        buffer = self.buffer
        if buffer.get_has_selection():
            buffer.place_cursor(buffer.get_iter_at_mark(buffer.get_insert()))

    def selection_text(self) -> str:
        """The selected text, or with no selection the whole view's."""
        bounds = _selection_bounds(self.buffer)
        start, end = bounds if bounds is not None else self.buffer.get_bounds()
        return self.buffer.get_text(start, end, False)

    def _gutter_row(self, y: float) -> int | None:
        """The row under gutter y (the LEFT text window's coordinates)."""
        if not self.rows:
            return None
        _x, buffer_y = self.view.window_to_buffer_coords(Gtk.TextWindowType.LEFT, 0, int(y))
        # PyGObject hands back (target_iter, line_top) — the C out
        # parameters in order, no boolean first.
        it, _top = self.view.get_line_at_y(buffer_y)
        return min(it.get_line(), len(self.rows) - 1)

    def gutter_y(self, row: int) -> float | None:
        """Probe: a y in the gutter (the LEFT text window's coordinates)
        over *row*, the inverse of _gutter_row — None before the view has
        a layout."""
        if not self.rows or not 0 <= row < len(self.rows):
            return None
        _ok, it = self.buffer.get_iter_at_line(row)
        rect = self.view.get_iter_location(it)
        if rect.height <= 0:
            return None
        middle = rect.y + rect.height // 2
        _wx, wy = self.view.buffer_to_window_coords(Gtk.TextWindowType.LEFT, rect.x, middle)
        return float(wy)

    def gutter_press(self, y: float, shift: bool = False) -> bool:
        """A press on the line numbers at gutter *y*: the row under it is
        selected (with Shift, the selection extends from the far end of
        what is selected); a drag then goes through gutter_extend."""
        row = self._gutter_row(y)
        if row is None:
            return False
        current = self.selected_rows()
        if shift and current is not None:
            self._gutter_anchor = current[0] if row >= current[0] else current[1]
        else:
            self._gutter_anchor = row
        self.view.grab_focus()
        self.select_rows(self._gutter_anchor, row)
        return True

    def gutter_extend(self, y: float) -> bool:
        """The drag after gutter_press reached gutter *y*."""
        if self._gutter_anchor is None:
            return False
        row = self._gutter_row(y)
        if row is None:
            return False
        self.select_rows(self._gutter_anchor, row)
        return True

    def _on_gutter_drag_begin(self, gesture: Gtk.GestureDrag, _x: float, y: float) -> None:
        shift = bool(gesture.get_current_event_state() & Gdk.ModifierType.SHIFT_MASK)
        if self.gutter_press(y, shift):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_gutter_drag_update(self, gesture: Gtk.GestureDrag, _dx: float, dy: float) -> None:
        _ok, _x, y = gesture.get_start_point()
        self.gutter_extend(y + dy)


class _ActionButton(Gtk.Button):
    """A header's button: a label that becomes a spinner while the page
    runs what it asked for (a Gtk.Stack, so the width holds). *on_click* is
    held: hand it over through `weakly`."""

    def __init__(self, on_click: Callable[[], None]) -> None:
        super().__init__()
        self.add_css_class("flat")
        self.add_css_class("git-action")
        self._stack = Gtk.Stack()
        self._label = Gtk.Label()
        self._stack.add_named(self._label, "label")
        self._stack.add_named(Gtk.Spinner(spinning=True), "spinner")
        self.set_child(self._stack)
        self._on_click = on_click
        weakly.connect(self, "clicked", self._clicked, drop=True)

    def _clicked(self) -> None:
        self._on_click()

    def set_text(self, text: str) -> None:
        self._label.set_text(text)

    def text(self) -> str:
        return self._label.get_text()

    def set_spinning(self, spinning: bool) -> None:
        self._stack.set_visible_child_name("spinner" if spinning else "label")


# -- split layout allocation ---------------------------------------------------


class _SplitPane(Gtk.Widget):
    """Two children side by side, each half the width, that tells its owner
    when its width changed — the hook the split layout's alignment pass
    hangs on. A Gtk.Box allocates through its layout manager and never
    calls `do_size_allocate`; a bare widget does, so this one allocates its
    two halves itself. The pass runs a beat after the allocation (the text
    views validate their wrapped heights in an idle of their own) and
    coalesces across a resize's stream of allocations. *on_resized* is held:
    the owner hands it over through `weakly`."""

    __gtype_name__ = "CollinsDiffSplitPane"

    def __init__(self, left: Gtk.Widget, right: Gtk.Widget, on_resized: Callable[[], None]) -> None:
        super().__init__()
        self._left = left
        self._right = right
        self._on_resized = on_resized
        self._size = (-1, -1)
        self._source = 0
        left.set_parent(self)
        right.set_parent(self)

    def do_get_request_mode(self) -> Gtk.SizeRequestMode:
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation: Gtk.Orientation, for_size: int) -> tuple:
        if orientation == Gtk.Orientation.HORIZONTAL:
            minimum = natural = 0
            for child in (self._left, self._right):
                child_min, child_nat, _b, _c = child.measure(orientation, -1)
                minimum += child_min
                natural += child_nat
            return (minimum, natural, -1, -1)
        half = for_size // 2 if for_size > 0 else -1
        minimum = natural = 0
        for child, width in ((self._left, half), (self._right, for_size - half if for_size > 0 else -1)):
            child_min, child_nat, _b, _c = child.measure(orientation, width)
            minimum = max(minimum, child_min)
            natural = max(natural, child_nat)
        return (minimum, natural, -1, -1)

    def do_size_allocate(self, width: int, height: int, baseline: int) -> None:
        half = width // 2
        self._left.allocate(half, height, -1, None)
        self._right.allocate(
            width - half, height, -1, Gsk.Transform.new().translate(Graphene.Point().init(half, 0))
        )
        # A new width re-wraps every line; a new height at the same width
        # is a text view's validation landing (or the pass's own pads) —
        # either way the rows want measuring again. The pass converges:
        # once no pad changes, no height changes, and it stops firing.
        if (width, height) != self._size:
            self._size = (width, height)
            if self._source:
                GLib.source_remove(self._source)
            self._source = GLib.timeout_add(_ALIGN_SETTLE_MS, weakly.callback(self._fire))

    def _fire(self) -> bool:
        self._source = 0
        self._on_resized()
        return GLib.SOURCE_REMOVE

    def do_dispose(self) -> None:
        if self._source:
            GLib.source_remove(self._source)
            self._source = 0
        for child in (self._left, self._right):
            if child.get_parent() is self:
                child.unparent()
        Gtk.Widget.do_dispose(self)


# -- sections -------------------------------------------------------------------


@dataclass
class _Options:
    """What `DiffView.set_options` decided, as the sections read it:
    *split* is the layout already resolved (auto → the breakpoint's word)."""

    split: bool
    line_numbers: bool
    wrap: bool
    word_diff: bool
    hide_whitespace: bool = False


_HUNK_SERIALS = itertools.count(1)


class _NoteCard(Gtk.Box):
    """One note under its hunk (decision 5: a card, not an inline row):
    who wrote it and where it sits, the summary and the rationale — or,
    while it is being written, a text editor with *Save* / *Cancel*
    (`Ctrl+Enter` saves, `Esc` cancels). A draft (*note* None) is a card
    for a note not yet in the store; cancelling one removes it. Every
    word shows through `set_text`; the editor's text is bounded by
    diffnotes when it is saved. It holds neither its section nor the view:
    both properties are None once they are gone."""

    def __init__(
        self,
        section: _NoteHost,
        owner: DiffView,
        note: diffnotes.Note | None,
        side: str,
        line: int,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.add_css_class("git-note")
        self._section_ref = weakly.ref(section)
        self._owner_ref = weakly.ref(owner)
        self.note = note
        self.side = side
        self.line = line
        self.editing = False
        self._commit_button: Gtk.Button | None = None

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.add_css_class("git-note-header")
        self._source = Gtk.Label(xalign=0.0)
        self._source.add_css_class("caption-heading")
        header.append(self._source)
        self._where = Gtk.Label(xalign=0.0, hexpand=True)
        self._where.add_css_class("caption")
        self._where.add_css_class("dim-label")
        header.append(self._where)
        self._edit = Gtk.Button(label=_("Edit"))
        self._edit.add_css_class("flat")
        self._edit.add_css_class("caption")
        weakly.connect(self._edit, "clicked", self.start_edit, drop=True)
        header.append(self._edit)
        self._delete = Gtk.Button(label=_("Delete"))
        self._delete.add_css_class("flat")
        self._delete.add_css_class("caption")
        weakly.connect(self._delete, "clicked", self._on_delete_clicked, drop=True)
        header.append(self._delete)
        self.append(header)

        self._stack = Gtk.Stack()
        self._stack.set_hhomogeneous(False)
        self._stack.set_vhomogeneous(False)
        shown = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self._summary = Gtk.Label(xalign=0.0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        self._summary.add_css_class("git-note-summary")
        shown.append(self._summary)
        self._rationale = Gtk.Label(xalign=0.0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        self._rationale.add_css_class("dim-label")
        self._rationale.add_css_class("git-note-rationale")
        shown.append(self._rationale)
        self._stack.add_named(shown, "show")
        editor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._text = Gtk.TextView()
        self._text.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._text.set_accepts_tab(False)
        self._text.set_left_margin(6)
        self._text.set_right_margin(6)
        self._text.set_top_margin(4)
        self._text.set_bottom_margin(4)
        self._text.add_css_class("git-note-editor")
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        weakly.connect(keys, "key-pressed", self._on_editor_key)
        self._text.add_controller(keys)
        scroller = Gtk.ScrolledWindow(child=self._text)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_propagate_natural_height(True)
        scroller.set_max_content_height(_NOTE_EDITOR_MAX_HEIGHT)
        scroller.set_min_content_height(48)
        scroller.add_css_class("git-note-editor-frame")
        editor.append(scroller)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        hint = Gtk.Label(xalign=0.0, hexpand=True)
        hint.set_text(_("Ctrl+Enter saves · Esc cancels"))
        hint.add_css_class("caption")
        hint.add_css_class("dim-label")
        buttons.append(hint)
        cancel = Gtk.Button(label=_("Cancel"))
        weakly.connect(cancel, "clicked", self.cancel, drop=True)
        buttons.append(cancel)
        save = Gtk.Button(label=_("Save"))
        save.add_css_class("suggested-action")
        weakly.connect(save, "clicked", self.commit, drop=True)
        buttons.append(save)
        editor.append(buttons)
        self._stack.add_named(editor, "edit")
        self.append(self._stack)
        self.set_note(note)

    @property
    def section(self) -> _NoteHost | None:
        return self._section_ref()

    @property
    def _owner(self) -> DiffView | None:
        return self._owner_ref()

    def _on_delete_clicked(self) -> None:
        if (owner := self._owner) is not None:
            owner.delete_note(self.note.id if self.note else "")

    # -- words --

    def set_note(self, note: diffnotes.Note | None) -> None:
        self.note = note
        if note is not None:
            self.side, self.line = note.side, note.line
        source = note.source if note is not None else diffnotes.USER
        for css in ("git-note-user", "git-note-agent"):
            self.remove_css_class(css)
        self.add_css_class(f"git-note-{source}")
        who = _("You") if source == diffnotes.USER else _("Agent")
        if note is not None and note.author:
            who = f"{who} · {note.author}"
        self._source.set_text(who)
        where = _("new line {n}") if self.side == diffmodel.NEW else _("old line {n}")
        self._where.set_text(where.format(n=self.line))
        self._summary.set_text(note.summary if note is not None else "")
        self._rationale.set_text(note.rationale or "" if note is not None else "")
        self._rationale.set_visible(bool(note is not None and note.rationale))
        self._edit.set_visible(note is not None and source == diffnotes.USER and not self.editing)
        self._delete.set_visible(note is not None and not self.editing)

    @property
    def draft(self) -> bool:
        return self.note is None

    # -- the editor --

    def start_edit(self) -> None:
        """Open the editor on the note's text (empty for a draft) and put
        the keyboard in it."""
        if self.editing:
            self._text.grab_focus()
            return
        self.editing = True
        text = diffnotes.join_note_text(self.note.summary, self.note.rationale) if self.note else ""
        buffer = self._text.get_buffer()
        buffer.set_text(text)
        buffer.place_cursor(buffer.get_end_iter())
        self._stack.set_visible_child_name("edit")
        self._edit.set_visible(False)
        self._delete.set_visible(False)
        # The keyboard first, then the view (which may drop another draft:
        # its editor must not be the focus widget when it goes).
        self._text.grab_focus()
        if (owner := self._owner) is not None:
            owner.on_note_editing(self, True)
        GLib.idle_add(weakly.callback(self._refocus), priority=GLib.PRIORITY_DEFAULT)

    def _refocus(self) -> bool:
        if self.editing and self._text.get_root() is not None:
            self._text.grab_focus()
        return GLib.SOURCE_REMOVE

    def text(self) -> str:
        buffer = self._text.get_buffer()
        start, end = buffer.get_bounds()
        return buffer.get_text(start, end, False)

    def set_text(self, text: str) -> None:
        self._text.get_buffer().set_text(text)

    def unsaved(self) -> bool:
        """Whether the editor's text is something, and not the saved note's."""
        saved = diffnotes.join_note_text(self.note.summary, self.note.rationale) if self.note else ""
        text = self.text().strip()
        return bool(text) and text != saved.strip()

    def commit(self) -> bool:
        """`Ctrl+Enter` / *Save*: hand the text to the view; an empty text
        keeps the editor open (a note needs a summary)."""
        owner = self._owner
        if not self.editing or owner is None:
            return False
        return owner.on_note_saved(self, self.text())

    def cancel(self) -> None:
        """`Esc` / *Cancel*: close the editor, keeping the note as it was;
        a draft goes away."""
        owner = self._owner
        if self.editing and owner is not None:
            owner.on_note_cancelled(self)

    def finish(self) -> None:
        """Back to the card (the view calls it after a save or cancel)."""
        self.close_quietly()
        if (owner := self._owner) is not None:
            owner.on_note_editing(self, False)

    def close_quietly(self) -> None:
        """Back to the card without telling the view (it already knows)."""
        self.editing = False
        self._stack.set_visible_child_name("show")
        self.set_note(self.note)

    def _on_editor_key(self, _ctrl, keyval: int, _keycode: int, state) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.cancel()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter) and (
            state & Gdk.ModifierType.CONTROL_MASK
        ):
            self.commit()
            return True
        return False


class _NoteHost:
    """What a widget that carries note cards has in common — a hunk
    section and a gap row: the `.git-hunk-notes` box under its lines,
    the cards by note id, the drafts at the end, and the agent-notes
    fold. The host is what a `_NoteCard.section` is: `file`, `outside`
    (whether its notes anchor by number, no hunk to key on), `grab()`
    to put the keyboard back after an editor closes, and the card
    calls below. `_init_notes` builds the box; the host appends it.

    `_owner` is the view, weakly: the host sits inside it. It is there for
    as long as the host is shown, and None after."""

    outside = False
    file: diffmodel.File
    _owner_ref: Callable[[], DiffView | None]

    @property
    def _owner(self) -> DiffView | None:
        return self._owner_ref()

    def _init_notes(self) -> Gtk.Box:
        self._cards: dict[str, _NoteCard] = {}
        self._drafts: list[_NoteCard] = []
        self._agent_notes_shown = True
        self._notes_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._notes_box.add_css_class("git-hunk-notes")
        self._notes_box.set_visible(False)
        return self._notes_box

    def grab(self) -> bool:  # pragma: no cover - the hosts override it
        return False

    def _set_cards(self, notes: Sequence[diffnotes.Note]) -> None:
        """Show *notes* as this host's cards (kept by note id, so one
        being edited keeps its editor), in the store's order, drafts
        last."""
        wanted = {note.id: note for note in notes}
        for note_id in list(self._cards):
            if note_id not in wanted:
                self._remove_card(self._cards.pop(note_id))
        for note in notes:
            card = self._cards.get(note.id)
            if card is None:
                card = _NoteCard(self, self._owner, note, note.side, note.line)
                self._cards[note.id] = card
            else:
                card.set_note(note)
        for child in list(self._cards.values()) + list(self._drafts):
            if child.get_parent() is self._notes_box:
                self._notes_box.remove(child)
        for note in notes:
            self._notes_box.append(self._cards[note.id])
        for draft in self._drafts:
            self._notes_box.append(draft)
        self._sync_cards_shown()

    def set_agent_notes_shown(self, shown: bool) -> None:
        """`a`: the agent's cards fold away (their markers stay)."""
        self._agent_notes_shown = shown
        self._sync_cards_shown()

    def _sync_cards_shown(self) -> None:
        any_shown = False
        for card in self._cards.values():
            agent = card.note is not None and card.note.source == diffnotes.AGENT
            visible = self._agent_notes_shown or not agent
            card.set_visible(visible)
            any_shown = any_shown or visible
        self._notes_box.set_visible(any_shown or bool(self._drafts))

    def add_draft(self, side: str, line: int) -> _NoteCard:
        """A card for a note not yet written, at the end of the notes."""
        card = _NoteCard(self, self._owner, None, side, line)
        self._drafts.append(card)
        self._notes_box.append(card)
        self._notes_box.set_visible(True)
        return card

    def drop_draft(self, card: _NoteCard) -> None:
        if card in self._drafts:
            self._drafts.remove(card)
            self._remove_card(card)
            self._sync_cards_shown()

    def _remove_card(self, card: _NoteCard) -> None:
        """Take *card* out of the tree: the keyboard moves off it first
        (the host's view takes it), it hides now, and it is unparented
        _CARD_REAP_MS later — never in the turn its editor's focus left
        (see the constant)."""
        root = self.get_root()
        focus = root.get_focus() if root is not None else None
        if focus is not None and (focus is card or focus.is_ancestor(card)):
            if not self.grab():
                root.set_focus(None)
        card.set_visible(False)
        GLib.timeout_add(_CARD_REAP_MS, weakly.callback(self._reap_card, card))

    def _reap_card(self, card: _NoteCard) -> bool:
        if card.get_parent() is self._notes_box:
            self._notes_box.remove(card)
        return GLib.SOURCE_REMOVE

    def cards(self) -> list[_NoteCard]:
        """Every card in the box's order, drafts included."""
        return [c for c in self._cards.values()] + list(self._drafts)

    def first_user_card(self) -> _NoteCard | None:
        for card in self._cards.values():
            if card.note is not None and card.note.source == diffnotes.USER:
                return card
        return None


class _HunkSection(Gtk.Box, _NoteHost):
    """One hunk: its `@@` header row — the ranges, the context, and the
    buttons (*Stage hunk* · *Discard hunk*, whose words follow the load
    and the selection: gitpatch.action_labels) — over its view(s). Wears
    `.git-hunk`, and `.git-hunk-focused` while one of its views has the
    keyboard — the lit rail that says "current hunk". A right-click on a
    view pops the same actions plus Copy, Open in editor, Add note and
    Expand context, through the `hunk.*` action group on the section.
    Under the views sit the hunk's note cards (`set_marks`: the notes and
    highlights the store placed in this hunk, drawn as cards and as the
    marker column's glyphs, the highlights as tags on their rows).
    *on_focus* is held: the file section hands it over through `weakly`."""

    def __init__(
        self,
        file: diffmodel.File,
        hunk: diffmodel.Hunk,
        language: GtkSource.Language | None,
        scheme: GtkSource.StyleScheme | None,
        palette: diffmodel.DiffPalette,
        options: _Options,
        on_focus: Callable[[_HunkSection, bool], None],
        owner: DiffView,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("git-hunk")
        self.file = file
        self.hunk = hunk
        # A number no other section ever gets (an id() could be reused
        # once a dropped widget is freed): the probe that says "this hunk
        # kept its widget across a reload" compares these.
        self.serial = next(_HUNK_SERIALS)
        self._language = language
        self._scheme = scheme
        self._palette = palette
        self._options = options
        self._on_focus = on_focus
        self._owner_ref = weakly.ref(owner)
        self.views: list[_HunkView] = []
        self._body: Gtk.Widget | None = None
        self._pane: _SplitPane | None = None
        self._focused = False
        self._menu_view: _HunkView | None = None
        self._menu_popover: Gtk.PopoverMenu | None = None
        # The marks placed in this hunk — (mark, line index into
        # hunk.lines); the cards are the note host's (_NoteHost).
        self._placed_notes: list[tuple[diffnotes.Note, int]] = []
        self._placed_highlights: list[tuple[diffnotes.Highlight, int]] = []

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("git-hunk-header")
        ranges = Gtk.Label(xalign=0.0)
        ranges.add_css_class("git-hunk-ranges")
        header.append(ranges)
        self._ranges = ranges
        context = Gtk.Label(xalign=0.0, hexpand=True)
        context.set_ellipsize(Pango.EllipsizeMode.END)
        context.set_single_line_mode(True)
        context.add_css_class("dim-label")
        context.add_css_class("git-hunk-context")
        header.append(context)
        self._context = context
        self._sync_header()
        # The buttons: the stage / unstage / revert one, and discard on
        # the unstaged load (sync_actions words them).
        self.actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.actions.add_css_class("git-hunk-actions")
        self.primary_button = _ActionButton(weakly.callback(self._owner_request, False))
        self.discard_button = _ActionButton(weakly.callback(self._owner_request, True))
        self.actions.append(self.primary_button)
        self.actions.append(self.discard_button)
        header.append(self.actions)
        self.header = header
        self.append(header)
        self.append(self._init_notes())
        self._install_actions()
        self._build_body()
        self.sync_actions()

    # -- building --

    def _make_view(self, numbers: Sequence[str]) -> _HunkView:
        view = _HunkView(
            self._language,
            self._scheme,
            self._palette,
            numbers,
            sign=True,
            line_numbers=self._options.line_numbers,
            wrap=self._options.wrap,
            on_selection=weakly.callback(self._on_view_selection),
        )
        focus = Gtk.EventControllerFocus()
        weakly.connect(focus, "enter", self._on_focus_enter)
        weakly.connect(focus, "leave", self._on_focus_leave)
        view.view.add_controller(focus)
        # The context menu: claimed in the capture phase, ahead of the
        # text view's own (Cut / Paste / Select all — none of them the
        # point here).
        secondary = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        secondary.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        weakly.connect(secondary, "pressed", self._on_view_secondary_click)
        view.view.add_controller(secondary)
        return view

    def _install_actions(self) -> None:
        """The `hunk.*` actions the context menu fires: the menu sits on the
        section (`contextmenu`), and looks them up from there."""
        group = Gio.SimpleActionGroup()
        for name, handler in (
            ("primary", lambda self: self._owner_request(False)),
            ("discard", lambda self: self._owner_request(True)),
            ("copy", lambda self: self._copy()),
            ("open", lambda self: self._owner.open_from(self)),
            ("note", lambda self: self._owner.request_note(self)),
            ("expand", lambda self: self._owner.expand_gap_before(self)),
        ):
            action = Gio.SimpleAction.new(name, None)
            weakly.connect_fn(action, "activate", self, handler, drop=True)
            group.add_action(action)
        self.insert_action_group(_HUNK_ACTIONS, group)

    def _on_view_secondary_click(self, gesture: Gtk.GestureClick, _n: int, x: float, y: float) -> None:
        view = self._view_of(gesture.get_widget())
        if view is not None:
            self._on_secondary_click(gesture, view, x, y)

    def _on_secondary_click(self, gesture: Gtk.GestureClick, view: _HunkView, x: float, y: float) -> None:
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._menu_view = view
        selected = self.selection() is not None
        if not selected:
            # The menu's *Add note* and *Open in editor* speak of the
            # cursor line: put it under the pointer (a selection stays —
            # placing the cursor would clear it).
            _bx, by = view.view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x), int(y))
            it, _top = view.view.get_line_at_y(by)  # (target_iter, line_top): no boolean first
            view.place_cursor(min(it.get_line(), max(0, len(view.rows) - 1)))
        popover = Gtk.PopoverMenu.new_from_model(self.context_menu(selected))
        self._menu_popover = popover
        contextmenu.popup_at(popover, view.view, x, y, halign=Gtk.Align.START)
        weakly.connect(popover, "map", self._on_menu_mapped, drop=True)

    def _on_menu_mapped(self) -> None:
        """The menu is about its view, which is the focused one while the menu
        has the keyboard (`_on_focus_leave`): the line it speaks of is lit."""
        if self._menu_view in self.views:
            self._set_focused(self._menu_view)

    def context_menu(self, selected: bool) -> Gio.Menu:
        """The right-click menu's model: the hunk's two actions worded for
        the load and the selection, then Copy / Open in editor / Add note /
        Expand context, over the `hunk.*` group. A review view's (the PR
        page's) is Copy and Add note, and Expand context while it has a
        context reader: nothing there is the working tree's."""
        menu = Gio.Menu()
        if self._owner.review:
            menu.append(_("Copy"), f"{_HUNK_ACTIONS}.copy")
            menu.append(_("Add note"), f"{_HUNK_ACTIONS}.note")
            if self._owner.has_context:
                menu.append(_("Expand context"), f"{_HUNK_ACTIONS}.expand")
            return menu
        primary, discard = gitpatch.action_labels(self._owner.loaded, gitpatch.HUNK, selected)
        acts = Gio.Menu()
        acts.append(primary, f"{_HUNK_ACTIONS}.primary")
        if discard is not None:
            acts.append(discard, f"{_HUNK_ACTIONS}.discard")
        menu.append_section(None, acts)
        more = Gio.Menu()
        more.append(_("Copy"), f"{_HUNK_ACTIONS}.copy")
        more.append(_("Open in editor"), f"{_HUNK_ACTIONS}.open")
        more.append(_("Add note"), f"{_HUNK_ACTIONS}.note")
        more.append(_("Expand context"), f"{_HUNK_ACTIONS}.expand")
        menu.append_section(None, more)
        return menu

    def open_context_menu(self, view: _HunkView, row: int) -> Gtk.PopoverMenu | None:
        """Probe: a right-click on *row* of *view*, through the gesture's
        handler with the pointer over the row (the WIDGET window's
        coordinates); the popover it left up, for its model and popdown."""
        if view not in self.views or not view.rows or not 0 <= row < len(view.rows):
            return None
        _ok, it = view.buffer.get_iter_at_line(row)
        rect = view.view.get_iter_location(it)
        if rect.height <= 0:
            return None
        middle = rect.y + rect.height // 2
        x, y = view.view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, rect.x + 4, middle)
        self._on_secondary_click(Gtk.GestureClick(), view, float(x), float(y))
        return self._menu_popover

    def _copy(self) -> None:
        view = self._menu_view if self._menu_view in self.views else self.focused_view
        if view is None and self.views:
            view = self.views[0]
        if view is None:
            return
        display = self.get_display()
        if display is not None:
            display.get_clipboard().set(view.selection_text())

    # -- the buttons --

    def _owner_request(self, discard: bool) -> None:
        self._owner.request_hunk(self, discard)

    def sync_actions(self) -> None:
        """Word the buttons for the load and the selection (the spec's
        table), with the keys' hints; the discard button shows on the
        unstaged load alone."""
        if self._owner.review:
            self.actions.set_visible(False)  # read-only: nothing to stage
            return
        selected = self.selection() is not None
        primary, discard = gitpatch.action_labels(self._owner.loaded, gitpatch.HUNK, selected)
        self.primary_button.set_text(primary)
        self.primary_button.set_tooltip_text(keybindings.with_hint(primary, "git.stage"))
        self.discard_button.set_visible(discard is not None)
        if discard is not None:
            self.discard_button.set_text(discard)
            self.discard_button.set_tooltip_text(keybindings.with_hint(discard, "git.discard"))
        # An unmerged file takes no partial patch (gitpatch refuses the
        # keys too): its hunks carry no buttons, the file header's Stage
        # file marks it resolved.
        self.actions.set_visible(self._owner.loaded is not None and not self.file.conflict)

    def button(self, discard: bool) -> _ActionButton:
        return self.discard_button if discard else self.primary_button

    def set_busy(self, busy: bool, acting: _ActionButton | None) -> None:
        for button in (self.primary_button, self.discard_button):
            button.set_sensitive(not busy)
            button.set_spinning(busy and button is acting)

    # -- the selection --

    def _on_view_selection(self, view: _HunkView) -> None:
        if view not in self.views:
            return  # a view still being built
        self._owner.on_hunk_selection(self, view)

    def selection(self) -> tuple[int, int] | None:
        """The selected patch lines as inclusive indexes into
        `hunk.lines` — the lowest and highest a selected row shows (a
        span in patch order, as gitpatch.LineRange reads it) — or None
        when no row is selected, or only padding is."""
        for view in self.views:
            rows = view.selected_rows()
            if rows is None:
                continue
            lines = [row.line for row in view.rows[rows[0] : rows[1] + 1] if row.line is not None]
            if lines:
                return min(lines), max(lines)
        return None

    def clear_selection(self) -> None:
        for view in self.views:
            view.clear_selection()

    def _sync_header(self) -> None:
        hunk = self.hunk
        self._ranges.set_text(f"@@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@")
        self._context.set_text(hunk.context)

    def rebase(self, file: diffmodel.File, hunk: diffmodel.Hunk) -> None:
        """A reload kept this section for *hunk* of *file* — the same lines
        under the same key (diffmodel.stable_key leaves the spans and the
        index out), maybe at other numbers or another index: re-point it,
        re-word the header, and renumber the views' gutters in place — the
        buffers, and with them the selection, the cursor and the marks,
        stay as they are."""
        moved = (hunk.old_start, hunk.new_start) != (self.hunk.old_start, self.hunk.new_start)
        self.file = file
        self.hunk = hunk
        self._sync_header()
        if not moved:
            return
        rows = self._layout_rows(hunk)
        if len(rows) != len(self.views) or not all(
            view.renumber(view_rows) for view, view_rows in zip(self.views, rows, strict=True)
        ):
            self._build_body()  # the rows no longer line up (they must): draw afresh

    def _layout_rows(
        self, hunk: diffmodel.Hunk, split: Sequence[diffmodel.SplitRow] | None = None
    ) -> list[list[_Row]]:
        """The rows each view of the current layout draws for *hunk*: the
        old and the new side's in split (over *split*, the hunk's
        `diffmodel.split_rows`, computed here when not handed in), the
        one list in stack."""
        if self._options.split:
            rows = diffmodel.split_rows(hunk) if split is None else split
            line_index = {id(line): i for i, line in enumerate(hunk.lines)}
            old_rows = [
                _Row(r.old.kind, r.old.text, r.old.old, None, line_index.get(id(r.old)))
                if r.old
                else _Row(PAD, "", None, None)
                for r in rows
            ]
            new_rows = [
                _Row(r.new.kind, r.new.text, None, r.new.new, line_index.get(id(r.new)))
                if r.new
                else _Row(PAD, "", None, None)
                for r in rows
            ]
            return [old_rows, new_rows]
        return [
            [_Row(line.kind, line.text, line.old, line.new, index) for index, line in enumerate(hunk.lines)]
        ]

    def _build_body(self) -> None:
        if self._body is not None:
            contextmenu.close(self._menu_popover)
            self._menu_popover = self._menu_view = None
            self.remove(self._body)
            self._body = None
            self._pane = None
        self.views = []
        hunk = self.hunk
        emphasis = diffmodel.word_emphasis(hunk) if self._options.word_diff else []
        # The whitespace-only lines drawn as context (Hide whitespace
        # changes), in hunk line indexes; each view maps them to its rows.
        plain_lines = (
            diffmodel.whitespace_only_lines(hunk) if self._options.hide_whitespace else frozenset()
        )
        if self._options.split:
            rows = diffmodel.split_rows(hunk)
            old_rows, new_rows = self._layout_rows(hunk, rows)
            old_plain = [i for i, r in enumerate(old_rows) if r.line in plain_lines]
            new_plain = [i for i, r in enumerate(new_rows) if r.line in plain_lines]
            # Emphasis speaks in hunk line indexes; the buffers in row indexes.
            old_index = {id(r.old): i for i, r in enumerate(rows) if r.old is not None}
            new_index = {id(r.new): i for i, r in enumerate(rows) if r.new is not None}
            old_emphasis: dict[int, tuple[tuple[int, int], ...]] = {}
            new_emphasis: dict[int, tuple[tuple[int, int], ...]] = {}
            for entry in emphasis:
                line = hunk.lines[entry.line_index]
                if entry.side == diffmodel.OLD and id(line) in old_index:
                    old_emphasis[old_index[id(line)]] = entry.spans
                elif entry.side == diffmodel.NEW and id(line) in new_index:
                    new_emphasis[new_index[id(line)]] = entry.spans
            old_view = self._make_view((diffmodel.OLD,))
            new_view = self._make_view((diffmodel.NEW,))
            old_view.set_rows(old_rows, old_emphasis, conflict=self.file.conflict, plain=old_plain)
            new_view.set_rows(new_rows, new_emphasis, conflict=self.file.conflict, plain=new_plain)
            self.views = [old_view, new_view]
            pane = _SplitPane(
                old_view.scroller, new_view.scroller, weakly.callback(self._align_rows)
            )
            pane.add_css_class("git-hunk-split")
            self._pane = pane
            self._body = pane
        else:
            (rows,) = self._layout_rows(hunk)
            by_line = {entry.line_index: entry.spans for entry in emphasis}
            view = self._make_view((diffmodel.OLD, diffmodel.NEW))
            view.set_rows(rows, by_line, conflict=self.file.conflict, plain=plain_lines)
            self.views = [view]
            self._body = view.scroller
        # Between the header and the note cards (a rebuilt body must not
        # land under the notes).
        self.insert_child_after(self._body, self.header)
        self._apply_view_marks()

    # -- notes and highlights --

    def set_marks(
        self,
        notes: Sequence[tuple[diffnotes.Note, int]],
        highlights: Sequence[tuple[diffnotes.Highlight, int]],
    ) -> None:
        """Show *notes* and *highlights* — each with the index into
        hunk.lines the store placed it at — as this hunk's: the cards
        (kept by note id, so one being edited keeps its editor), the
        marker glyphs and the highlight tags on the views."""
        self._placed_notes = list(notes)
        self._placed_highlights = list(highlights)
        self._set_cards([note for note, _index in notes])
        self._apply_view_marks()

    def _apply_view_marks(self) -> None:
        """The marker column's glyphs and the highlight tags per view: a
        row carrying a note shows the note's glyph (over a highlight's),
        the side's view in split, the one view in stack."""
        for view in self.views:
            side = self.side_of(view)
            both = len(self.views) == 1
            icons: dict[int, str] = {}
            spans: list[tuple[int, int, int, str]] = []
            for mark, index in self._placed_highlights:
                if both or mark.side == side:
                    row = self._row_for(view, index)
                    icons[row] = _HIGHLIGHT_ICON
                    spans.append((row, mark.start, mark.end, mark.tone))
            for note, index in self._placed_notes:
                if both or note.side == side:
                    icons[self._row_for(view, index)] = _NOTE_ICON
            view.set_marks(icons)
            view.set_highlights(spans)

    def anchor_at_cursor(self, view: _HunkView | None = None) -> tuple[str, int]:
        """(side, 1-based line) a note asked for here would sit at: the
        cursor row of *view* (the focused view, else the last), its new
        number when it has one, else its old; a padding row takes the
        next numbered row; failing all, the hunk's first numbered line."""
        view = view if view in self.views else (self.focused_view or (self.views[-1] if self.views else None))
        if view is not None and view.rows:
            start = min(view.cursor_row(), len(view.rows) - 1)
            for row in view.rows[start:]:
                if row.new is not None:
                    return diffmodel.NEW, row.new
                if row.old is not None:
                    return diffmodel.OLD, row.old
        for line in self.hunk.lines:
            if line.new is not None:
                return diffmodel.NEW, line.new
            if line.old is not None:
                return diffmodel.OLD, line.old
        return diffmodel.NEW, 0

    @property
    def placed_notes(self) -> list[tuple[diffnotes.Note, int]]:
        return list(self._placed_notes)

    @property
    def placed_highlights(self) -> list[tuple[diffnotes.Highlight, int]]:
        return list(self._placed_highlights)

    def apply_options(self, options: _Options) -> None:
        """Re-read the options: a layout, word-diff or hide-whitespace
        change rebuilds the body, line numbers and wrap are flipped in
        place."""
        previous = self._options
        self._options = options
        if (
            options.split != previous.split
            or options.word_diff != previous.word_diff
            or options.hide_whitespace != previous.hide_whitespace
        ):
            self._build_body()
            return
        for view in self.views:
            view.set_line_numbers(options.line_numbers)
            view.set_wrap(options.wrap)
        if options.wrap and self._pane is not None:
            GLib.timeout_add(_ALIGN_SETTLE_MS, weakly.callback(self._align_rows))

    def set_scheme(self, scheme: GtkSource.StyleScheme | None, palette: diffmodel.DiffPalette) -> None:
        self._scheme = scheme
        self._palette = palette
        for view in self.views:
            view.set_scheme(scheme)
            view.set_palette(palette)

    # -- the split alignment pass --

    def _align_rows(self) -> None:
        """Even the two sides' row heights under wrap: whichever side's
        paragraph wrapped taller sets the row, the other gets the
        difference as pixels below its line."""
        if len(self.views) != 2 or not self._options.wrap:
            return
        old, new = self.views
        if not old.view.get_mapped() or not new.view.get_mapped():
            return
        count = min(len(old.rows), len(new.rows))
        for index in range(count):
            left, right = old.row_height(index), new.row_height(index)
            if left == 0 or right == 0:
                continue  # not validated yet; the next allocation asks again
            target = max(left, right)
            old.set_pad(index, target - left)
            new.set_pad(index, target - right)

    # -- focus --

    def _view_of(self, widget: Gtk.Widget) -> _HunkView | None:
        return next((view for view in self.views if view.view is widget), None)

    def _on_focus_enter(self, controller: Gtk.EventControllerFocus) -> None:
        self._set_focused(self._view_of(controller.get_widget()))

    def _set_focused(self, view: _HunkView | None) -> None:
        if view is not None:
            view.set_focused(True)
        if not self._focused:
            self._focused = True
            self.add_css_class("git-hunk-focused")
            self._on_focus(self, True)

    def _on_focus_leave(self, controller: Gtk.EventControllerFocus) -> None:
        view = self._view_of(controller.get_widget())
        # Into the hunk's own menu, which gives the keyboard to its view as it closes.
        in_menu = self._menu_popover is not None and self._menu_popover.get_visible()
        if view is not None and not (in_menu and view is self._menu_view):
            view.set_focused(False)
        if self._focused and not in_menu:
            self._focused = False
            self.remove_css_class("git-hunk-focused")
            self._on_focus(self, False)

    @property
    def focused(self) -> bool:
        return self._focused

    @property
    def marked(self) -> bool:
        """Whether a note or highlight marker sits on one of the hunk's
        lines (what `}` / `{` walk)."""
        return any(view.marks for view in self.views)

    def grab(self, line_index: int | None = None, side: str = diffmodel.NEW, focus: bool = True) -> bool:
        """Focus the view (the *side*'s in split) with the cursor on hunk
        line *line_index* (a Line's index in hunk.lines) when given. With
        *focus* False the cursor is placed and the keyboard stays where it
        is (the show_diff tool's reveal: the agent asked, nobody clicked)."""
        if not self.views:
            return False
        view = self.views[0]
        if len(self.views) == 2 and side == diffmodel.NEW:
            view = self.views[1]
        if line_index is not None and 0 <= line_index < len(self.hunk.lines):
            view.place_cursor(self._row_for(view, line_index))
        if not focus:
            return True
        return view.view.grab_focus()

    def _row_for(self, view: _HunkView, line_index: int) -> int:
        line = self.hunk.lines[line_index]
        if len(self.views) == 1:
            return line_index
        wanted = line.old if view is self.views[0] else line.new
        for index, row in enumerate(view.rows):
            number = row.old if view is self.views[0] else row.new
            if number is not None and number == wanted and row.kind == line.kind:
                return index
        return 0

    @property
    def focused_view(self) -> _HunkView | None:
        """The view holding the keyboard (one side's, in split), else None."""
        for view in self.views:
            root = view.view.get_root()
            if view.view.has_focus() or (root is not None and root.get_focus() is view.view):
                return view
        return None

    def side_of(self, view: _HunkView) -> str:
        """Which side *view* draws: OLD for the split's left view, NEW for
        the right one and for the stack's single view."""
        return diffmodel.OLD if len(self.views) == 2 and view is self.views[0] else diffmodel.NEW

    def cursor_line(self) -> tuple[str, int] | None:
        """(side, 1-based line number) under the cursor of the focused
        view, for `open-requested`: the new side's number when the line has
        one, else the old side's."""
        view = self.focused_view
        if view is None or not view.rows:
            return None
        row = view.rows[min(view.cursor_row(), len(view.rows) - 1)]
        if row.new is not None:
            return diffmodel.NEW, row.new
        if row.old is not None:
            return diffmodel.OLD, row.old
        return None


class _GapRow(Gtk.Box, _NoteHost):
    """An unchanged stretch between (or around) hunks: one ⇕ button on the
    left, where the line numbers are, the `⋯ n unchanged lines` words
    beside it, and the context view the click grows above the row. A
    click draws the whole gap (up to MAX_EXPAND_ALL lines; the row stays
    for any rest), and with nothing left the row hides and the context
    stands in its place. A trailing gap (`gap` None) is drawn as a bare
    `⋯` until it is measured — by the view when the row scrolls into
    sight, or by the click: its size needs the file's length, which only
    the context read knows — and folds away when the last hunk reaches
    the end of the file. A right-click on the drawn context pops Copy /
    Open in editor / Add note (the `gap.*` group): a note on a line no
    hunk carries, anchored by its number (diffnotes.CONTEXT_KEY), whose
    card sits under the row — with the context drawn or folded.
    *on_expand* is held: the file section hands it over through `weakly`."""

    outside = True

    def __init__(
        self,
        file: diffmodel.File,
        gap: diffmodel.Gap | None,
        position: str,
        hunk_index: int,
        language: GtkSource.Language | None,
        scheme: GtkSource.StyleScheme | None,
        palette: diffmodel.DiffPalette,
        options: _Options,
        on_expand: Callable[[_GapRow], None],
        owner: DiffView,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.file = file
        self.gap = gap
        self.position = position
        self.hunk_index = hunk_index
        self._language = language
        self._scheme = scheme
        self._palette = palette
        self._options = options
        self._on_expand = on_expand
        self._owner_ref = weakly.ref(owner)
        self._view: _HunkView | None = None
        self._lines: list[_Row] = []
        self._placed_notes: list[diffnotes.Note] = []
        self._menu_popover: Gtk.PopoverMenu | None = None
        self.shown = 0
        self.known = gap is not None  # a trailing gap's count is read lazily
        self.measuring = False  # a trailing gap's read is out

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row.add_css_class("git-gap")
        # The button first, on the left, then the words.
        button = Gtk.Button()
        image = Gtk.Image.new_from_icon_name(_UNFOLD_ICON)
        image.set_pixel_size(_GAP_ICON_PX)
        button.set_child(image)
        button.add_css_class("flat")
        button.add_css_class("git-gap-button")
        button.set_tooltip_text(_("Expand every unchanged line"))
        weakly.connect_fn(button, "clicked", self, lambda self: self._on_expand(self), drop=True)
        row.append(button)
        self._label = Gtk.Label(xalign=0.0, hexpand=True)
        self._label.add_css_class("dim-label")
        self._label.add_css_class("caption")
        row.append(self._label)
        self._row = row
        self.append(row)
        self.append(self._init_notes())
        self._install_actions()
        self._sync()

    @property
    def key(self) -> str:
        """The model's address for this gap: `before:<i>` / `trailing:<i>`."""
        return f"{self.position}:{self.hunk_index}"

    # -- the context menu and the notes --

    def _install_actions(self) -> None:
        group = Gio.SimpleActionGroup()
        for name, handler in (
            ("copy", lambda self: self._copy()),
            ("open", lambda self: self._owner.open_from_gap(self)),
            ("note", lambda self: self._owner.request_gap_note(self)),
        ):
            action = Gio.SimpleAction.new(name, None)
            weakly.connect_fn(action, "activate", self, handler, drop=True)
            group.add_action(action)
        self.insert_action_group(_GAP_ACTIONS, group)

    def _on_view_secondary_click(self, gesture: Gtk.GestureClick, _n: int, x: float, y: float) -> None:
        self._on_secondary_click(gesture, x, y)

    def _on_secondary_click(self, gesture: Gtk.GestureClick, x: float, y: float) -> None:
        view = self._view
        if view is None or not view.rows:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        # The menu's items speak of the cursor line: put it under the
        # pointer (the view takes no focus, but its buffer has a cursor).
        _bx, by = view.view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x), int(y))
        it, _top = view.view.get_line_at_y(by)  # (target_iter, line_top): no boolean first
        view.place_cursor(min(it.get_line(), len(view.rows) - 1))
        popover = Gtk.PopoverMenu.new_from_model(self.context_menu())
        popover.set_can_focus(False)  # like the view: the keyboard stays in the hunk that has it
        self._menu_popover = popover
        contextmenu.popup_at(popover, view.view, x, y, halign=Gtk.Align.START)

    def context_menu(self) -> Gio.Menu:
        """The right-click menu's model: Copy / Open in editor / Add note
        over the `gap.*` group (no staging: nothing here is a change; a
        review view's has no editor to open either)."""
        menu = Gio.Menu()
        menu.append(_("Copy"), f"{_GAP_ACTIONS}.copy")
        if not self._owner.review:
            menu.append(_("Open in editor"), f"{_GAP_ACTIONS}.open")
        menu.append(_("Add note"), f"{_GAP_ACTIONS}.note")
        return menu

    def open_context_menu(self, row: int) -> Gtk.PopoverMenu | None:
        """Probe: a right-click on *row* of the drawn context, through the
        gesture's handler; the popover it left up."""
        view = self._view
        if view is None or not 0 <= row < len(view.rows):
            return None
        _ok, it = view.buffer.get_iter_at_line(row)
        rect = view.view.get_iter_location(it)
        if rect.height <= 0:
            return None
        middle = rect.y + rect.height // 2
        x, y = view.view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, rect.x + 4, middle)
        self._on_secondary_click(Gtk.GestureClick(), float(x), float(y))
        return self._menu_popover

    def _copy(self) -> None:
        view = self._view
        display = self.get_display()
        if view is not None and display is not None:
            display.get_clipboard().set(view.selection_text())

    def cursor_line(self) -> tuple[str, int] | None:
        """(side, 1-based number) of the cursor row of the drawn context:
        the new side's number when the row has one, else the old's."""
        view = self._view
        if view is None or not view.rows:
            return None
        row = view.rows[min(view.cursor_row(), len(view.rows) - 1)]
        if row.new is not None:
            return diffmodel.NEW, row.new
        if row.old is not None:
            return diffmodel.OLD, row.old
        return None

    def anchor_at_cursor(self) -> tuple[str, int] | None:
        """Where a note asked for here would sit: the cursor line."""
        return self.cursor_line()

    def grab(self) -> bool:
        """The context takes no keyboard: the hunk the gap sits by does."""
        return self._owner.grab_after_gap(self)

    def set_notes(self, notes: Sequence[diffnotes.Note]) -> None:
        """Show *notes* (the store's, on lines of this gap) as cards under
        the row and as glyphs beside the drawn lines that carry them."""
        self._placed_notes = list(notes)
        self._set_cards(notes)
        self._apply_view_marks()

    def _apply_view_marks(self) -> None:
        view = self._view
        if view is None:
            return
        icons: dict[int, str] = {}
        for note in self._placed_notes:
            for index, row in enumerate(self._lines):
                number = row.new if note.side == diffmodel.NEW else row.old
                if number is not None and number == note.line:
                    icons[index] = _NOTE_ICON
                    break
        view.set_marks(icons)

    @property
    def placed_notes(self) -> list[diffnotes.Note]:
        return list(self._placed_notes)

    @property
    def remaining(self) -> int:
        if self.gap is None:
            return 0
        return max(0, self.gap.count - self.shown)

    def _sync(self) -> None:
        """Word the row for what is left."""
        if self.gap is None:
            # An unmeasured trailing gap: a bare ellipsis, the button live —
            # the click measures it. Measured to nothing, it folds away.
            self._label.set_text("⋯" if not self.known else "")
            shown = not self.known
        else:
            self._label.set_text(_("⋯ {n} unchanged lines").format(n=self.remaining))
            shown = self.remaining > 0
        # A row with nothing left to show, or with no gap at all, folds away
        # — and so does every gap of a load nothing can read context for
        # (the PR page's: the patch is all there is).
        self._row.set_visible(shown and self._owner.has_context)

    @property
    def row_shown(self) -> bool:
        """Whether the `⋯` row with the button is drawn."""
        return self._row.get_visible()

    def set_gap(self, gap: diffmodel.Gap | None) -> None:
        """The trailing gap's answer, once the file's length is known."""
        self.gap = gap
        self.known = True
        self._sync()

    def expand(self, lines: Sequence[str] | None) -> None:
        """Draw everything left (up to MAX_EXPAND_ALL lines) from *lines*,
        the whole file on the side the gap's ranges index into. None (no
        file to read) leaves the row as it is."""
        gap = self.gap
        if gap is None or lines is None:
            return
        span = gap.new_range or gap.old_range
        if span is None:
            return
        count = min(self.remaining, MAX_EXPAND_ALL)
        if count <= 0:
            return
        first_in_file = span[0]  # 1-based, on the side *lines* is
        old0 = gap.old_range[0] if gap.old_range else None
        new0 = gap.new_range[0] if gap.new_range else None

        def row_at(offset: int) -> _Row:
            number = first_in_file + offset
            text = lines[number - 1] if 0 <= number - 1 < len(lines) else ""
            return _Row(
                diffmodel.CONTEXT,
                text,
                old0 + offset if old0 is not None else None,
                new0 + offset if new0 is not None else None,
            )

        start = self.shown
        self._lines.extend(row_at(offset) for offset in range(start, start + count))
        self.shown += count
        if self._view is None:
            self._view = self._context_view()
            self.insert_child_after(self._view.scroller, None)
        self._view.set_rows(self._lines)
        self._apply_view_marks()
        self._sync()

    @property
    def expanded(self) -> bool:
        """Whether any of the gap's lines are drawn."""
        return self.shown > 0

    def collapse(self) -> None:
        """Take every drawn line back: the context view goes, the row
        returns worded for the whole gap (a measured trailing gap keeps
        its count)."""
        if self._view is not None:
            contextmenu.close(self._menu_popover)
            self._menu_popover = None
            self.remove(self._view.scroller)
            self._view = None
        self._lines = []
        self.shown = 0
        self._sync()

    def _context_view(self) -> _HunkView:
        view = _HunkView(
            self._language,
            self._scheme,
            self._palette,
            (diffmodel.OLD, diffmodel.NEW),
            sign=True,  # blank on context rows, but the width keeps the code in line with the hunks'
            line_numbers=self._options.line_numbers,
            wrap=self._options.wrap,
        )
        view.view.add_css_class("git-gap-text")
        view.scroller.add_css_class("git-gap-context")  # the hunk rail's width as a margin
        view.view.set_can_focus(False)
        secondary = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        secondary.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        weakly.connect(secondary, "pressed", self._on_view_secondary_click)
        view.view.add_controller(secondary)
        return view

    @property
    def views(self) -> list[_HunkView]:
        return [self._view] if self._view is not None else []

    def apply_options(self, options: _Options) -> None:
        self._options = options
        for view in self.views:
            view.set_line_numbers(options.line_numbers)
            view.set_wrap(options.wrap)

    def set_scheme(self, scheme: GtkSource.StyleScheme | None, palette: diffmodel.DiffPalette) -> None:
        self._scheme = scheme
        self._palette = palette
        for view in self.views:
            view.set_scheme(scheme)
            view.set_palette(palette)


def _menu_labels(model: Gio.MenuModel | None) -> list[str]:
    """The item labels of a menu model, its sections walked in order (the
    items of a sectionless model too)."""
    labels: list[str] = []
    for i in range(model.get_n_items() if model is not None else 0):
        part = model.get_item_link(i, Gio.MENU_LINK_SECTION)
        if part is None:
            label = model.get_item_attribute_value(i, Gio.MENU_ATTRIBUTE_LABEL, GLib.VariantType("s"))
            if label is not None:
                labels.append(label.get_string())
            continue
        for j in range(part.get_n_items()):
            label = part.get_item_attribute_value(j, Gio.MENU_ATTRIBUTE_LABEL, GLib.VariantType("s"))
            if label is not None:
                labels.append(label.get_string())
    return labels


def _collapse_button(on_click: Callable[[], None]) -> Gtk.Button:
    """The file header's fold-the-gaps button: the unfold glyph turned
    inward, flat, hidden until a gap of the file is expanded. *on_click* is
    held: hand it over through `weakly`."""
    button = Gtk.Button()
    image = Gtk.Image.new_from_icon_name(_FOLD_ICON)
    image.set_pixel_size(_GAP_ICON_PX)
    button.set_child(image)
    button.add_css_class("flat")
    button.add_css_class("git-gap-button")
    button.set_tooltip_text(_("Fold the unchanged lines back up"))
    button.connect("clicked", lambda _b: on_click())
    button.set_visible(False)
    return button


class _FileSection(Gtk.Box):
    """One file: the header row (fold, type icon, path — `old → new` for a
    rename — the +/− counts and what kind of change it is), then, unless
    folded, the picture for an image, and the gap rows and hunk sections
    in patch order, patched by stable key on every `update`."""

    def __init__(
        self,
        file: diffmodel.File,
        owner: DiffView,
        deferred: bool = False,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.add_css_class("git-file")
        self.file = file
        self._owner_ref = weakly.ref(owner)
        self._folded = False
        # Built folded with no hunk widgets (DiffView.load's *defer*): the
        # first unfold builds them, so a long file costs nothing until it
        # is read.
        self.deferred = deferred
        self._preview_key: object = None
        self._preview: Gtk.Widget | None = None
        self.hunks: list[_HunkSection] = []
        self.gaps: list[_GapRow] = []

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.add_css_class("git-file-header")
        self._fold = Gtk.Button.new_from_icon_name("pan-down-symbolic")
        self._fold.add_css_class("flat")
        self._fold.add_css_class("circular")
        self._fold.set_tooltip_text(_("Fold this file"))
        weakly.connect(self._fold, "clicked", self._on_fold_clicked, drop=True)
        header.append(self._fold)
        self._icon = Gtk.Image()
        header.append(self._icon)
        self._path = Gtk.Label(xalign=0.0, hexpand=True)
        self._path.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self._path.add_css_class("git-file-path")
        header.append(self._path)
        self._added = Gtk.Label()
        self._added.add_css_class("caption")
        self._added.add_css_class("pr-checks-passed")
        header.append(self._added)
        self._removed = Gtk.Label()
        self._removed.add_css_class("caption")
        self._removed.add_css_class("pr-checks-failed")
        header.append(self._removed)
        self._badge = Gtk.Label()
        self._badge.add_css_class("caption")
        self._badge.add_css_class("dim-label")
        self._badge.add_css_class("git-file-badge")
        header.append(self._badge)
        # The way back from an expanded gap: one button that folds every
        # drawn stretch of the file up again, shown only while one is out
        # (the pinned header carries a copy, since the gap rows scroll off
        # under it).
        self.collapse_button = _collapse_button(weakly.callback(self.collapse_gaps))
        header.append(self.collapse_button)
        # Stage file / Discard file (Unstage file; Revert file), worded by
        # sync_actions for the load.
        self.actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.actions.add_css_class("git-file-actions")
        self.primary_button = _ActionButton(weakly.callback(self._request, False))
        self.discard_button = _ActionButton(weakly.callback(self._request, True))
        self.actions.append(self.primary_button)
        self.actions.append(self.discard_button)
        header.append(self.actions)
        self.header = header
        self.append(header)

        self._body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self._body.add_css_class("git-file-body")
        self.append(self._body)
        self._preview_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._body.append(self._preview_slot)
        self._slots = keyedslots.BoxSlots(self._body, anchor=self._preview_slot)
        # The host's own widgets under the diff (DiffView.file_footer: the
        # PR page's review threads). Outside the body, so a folded file
        # still shows them; hidden until a host asks for it, so the git
        # page's sections keep their spacing.
        self.footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.footer.add_css_class(_FOOTER_CLASS)
        self.footer.set_visible(False)
        self.append(self.footer)
        self.update(file)

    @property
    def _owner(self) -> DiffView | None:
        """The view this section sits in: there for as long as it is shown."""
        return self._owner_ref()

    def _request(self, discard: bool) -> None:
        self._owner.request_file(self, discard)

    def _on_fold_clicked(self) -> None:
        self.set_folded(not self._folded)

    # -- header words --

    @property
    def path(self) -> str:
        return self.file.path

    def header_text(self) -> tuple[str, str]:
        """(path label, badge) as the header shows them — what the pinned
        header copies."""
        return self._path.get_text(), self._badge.get_text()

    def _sync_header(self) -> None:
        file = self.file
        icon_name, colour = filetypes.icon_for(PurePosixPath(file.path).name)
        self._icon.set_from_icon_name(icon_name)
        self._icon.set_css_classes([colour] if colour else [])
        if file.previous_path is not None and file.previous_path != file.path:
            self._path.set_text(f"{file.previous_path} → {file.path}")
        else:
            self._path.set_text(file.path)
        self._path.set_tooltip_text(file.path)
        self._added.set_text(f"+{file.additions}")
        self._removed.set_text(f"−{file.deletions}")
        counts = file.kind not in (diffmodel.KIND_BINARY, diffmodel.KIND_MODE)
        self._added.set_visible(counts)
        self._removed.set_visible(counts)
        badge = self._badge_text(file)
        self._badge.set_text(badge)
        self._badge.set_visible(bool(badge))

    @staticmethod
    def _badge_text(file: diffmodel.File) -> str:
        words: list[str] = []
        if file.conflict:
            # An unmerged path of a half-finished operation: the diff is
            # the working tree, markers and all, against our side.
            words.append(_("conflict"))
        if file.untracked or file.kind == diffmodel.KIND_NEW:
            # An untracked file reads `new` too (the files list's `?` row
            # already says it is not in the index).
            words.append(_("new"))
        if file.kind == diffmodel.KIND_DELETED:
            words.append(_("deleted"))
        elif file.kind == diffmodel.KIND_BINARY:
            words.append(_("binary"))
        elif file.kind == diffmodel.KIND_TOO_LARGE:
            words.append(_("too large: {n} changed lines").format(n=file.additions + file.deletions))
        elif file.kind == diffmodel.KIND_RENAME:
            words.append(
                _("renamed") if file.similarity is None else _("renamed {n}%").format(n=file.similarity)
            )
        elif file.previous_path is not None and file.similarity is not None:
            words.append(_("renamed {n}%").format(n=file.similarity))
        if file.old_mode and file.new_mode and file.old_mode != file.new_mode:
            words.append(_("mode {a} → {b}").format(a=file.old_mode, b=file.new_mode))
        return " · ".join(words)

    # -- content --

    def update(self, file: diffmodel.File) -> None:
        """Bring the section up to *file*: the header words, the picture
        (rebuilt only when the file's bytes changed), and the gaps and hunks
        patched by key — an untouched hunk keeps its widget."""
        self.file = file
        self._sync_header()
        owner = self._owner
        preview_key = (
            file.path,
            file.previous_path,
            file.kind,
            file.patch_hash,
            owner.repo_key,
            repr(owner.loaded),
        )
        if preview_key != self._preview_key:
            self._preview_key = preview_key
            self._set_preview(owner.image_preview(file))
        if self.deferred:
            self.set_folded(True)
            self.sync_actions()
            return
        language = _language_for(
            file.path, file.hunks[0].lines[0].text if file.hunks and file.hunks[0].lines else ""
        )
        items: list[tuple[object, object, Callable[[], Gtk.Widget]]] = []
        gaps = {(gap.position, gap.hunk_index): gap for gap in diffmodel.gaps(file)}
        keys = diffmodel.stable_keys(file)
        for hunk in file.hunks:
            gap = gaps.get((diffmodel.BEFORE, hunk.index))
            if gap is not None:
                items.append(
                    (
                        f"gap:{diffmodel.BEFORE}:{hunk.index}",
                        (gap.old_range, gap.new_range, gap.count, file.patch_hash),
                        lambda g=gap, h=hunk: self._make_gap(g, diffmodel.BEFORE, h.index),
                    )
                )
            items.append(
                (
                    keys[hunk.index],
                    None,  # the key says it all: equal key, equal lines
                    lambda h=hunk, lang=language: self._make_hunk(h, lang),
                )
            )
        if file.hunks and file.kind not in (diffmodel.KIND_BINARY, diffmodel.KIND_TOO_LARGE):
            last = file.hunks[-1]
            items.append(
                (
                    f"gap:{diffmodel.TRAILING}",
                    (last.index, file.patch_hash),
                    lambda h=last: self._make_gap(None, diffmodel.TRAILING, h.index),
                )
            )
        plan = self._slots.plan(items)
        owner.park_focus(plan.dropped)
        plan.commit()
        self.hunks = [w for w in plan.widgets if isinstance(w, _HunkSection)]
        self.gaps = [w for w in plan.widgets if isinstance(w, _GapRow)]
        # A kept section still holds the Hunk of the load it was built for:
        # the key leaves the index and the spans out on purpose (a hunk
        # above going away, or a range staged out of it, must not rebuild
        # the ones below), so re-point every section at this read's Hunk —
        # the items list yields one section per file.hunks entry, in order
        # — or `]`, `z`, reveal and the sidebar would keep speaking the old
        # indexes, and the gutters the old numbers (`rebase` renumbers).
        built = set(plan.built)
        for section, hunk in zip(self.hunks, file.hunks, strict=True):
            if section not in built:
                section.rebase(file, hunk)
        for gap in self.gaps:  # a kept gap likewise: its file is this read's
            gap.file = file
        self.sync_actions()
        self.sync_gaps()

    @property
    def gaps_expanded(self) -> bool:
        """Whether any gap of the file has lines drawn."""
        return any(gap.expanded for gap in self.gaps)

    def sync_gaps(self) -> None:
        """Show the fold button while a gap is expanded (the pinned header
        reads the same flag), and level the gutters: every view of the
        file — the hunks' and the expanded context's — reserves the file's
        widest line number, so the code starts at one x across them."""
        self.collapse_button.set_visible(self.gaps_expanded)
        views = [view for hunk in self.hunks for view in hunk.views]
        views += [view for gap in self.gaps for view in gap.views]
        widest = max((view.widest_number for view in views), default=0)
        floor = str(widest) if widest else ""
        for view in views:
            view.set_number_floor(floor)

    def collapse_gaps(self) -> None:
        """Fold every expanded gap of the file back up (the header's and the
        pinned header's button), and put the file's header in view: the
        drawn lines the viewport sat in are gone, and the stream would
        otherwise land wherever the shrink left it."""
        if not self.gaps_expanded:
            return
        for gap in self.gaps:
            gap.collapse()
        self.sync_gaps()
        self._owner.on_gaps_collapsed(self)

    def sync_actions(self) -> None:
        """Word the file buttons for the load (gitpatch.action_labels), and
        every hunk's after them."""
        if self._owner.review:
            self.actions.set_visible(False)
            for section in self.hunks:
                section.sync_actions()
            return
        primary, discard = gitpatch.action_labels(self._owner.loaded, gitpatch.FILE)
        if self.file.conflict:
            # `git checkout -- path` refuses an unmerged path: no discard.
            discard = None
        self.primary_button.set_text(primary)
        self.primary_button.set_tooltip_text(keybindings.with_hint(primary, "git.stage-file"))
        self.discard_button.set_visible(discard is not None)
        if discard is not None:
            self.discard_button.set_text(discard)
            self.discard_button.set_tooltip_text(discard)
        self.actions.set_visible(self._owner.loaded is not None)
        for section in self.hunks:
            section.sync_actions()

    def button(self, discard: bool) -> _ActionButton:
        return self.discard_button if discard else self.primary_button

    def set_busy(self, busy: bool, acting: _ActionButton | None) -> None:
        for button in (self.primary_button, self.discard_button):
            button.set_sensitive(not busy)
            button.set_spinning(busy and button is acting)
        for section in self.hunks:
            section.set_busy(busy, acting)

    def _make_hunk(self, hunk: diffmodel.Hunk, language: GtkSource.Language | None) -> _HunkSection:
        owner = self._owner
        return _HunkSection(
            self.file,
            hunk,
            language,
            owner.scheme,
            owner.palette,
            owner.options,
            weakly.callback(owner.on_hunk_focus),
            owner,
        )

    def _make_gap(self, gap: diffmodel.Gap | None, position: str, hunk_index: int) -> _GapRow:
        owner = self._owner
        language = _language_for(self.file.path)
        return _GapRow(
            self.file,
            gap,
            position,
            hunk_index,
            language,
            owner.scheme,
            owner.palette,
            owner.options,
            weakly.callback(owner.on_gap_expand),
            owner,
        )

    def _set_preview(self, preview: Gtk.Widget | None) -> None:
        if self._preview is not None:
            self._preview_slot.remove(self._preview)
        self._preview = preview
        if preview is not None:
            preview.add_css_class("git-file-preview")
            self._preview_slot.append(preview)
        self._preview_slot.set_visible(preview is not None)

    def set_folded(self, folded: bool) -> None:
        if not folded and self.deferred:
            self.deferred = False
            self.update(self.file)  # the hunks, built now
            self._owner.on_section_built(self)
        self._folded = folded
        self._body.set_visible(not folded)
        self._fold.set_icon_name("pan-end-symbolic" if folded else "pan-down-symbolic")
        self._fold.set_tooltip_text(_("Unfold this file") if folded else _("Fold this file"))

    @property
    def folded(self) -> bool:
        return self._folded

    def apply_options(self, options: _Options) -> None:
        for section in self.hunks:
            section.apply_options(options)
        for gap in self.gaps:
            gap.apply_options(options)
        self.sync_gaps()  # a layout change rebuilt the hunk views: level the gutters again

    def set_scheme(self, scheme: GtkSource.StyleScheme | None, palette: diffmodel.DiffPalette) -> None:
        for section in self.hunks:
            section.set_scheme(scheme, palette)
        for gap in self.gaps:
            gap.set_scheme(scheme, palette)

    def matches(self, needle: str) -> bool:
        """The files-list filter's rule: a case-insensitive substring of the
        path (or the old path of a rename)."""
        if not needle:
            return True
        folded = needle.casefold()
        return folded in self.file.path.casefold() or (
            self.file.previous_path is not None and folded in self.file.previous_path.casefold()
        )


# -- the view -----------------------------------------------------------------


class DiffView(Gtk.Box):
    """The git page's review stream: every file of a load, drawn native.
    See the module docstring for the shape; the public face is below."""

    __gtype_name__ = "CollinsDiffView"

    __gsignals__ = {
        # The file / hunk the sidebar should highlight moved: the file at
        # the top of the viewport (hunk -1 when none of its hunks is), or
        # the hunk the keyboard moved into. (path "" = nothing loaded.)
        "current-changed": (GObject.SignalFlags.RUN_FIRST, None, (str, int)),
        # Open this file in the editor at this 1-based line (0: unknown) —
        # the `e` key / context-menu item of later PRs; nothing emits it yet
        # but `request_open`.
        "open-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, int)),
        # A gap is being expanded: the file, the gap's address
        # (`before:<i>` / `trailing:<i>`) and the line count asked for
        # (0 = all). Informational — the view reads the context itself.
        "context-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),
        # A button or key asked for a mutation: a gitpatch.MutationRequest
        # (the file, the load, the grain, the hunk and lines). The page
        # reads the file's patch, plans, confirms, runs and reloads.
        "mutation-requested": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        # The notes or highlights changed (added, edited, deleted, cleared,
        # or pruned by a reload): what the page and the tools re-read
        # `notes()` / `highlights()` on.
        "notes-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # A note editor opened (True) or closed (False): the page must
        # disable the page-local letter chords meanwhile, or `e` types
        # nothing and `c` opens another card.
        "editing-changed": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
    }

    def __init__(self, review: bool = False) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("git-diff")
        # Read-only (the PR page's Files view): no staging buttons, a
        # right-click of Copy and Add note, and no mutation ever requested.
        # A review view's `loaded` is opaque (the PR page hands a tuple):
        # only repr() it — every gitpatch / gitloads reader of it sits
        # behind a `review` guard, and a new one must too.
        self.review = review
        # Whether the keyboard is in a file's footer (a host's widgets: the
        # PR page's thread cards and their reply boxes): the chords and the
        # Escape handler go quiet meanwhile, or `c` and `.` never type.
        self._footer_focus = False
        self._focus_root: Gtk.Root | None = None
        self._focus_id = 0
        self._image_previewer: Callable[[diffmodel.File], Gtk.Widget | None] | None = None
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._files: list[diffmodel.File] = []
        self.loaded: object = None
        self.repo_key = ""
        self._reader: ContextReader | None = None
        self._image_locator: ImageLocator | None = None
        self._gen = 0
        self._context_cache: dict[tuple[str, str], list[str] | None] = {}
        # What waits for a side's lines: called with the view and the lines,
        # so that the view holds nothing that holds it.
        self._pending: dict[tuple[str, str], list[Callable[[DiffView, list[str] | None], None]]] = {}
        self.scheme: GtkSource.StyleScheme | None = None
        self._dark = False
        self.palette = diffmodel.palette(None, None, None, False)
        self._layout = LAYOUT_AUTO
        self._narrow = False
        self._line_numbers = True
        self._wrap = False
        self._word_diff = True
        self._hide_whitespace = False
        self.options = _Options(split=False, line_numbers=True, wrap=False, word_diff=True)
        self._filter = ""
        # The files list's solo: one file's section shown alone (a row
        # click), None for the whole stream (a section heading's click).
        self._solo: str | None = None
        self._current: tuple[str, int] = ("", -1)
        self._focused_hunk: _HunkSection | None = None
        self._refocus = False
        self._scroll_source = 0
        # The one line selection (decision 4: contiguous, inside one hunk):
        # the section holding it — its view's buffer holds the range;
        # selecting in another hunk clears it. The button a request came
        # from spins while the page runs it (set_busy).
        self._selection: _HunkSection | None = None
        self._acting: _ActionButton | None = None
        self._busy = False
        self._pinned_section: _FileSection | None = None
        # The notes and highlights (decision 8: the page's for the tab's
        # life, keyed by hunk to survive a reload), the one note editor
        # open, and whether the agent's cards are shown (`a`).
        self._store = diffnotes.MarkStore()
        self._editing: _NoteCard | None = None
        self._agent_notes = True
        # The find bar's half: the query, one GtkSource.SearchContext per
        # hunk buffer (the highlight of every occurrence; weakly keyed so a
        # rebuilt hunk's context goes with its view), and the matches in
        # document order — (hunk section, view, row, start, end), walked by
        # search_step.
        self._search_text = ""
        self._search_settings = GtkSource.SearchSettings()
        self._search_settings.set_case_sensitive(False)
        self._search_settings.set_wrap_around(False)
        self._search_contexts: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
        self._matches: list[tuple[_HunkSection, _HunkView, int, int, int]] = []
        self._match_index = -1
        # The page-scoped chords (keybindings.GROUP_GIT), see apply_keybindings.
        self._shortcuts: Gtk.ShortcutController | None = None

        # The breakpoint is what resolves `auto`: split at SPLIT_MIN_WIDTH
        # and up, stack below. The bin wants a floor on both axes or it
        # warns per allocation; this one is the page's, not a real minimum.
        bin_ = Adw.BreakpointBin()
        bin_.set_size_request(200, 100)
        breakpoint = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f"max-width: {SPLIT_MIN_WIDTH - 1}px"))
        bin_.add_breakpoint(breakpoint)
        # On the bin and never on the breakpoint: libadwaita does not free one
        # that was added, so a handler on it, however weak, stays with it.
        weakly.connect(bin_, "notify::current-breakpoint", self._on_breakpoint, drop=True)
        self._bin = bin_

        self._stack = Gtk.Stack()
        self._stack.set_hhomogeneous(False)
        self._stack.set_vhomogeneous(False)
        empty = Adw.StatusPage()
        empty.set_icon_name("git-merge-symbolic")
        empty.set_title(_("No changes"))
        empty.add_css_class("compact")
        self._empty = empty
        self._stack.add_named(empty, "empty")

        overlay = Gtk.Overlay()
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_hexpand(True)
        scroller.set_vexpand(True)
        self._scroller = scroller
        # 16 px between file cards: a hunk boundary inside a card is 2 px,
        # so the wider gap is what tells a file split from a hunk split.
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        column.set_margin_start(6)
        column.set_margin_end(6)
        column.set_margin_top(6)
        column.set_margin_bottom(12)
        column.add_css_class("git-diff-column")
        self._column = column
        scroller.set_child(column)
        self._slots = keyedslots.BoxSlots(column)
        overlay.set_child(scroller)
        pinned = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        pinned.add_css_class("git-pinned-header")
        pinned.set_valign(Gtk.Align.START)
        pinned.set_halign(Gtk.Align.FILL)
        self._pinned_icon = Gtk.Image()
        pinned.append(self._pinned_icon)
        self._pinned_path = Gtk.Label(xalign=0.0, hexpand=True)
        self._pinned_path.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self._pinned_path.add_css_class("git-file-path")
        pinned.append(self._pinned_path)
        self._pinned_badge = Gtk.Label()
        self._pinned_badge.add_css_class("caption")
        self._pinned_badge.add_css_class("dim-label")
        pinned.append(self._pinned_badge)
        # The pinned header carries the file's buttons too (spec): they
        # act on the section pinned at the time of the click.
        self._pinned_collapse = _collapse_button(weakly.callback(self._collapse_pinned))
        pinned.append(self._pinned_collapse)
        pinned_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        pinned_actions.add_css_class("git-file-actions")
        self._pinned_primary = _ActionButton(weakly.callback(self._request_pinned, False))
        self._pinned_discard = _ActionButton(weakly.callback(self._request_pinned, True))
        pinned_actions.append(self._pinned_primary)
        pinned_actions.append(self._pinned_discard)
        pinned_actions.set_visible(not review)
        self._pinned_actions = pinned_actions
        pinned.append(pinned_actions)
        pinned.set_visible(False)
        # A wheel over the header scrolls the stream under it (the header
        # is the overlay's child, not the scroller's, so the event would
        # otherwise stop here).
        wheel = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        weakly.connect(wheel, "scroll", self._on_pinned_scroll)
        pinned.add_controller(wheel)
        self._pinned = pinned
        overlay.add_overlay(pinned)
        self._stack.add_named(overlay, "files")
        bin_.set_child(self._stack)
        self.append(bin_)
        weakly.connect(scroller.get_vadjustment(), "value-changed", self._on_scrolled)
        weakly.connect(scroller.get_vadjustment(), "changed", self._on_scrolled)
        # Escape clears the selection — and only then: with none, the key
        # goes on to whoever wants it (the dock's restore-from-maximized).
        escape = Gtk.EventControllerKey()
        escape.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        weakly.connect(escape, "key-pressed", self._on_key_pressed)
        self.add_controller(escape)
        weakly.connect(self, "map", self._on_map_focus)
        weakly.connect(self, "unmap", self._on_unmap_focus)

    # -- public face -------------------------------------------------------------

    def apply_keybindings(self, custom) -> None:
        """Bind the `git.*` chords of keybindings.BINDINGS (with *custom*,
        the "keybindings" setting, applied) on the view: a controller
        scoped to the view — it fires only while the keyboard is inside it
        — in the capture phase, so a bare letter (`]`, `z`, `e`) beats the
        GtkSource.View under it, which would otherwise swallow the press as
        text it can't insert. The actions themselves live in the page's
        `git` action group (an ancestor's groups are found from here)."""
        if self._shortcuts is not None:
            self.remove_controller(self._shortcuts)
        self._shortcuts = keymap.shortcut_controller(custom, "git", Gtk.PropagationPhase.CAPTURE)
        self._shortcuts.set_scope(Gtk.ShortcutScope.LOCAL)
        self.add_controller(self._shortcuts)
        self._sync_chords()

    def _on_map_focus(self, *_args) -> None:
        """Follow the window's focus while mapped: a focus controller on the
        footer box hears nothing (it takes no focus itself; neither its
        enter nor its contains-focus notify comes), the window's
        focus-widget always does."""
        root = self.get_root()
        if root is None or root is self._focus_root:
            return
        self._on_unmap_focus()
        self._focus_root = root
        self._focus_id = weakly.connect(root, "notify::focus-widget", self.on_footer_focus)
        self.on_footer_focus()

    def _on_unmap_focus(self, *_args) -> None:
        if self._focus_root is not None and self._focus_id:
            self._focus_root.disconnect(self._focus_id)
        self._focus_root = None
        self._focus_id = 0

    def on_footer_focus(self, *_args) -> None:
        """The keyboard moved: whether it is now in a file's footer (walked
        up from the focused widget to this view) gates the chords."""
        root = self.get_root()
        widget = root.get_focus() if root is not None else None
        inside = False
        while widget is not None and widget is not self:
            if widget.has_css_class(_FOOTER_CLASS):
                inside = True
                break
            widget = widget.get_parent()
        if inside != self._footer_focus:
            self._footer_focus = inside
            self._sync_chords()

    def _sync_chords(self) -> None:
        """The capture-phase chords run unless a footer has the keyboard:
        bare letters there are a reply being typed, not the diff's keys."""
        if self._shortcuts is not None:
            self._shortcuts.set_propagation_phase(
                Gtk.PropagationPhase.NONE if self._footer_focus else Gtk.PropagationPhase.CAPTURE
            )

    @property
    def chords_live(self) -> bool:
        """Probe: whether the `git.*` chords would fire now (False while a
        footer holds the keyboard)."""
        return self._shortcuts is not None and (
            self._shortcuts.get_propagation_phase() != Gtk.PropagationPhase.NONE
        )

    def set_scheme(self, scheme: GtkSource.StyleScheme | None, dark: bool) -> None:
        """Restyle every buffer with the editor's *scheme* (editor.style_scheme
        already resolved "" against *dark*); the palette follows."""
        self.scheme = scheme
        self._dark = dark
        self.palette = palette_for(scheme, dark)
        for section in self._sections():
            section.set_scheme(scheme, self.palette)

    def set_options(
        self,
        layout: str,
        line_numbers: bool,
        wrap: bool,
        word_diff: bool,
        hide_whitespace: bool = False,
    ) -> None:
        """Preferences → Git's words: *layout* one of gitloads.LAYOUTS
        (`auto` resolved by width), the line-number columns, wrap, the word
        emphasis pass, and *hide_whitespace* — a changed line that differs
        from its partner in whitespace alone drawn as context. Applied to
        every section now and to the ones built later."""
        self._layout = layout if layout in gitloads.LAYOUTS else LAYOUT_AUTO
        self._line_numbers = bool(line_numbers)
        self._wrap = bool(wrap)
        self._word_diff = bool(word_diff)
        self._hide_whitespace = bool(hide_whitespace)
        self._sync_options()

    def load(
        self,
        files: Sequence[diffmodel.File],
        load: object,
        context_reader: ContextReader | None,
        repo: str = "",
        image_locator: ImageLocator | None = None,
        image_previewer: Callable[[diffmodel.File], Gtk.Widget | None] | None = None,
        defer: Callable[[diffmodel.File], bool] | None = None,
    ) -> None:
        """Show *files* (gitops.read_diff's, in order) for the Loaded *load*.
        *context_reader(file, side)* is the blocking read of a whole file on
        one side (gitops.file_at through gitops.side_ref), called on a
        thread when a gap expands; *image_locator(file, side)* is the blob
        URL an image preview's side is fetched from (blobcache.fetch, on a
        thread; no previews without one); *repo* names the repository for
        the preview cache's keys. *image_previewer(file)*, when given, builds
        an image file's picture instead (the PR page's, from its commits'
        blobs); a picture is rebuilt when *load* or the file's patch moves.
        *defer(file)* True builds a new section folded with no hunk widgets
        until it is first unfolded (its header, reveal, `fold_file`): the
        PR page's long files, which would otherwise cost their whole build
        on the main loop up front.
        Sections are patched by key: a file keeps its section, an untouched
        hunk its widget, the scroll its place."""
        self._gen += 1
        self.loaded = load
        self.repo_key = repo
        self._reader = context_reader
        self._image_locator = image_locator
        self._image_previewer = image_previewer
        self._context_cache = {}
        self._pending = {}
        self._files = list(files)
        items: list[tuple[object, object, Callable[[], Gtk.Widget]]] = [
            (
                (file.previous_path, file.path),
                None,
                lambda f=file: _FileSection(f, self, deferred=defer is not None and defer(f)),
            )
            for file in self._files
        ]
        plan = self._slots.plan(items)
        self.park_focus(plan.dropped)
        keyedslots.pin_scroll(self._scroller, plan.kept)
        plan.commit()
        by_key = {(file.previous_path, file.path): file for file in self._files}
        for section in self._sections():
            file = by_key.get((section.file.previous_path, section.file.path))
            if file is not None and section not in plan.built:
                section.update(file)
        # A read in flight was the last load's (its landing is dropped by
        # the generation): a kept trailing gap waiting on one is free to be
        # measured again by the settle below, or it would read "measuring"
        # for good — a reload landing between a scroll and its measure.
        for section in self._sections():
            for gap in section.gaps:
                gap.measuring = False
        if self._solo is not None and self._section_for(self._solo, diffmodel.NEW) is None:
            self._solo = None  # the soloed file left the load: the whole stream again
        for section in self._sections():
            section.set_visible(self._shown(section))
        self._stack.set_visible_child_name("files" if self._files else "empty")
        if self._refocus:
            # The keyboard was parked off a dropped hunk: back into the view.
            self._refocus = False
            self.grab_focus()
        # A kept hunk keeps its widget, its buffer and so its selection; a
        # rebuilt one lost it (and a section built now words its buttons
        # for this load in its constructor).
        if self._selection is not None and self._selection.get_parent() is None:
            self._selection = None
        # The marks: a note on a hunk this read still carries stays (the
        # kept widget keeps its cards too), one on a hunk that changed or
        # went is dropped; a draft being written in a dropped hunk went
        # with it.
        pruned = self._store.prune(self._files)
        if self._editing is not None and self._editing.get_root() is None:
            editing = self._editing
            self._editing = None
            editing.editing = False
            self.emit("editing-changed", False)
        self._apply_marks()
        if self._footer_focus:
            self.on_footer_focus()
        if pruned:
            self.emit("notes-changed")
        self._rescan_search()
        self._schedule_scroll_sync()

    def reveal(
        self,
        path: str,
        hunk: int | None = None,
        side: str | None = None,
        line: int | None = None,
        focus: bool = True,
    ) -> bool:
        """Scroll to *path*'s section — or its hunk *hunk* (0-based), or the
        hunk holding 1-based *line* on *side* (new by default) — and focus
        that hunk's view with the cursor on the line (with *focus* False
        the cursor is placed and the keyboard left where it is). A line no
        hunk carries (an unchanged stretch) lands on the nearest hunk: the
        file is in the diff, which is what the caller asked about
        (`holds_line` says whether the line itself was). False only when
        the file isn't in the load. Synchronous."""
        side = side if side in diffmodel.SIDES else diffmodel.NEW
        section = self._section_for(path, side)
        if section is None:
            return False
        line_index: int | None = None
        if hunk is None and line is not None:
            located = diffmodel.locate(self._files, section.file.path, side, line)
            if located is not None:
                _file, hunk, line_index = located
            else:
                hunk = diffmodel.nearest_hunk(section.file, side, line)
        section.set_folded(False)
        target: _HunkSection | None = None
        if hunk is not None and 0 <= hunk < len(section.hunks):
            target = section.hunks[hunk]
        elif section.hunks:
            target = section.hunks[0]
        keyedslots.scroll_to(self._scroller, target if hunk is not None and target is not None else section)
        if target is not None:
            target.grab(line_index, side, focus=focus)
            self._set_current(section.file.path, target.hunk.index)
        else:
            self._set_current(section.file.path, -1)
        return True

    @property
    def has_context(self) -> bool:
        """Whether the load can read the unchanged lines between hunks
        (a context reader was handed in): without one no gap is drawn."""
        return self._reader is not None

    def file_footer(self, path: str) -> Gtk.Box | None:
        """The box under *path*'s diff that a host hangs its own widgets
        in (the PR page's review threads); None when the file isn't in the
        load. The same box for as long as the file keeps its section."""
        section = self._section_for(path, diffmodel.NEW)
        if section is None:
            return None
        section.footer.set_visible(True)
        return section.footer

    def on_section_built(self, section: _FileSection) -> None:
        """A deferred section built its hunks (its first unfold): hand them
        their marks and count them into the find bar's matches."""
        self._apply_marks()
        self._rescan_search()
        section.sync_gaps()

    def fold_file(self, path: str, folded: bool = True) -> bool:
        """Fold (or unfold) *path*'s section, as its header's button does."""
        section = self._section_for(path, diffmodel.NEW)
        if section is None:
            return False
        section.set_folded(folded)
        return True

    def file_deferred(self, path: str) -> bool | None:
        """Probe: whether *path*'s section still waits to build its hunks."""
        section = self._section_for(path, diffmodel.NEW)
        return section.deferred if section is not None else None

    def file_folded(self, path: str) -> bool | None:
        """Probe: whether *path*'s section is folded (None: not loaded)."""
        section = self._section_for(path, diffmodel.NEW)
        return section.folded if section is not None else None

    @property
    def files(self) -> tuple[diffmodel.File, ...]:
        """The files of the load, in the diff's order (what the tools read
        hunk counts and addresses against)."""
        return tuple(self._files)

    def holds_line(self, path: str, side: str | None, line: int) -> bool:
        """Whether a hunk of the load carries 1-based *line* of *path* on
        *side* (new by default) — what reveal landed on exactly, against
        the nearest hunk it settles for otherwise."""
        side = side if side in diffmodel.SIDES else diffmodel.NEW
        return diffmodel.locate(self._files, path, side, line) is not None

    def current(self) -> tuple[str | None, int | None, tuple[str, int, int, int] | None]:
        """(path, hunk index, selection) — the file the reader is in (the
        focused hunk's, else the one at the top of the viewport), its
        current hunk (None when none), and the line selection as (path,
        hunk index, first, last) — inclusive indexes into that hunk's
        lines — or None."""
        path, hunk = self._current
        return (path or None, hunk if hunk >= 0 else None, self.selection())

    def selection(self) -> tuple[str, int, int, int] | None:
        """The selected lines: (path, hunk index, first, last), or None."""
        section = self._selection
        if section is None or section.get_parent() is None:
            return None
        lines = section.selection()
        if lines is None:
            return None
        return section.file.path, section.hunk.index, lines[0], lines[1]

    def has_selection(self) -> bool:
        return self.selection() is not None

    def clear_selection(self) -> bool:
        """`Esc`: drop the line selection. False when there was none."""
        section = self._selection
        self._selection = None
        if section is None or section.get_parent() is None:
            return False
        had = section.selection() is not None
        section.clear_selection()
        section.sync_actions()
        return had

    # -- the staging keys --

    def request_stage(self) -> bool:
        """`x`: stage / unstage / revert the selected lines, or the focused
        hunk (the current one when none has the keyboard)."""
        section = self._target_hunk()
        if section is None:
            return False
        self.request_hunk(section, False)
        return True

    def request_stage_file(self) -> bool:
        """`X`: the focused (or current) hunk's file, whole."""
        section = self._target_file()
        if section is None:
            return False
        self.request_file(section, False)
        return True

    def request_discard(self) -> bool:
        """`D`: discard (revert, on a read-only load) the selected lines or
        the focused hunk, after the page's confirmation."""
        section = self._target_hunk()
        if section is None:
            return False
        self.request_hunk(section, True)
        return True

    def _target_hunk(self) -> _HunkSection | None:
        focused = self._focused_hunk
        if focused is not None and focused.get_parent() is not None:
            return focused
        selected = self._selection
        if selected is not None and selected.get_parent() is not None:
            return selected
        path, index = self._current
        section = self._section_for(path, diffmodel.NEW)
        if section is None:
            return None
        return next((h for h in section.hunks if h.hunk.index == index), None)

    def _target_file(self) -> _FileSection | None:
        hunk = self._target_hunk()
        if hunk is not None:
            return self._section_for(hunk.file.path, diffmodel.NEW)
        return self._section_for(self._current[0], diffmodel.NEW)

    def request_hunk(self, section: _HunkSection, discard: bool) -> None:
        """A hunk header's button (or its menu, or `x` / `D`): the selected
        lines when the selection is in this hunk, else the whole hunk.
        Nothing in a review view."""
        if self.review or self._busy or self.loaded is None:
            return
        lines = section.selection() if self._selection is section else None
        if lines is not None:
            request = gitpatch.MutationRequest(
                section.file, self.loaded, gitpatch.LINES, discard, section.hunk.index, lines[0], lines[1]
            )
        else:
            request = gitpatch.MutationRequest(
                section.file, self.loaded, gitpatch.HUNK, discard, section.hunk.index
            )
        self._acting = section.button(discard)
        self.emit("mutation-requested", request)

    def request_file(self, section: _FileSection, discard: bool, acting: _ActionButton | None = None) -> None:
        """A file header's button (or `X`, or the pinned header's copy —
        *acting* names the button that spins): the file, whole. Nothing in
        a review view."""
        if self.review or self._busy or self.loaded is None:
            return
        self._acting = acting or section.button(discard)
        request = gitpatch.MutationRequest(section.file, self.loaded, gitpatch.FILE, discard)
        self.emit("mutation-requested", request)

    def request_file_at(self, path: str) -> bool:
        """The sidebar's *Revert file* (a file row's context menu on a
        read-only load): press the file header's button for *path* as a
        click would — the file, whole. False when nothing was asked: the
        view is busy (request_file drops the press; the page gates and
        toasts before calling) or holds no such file (the list and the
        view read the same diff, so only a load in flight gets here)."""
        section = self._section_for(path, diffmodel.NEW)
        if section is None or self._busy or self.loaded is None:
            return False
        self.request_file(section, False)
        return True

    def _collapse_pinned(self) -> None:
        section = self._pinned_section
        if section is not None and section.get_parent() is not None:
            section.collapse_gaps()
        # The copy follows at once, not on the scroll settle that re-syncs
        # the pinned header a beat later: nothing is left to fold.
        self._pinned_collapse.set_visible(False)

    def on_gaps_collapsed(self, section: _FileSection) -> None:
        """A file's gaps folded up: scroll its header into view (the lines
        under the viewport went away) and re-sync the pinned header."""
        keyedslots.scroll_to(self._scroller, section)
        self._schedule_scroll_sync()

    def _request_pinned(self, discard: bool) -> None:
        section = self._pinned_section
        if section is not None and section.get_parent() is not None:
            self.request_file(section, discard, self._pinned_discard if discard else self._pinned_primary)

    def set_busy(self, busy: bool) -> None:
        """The page is running (or planning) a request: every header
        button goes insensitive, the one the request came from spins."""
        self._busy = busy
        acting = self._acting if busy else None
        for section in self._sections():
            section.set_busy(busy, acting)
        for button in (self._pinned_primary, self._pinned_discard):
            button.set_sensitive(not busy)
            button.set_spinning(busy and button is acting)
        if not busy:
            self._acting = None

    def open_from(self, section: _HunkSection) -> None:
        """The context menu's *Open in editor*: the hunk's file at the
        cursor line (the first line of the hunk when none)."""
        where = section.cursor_line()
        line = where[1] if where else (section.hunk.lines[0].new or section.hunk.lines[0].old or 0)
        self.emit("open-requested", section.file.path, line or 0)

    def request_note(self, section: _HunkSection) -> None:
        """The context menu's *Add note*: a draft card under the hunk,
        anchored to the line the menu opened on."""
        view = section._menu_view if section._menu_view in section.views else None
        self._open_draft(section, section.anchor_at_cursor(view))

    def open_from_gap(self, gap: _GapRow) -> None:
        """A gap's context menu's *Open in editor*: the file at the line
        the menu opened on."""
        where = gap.cursor_line()
        if where is not None:
            self.emit("open-requested", gap.file.path, where[1])

    def request_gap_note(self, gap: _GapRow) -> None:
        """A gap's context menu's *Add note*: a draft card under the gap
        row, anchored to the drawn line the menu opened on — a line no
        hunk carries, so the note is number-anchored (diffnotes)."""
        where = gap.anchor_at_cursor()
        if where is not None:
            self._open_draft(gap, where)

    def grab_after_gap(self, gap: _GapRow) -> bool:
        """The keyboard's home after a gap's note editor closes: the hunk
        the gap sits by (its context takes no focus)."""
        section = self._section_of(gap)
        if section is None:
            return False
        target = next((h for h in section.hunks if h.hunk.index == gap.hunk_index), None)
        return target is not None and target.grab()

    # -- notes and highlights --

    def notes(self, path: str | None = None) -> list[diffnotes.Note]:
        """Every note held (of *path*), in the order they were made — the
        ones parked off the current load included (diffnotes.MarkStore)."""
        return self._store.notes(path)

    def export_marks(self) -> tuple[list[dict], list[dict]]:
        """Every mark as a record (diffnotes.MarkStore.export): what the
        tab sends the service, whose store this one mirrors (PR-1.11)."""
        return self._store.export()

    def load_marks(self, notes: list, highlights: list) -> None:
        """The service's marks for this session, in place of these (a
        change made on the service: an agent's call that landed with no
        page open, another client's edit). Redrawn, and announced as any
        change is; a load of what is already here changes nothing."""
        if self._store.export() == (list(notes), list(highlights)):
            return
        self._store.load(notes, highlights)
        self._apply_marks()
        self.emit("notes-changed")

    def highlights(self, path: str | None = None) -> list[diffnotes.Highlight]:
        return self._store.highlights(path)

    def add_notes(
        self, specs: Sequence[diffnotes.NoteSpec], focus: bool = False, source: str = diffnotes.AGENT
    ) -> list[str] | str:
        """Land *specs* as *source*'s notes (the annotate tool's door):
        the whole batch or none, validated against the loaded diff first
        — a refusal is its reason, a success the ids. With *focus* the
        view reveals the first one's hunk (without taking the keyboard
        from where it was, unless it is already in the view)."""
        added = self._store.add_notes(self._files, specs, source)
        if isinstance(added, str):
            return added
        self._apply_marks()
        self.emit("notes-changed")
        if focus and added:
            self._reveal_mark(added[0])
        return [note.id for note in added]

    def add_highlights(self, specs: Sequence[diffnotes.HighlightSpec], focus: bool = False) -> int | str:
        """Land *specs* as highlights (the highlight tool's door), the
        batch or none; the count, or the reason."""
        added = self._store.add_highlights(self._files, specs)
        if isinstance(added, str):
            return added
        self._apply_marks()
        self.emit("notes-changed")
        if focus and added:
            self._reveal_mark(added[0])
        return len(added)

    def clear_marks(
        self,
        path: str | None = None,
        notes: bool = False,
        highlights: bool = False,
        include_user: bool = False,
    ) -> int:
        """Drop the agent's notes (the user's too with *include_user*)
        and / or the highlights, of *path* or of every file."""
        gone = self._store.clear(path, notes, highlights, include_user)
        if gone:
            self._apply_marks()
            self.emit("notes-changed")
        return gone

    def add_note_at_cursor(self) -> bool:
        """`c`: a draft card under the focused (or current) hunk, anchored
        to the cursor line, its editor open. With an editor already open,
        the keyboard goes back to it. False with no hunk."""
        if self._editing is not None and self._editing.get_root() is not None:
            self._editing.start_edit()
            return True
        section = self._target_hunk()
        if section is None:
            return False
        return self._open_draft(section, section.anchor_at_cursor())

    def edit_first_note(self) -> bool:
        """`E`: the focused (or current) hunk's first user note opens in
        its editor. False with none."""
        section = self._target_hunk()
        card = section.first_user_card() if section is not None else None
        if card is None:
            return False
        card.start_edit()
        return True

    def delete_note(self, note_id: object) -> bool:
        """A card's *Delete*: the note goes (agent or user; a note with
        replies would stay, but replies are a later PR's)."""
        card = self._card_for(note_id)
        if not self._store.remove(note_id):
            return False
        if card is not None and card is self._editing:
            self._editing = None
            card.editing = False
            self.emit("editing-changed", False)
        self._apply_marks()
        self.emit("notes-changed")
        if card is not None:
            card.section.grab()
        return True

    def set_agent_notes_shown(self, shown: bool) -> None:
        """`a`: show or fold the agent's cards (the markers stay, `}` still
        finds the hunk)."""
        self._agent_notes = bool(shown)
        for section in self._sections():
            for host in section.hunks + section.gaps:
                host.set_agent_notes_shown(self._agent_notes)

    def editing(self) -> bool:
        """Whether a note editor is open (the page's letter chords are off
        meanwhile, and Escape is the editor's)."""
        return self._editing is not None and self._editing.get_root() is not None

    def unsaved_note(self) -> bool:
        """Whether the open note editor holds words the store does not have:
        a draft with something in it, or a saved note re-worded. An empty
        editor and a note opened and left as it was hold nothing."""
        return self.editing() and self._editing.unsaved()

    def _open_draft(self, section: _NoteHost, where: tuple[str, int]) -> bool:
        side, line = where
        anchor = diffnotes.resolve_anchor(self._files, section.file.path, side, line, outside=section.outside)
        if isinstance(anchor, str):
            log.info("note refused: %s", anchor)
            return False
        card = section.add_draft(side, line)
        card.start_edit()
        return True

    def _card_for(self, note_id: object) -> _NoteCard | None:
        for section in self._sections():
            for host in section.hunks + section.gaps:
                for card in host.cards():
                    if card.note is not None and card.note.id == note_id:
                        return card
        return None

    def _apply_marks(self) -> None:
        """Hand every hunk section the marks the store places in it, and
        every gap row the notes on its lines."""
        notes = self._store.placed_notes(self._files)
        highlights = self._store.placed_highlights(self._files)
        outside = self._store.placed_outside_notes(self._files)
        for section in self._sections():
            for hunk in section.hunks:
                key = (section.file.path, hunk.hunk.index)
                hunk.set_marks(notes.get(key, []), highlights.get(key, []))
                hunk.set_agent_notes_shown(self._agent_notes)
            for gap in section.gaps:
                gap.set_notes(outside.get((section.file.path, gap.key), []))
                gap.set_agent_notes_shown(self._agent_notes)

    def _reveal_mark(self, mark: diffnotes.Note | diffnotes.Highlight) -> None:
        section = self._section_for(mark.path, mark.side)
        if section is None:
            return
        located = diffmodel.locate(self._files, section.file.path, mark.side, mark.line)
        if located is None:
            # A note outside every hunk: its gap row, its context drawn so
            # the line and its glyph show (the card shows either way).
            address = diffnotes.gap_address(section.file, mark.side, mark.line)
            gap = next((g for g in section.gaps if g.key == address), None)
            if gap is not None:
                section.set_folded(False)
                if not gap.expanded and not gap.measuring:
                    self.on_gap_expand(gap)
                keyedslots.scroll_to(self._scroller, gap)
            return
        _file, index, _line = located
        target = next((h for h in section.hunks if h.hunk.index == index), None)
        if target is None:
            return
        section.set_folded(False)
        keyedslots.scroll_to(self._scroller, target)
        self._set_current(section.file.path, target.hunk.index)

    # -- what the cards call back --

    def on_note_editing(self, card: _NoteCard, editing: bool) -> None:
        if editing:
            was_editing = self.editing()
            previous = self._editing
            self._editing = card
            if previous is not None and previous is not card and previous.editing:
                # One editor at a time: the other closes unsaved, a draft
                # going with it.
                previous.close_quietly()
                if previous.draft:
                    previous.section.drop_draft(previous)
            if not was_editing:
                self.emit("editing-changed", True)
            return
        if self._editing is card:
            self._editing = None
            self.emit("editing-changed", False)

    def on_note_saved(self, card: _NoteCard, text: str) -> bool:
        """`Ctrl+Enter` / *Save* on *card*: the text's first line is the
        summary, the rest the rationale; an empty text keeps the editor
        open. A draft becomes a user note; an existing note is re-worded."""
        summary, rationale = diffnotes.split_note_text(text)
        if not summary:
            return False
        section = card.section
        if card.note is None:
            spec = diffnotes.NoteSpec(section.file.path, summary, rationale, side=card.side, line=card.line)
            added = self._store.add_notes(self._files, [spec], diffnotes.USER, outside=section.outside)
            if isinstance(added, str):
                log.info("note not saved: %s", added)
                self.on_note_cancelled(card)
                return False
            card.editing = False
            section.drop_draft(card)
            if self._editing is card:
                self._editing = None
                self.emit("editing-changed", False)
        else:
            self._store.edit(card.note.id, summary, rationale)
            card.finish()
        self._apply_marks()
        self.emit("notes-changed")
        section.grab()
        return True

    def on_note_cancelled(self, card: _NoteCard) -> None:
        """`Esc` / *Cancel*: a draft goes away, an edit is dropped."""
        section = card.section
        if card.draft:
            card.editing = False
            section.drop_draft(card)
            if self._editing is card:
                self._editing = None
                self.emit("editing-changed", False)
        else:
            card.finish()
        section.grab()

    def expand_gap_before(self, section: _HunkSection) -> bool:
        """Draw every unchanged line above *section* (the context menu's
        *Expand context*; `z` is expand_gap_before_focus)."""
        file_section = self._section_for(section.file.path, diffmodel.NEW)
        if file_section is None:
            return False
        key = f"{diffmodel.BEFORE}:{section.hunk.index}"
        gap = next((g for g in file_section.gaps if g.key == key and g.remaining > 0), None)
        if gap is None:
            return False
        self.on_gap_expand(gap)
        return True

    def hidden_by_filter(self, path: object, side: str | None = None) -> bool:
        """Whether *path*'s section is in the load but hidden by the files
        filter (what a reveal of it would have to clear first). False for
        a file the load doesn't hold."""
        side = side if side in diffmodel.SIDES else diffmodel.NEW
        section = self._section_for(path, side)
        return section is not None and not section.get_visible()

    def filter(self, text: str) -> int:
        """Show only the files whose path contains *text* (case-insensitive);
        "" shows all. Sections hide, they are not destroyed. Returns how
        many are shown. A word that leaves out the soloed file drops the
        solo: the filter is the newer ask, and the two together would
        show nothing at all."""
        self._filter = (text or "").strip()
        if self._solo is not None:
            section = self._section_for(self._solo, diffmodel.NEW)
            if section is not None and not section.matches(self._filter):
                self._solo = None
        return self._apply_visibility()

    @property
    def soloed(self) -> str | None:
        """The path shown alone (solo), None when the whole stream shows."""
        return self._solo

    def solo(self, path: str | None) -> bool:
        """Show *path*'s section alone — the files list's row click — or,
        with None, every section the filter admits again (a section
        heading's click). Sections hide, they are not destroyed; the
        reload rule keeps the solo until the file leaves the load. False
        when *path* names no file of the load (nothing changes)."""
        if path is not None and self._section_for(path, diffmodel.NEW) is None:
            return False
        if path == self._solo:
            return True
        self._solo = path
        self._apply_visibility()
        return True

    def _shown(self, section: _FileSection) -> bool:
        """The visibility rule: the filter's word and the solo, both."""
        return section.matches(self._filter) and (self._solo is None or section.file.path == self._solo)

    def _apply_visibility(self) -> int:
        shown = 0
        for section in self._sections():
            visible = self._shown(section)
            section.set_visible(visible)
            shown += visible
        self._rescan_search()
        self._schedule_scroll_sync()
        return shown

    def _navigable(self) -> list[_FileSection]:
        """The sections the keyboard may walk: what shows — and, under a
        solo, every section the filter admits, so `]` and `.` walk out of
        the soloed file into the next one (which _focus then solos)."""
        if self._solo is None:
            return [s for s in self._sections() if s.get_visible()]
        return [s for s in self._sections() if s.matches(self._filter)]

    def focus_hunk(self, delta: int) -> bool:
        """Move the keyboard *delta* hunks on from the current one (the
        first / last when nothing is focused), across files, skipping
        hidden sections; scrolls it into view."""
        hunks = [h for s in self._navigable() if not s.folded for h in s.hunks]
        if not hunks:
            return False
        index = self._focused_index(hunks)
        if index is None:
            index = 0 if delta >= 0 else len(hunks) - 1
        else:
            index = max(0, min(len(hunks) - 1, index + delta))
        return self._focus(hunks[index])

    def focus_file(self, delta: int) -> bool:
        """Move the keyboard to the first hunk of the file *delta* files on
        from the current one (a placeholder file with no hunks is skipped)."""
        sections = [s for s in self._navigable() if s.hunks]
        if not sections:
            return False
        current_path = self._current[0]
        index = next((i for i, s in enumerate(sections) if s.file.path == current_path), None)
        if index is None:
            index = 0 if delta >= 0 else len(sections) - 1
        else:
            index = max(0, min(len(sections) - 1, index + delta))
        section = sections[index]
        section.set_folded(False)
        return self._focus(section.hunks[0])

    def focus_annotated(self, delta: int) -> bool:
        """`}` / `{`: the keyboard moves to the next (previous) hunk wearing
        a note or highlight marker after (before) the focused one — the
        first (last) such hunk when nothing is focused. False with none."""
        hunks = [h for s in self._navigable() if not s.folded for h in s.hunks]
        annotated = [h for h in hunks if h.marked]
        if not annotated:
            return False
        index = self._focused_index(hunks)
        if index is None:
            return self._focus(annotated[0] if delta >= 0 else annotated[-1])
        if delta >= 0:
            after = [h for h in hunks[index + 1 :] if h.marked]
            return bool(after) and self._focus(after[0])
        before = [h for h in hunks[:index] if h.marked]
        return bool(before) and self._focus(before[-1])

    def step_cursor(self, delta: int) -> bool:
        """`j` / `k`: the cursor a row down (up) in the focused hunk's view,
        the column scrolling to keep the line on screen; past the hunk's
        last (first) row the keyboard moves into the next (previous)
        hunk's first (last) row on the same side, as a reader walking the
        stream expects. With nothing focused, the first (last) hunk's
        edge. False at the end of the stream."""
        focused = self._focused_hunk
        if focused is None or focused.get_parent() is None:
            if not self.focus_hunk(1 if delta >= 0 else -1):
                return False
            focused = self._focused_hunk
            view = focused.focused_view if focused is not None else None
            if view is None:
                return False
            view.place_cursor(0 if delta >= 0 else len(view.rows) - 1)
            self._show_cursor(view)
            return True
        view = focused.focused_view
        if view is None:
            return focused.grab()
        target = view.cursor_row() + delta
        if 0 <= target < len(view.rows):
            view.place_cursor(target)
            self._show_cursor(view)
            return True
        hunks = [h for s in self._navigable() if not s.folded for h in s.hunks]
        index = self._focused_index(hunks)
        if index is None:
            return False
        index += 1 if delta > 0 else -1
        if not 0 <= index < len(hunks):
            return False
        section = hunks[index]
        side = focused.side_of(view)
        old_side = len(section.views) == 2 and side == diffmodel.OLD
        entering = section.views[0] if old_side else section.views[-1]
        entering.place_cursor(0 if delta > 0 else len(entering.rows) - 1)
        if self._solo is not None and section.file.path != self._solo:
            self.solo(section.file.path)  # the cursor walked into another file: it shows alone now
        ok = section.grab(None, side)
        self._set_current(section.file.path, section.hunk.index)
        self._show_cursor(entering)
        return ok

    def _show_cursor(self, view: _HunkView) -> None:
        """Scroll the column so *view*'s cursor line is on screen (each hunk
        sits in a scroller that never scrolls vertically: the column
        must). Placed now and again from a low idle, past the viewport's
        own scroll-to-focus and a fresh buffer's estimated heights."""
        view_ref = weakly.ref(view)

        def place(self: DiffView) -> bool:
            view = view_ref()
            if view is None or view.view.get_parent() is None:
                return GLib.SOURCE_REMOVE
            it = view.buffer.get_iter_at_mark(view.buffer.get_insert())
            y, height = view.view.get_line_yrange(it)
            _x, top = view.view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, y)
            # In the column's coordinates (plus its top margin: the
            # viewport's content), which hold whatever the scroll value
            # is — bounds against the scroller itself are stale until the
            # next layout after a set_value.
            ok, bounds = view.view.compute_bounds(self._column)
            if not ok:
                return GLib.SOURCE_REMOVE
            adj = self._scroller.get_vadjustment()
            line_top = bounds.get_y() + self._column.get_margin_top() + top
            line_bottom = line_top + height
            value = adj.get_value()
            page = adj.get_page_size()
            margin = height  # a line of air, so the next step is on screen too
            if line_top - value < margin:
                adj.set_value(max(0.0, line_top - margin))
            elif line_bottom - value > page - margin:
                end = adj.get_upper() - page
                adj.set_value(max(0.0, min(end, line_bottom - page + margin)))
            return GLib.SOURCE_REMOVE

        place(self)
        GLib.idle_add(weakly.fn(self, place), priority=GLib.PRIORITY_LOW)

    def expand_gap_before_focus(self) -> bool:
        """`z`: draw every unchanged line above the focused hunk (the
        current one when none has the keyboard) — the gap's *all* button
        from the keyboard, one way: the row folds itself away once nothing
        is left to show."""
        hunk = self._focused_hunk
        if hunk is None or hunk.get_parent() is None:
            path, index = self._current
            section = self._section_for(path, diffmodel.NEW)
            hunk = next((h for h in (section.hunks if section else []) if h.hunk.index == index), None)
        if hunk is None:
            return False
        return self.expand_gap_before(hunk)

    def request_open(self) -> bool:
        """Emit `open-requested` for the file and line under the cursor."""
        focused = self._focused_hunk
        if focused is None:
            path = self._current[0]
            if not path:
                return False
            self.emit("open-requested", path, 0)
            return True
        where = focused.cursor_line()
        self.emit("open-requested", focused.file.path, where[1] if where else 0)
        return True

    # -- find --

    def search(self, text: str) -> tuple[int, int]:
        """The find bar's query: every occurrence of *text* (case-insensitive,
        plain text) in the shown hunks' lines is highlighted, the first is
        selected and scrolled to. Returns (1-based current, total) —
        (0, 0) for no query or no match; the total stops at
        MAX_SEARCH_MATCHES."""
        self._search_text = text or ""
        self._search_settings.set_search_text(self._search_text or None)
        self._rescan_search()
        if self._matches:
            self._match_index = 0
            self._show_match()
        return self.search_position()

    def search_step(self, forward: bool) -> tuple[int, int]:
        """Enter / Shift+Enter: select the next (previous) match, wrapping
        around the whole diff, across hunks and files."""
        if not self._matches:
            return self.search_position()
        self._match_index = (self._match_index + (1 if forward else -1)) % len(self._matches)
        self._show_match()
        return self.search_position()

    def search_position(self) -> tuple[int, int]:
        """(1-based current match, total) as the find bar reports them."""
        if not self._matches:
            return 0, 0
        return self._match_index + 1, len(self._matches)

    def search_clear(self) -> None:
        """The find bar closed: no query, no highlights."""
        self._search_text = ""
        self._search_settings.set_search_text(None)
        self._matches = []
        self._match_index = -1

    def focus_search_match(self) -> bool:
        """Put the keyboard in the hunk holding the current match (the find
        bar is closing; the reader carries on from there)."""
        if not self._matches or not 0 <= self._match_index < len(self._matches):
            return False
        hunk, view, _row, _start, _end = self._matches[self._match_index]
        if hunk.get_parent() is None:
            return False
        return view.view.grab_focus()

    def _rescan_search(self) -> None:
        """Recompute the matches over what is shown now (a reload, a filter,
        a layout change); the position is kept when it still exists. The
        stack layout reads each hunk's one view; split reads the old view
        for deletions and context and the new for additions, so a context
        line counts once."""
        previous = self._matches[self._match_index] if 0 <= self._match_index < len(self._matches) else None
        self._matches = []
        self._match_index = -1
        text = self._search_text
        if not text:
            return
        pattern = re.compile(re.escape(text), re.IGNORECASE)
        for section in self._sections():
            if not section.get_visible() or section.folded:
                continue
            for hunk in section.hunks:
                for position, view in enumerate(hunk.views):
                    self._search_context_for(view)
                    skip_context = position == 1
                    for row_index, row in enumerate(view.rows):
                        if row.kind == PAD or (skip_context and row.kind == diffmodel.CONTEXT):
                            continue
                        for match in pattern.finditer(row.text):
                            self._matches.append((hunk, view, row_index, match.start(), match.end()))
                            if len(self._matches) >= MAX_SEARCH_MATCHES:
                                break
                        if len(self._matches) >= MAX_SEARCH_MATCHES:
                            break
        if previous is not None and previous in self._matches:
            self._match_index = self._matches.index(previous)
        elif self._matches:
            self._match_index = 0

    def _search_context_for(self, view: _HunkView) -> None:
        if view in self._search_contexts:
            return
        context = GtkSource.SearchContext.new(view.buffer, self._search_settings)
        context.set_highlight(True)
        self._search_contexts[view] = context

    def _show_match(self) -> None:
        hunk, view, row, start, end = self._matches[self._match_index]
        if hunk.get_parent() is None:
            return
        if not view.select_match(row, start, end):
            return
        _ok, first = view.buffer.get_iter_at_line_offset(row, start)
        keyedslots.scroll_to(self._scroller, hunk)
        view.view.scroll_to_iter(first, 0.1, False, 0, 0)
        self._set_current(hunk.file.path, hunk.hunk.index)

    # -- probes (the e2e's) --

    def file_rows(self) -> list[tuple[str, str, bool]]:
        """(path, kind, shown) per section, in order."""
        return [(s.file.path, s.file.kind, s.get_visible()) for s in self._sections()]

    def hunk_rows(self, path: str) -> list[str]:
        """The hunk headers of *path*'s section, in order."""
        section = self._section_for(path, diffmodel.NEW)
        return [h.hunk.header for h in section.hunks] if section is not None else []

    def conflict_rows(self, path: str, hunk: int) -> list[str]:
        """Probe: the text of every row of hunk *hunk* of *path* wearing
        the conflict marker tag, in row order across the hunk's views."""
        section = self._section_for(path, diffmodel.NEW)
        target = next((h for h in (section.hunks if section else []) if h.hunk.index == hunk), None)
        if target is None:
            return []
        rows: list[str] = []
        for view in target.views:
            tag = view.buffer.get_tag_table().lookup("git-conflict")
            for index, row in enumerate(view.rows):
                _ok, start = view.buffer.get_iter_at_line(index)
                if tag is not None and start.has_tag(tag):
                    rows.append(row.text)
        return rows

    def tinted_rows(self, path: str, hunk: int) -> list[str]:
        """Probe: the text of every row of hunk *hunk* of *path* wearing
        an addition or deletion background, in row order across the
        hunk's views — what Hide whitespace changes takes off a
        whitespace-only pair."""
        section = self._section_for(path, diffmodel.NEW)
        target = next((h for h in (section.hunks if section else []) if h.hunk.index == hunk), None)
        if target is None:
            return []
        rows: list[str] = []
        for view in target.views:
            table = view.buffer.get_tag_table()
            tags = [t for t in (table.lookup("git-add"), table.lookup("git-del")) if t is not None]
            for index, row in enumerate(view.rows):
                _ok, start = view.buffer.get_iter_at_line(index)
                if any(start.has_tag(tag) for tag in tags):
                    rows.append(row.text)
        return rows

    def hunk_serials(self, path: str) -> list[int]:
        """The serial of each hunk section of *path*, in order — a number
        minted once per widget, so a check can say across a reload which
        hunks kept theirs (and hold no reference to a widget for it)."""
        section = self._section_for(path, diffmodel.NEW)
        return [h.serial for h in section.hunks] if section is not None else []

    def gutter_numbers(self, path: str, hunk: int) -> dict[str, list[int | None]]:
        """Probe: the numbers the gutters of *path*'s hunk *hunk* draw, per
        side (`old` / `new`, as the renderers hold them — one view carrying
        both in stack, one per side in split)."""
        section = self._section_for(path, diffmodel.NEW)
        target = next((h for h in (section.hunks if section else []) if h.hunk.index == hunk), None)
        if target is None:
            return {}
        return {
            side: list(renderer._numbers)
            for view in target.views
            for side, renderer in zip(view._number_sides, view._numbers, strict=True)
        }

    def hunk_indexes(self, path: str) -> list[int]:
        """The `hunk.index` each hunk section of *path* speaks for, in
        order — `list(range(n))` after any reload, kept widgets included."""
        section = self._section_for(path, diffmodel.NEW)
        return [h.hunk.index for h in section.hunks] if section is not None else []

    def badge_rows(self) -> list[tuple[str, str, bool]]:
        """(path label, badge, has picture) per section, in order — the
        header's words as drawn, and whether an image preview sits under
        it."""
        return [(*s.header_text(), s._preview is not None) for s in self._sections()]

    def preview_pictures(self, path: str) -> int:
        """How many of *path*'s preview sides have landed as a picture (not
        the placeholder, not a stand-in): the e2e's probe of the blob GET."""
        section = self._section_for(path, diffmodel.NEW)
        if section is None or section._preview is None:
            return 0
        count = 0
        stack = [section._preview]
        while stack:
            widget = stack.pop()
            if isinstance(widget, imagediff.pictures.BoundedPicture):
                count += 1
                continue
            child = widget.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        return count

    def set_scroll(self, fraction: float) -> None:
        """Scroll the stream to *fraction* of its range (0.0 top, 1.0
        bottom), as a wheel would — the current file follows after the
        settle."""
        adjustment = self._scroller.get_vadjustment()
        span = adjustment.get_upper() - adjustment.get_page_size()
        adjustment.set_value(adjustment.get_lower() + max(span, 0.0) * min(max(fraction, 0.0), 1.0))

    def gap_rows(self, path: str) -> list[tuple[str, int, int]]:
        """(address, remaining, shown) per gap row of *path*."""
        section = self._section_for(path, diffmodel.NEW)
        if section is None:
            return []
        return [(g.key, g.remaining, g.shown) for g in section.gaps]

    def gap_row_shown(self, path: str, address: str) -> bool | None:
        """Whether *path*'s gap *address* draws its `⋯` row with the expander
        (an unmeasured trailing gap does; a spent one folds); None for no
        such gap."""
        gap = self._gap_at(path, address)
        return gap.row_shown if gap is not None else None

    def gap_measured(self, path: str, address: str) -> bool | None:
        """Whether *path*'s gap *address* knows its size (a trailing gap
        learns it when it scrolls into sight, or on its click)."""
        gap = self._gap_at(path, address)
        return gap.known if gap is not None else None

    def _gap_at(self, path: str, address: str) -> _GapRow | None:
        section = self._section_for(path, diffmodel.NEW)
        if section is None:
            return None
        return next((gap for gap in section.gaps if gap.key == address), None)

    def expand_gap(self, path: str, address: str) -> bool:
        """Expand *path*'s gap *address* as a click on its button would."""
        gap = self._gap_at(path, address)
        if gap is None:
            return False
        self.on_gap_expand(gap)
        return True

    def gaps_expanded(self, path: str) -> bool | None:
        """Whether *path*'s header shows the fold button (a gap is drawn);
        None with no such file."""
        section = self._section_for(path, diffmodel.NEW)
        if section is None:
            return None
        return section.collapse_button.get_visible()

    def collapse_gaps(self, path: str) -> bool:
        """Fold *path*'s expanded gaps as its header's button would."""
        section = self._section_for(path, diffmodel.NEW)
        if section is None:
            return False
        section.collapse_gaps()
        return True

    def pinned_collapse_shown(self) -> bool:
        """Whether the pinned header's fold button is up."""
        return self._pinned.get_visible() and self._pinned_collapse.get_visible()

    def click_pinned_collapse(self) -> bool:
        """Press the pinned header's fold button; False while it is not up."""
        if not self.pinned_collapse_shown():
            return False
        self._pinned_collapse.emit("clicked")
        return True

    def is_split(self) -> bool:
        return self.options.split

    def select_lines(self, path: str, hunk: int, first: int, last: int) -> bool:
        """Select lines *first*..*last* (indexes into the hunk's lines) of
        hunk *hunk* of *path* as a drag on the line numbers would — in the
        stack layout's one view, or the split's new side (the old for a
        selection of deletions alone)."""
        section = self._section_for(path, diffmodel.NEW)
        if section is None or not 0 <= hunk < len(section.hunks):
            return False
        target = section.hunks[hunk]
        wanted = set(range(min(first, last), max(first, last) + 1))
        for view in reversed(target.views):  # the new side first
            rows = [i for i, row in enumerate(view.rows) if row.line in wanted]
            if rows:
                view.view.grab_focus()
                view.select_rows(min(rows), max(rows))
                return True
        return False

    def action_buttons_shown(self) -> bool:
        """Probe: whether any file, hunk or pinned header shows its staging
        buttons (never, in a review view)."""
        if self._pinned_actions.get_visible():
            return True
        for section in self._sections():
            if section.actions.get_visible():
                return True
            if any(hunk.actions.get_visible() for hunk in section.hunks):
                return True
        return False

    def hunk_action_labels(self, path: str, hunk: int) -> tuple[str, str | None]:
        """(the primary button's words, the discard button's or None when
        hidden) on hunk *hunk* of *path*."""
        section = self._section_for(path, diffmodel.NEW)
        if section is None or not 0 <= hunk < len(section.hunks):
            return "", None
        target = section.hunks[hunk]
        discard = target.discard_button.text() if target.discard_button.get_visible() else None
        return target.primary_button.text(), discard

    def file_action_labels(self, path: str) -> tuple[str, str | None]:
        section = self._section_for(path, diffmodel.NEW)
        if section is None:
            return "", None
        discard = section.discard_button.text() if section.discard_button.get_visible() else None
        return section.primary_button.text(), discard

    def click_hunk_action(self, path: str, hunk: int, discard: bool = False) -> bool:
        """Press a hunk header's button as a click would."""
        section = self._section_for(path, diffmodel.NEW)
        if section is None or not 0 <= hunk < len(section.hunks):
            return False
        section.hunks[hunk].button(discard).emit("clicked")
        return True

    def click_file_action(self, path: str, discard: bool = False) -> bool:
        """Press a file header's button as a click would."""
        section = self._section_for(path, diffmodel.NEW)
        if section is None:
            return False
        section.button(discard).emit("clicked")
        return True

    def busy(self) -> bool:
        return self._busy

    def acting_button_spinning(self) -> bool:
        """Probe: the button the running request came from shows its
        spinner (set_busy keeps it for the request's whole life: the plan
        read, the confirm dialog, the run)."""
        acting = self._acting
        return acting is not None and acting._stack.get_visible_child_name() == "spinner"

    def _probe_view(self, path: str, hunk: int, row: int) -> tuple[_HunkSection, _HunkView] | None:
        """The hunk section and the view a gutter or pointer probe drives:
        the stack's one view, or the split's new side."""
        section = self._section_for(path, diffmodel.NEW)
        if section is None or not 0 <= hunk < len(section.hunks):
            return None
        target = section.hunks[hunk]
        view = target.views[-1] if target.views else None
        if view is None or not 0 <= row < len(view.rows):
            return None
        return target, view

    def gutter_press(self, path: str, hunk: int, row: int, shift: bool = False) -> bool:
        """Probe: a press on the line numbers over *row* (a row index of
        the hunk's view) through the gutter mapping the gesture uses."""
        found = self._probe_view(path, hunk, row)
        if found is None:
            return False
        _section, view = found
        y = view.gutter_y(row)
        return y is not None and view.gutter_press(y, shift)

    def gutter_drag(self, path: str, hunk: int, row: int) -> bool:
        """Probe: the drag after gutter_press reached *row*."""
        found = self._probe_view(path, hunk, row)
        if found is None:
            return False
        _section, view = found
        y = view.gutter_y(row)
        return y is not None and view.gutter_extend(y)

    def context_menu_labels(self, path: str, hunk: int, row: int) -> list[str] | None:
        """Probe: right-click *row* of the hunk's view as the gesture
        would; the labels of the menu that opened (popped down again), or
        None when none did."""
        found = self._probe_view(path, hunk, row)
        if found is None:
            return None
        section, view = found
        popover = section.open_context_menu(view, row)
        if popover is None:
            return None
        labels = _menu_labels(popover.get_menu_model())
        popover.popdown()
        return labels

    def note_rows(self, path: str, hunk: int) -> list[tuple[str, str, str, int, str, bool]]:
        """Probe: the cards under *path*'s hunk *hunk* as (id, source,
        side, line, summary, shown) — a draft's id is ""."""
        section = self._section_for(path, diffmodel.NEW)
        target = next((h for h in (section.hunks if section else []) if h.hunk.index == hunk), None)
        return self._card_rows(target)

    def gap_note_rows(self, path: str, address: str) -> list[tuple[str, str, str, int, str, bool]]:
        """Probe: the cards under *path*'s gap *address*, as note_rows."""
        return self._card_rows(self._gap_at(path, address))

    @staticmethod
    def _card_rows(host: _NoteHost | None) -> list[tuple[str, str, str, int, str, bool]]:
        if host is None:
            return []
        return [
            (
                card.note.id if card.note else "",
                card.note.source if card.note else diffnotes.USER,
                card.side,
                card.line,
                card.note.summary if card.note else card.text(),
                card.get_visible(),
            )
            for card in host.cards()
        ]

    def gap_note_marks(self, path: str, address: str) -> list[int]:
        """Probe: the row indexes of the drawn context carrying a glyph."""
        gap = self._gap_at(path, address)
        return sorted(gap._view.marks) if gap is not None and gap._view is not None else []

    def gap_context_menu_labels(self, path: str, address: str, row: int) -> list[str] | None:
        """Probe: right-click *row* of the gap's drawn context; the labels
        of the menu that opened (popped down again), or None."""
        gap = self._gap_at(path, address)
        popover = gap.open_context_menu(row) if gap is not None else None
        if popover is None:
            return None
        labels = _menu_labels(popover.get_menu_model())
        popover.popdown()
        return labels

    def add_gap_note(self, path: str, address: str, row: int) -> bool:
        """Probe: the gap menu's *Add note* on *row* of the drawn context
        (a right-click there, then the item)."""
        gap = self._gap_at(path, address)
        popover = gap.open_context_menu(row) if gap is not None else None
        if popover is None:
            return False
        popover.popdown()
        return gap.activate_action(f"{_GAP_ACTIONS}.note", None)

    def note_marks(self, path: str, hunk: int) -> list[int]:
        """Probe: the indexes into the hunk's lines that carry a note."""
        section = self._section_for(path, diffmodel.NEW)
        target = next((h for h in (section.hunks if section else []) if h.hunk.index == hunk), None)
        return sorted({index for _note, index in target.placed_notes}) if target else []

    def highlight_rows(self, path: str, hunk: int) -> list[tuple[int, int, int, str]]:
        """Probe: (line index, start, end, tone) of the highlights painted
        on the hunk's views, as the views hold them."""
        section = self._section_for(path, diffmodel.NEW)
        target = next((h for h in (section.hunks if section else []) if h.hunk.index == hunk), None)
        if target is None:
            return []
        return sorted((index, m.start, m.end, m.tone) for m, index in target.placed_highlights)

    def note_editor_text(self) -> str | None:
        return self._editing.text() if self.editing() else None

    def set_note_editor_text(self, text: str) -> bool:
        if not self.editing():
            return False
        self._editing.set_text(text)
        return True

    def commit_note(self) -> bool:
        """Probe: what `Ctrl+Enter` does in the open editor."""
        return self.editing() and self._editing.commit()

    def cancel_note(self) -> bool:
        """Probe: what `Esc` does in the open editor."""
        if not self.editing():
            return False
        self._editing.cancel()
        return True

    def pinned_header_text(self) -> str | None:
        return self._pinned_path.get_text() if self._pinned.get_visible() else None

    def do_grab_focus(self) -> bool:
        """The composite's focus lands on the current hunk's view (a Box's
        own grab stops at the scroller)."""
        hunks = [h for s in self._sections() if s.get_visible() and not s.folded for h in s.hunks]
        if not hunks:
            return False
        index = self._focused_index(hunks)
        if index is None:
            path, hunk = self._current
            index = next((i for i, h in enumerate(hunks) if h.file.path == path and h.hunk.index == hunk), 0)
        return hunks[index].grab()

    # -- what the sections call back --------------------------------------------

    def on_hunk_focus(self, section: _HunkSection, focused: bool) -> None:
        if focused:
            self._focused_hunk = section
            self._set_current(section.file.path, section.hunk.index)
        elif self._focused_hunk is section:
            self._focused_hunk = None

    def on_hunk_selection(self, section: _HunkSection, view: _HunkView) -> None:
        """A view's selection moved (snapped already): one selection in
        the whole stream — a new one clears the others, in every other
        hunk and on the hunk's other side — and the hunk's buttons follow."""
        if view.selected_rows() is None:
            if self._selection is section and section.selection() is None:
                self._selection = None
            section.sync_actions()
            return
        previous = self._selection
        self._selection = section
        if previous is not None and previous is not section and previous.get_parent() is not None:
            previous.clear_selection()
            previous.sync_actions()
        for other in section.views:
            if other is not view:
                other.clear_selection()
        section.sync_actions()

    def _on_key_pressed(self, _ctrl, keyval: int, _keycode: int, _state) -> bool:
        if self.editing() or self._footer_focus:
            return False  # the note editor's own controller reads Escape; a footer's widgets theirs
        if keyval == Gdk.KEY_Escape and self.has_selection():
            self.clear_selection()
            return True
        return False

    def _on_pinned_scroll(self, controller: Gtk.EventControllerScroll, _dx: float, dy: float) -> bool:
        adjustment = self._scroller.get_vadjustment()
        step = dy
        if controller.get_unit() == Gdk.ScrollUnit.WHEEL:
            step = dy * (adjustment.get_page_size() ** (2.0 / 3.0))
        upper = adjustment.get_upper() - adjustment.get_page_size()
        adjustment.set_value(max(0.0, min(upper, adjustment.get_value() + step)))
        return True

    def on_gap_expand(self, gap: _GapRow) -> None:
        """A gap's button: read the file on the gap's side (a thread), then
        draw the lines. A trailing gap is measured first."""
        file = gap.file
        self.emit("context-requested", file.path, gap.key)
        side = self._gap_side(gap)
        if side is None:
            return

        def landed(self: DiffView, lines: list[str] | None) -> None:
            if gap.get_parent() is None:
                return
            self._measured(gap, side, lines)
            gap.expand(lines)
            section = self._section_of(gap)
            if section is not None:
                section.sync_gaps()
                if section is self._pinned_section:
                    self._pinned_collapse.set_visible(section.gaps_expanded)

        gap.measuring = True
        self._read_context(file, side, landed)

    def measure_trailing_gaps(self) -> None:
        """Measure the unmeasured trailing gap of every file on screen (the
        scroll settled, or a load landed): the file on the gap's side is
        read on a thread and the row then says how many lines are left
        below the last hunk, or folds away when there are none. Reading
        every file at load would cost a subprocess per file; the rows in
        sight are few, and the read is cached for the click."""
        if self._reader is None:
            return  # no context to read: the gaps aren't drawn
        for section in self._sections():
            if not section.get_visible():
                continue
            for gap in section.gaps:
                if gap.known or gap.measuring or gap.position != diffmodel.TRAILING:
                    continue
                if not self._in_view(gap):
                    continue
                side = self._gap_side(gap)
                if side is None:
                    continue
                gap.measuring = True
                self._read_context(
                    gap.file,
                    side,
                    lambda self, lines, gap=gap, side=side: (
                        None if gap.get_parent() is None else self._measured(gap, side, lines)
                    ),
                )

    @staticmethod
    def _section_of(gap: _GapRow) -> _FileSection | None:
        """The file section a gap row sits in (its body's parent)."""
        widget = gap.get_parent()
        while widget is not None and not isinstance(widget, _FileSection):
            widget = widget.get_parent()
        return widget

    def _measured(self, gap: _GapRow, side: str, lines: list[str] | None) -> None:
        """A trailing gap's file landed: size the gap off its length."""
        gap.measuring = False
        if gap.position != diffmodel.TRAILING or gap.known:
            return
        length = len(lines) if lines is not None else None
        old_len = length if side == diffmodel.OLD else None
        new_len = length if side == diffmodel.NEW else None
        trailing = [g for g in diffmodel.gaps(gap.file, old_len, new_len) if g.position == diffmodel.TRAILING]
        gap.set_gap(trailing[0] if trailing else None)

    def park_focus(self, going: Sequence[Gtk.Widget]) -> None:
        """Move the keyboard off widgets about to be removed, so GTK does
        not re-place it somewhere the view didn't choose."""
        root = self.get_root()
        focus = root.get_focus() if root is not None else None
        if focus is None:
            return
        for widget in going:
            if focus is widget or focus.is_ancestor(widget):
                self._focused_hunk = None
                self._refocus = True
                root.set_focus(None)
                return

    def image_preview(self, file: diffmodel.File) -> Gtk.Widget | None:
        """The before / after pictures for an image *file*, each side's blob
        fetched by the URL the image locator names, into the blobcache, on
        a thread (§3.23: never a path, never bytes over a request); None
        for a text file or with no locator. A side the locator names no
        URL for is the stand-in. An `image_previewer` the load was handed
        answers instead."""
        if self._image_previewer is not None:
            return self._image_previewer(file)
        if self._image_locator is None or not prblobs.is_image(file.path):
            return None
        sides: list[imagediff.ImageSide] = []
        if file.kind == diffmodel.KIND_NEW or file.untracked:
            wanted = [diffmodel.NEW]
        elif file.kind == diffmodel.KIND_DELETED:
            wanted = [diffmodel.OLD]
        else:
            wanted = [diffmodel.OLD, diffmodel.NEW]
        both = len(wanted) > 1
        locator = self._image_locator
        for side in wanted:
            path = file.previous_path if side == diffmodel.OLD and file.previous_path else file.path
            # The run's key names the load, the side and the patch: an edit
            # to the working tree is another key (a fresh fetch, answered
            # 304 when the file's tag did not move), not the old picture.
            key = f"git-blob://{self.repo_key}/{self.loaded!r}/{side}/{path}#{file.patch_hash}"
            caption = "" if not both else (_("Before") if side == diffmodel.OLD else _("After"))
            url = locator(file, side)
            suffix = PurePosixPath(path).suffix.lower()[:8]
            sides.append(
                imagediff.ImageSide(
                    key=key,
                    path=path,
                    caption=caption,
                    fetcher=lambda url=url, suffix=suffix: _fetch_blob(url, suffix),
                )
            )
        return imagediff.preview_row(sides)

    # -- internals ----------------------------------------------------------------

    def _sections(self) -> list[_FileSection]:
        return [w for w in self._slots.widgets if isinstance(w, _FileSection)]

    def _section_for(self, path: object, side: str) -> _FileSection | None:
        if not isinstance(path, str) or not path:
            return None
        for section in self._sections():
            file = section.file
            if file.path == path or (side == diffmodel.OLD and file.previous_path == path):
                return section
        return None

    def _focused_index(self, hunks: list[_HunkSection]) -> int | None:
        focused = self._focused_hunk
        if focused is None:
            return None
        return next((i for i, h in enumerate(hunks) if h is focused), None)

    def _focus(self, section: _HunkSection) -> bool:
        if self._solo is not None and section.file.path != self._solo:
            self.solo(section.file.path)  # the keyboard walked into another file: it shows alone now
        keyedslots.scroll_to(self._scroller, section)
        ok = section.grab()
        self._set_current(section.file.path, section.hunk.index)
        return ok

    def _set_current(self, path: str, hunk: int) -> None:
        if (path, hunk) == self._current:
            return
        self._current = (path, hunk)
        self.emit("current-changed", path, hunk)

    def _on_breakpoint(self) -> None:
        self._set_narrow(self._bin.get_current_breakpoint() is not None)

    def _set_narrow(self, narrow: bool) -> None:
        if narrow != self._narrow:
            self._narrow = narrow
            self._sync_options()

    def _sync_options(self) -> None:
        split = self._layout == LAYOUT_SPLIT or (self._layout == LAYOUT_AUTO and not self._narrow)
        options = _Options(
            split=split,
            line_numbers=self._line_numbers,
            wrap=self._wrap,
            word_diff=self._word_diff,
            hide_whitespace=self._hide_whitespace,
        )
        if options == self.options:
            return
        self.options = options
        for section in self._sections():
            section.apply_options(options)
        self._rescan_search()  # a layout change rebuilt the views the matches point into

    # -- scroll → current file, pinned header --

    def _on_scrolled(self, _adjustment) -> None:
        self._schedule_scroll_sync()

    def _schedule_scroll_sync(self) -> None:
        if self._scroll_source:
            GLib.source_remove(self._scroll_source)
        self._scroll_source = GLib.timeout_add(_SCROLL_SETTLE_MS, weakly.callback(self._sync_from_scroll))

    def _sync_from_scroll(self) -> bool:
        self._scroll_source = 0
        top: _FileSection | None = None
        top_y = 0.0
        for section in self._sections():
            if not section.get_visible():
                continue
            ok, bounds = section.compute_bounds(self._scroller)
            if ok and bounds.get_y() + bounds.get_height() > 0:
                top, top_y = section, bounds.get_y()
                break
        self._sync_pinned(top, top_y)
        self.measure_trailing_gaps()
        if top is None:
            self._set_current("", -1)
            return GLib.SOURCE_REMOVE
        # A hunk the keyboard is in, still on screen, stays current: the
        # scroll takes over once it has left the viewport.
        focused = self._focused_hunk
        if focused is not None and focused.get_parent() is not None and self._in_view(focused):
            return GLib.SOURCE_REMOVE
        hunk = -1
        for section in top.hunks:
            ok, bounds = section.compute_bounds(self._scroller)
            if ok and bounds.get_y() + bounds.get_height() > 0:
                hunk = section.hunk.index
                break
        self._set_current(top.file.path, hunk)
        return GLib.SOURCE_REMOVE

    def _in_view(self, widget: Gtk.Widget) -> bool:
        ok, bounds = widget.compute_bounds(self._scroller)
        if not ok:
            return False
        height = self._scroller.get_height()
        return bounds.get_y() + bounds.get_height() > 0 and bounds.get_y() < height

    def _sync_pinned(self, top: _FileSection | None, top_y: float) -> None:
        """The pinned header shows while the top section's own header has
        scrolled off (its top above the viewport by more than its height)."""
        if top is None:
            self._pinned.set_visible(False)
            return
        header_height = top.header.get_height() or 0
        show = top_y < -header_height
        if show:
            path, badge = top.header_text()
            self._pinned_path.set_text(path)
            self._pinned_badge.set_text(badge)
            self._pinned_badge.set_visible(bool(badge))
            icon_name, colour = filetypes.icon_for(PurePosixPath(top.file.path).name)
            self._pinned_icon.set_from_icon_name(icon_name)
            self._pinned_icon.set_css_classes([colour] if colour else [])
            self._pinned_section = top
            self._pinned_collapse.set_visible(top.gaps_expanded)
            self._pinned_primary.set_text(top.primary_button.text())
            self._pinned_primary.set_tooltip_text(top.primary_button.get_tooltip_text())
            self._pinned_discard.set_visible(top.discard_button.get_visible())
            self._pinned_discard.set_text(top.discard_button.text())
            self._pinned_discard.set_tooltip_text(top.discard_button.get_tooltip_text())
        else:
            self._pinned_section = None
        self._pinned.set_visible(show)

    # -- context reads --

    @staticmethod
    def _gap_side(gap: _GapRow) -> str | None:
        """Which side a gap's lines are read from: the new side when the
        file has one there, else the old."""
        if gap.gap is not None:
            if gap.gap.new_range is not None:
                return diffmodel.NEW
            return diffmodel.OLD if gap.gap.old_range is not None else None
        # A trailing gap not yet measured: the side the file exists on after.
        return diffmodel.OLD if gap.file.kind == diffmodel.KIND_DELETED else diffmodel.NEW

    def _read_context(
        self, file: diffmodel.File, side: str, callback: Callable[[DiffView, list[str] | None], None]
    ) -> None:
        """Read *file*'s *side* on a thread and hand its lines to *callback*,
        which takes the view as its first parameter: a view closed while the
        read is out is not kept by it."""
        key = (diffmodel.stable_key(file), side)
        if key in self._context_cache:
            callback(self, self._context_cache[key])
            return
        waiting = self._pending.get(key)
        if waiting is not None:
            waiting.append(callback)
            return
        self._pending[key] = [callback]
        reader = self._reader
        gen = self._gen
        land = weakly.callback(self._context_landed)

        def work() -> None:
            lines: list[str] | None = None
            try:
                data = reader(file, side) if reader is not None else None
                lines = _decode_lines(data)
            except Exception:  # a reader must never take the view with it
                log.debug("diffview: context read failed for %s", file.path, exc_info=True)
            GLib.idle_add(land, gen, key, lines, priority=GLib.PRIORITY_DEFAULT)

        threading.Thread(target=work, daemon=True, name="collins-diff-context").start()

    def _context_landed(self, gen: int, key: tuple[str, str], lines: list[str] | None) -> bool:
        if gen != self._gen:
            return GLib.SOURCE_REMOVE  # a later load; its own reads answer
        self._context_cache[key] = lines
        for waiting in self._pending.pop(key, []):
            waiting(self, lines)
        return GLib.SOURCE_REMOVE


def _fetch_blob(url: str | None, suffix: str):
    """`imagediff`'s fetcher half for a side's blob: the blobcache's file
    for *url* (the service's GET, ``If-None-Match`` against the last
    tag). Raises for no URL — the stand-in's reason. Worker thread."""
    if url is None:
        raise ValueError(_("No such file on this side."))
    return blobcache.fetch(url, suffix)
