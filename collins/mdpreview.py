# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The editor's Markdown preview: a file drawn as the page GitHub would make
of it, in place of its source (the eye button in the editor's footer).

The PR page's renderer (mdblocks parses, mdwidgets draws) under a file's
rules rather than a comment's: a newline inside a paragraph is a space, YAML
front matter is a code block, nothing folds behind "Show more", and there is
no repository to link ``#123`` or a relative path into, so those stay text.
Remote images follow the PR page's ``pr_inline_images`` setting and are
fetched by the service like a PR body's, with the same exposure, accepted for
both: the author picks the URL, so a file from elsewhere can make the service
GET an address of its own machine or network, or log that it was read. The
setting off fetches nothing. The text is the editor's buffer:
nothing here reads a file.
"""

from __future__ import annotations

import logging

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from . import mdblocks, mdwidgets  # noqa: E402
from .editor import GtkSource  # noqa: E402 — require_version + friendly exit live there
from .formatting import md_to_pango  # noqa: E402
from .i18n import _  # noqa: E402
from .prview import image_row  # noqa: E402

log = logging.getLogger(__name__)

# A document is drawn whole, on the main loop, and again when it changes:
# these bound the layout (0.4 to 0.7 s at the caps on a dev box). Past the
# first the text is cut (and says so), past the second mdwidgets draws what
# is left as one label of its source.
MAX_CHARS = 100_000
WIDGET_BUDGET = 1_000
# The reading column's widest, for an editor popped out to a big window.
_COLUMN_WIDTH = 900


class MarkdownPreview(Gtk.ScrolledWindow):
    """`show_markdown` draws a text, keeping the scroll position when it
    replaces another; `set_scheme` restyles the code blocks."""

    __gtype_name__ = "CollinsMarkdownPreview"

    def __init__(self) -> None:
        super().__init__(vexpand=True, hexpand=True)
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_focusable(True)  # the keyboard scrolls it
        self._clamp = Adw.Clamp(maximum_size=_COLUMN_WIDTH)
        self.set_child(self._clamp)
        self._drawn: tuple[str, bool] | None = None

    def show_markdown(self, text: str, images: bool, scheme: GtkSource.StyleScheme | None) -> None:
        if (text, images) == self._drawn:
            self.set_scheme(scheme)
            return
        self._drawn = (text, images)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, valign=Gtk.Align.START)
        column.set_margin_top(12)
        column.set_margin_bottom(24)
        column.set_margin_start(16)
        column.set_margin_end(16)
        whole = len(text) <= MAX_CHARS
        if not whole:
            text = text[: text.rfind("\n", 0, MAX_CHARS) + 1 or MAX_CHARS]
        for widget in _widgets(text, images, scheme):
            column.append(widget)
        if not whole:
            note = Gtk.Label(
                label=_("The preview stops here; the file goes on in its source."), xalign=0.0, wrap=True
            )
            note.add_css_class("dim-label")
            column.append(note)
        # A focused label about to go would send the focus, and the scroll
        # after it, to the first thing in the new column.
        root = self.get_root()
        focus = root.get_focus() if root is not None else None
        if focus is not None and focus.is_ancestor(self._clamp):
            self.grab_focus()
        # Swapped in one step: no layout runs in between, so the scroll
        # position stands wherever the new column is tall enough for it.
        self._clamp.set_child(column)

    def set_scheme(self, scheme: GtkSource.StyleScheme | None) -> None:
        mdwidgets.restyle_code(self, scheme)


def _widgets(text: str, images: bool, scheme: GtkSource.StyleScheme | None) -> list[Gtk.Widget]:
    front, body = mdblocks.split_front_matter(text)
    try:
        blocks = mdblocks.parse_blocks(body, images=images, soft_breaks=False)
    except Exception as exc:  # noqa: BLE001 — no markdown-it, or a text it refuses
        log.debug("block parse failed, the preview falls back to the regex renderer: %s", exc)
        return [mdwidgets.text_label(md_to_pango(text, links=True), text)]
    if front:
        blocks.insert(0, mdblocks.CodeBlock(front, "yaml", front))
    return mdwidgets.build(blocks, mdwidgets.Budget(WIDGET_BUDGET), image_row, scheme=scheme)
