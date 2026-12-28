# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The native pull-request page: one PR rendered as GTK widgets, no browser.

`PrViewPage` is the `pr` kind of PanelPage (see panelstrip): a panel-dock tab
beside the agent terminal showing what the PR's own page would — header,
description, checks, conversation, and the per-file diff — off the `gh` auth
Collins already has. Two views under one switcher: **Conversation** (the
description, checks and timeline column) and **Files** (a navigation list
beside every file's patch in a GtkSource diff buffer, styled by the editor's
own scheme setting — the bodies' fenced code wears that scheme too). A
right-click on either tab opens that view's github.com
twin in the browser (`_VIEW_GITHUB_PATHS`) — the escape hatch for whatever
the native page doesn't render. The data is `prdetail.fetch`'s reply, fetched on a
worker thread on first show, on the Refresh button, and (throttled) whenever
the page comes back into view. The last reply for each PR outlives its page
(`remoteprs.cached_detail`), so a page opened again, as every switch back to
its session does, draws that at once and asks only if it is out of date; the
widgets here only ever render what that GTK-free layer parsed and bounded.
Failures keep the last-loaded content under an inline banner — stale beats
blank, as everywhere in the PR stack.

A landed fetch patches the page rather than rebuilding it (`_Slots`): every
card, check row, file section and list row is keyed, and one the new reply
describes exactly as the last one did stays as the reader left it — the fold
they opened, the diff they expanded, the scroll they were at, the keyboard
where it was. Only what the reply changed is built again, and only in its own
place: a check going green swaps that one row, a new comment lands at the end
of the timeline, and nothing else on the page so much as flickers. Refreshes
arrive on their own (the hub's news, a re-map, a finished run), most often
while the page is being read, and one the reader notices by anything other
than the news is a refresh that took something from them.

On the switcher's own row, at its end, sits the action that moves the PR
itself along, as one button: whatever `practions.header_actions` says its
state offers — "Ready" for a draft, "Auto-Merge" or "Merge" for an open one,
whichever fits its checks, and "Disable Auto-Merge" once GitHub is already
holding it to land on its own, naming in full on its tooltip what it is about to
do — behind the same confirmation and the same `gh` call the chip's actions
menu runs it with (`_ActionBar`), and no button at all where a PR offers
none. A right-click on that button opens the alternatives to what it says
(`practions.alternate_actions`): "Close pull request" while there is still
one to close, "Merge pull request" where the button has stopped offering it,
on a draft the ready-and-merged shortcuts past "Ready" itself,
and — beside any merge-now — the merge-and-archive, which lands the
PR and then puts the session that opened it away, in that order and only if
the merge worked. Everything else the PR offers
is still a chip's right-click menu away.

The Checks list carries the page's other button. A conflicting branch shows
there as a failed check of its own (prdetail adds the row: it blocks the merge
exactly as a failure does), and under a list with anything red in it sits the
one prompt that would clear it — "Fix errors", "Resolve conflicts", or both at
once — typed into the owning session (`practions.repair_action`). The list
shows `_CHECK_ROWS_SHOWN` rows: past that the rest folds behind "Show more"
(`_fold`, the description's own step), the heading counts the lot, and the
shown rows are the ones that block the merge, so a fifty-context rollup can't
push the conversation off the page or fold away the very failures the button is
offering to fix.

The Conversation column ends in the page's write half: a composer that posts
its text as a comment or a review verdict through practions' write calls
(bodies over stdin, never argv), with a Claude button beside them that either
types the COMMENTS prompt into the owning session ("Address comments", while
someone is waiting on a reply) or asks the repository's workflow for a review
("Request review") — the composer is for answering a reviewer yourself, the
button for making the agent do it. The verdicts sit out a pull request the
signed-in account opened, which GitHub won't let anyone review their own of.

Review threads render as their own cards (`_ThreadCard`): anchored in the
Conversation timeline by when they started, and again under their file's
section in the Files view, each with the thread's write half — a reply
composer behind a revealer, and Resolve/Unresolve. Resolved threads collapse
behind an expander. Reply drafts live on the page keyed by thread id, so the
patch that swaps a changed thread's card never eats one — the main composer's
lesson, thread-sized. `reveal_unresolved` is the unresolved badge's deep
link: the Conversation view fronted and scrolled to the first unresolved
thread, deferred until the first fetch when the page is fresh.

A pull request that is in a GitHub stack shows the stack down the page's
left edge, beside both views (`prstackrail.StackRail`, fed from the
detail's `stack` by `_sync_stack`): a node per PR wearing its mark, a click
on a neighbour opening that PR's own page beside the session, a
right-click a popover with its title and links. A PR in no stack shows no
rail, and a fetch that could not say keeps whatever the rail showed.

With the `gh stack` extension on the service's machine the stack can be
acted on from here. A node's popover offers "Merge up to N" where a stack
merge up to that PR could run (`prstack.mergeable_through`) and "Rebase
stack", a prompt for the session; and the header's own button reads "Merge
stack" on an open PR with an open one below it, the plain merge moving
behind its right-click (`practions.header_actions`), where the
merge-and-archive is the stack's as well ("Merge stack and archive
session"). A stack the page was not given the bottom of
(`PrStack.hidden_below`) is offered the same, its question saying that
more may land than it can name; there the header reads "Merge stack"
whatever the shown PRs below are, an open one possibly sitting under them. Every one of these merges runs
through `_ActionBar`'s one path (`run`), the rail held insensitive until
the answer lands, and any outcome of one, a failure included, re-reads the
page and marks every live PR of the stack due (`_stack_acted`): a stack
merge that timed out may have landed all the same.

Bylines lead with the author's picture (see avatars), the description folds
past a few lines behind "Show more", and the page's reading text renders at
the ``pr_font_scale`` setting's size — buttons and menus excepted — via one
display-level provider keyed off the page's css class (`_apply_font_scale`).

Bodies show the images they embed, in place (`formatting.split_body` finds
them, bodyimages fetches and sizes them, a click opens the lightbox) — a
screenshot in a PR description is most of what that description says, and
rendering it as the word "screenshot" underlined threw that away. The
``pr_inline_images`` setting turns it off, which is also the answer for
anyone who would rather a repository's bodies didn't make their machine
fetch anything: off, an image renders as the alt-text link it always did.

The Files view renders a *changed* image the same way, and for the same
reason: `prfileimages.preview` puts before and after pictures at the top of
the file's section (fetched by commit through `prblobs`) where a patch could
only ever have said that two binary files differ. A file with a real diff as
well — an SVG — keeps it under the pictures, behind its own line-count
expander when it is a long one, so the section can lead with the artwork
without eagerly building a buffer. The same setting gates it.

Bodies are markdown, parsed by `mdblocks` (markdown-it-py's ``gfm-like``
preset) into a tree of blocks that `mdwidgets` turns into widgets — sized
headings, structural lists with task-list glyphs, quotes, rules, image
rows — and `_fill_blocks` walks that tree the way `_fill_body` walks the
regex pipeline's segments: spending the fold's budgets front to back,
cutting the paragraph that overruns them on its *source* and re-rendering
the front through the same inline walker (so the preview never shows half
a link), keeping the first picture. Where markdown-it is missing, or ever
refuses a body, the page falls back to `formatting.split_body` +
`formatting.md_to_pango`, the regex pipeline that stays chat's renderer.

Everything shown is repository content and therefore untrusted: bodies go
through markup escaping either way (mis-nested markup comes back as
escaped plain text, since GTK 4 would render it as nothing), only http(s)
URLs ever reach a browser or a fetch (prdetail, mdblocks and split_body
all enforce that on the way in), and a pathological body renders capped
behind a "Show more" step — with a cap on images, nesting depth and
widgets built too — so building labels can't wedge the main loop.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from urllib.parse import urlsplit

import gi

gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gsk, Gtk, Pango  # noqa: E402

from . import (  # noqa: E402
    avatars,
    bodyimages,
    contextmenu,
    dialogs,
    diffview,
    gitloads,
    growbox,
    keybindings,
    keyedslots,
    mdblocks,
    mdwidgets,
    practions,
    prdetail,
    prdiff,
    prfileimages,
    prmenu,
    prstack,
    prstackrail,
    quitrules,
    remoteprs,
    weakly,
)
from .copylabel import (  # noqa: E402
    copy_hint,
    enable_copy_on_secondary_click,
    open_tooltip,
    open_uri,
)
from .editor import GtkSource, style_scheme  # noqa: E402 — require_version + friendly exit live there
from .formatting import (  # noqa: E402
    body_head,
    format_relative,
    format_timestamp,
    md_to_pango,
    split_body,
)
from .i18n import _, ngettext  # noqa: E402
from .prstatus import PullRequest, known  # noqa: E402

log = logging.getLogger(__name__)

# Re-showing the page re-reads the PR, but not more often than this — the
# same arrival throttle the footer chips use (terminal._PR_FOCUS_REFRESH_MIN_US).
_FOCUS_REFRESH_MIN_US = 10 * 1_000_000
# Where a body stops rendering until "Show more" is pressed. Well under
# prdetail's storage bound: a label this long is already a scroll of its own,
# and Pango layout cost grows with every character the main loop hands it.
_RENDER_CAP = 20_000
# Where the description folds by default: about the eight lines the card
# shows before "Show more", and the size past which a body plainly can't fit
# them even without a newline (long paragraphs wrap).
_FOLD_LINES = 8
_FOLD_CHARS = 550
# What a row of body images costs the fold's line budget: a picture caps at
# bodyimages._MAX_HEIGHT, several lines' worth of the preview's height.
_IMAGE_FOLD_LINES = 4
# The title may wrap this far before it ellipsizes — a PR title is a sentence,
# not a phrase, and one header line cut most of it off.
_TITLE_LINES = 3
# Byline avatars, GitHub's own inline size.
_AVATAR_PX = 24
# A file whose hunks run past this many lines starts folded, its hunk views
# unbuilt until the first unfold (DiffView.load's defer), the first time the
# Files view shows it: a handful of multi-thousand-line files built up front
# would wedge the main loop, and the PR's other files shouldn't sit
# thousands of lines of scroll away.
_LARGE_PATCH_LINES = 2_000
# The file list's share of the Files view until the user drags the divider —
# the editor gives its file tree the same kind of sliver (_TREE_INITIAL_WIDTH).
_FILE_LIST_WIDTH = 170
# What Adwaita leaves between the switcher's own two buttons, borrowed for the
# seam between Files and the action button beside it — applied where the two
# meet, on the switcher row's end widget (see `switcher_row` below).
_SWITCHER_GAP = 3
# The github.com page each view stands in for, as a path under the PR's URL —
# what a right-click on that view's tab opens in the browser. Conversation is
# the PR page itself; Files is its files-changed view.
_VIEW_GITHUB_PATHS = {"conversation": "", "files": "/changes"}
# The one width the page asks for, in every state it is ever in. A page whose
# minimum grew when its fetch landed would shove the panel divider out from
# under a panel already squeezed narrow — so nothing built below may ask for
# more than this: everything long wraps or ellipsizes, and the composer's
# button row wraps onto further lines (see _WrapRow) rather than setting a
# floor of its own. Comfortably above what the header alone needs, which is
# what the page shows while the first fetch is still in flight.
_MIN_PAGE_WIDTH = 320
# How many check rows the Checks list shows before the rest fold behind "Show
# more", and the gap between two of them. A repository is free to put fifty
# contexts on a pull request, and a section that grew a row per context would
# push the description off the top of the panel and the conversation off the
# bottom; past this the list folds like the description does (see _fold).
_CHECK_ROWS_SHOWN = 4
_CHECK_ROW_GAP = 2


def _verdict(state: str) -> tuple[str, str | None, str]:
    """A review's verdict as its card heading: icon, color class, wording.

    The colors are the PR marks' own (see app.py _SCHEME_CSS), so approved
    reads green here exactly as a passed check does on the chip. Translated
    at call time, so import order can't outrun locale setup.
    """
    verdicts = {
        "APPROVED": ("check-circle-fill-symbolic", "pr-checks-passed", _("Approved")),
        "CHANGES_REQUESTED": (
            "x-circle-fill-symbolic",
            "pr-checks-failed",
            _("Changes requested"),
        ),
        "DISMISSED": ("circle-fill-symbolic", None, _("Review dismissed")),
    }
    return verdicts.get(state, ("chat-bubble-symbolic", None, _("Commented")))


class PrViewPage(Adw.Bin):
    """One pull request as a panel page: header bar, then the conversation.

    Constructed from the summary record a chip already holds — enough for the
    tab title and header before anything is fetched — and filled in by the
    first `prdetail.fetch`. *host_factory* is the owning tab's ActionHost
    builder (`TerminalTab._pr_action_host`): how the page reaches the session
    the pull request belongs to — the composer's Claude button asks it whether
    a prompt can be typed there, and every landed action asks it to re-poll.
    """

    page_kind = "pr"
    # The width the dock doubles when the terminal's gutter can pay for it:
    # the page opens at up to 2x this without the terminal giving up a pixel,
    # decided before the first fetch lands so the column never resizes under
    # its own data (see PanelDock._column_floor).
    column_floor = _MIN_PAGE_WIDTH
    # Pull requests share a tab row: with one docked the next opens beside it,
    # spare width or not (see PanelDock.open_page).
    joins_own_kind = True

    __gsignals__ = {
        # The tab's title/icon inputs changed (a fetch landed a new state);
        # the strip re-reads page_title/page_icon.
        "title-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(
        self, pr: PullRequest, host_factory, pr_store=None, home_repository: str | None = None
    ) -> None:
        super().__init__()
        # The session's own `owner/repo`: a PR in it needs only its number on
        # the tab, one from anywhere else keeps the whole slug.
        self._home_repository = home_repository
        # The text-scale hook: _apply_font_scale's display-wide rules key off
        # this class, which is how a setting reaches every label in the page
        # without touching each one (see the function's comment).
        self.add_css_class("pr-view-page")
        # The filled page's width, asked for while the first fetch is still
        # in flight (see _MIN_PAGE_WIDTH).
        self.set_size_request(_MIN_PAGE_WIDTH, -1)
        self._pr = pr
        self._host_factory = host_factory
        self._last_host = prmenu.NO_HOST  # the last that had a tab (`_host`)
        self._detail: prdetail.PullRequestDetail | None = None
        # The last reply drawn, as `remoteprs` keeps it: a kept one that is
        # not this is another page's newer read (see `_on_map`).
        self._drawn: prdetail.PullRequestDetail | None = None
        self._fetching = False
        # A forced read that arrived while one was already in flight, waiting
        # to be re-issued: the fetch in flight was dispatched before whatever
        # asked, so it cannot be the answer (see `_fetch`).
        self._refetch = False
        self._fetch_gen = 0
        self._fetched_at = 0  # monotonic µs of the last fetch *attempt*
        # The app-wide PR hub (see prstore), when the page was given one: a
        # status fetch anyone makes for this URL re-reads the page, so the
        # checks list here follows the footer's probes (see prstatus.probe)
        # instead of waiting for the next map or the refresh button.
        self._pr_store = pr_store
        self._hub_status_id = (
            weakly.connect(pr_store, "status-changed", self._on_hub_status_changed)
            if pr_store is not None
            else None
        )
        # The Conversation view's thread cards in timeline order — what the
        # unresolved deep link scans — and the reply drafts, keyed by thread
        # id so they survive the patch that swaps a changed thread's card.
        self._thread_cards: list[tuple[prdetail.PrThread, _ThreadCard]] = []
        # Every live thread card, both views' copies of each — the ones a
        # landed fetch releases (the timeline list above is the Conversation
        # view's alone, and the deep link's business).
        self._cards: list[_ThreadCard] = []
        # What the header's mark and label pills were last built from: both
        # are widgets swapped whole, and a sync that says the same thing
        # leaves them be (see _sync_header).
        self._marked: PullRequest | None = None
        self._pills: tuple[str, ...] | None = None
        # The description's "Show more", while it has one: what a card built
        # for an edited description opens itself to match (_description_card).
        self._description_fold: _Fold | None = None
        self._thread_drafts: dict[str, str] = {}
        # Thread ids with a mutation in flight. On the page rather than the
        # card for the same reason the drafts are: a thread renders as twin
        # cards (one per view) and a fetch can rebuild them mid-flight, and
        # "one press, one mutation" has to hold across all of those copies.
        self._thread_busy: set[str] = set()
        self._pending_reveal = False  # reveal_unresolved asked before data came
        # The pr_inline_images setting, at its shipped default until the
        # first apply_settings lands (which is before anything is fetched).
        self._inline_images = True

        # -- header ---------------------------------------------------------
        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        header.add_css_class("pr-view-header")

        # Everything in the row anchors to its top: the title may run to
        # _TITLE_LINES, and the mark and buttons should ride its first line
        # rather than float at the vertical middle of three.
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._mark_slot = Adw.Bin(child=prmenu.status_icon(pr))
        self._mark_slot.set_valign(Gtk.Align.START)
        # Optically centers the mark on the title's first line of text.
        self._mark_slot.set_margin_top(4)
        top.append(self._mark_slot)
        self._title = Gtk.Label(xalign=0.0, yalign=0.0, hexpand=True, selectable=True)
        self._title.add_css_class("pr-view-title")
        # Wrapping up to _TITLE_LINES before the ellipsis: a one-line header
        # cut most real titles off, and the tooltip still holds the whole.
        self._title.set_wrap(True)
        self._title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._title.set_lines(_TITLE_LINES)
        self._title.set_ellipsize(Pango.EllipsizeMode.END)
        top.append(self._title)

        # The Refresh button and the spinner that stands in for it while a
        # fetch is in flight, as two pages of one Stack: the spinner says the
        # reload is running where the button that asked for it was, rather
        # than beside a greyed-out copy of it, and the stack measures as the
        # button either way so the header's buttons never shift.
        self._refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic")
        self._refresh_btn.add_css_class("flat")
        self._refresh_btn.set_tooltip_text(_("Reload this pull request"))
        weakly.connect(self._refresh_btn, "clicked", self.refresh, drop=True)
        self._spinner = Gtk.Spinner()
        self._spinner.set_halign(Gtk.Align.CENTER)
        self._spinner.set_valign(Gtk.Align.CENTER)
        self._refresh_slot = Gtk.Stack()
        self._refresh_slot.set_valign(Gtk.Align.START)
        self._refresh_slot.add_named(self._refresh_btn, "button")
        self._refresh_slot.add_named(self._spinner, "busy")
        top.append(self._refresh_slot)
        github_btn = Gtk.Button(icon_name="github-symbolic")
        github_btn.add_css_class("flat")
        github_btn.set_valign(Gtk.Align.START)
        github_btn.set_tooltip_text(open_tooltip(pr.url) + "\n" + copy_hint())
        weakly.connect_fn(github_btn, "clicked", self, lambda page, button: open_uri(button, page.pr_url))
        # And the link itself on a right-click, confirmed on the button's own
        # face — the page has the URL and nowhere else offers it.
        enable_copy_on_secondary_click(github_btn, weakly.fn(self, lambda page: page.pr_url, dead=""))
        top.append(github_btn)
        header.append(top)

        # owner/repo#number on a line of its own under the title, so the
        # title gets the whole first row. Shown from the start, unlike the
        # row below it: the slug is known before any fetch.
        self._number = Gtk.Label(label=pr.slug, xalign=0.0)
        self._number.add_css_class("dim-label")
        self._number.add_css_class("caption")
        self._number.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        header.append(self._number)

        sub = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._branches = Gtk.Label(xalign=0.0)
        self._branches.add_css_class("dim-label")
        self._branches.add_css_class("caption")
        self._branches.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        sub.append(self._branches)
        self._additions = Gtk.Label()
        self._additions.add_css_class("caption")
        self._additions.add_css_class("pr-checks-passed")
        sub.append(self._additions)
        self._deletions = Gtk.Label()
        self._deletions.add_css_class("caption")
        self._deletions.add_css_class("pr-checks-failed")
        sub.append(self._deletions)
        self._files = Gtk.Label()
        self._files.add_css_class("caption")
        self._files.add_css_class("dim-label")
        sub.append(self._files)
        self._labels = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        sub.append(self._labels)
        self._sub = sub
        sub.set_visible(False)  # nothing to say until a fetch lands
        header.append(sub)

        # -- failure banner --------------------------------------------------
        banner_icon = Gtk.Image.new_from_icon_name("alert-symbolic")
        banner_icon.add_css_class("pr-checks-pending")
        self._banner_label = Gtk.Label(xalign=0.0, hexpand=True, wrap=True)
        self._banner_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        banner_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        banner_box.add_css_class("pr-view-banner")
        banner_box.append(banner_icon)
        banner_box.append(self._banner_label)
        self._banner = Gtk.Revealer(child=banner_box)
        self._banner.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)

        # -- conversation -----------------------------------------------------
        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._content.set_margin_top(10)
        self._content.set_margin_bottom(10)
        self._content.set_margin_start(10)
        self._content.set_margin_end(10)
        self._scroller = Gtk.ScrolledWindow(child=self._content, vexpand=True)
        self._scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scroller.set_focusable(True)
        # The column's children, keyed, so a landed fetch patches the ones
        # that changed and leaves the rest alone (see _Slots).
        self._content_slots = _BoxSlots(self._content)
        # The Checks list, one widget for the page's life: it takes each new
        # rollup row by row rather than being built again (see _ChecksSection).
        self._checks = _ChecksSection()
        # The write half, built once and kept across fetches: a landed
        # background refresh must not eat a half-typed comment (see _Composer).
        host = weakly.callback(self._host, dead=prmenu.NO_HOST)
        self._composer = _Composer(host, weakly.callback(self._acted))

        # -- files ------------------------------------------------------------
        # The diff buffers follow the editor's style-scheme setting (or the
        # app's light/dark when it says "follow"), fanned in via apply_settings
        # and the style manager — the same pair editor.py listens to.
        self._scheme_setting = ""
        style_manager = Adw.StyleManager.get_default()
        self._dark = style_manager.get_dark()
        self._dark_id = weakly.connect(style_manager, "notify::dark", self._on_dark_changed)
        # The tab's mark is a texture baked at the page's scale factor (see
        # page_icon), so a move to a differently-scaled monitor re-bakes it.
        weakly.connect_fn(
            self, "notify::scale-factor", self, lambda page, *_a: page.emit("title-changed")
        )

        self._file_list = Gtk.ListBox()
        self._file_list.add_css_class("navigation-sidebar")
        weakly.connect(self._file_list, "row-activated", self._on_file_row)
        self._list_slots = _ListSlots(self._file_list)
        self._list_paths: list[str] = []
        list_scroller = Gtk.ScrolledWindow(child=self._file_list, vexpand=True)
        list_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        # The diff itself is the git page's native view in its review shape
        # (diffview.DiffView(review=True)): split or stacked per Preferences
        # → Git, a line selection and notes on it, no staging. Each file's
        # review threads hang in the box the view keeps under its diff
        # (`file_footer`), patched by thread id per file (`_footer_slots`).
        self._diffview = diffview.DiffView(review=True)
        weakly.connect(self._diffview, "editing-changed", self._on_note_editing_changed)
        self._diffview.apply_keybindings(keybindings.current())
        self._footer_slots: dict[str, tuple[Gtk.Box, _BoxSlots]] = {}
        self._pr_files: dict[str, prdetail.PrFile] = {}
        # Paths the view has shown: a long file is folded the first time it
        # appears and left as the reader set it after that.
        self._seen_paths: set[str] = set()
        self._files_message = Adw.Bin(vexpand=True)
        self._files_stack = Gtk.Stack(vexpand=True, hexpand=True)
        self._files_stack.add_named(self._diffview, "diff")
        self._files_stack.add_named(self._files_message, "message")
        self._install_diff_actions()
        files_paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, vexpand=True)
        files_paned.set_start_child(list_scroller)
        files_paned.set_resize_start_child(False)
        files_paned.set_end_child(self._files_stack)
        files_paned.set_position(_FILE_LIST_WIDTH)

        # -- what the PR's state offers ---------------------------------------
        # On the switcher's row rather than inside an actions menu: marking a
        # draft ready and merging are what a PR page is *for*, and both were
        # two clicks and a submenu away. This is the page's only copy of them
        # now — the chip's menu still holds the full practions list.
        self._actions = _ActionBar(
            host,
            weakly.callback(self._acted),
            weakly.callback(self._stack_acted),
            weakly.callback(self._set_stack_busy),
        )
        self._actions.set_valign(Gtk.Align.CENTER)
        # The gap the switcher keeps between Conversation and Files, kept on
        # this side of Files too: on a narrow page the centered switcher slides
        # right up to this button, and without it the two read as one control.
        self._actions.set_margin_start(_SWITCHER_GAP)

        # -- the two views under one switcher ---------------------------------
        self._stack = Adw.ViewStack(vexpand=True)
        self._stack.add_titled_with_icon(
            self._scroller, "conversation", _("Conversation"), "chat-bubble-symbolic"
        )
        self._stack.add_titled_with_icon(files_paned, "files", _("Files"), "ft-file-symbolic")
        switcher = Adw.ViewSwitcher(stack=self._stack)
        switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        self._link_switcher_tabs(switcher)
        # A CenterBox rather than a row with the button packed on the end: it
        # keeps the switcher centered on the *page* whatever button is beside
        # it, which is where it sat when it had the row to itself, and it
        # shifts out of the way only where the two would otherwise meet.
        switcher_row = Gtk.CenterBox()
        switcher_row.add_css_class("pr-view-switcher")
        switcher_row.set_center_widget(switcher)
        switcher_row.set_end_widget(self._actions)

        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        column.append(self._banner)  # above the stack: it speaks for both views
        column.append(self._stack)

        # -- the stack the PR is in -------------------------------------------
        # Down the left edge, beside both views and under the header: shown
        # only once a fetch says the PR is in a stack (see _sync_stack).
        self._rail = prstackrail.StackRail(
            weakly.callback(self._open_stack_entry), weakly.callback(self._stack_popover)
        )
        self._rail.set_visible(False)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        row.append(self._rail)
        row.append(column)

        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.add_top_bar(switcher_row)
        view.set_content(row)
        self.set_child(view)

        self._show_loading()
        self._files_loading()
        self._sync_header()
        # First shown (and every re-show): read the PR. "map" covers the
        # strip appearing, this tab being selected, and the session tab
        # coming back to the front — exactly the moments a stale page would
        # otherwise be looked at.
        weakly.connect(self, "map", self._on_map)

    def _link_switcher_tabs(self, switcher: Adw.ViewSwitcher) -> None:
        """Each tab opens its github.com twin on a right-click (see
        _VIEW_GITHUB_PATHS). The switcher's children are one toggle per
        stack page, in page order — walked and zipped here rather than
        addressed by name, since libadwaita keeps the toggles internal. A
        toggle answers the primary button and only that, so this never
        doubles up with the click that switches views."""
        pages = self._stack.get_pages()
        toggle = switcher.get_first_child()
        for index in range(pages.get_n_items()):
            if toggle is None:
                # The walk-and-zip assumption broke — a libadwaita keeping
                # widgets other than the toggles in the switcher. Say so
                # rather than silently shipping tabs without their links.
                log.warning("view switcher has fewer toggles than pages; tab links incomplete")
                break
            path = _VIEW_GITHUB_PATHS.get(pages.get_item(index).get_name())
            if path is not None:
                gesture = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
                weakly.connect(gesture, "pressed", self._on_tab_secondary, path)
                toggle.add_controller(gesture)
                # A right-click nobody is told about is a right-click nobody
                # finds — the same hint the page's other link buttons carry.
                toggle.set_tooltip_text(_("Right-click to open on GitHub"))
            toggle = toggle.get_next_sibling()

    def _on_tab_secondary(
        self, gesture: Gtk.GestureClick, _n_press: int, _x: float, _y: float, path: str
    ) -> None:
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        open_uri(gesture.get_widget(), self.pr_url + path)

    # -- identity ------------------------------------------------------------

    @property
    def pr_url(self) -> str:
        """The URL this page is keyed by — the tab-level dedupe identity."""
        return self._pr.url

    @property
    def base_ref(self) -> str | None:
        """The PR's base branch (`baseRefName`) as last fetched — the git
        page's first choice of parent branch (see TerminalTab._git_parent_branch);
        None until the first fetch lands."""
        return self._detail.base_ref if self._detail is not None else None

    @property
    def pull_request(self) -> PullRequest:
        """The summary as last fetched (or as constructed, before that)."""
        return self._pr

    # -- PanelPage protocol (see panelstrip) ----------------------------------

    def page_title(self) -> str:
        return self._pr.tab_label(self._home_repository)

    def page_icon(self) -> Gio.Icon:
        # The tab wears the same mark the chips and the header do — state
        # color plus status badge — rasterized, since a tab takes a GIcon.
        return prmenu.mark_icon(self._pr, self._dark, self.get_scale_factor())

    def grab_page_focus(self) -> None:
        if self._stack.get_visible_child_name() == "files":
            self._diffview.grab_focus()
        else:
            self._scroller.grab_focus()

    def page_busy(self) -> bool:
        return False  # nothing running: a PR page is cheap to refetch

    def unsent(self) -> bool:
        """Whether the page holds words nobody has posted: a comment, or a
        reply in one of the threads. They live in the page alone, so a
        window that switches tabs keeps this one (`TerminalTab.unsent_text`)."""
        return quitrules.has_text([self._composer.peek_text(), *self._thread_drafts.values()])

    def apply_settings(self, settings: dict) -> None:
        """The editor's style scheme and font (the diff wears them), the git
        page's diff options (layout, line numbers, wrap, word emphasis,
        whitespace), the `git.*` chords, the page's own text scale, and
        whether bodies render the images they embed. Everything else
        renders in the app font and theme."""
        scheme = settings.get("editor_style_scheme") or ""
        if scheme != self._scheme_setting:
            self._scheme_setting = scheme
            self._apply_scheme()
        options = gitloads.Options.from_settings(settings)
        diffview.apply_font(settings.get("editor_font") or "")
        self._diffview.set_options(
            options.layout, options.line_numbers, options.wrap, options.word_diff, options.hide_whitespace
        )
        self._diffview.apply_keybindings(settings.get(keybindings.SETTING))
        _apply_font_scale(self.get_display(), settings.get("pr_font_scale"))
        inline_images = bool(settings.get("pr_inline_images", True))
        if inline_images != self._inline_images:
            self._inline_images = inline_images
            # Bodies are built with the setting baked in, so the switch only
            # means anything once the cards are rebuilt around it — all of
            # them, this once: the reply hasn't changed, the rendering has.
            if self._detail is not None:
                self._sync_conversation(reset=True)
                self._sync_files(reset=True)

    def page_state(self) -> dict:
        """This page's slot in a serialized dock layout (see panellayout):
        the URL is the whole state — a restored page refetches the rest."""
        return {"kind": "pr", "url": self.pr_url}

    def page_closed(self) -> None:
        """Closed for good (a move between strips is no close)."""
        self.page_retired()

    def page_retired(self) -> None:
        """Closed, or its tab is gone: the style manager and the hub outlive any
        page, and hear no more for this one. What the page still has in flight
        on GitHub finishes (`_until_landed`)."""
        if self._dark_id is not None:
            Adw.StyleManager.get_default().disconnect(self._dark_id)
            self._dark_id = None
        if self._hub_status_id is not None:
            self._pr_store.disconnect(self._hub_status_id)
            self._hub_status_id = None

    # -- fetching -------------------------------------------------------------

    def refresh(self) -> None:
        """Re-read the PR now — the Refresh button, and the dedupe path's
        "you asked for this page again"."""
        self._fetch(force=True)

    def refresh_if_stale(self) -> None:
        """Re-read the PR unless one just landed — the news that the world may
        have moved, rather than a demand for a fresh read.

        What the session's finish edge asks for (see
        TerminalTab.note_run_finished): nobody clicked anything, so the page
        keeps the same arrival throttle a re-map gets, and a run that ends
        seconds after the page was read is left with the answer it has.
        """
        self._fetch()

    def sync_summary(self) -> None:
        """Redraw the header from the status cache — the PR hub's news.

        The tab calls this whenever a fetch made anywhere changes what is
        known about this URL (see TerminalTab._on_hub_status_changed), the
        page's own fetch included: absorbing its reply is one of those
        fetches. `known` is a dictionary lookup, so this is main-loop safe
        and re-entry proof — it reads the cache and never asks for it to be
        filled, which is what keeps the page's fetch → absorb → hub → here
        chain from circling back into another fetch. The conversation and
        diff aren't touched: they live outside the summary cache, and re-
        reading them costs real gh calls the Refresh button (or the next
        map) is entitled to spend where a passing status change is not.
        """
        self._pr = known(self._pr)
        self._sync_header()
        self.emit("title-changed")  # the dock tab's icon tracks the state

    def reveal_unresolved(self) -> None:
        """Front the Conversation view at its first unresolved thread.

        The unresolved badge's deep link (prmenu's "View unresolved comments"
        row). Before the first fetch lands there is nothing to land on yet,
        so the ask waits for it (see `_landed`); when no thread is unresolved
        — the unanswered word was an issue comment — it lands at the
        conversation's end, where the newest word is.
        """
        if self._detail is None:
            self._pending_reveal = True
            return
        self._stack.set_visible_child_name("conversation")
        target = next(
            (card for thread, card in self._thread_cards if not thread.is_resolved),
            None,
        )
        self._scroll_to(self._scroller, target)

    def _on_map(self, *_args) -> None:
        """The page came into view: show the newest detail any page of this
        PR has read, and read it again unless that one is still current.

        The kept copy goes up even when it is out of date (stale beats
        blank): the read that follows patches in what changed."""
        if not self._fetching:
            detail = remoteprs.cached_detail(self.pr_url)
            current = detail is not None and remoteprs.detail_is_current(self.pr_url)
            if detail is not None and detail is not self._drawn:
                # Under this page's own URL: the reader of the kept one may
                # have written the repository in another case.
                summary = known(replace(detail.summary, url=self.pr_url))
                self._show_detail(detail, summary, reveal=current)
            if current:
                return
        self._fetch()

    def _fetch(self, force: bool = False) -> None:
        """Load the PR off the main loop. Unforced calls (map events) are
        throttled once something is loaded, so flipping between tabs doesn't
        hammer gh; a failure doesn't dodge the throttle either — the stamp is
        the attempt's, or a dead gh would be retried on every map."""
        if self._fetching:
            # A forced read is somebody asking what the PR looks like *after*
            # something they just did. The read in flight was dispatched
            # before it and can't answer that, so the ask is remembered and
            # re-issued when that one lands (see `_landed`) rather than
            # dropped — which would leave the page showing the state the
            # action changed, and let a held button go on that answer.
            self._refetch = self._refetch or force
            return
        now = GLib.get_monotonic_time()
        if not force and self._fetched_at and now - self._fetched_at < _FOCUS_REFRESH_MIN_US:
            return
        self._fetched_at = now
        self._fetching = True
        self._spinner.start()
        self._refresh_slot.set_visible_child_name("busy")
        self._fetch_gen += 1
        # A page closed meanwhile is not kept for the answer, which goes to the
        # details `remoteprs` keeps either way: the PR's next page draws it.
        landed = weakly.callback(self._landed, self._fetch_gen)
        url = self.pr_url

        def work() -> None:
            detail = None
            try:
                detail = remoteprs.fetch_detail(url)
            except Exception:  # a page must never take the app down
                log.debug("prview: fetch of %s failed", url, exc_info=True)
            GLib.idle_add(landed, detail)

        threading.Thread(target=work, name="pr-view-fetch", daemon=True).start()

    def _landed(self, detail: prdetail.PullRequestDetail | None, gen: int) -> bool:
        if gen != self._fetch_gen:
            return GLib.SOURCE_REMOVE  # a newer fetch owns the page now
        self._fetching = False
        if self._refetch:
            # This answer is to a question asked before the action that has
            # since landed: it isn't dropped so much as unbelievable. Nothing
            # here renders it and nothing lets go of its spinner — the read
            # that was actually asked for goes out now, still spinning, and
            # that one settles the page.
            self._refetch = False
            self._fetch(force=True)
            return GLib.SOURCE_REMOVE
        self._spinner.stop()
        self._refresh_slot.set_visible_child_name("button")
        # Whatever this read says, the buttons that asked for it let go of
        # their spinners here: an action holds its own until the page it
        # changed has been re-read, and a failed read is still an answer.
        self._actions.settled()
        self._composer.settled()
        for card in self._cards:
            card.settled()
        if detail is None:
            self._banner_label.set_text(
                _("Couldn't load this pull request — is the GitHub CLI signed in?")
            )
            self._banner.set_reveal_child(True)
            if self._detail is None:
                self._show_empty()
                self._files_placeholder(_("Nothing loaded yet."))
            elif self._pending_reveal:
                # A kept detail is up and nothing newer is coming: the deep
                # link lands on what there is.
                self._pending_reveal = False
                self.reveal_unresolved()
            return GLib.SOURCE_REMOVE
        self._show_detail(detail, detail.summary)
        return GLib.SOURCE_REMOVE

    def _show_detail(
        self, detail: prdetail.PullRequestDetail, summary: PullRequest, reveal: bool = True
    ) -> None:
        """Draw *detail*, the header off *summary*. *reveal* False leaves a
        waiting `reveal_unresolved` to the read that is about to follow."""
        self._banner.set_reveal_child(False)
        self._detail = self._drawn = detail
        self._pr = summary
        self._sync_header()
        self._sync_conversation()
        self._sync_files()
        self._sync_stack()
        self.emit("title-changed")
        if self._pending_reveal and reveal:
            # The deep link arrived before the page had anything to land on.
            self._pending_reveal = False
            self.reveal_unresolved()

    # -- header ---------------------------------------------------------------

    def _sync_header(self) -> None:
        pr = self._pr
        # Before the first fetch this is the summary the chip already held —
        # enough of a state for the buttons, so a draft opened from the footer
        # offers "Mark ready for review" while the fetch is still in flight.
        self._actions.sync(pr, *self._header_stack())
        if pr != self._marked:
            # A widget swapped whole, so only for news: the labels below are
            # set in place and a same-text set is nothing, but a new mark is
            # a new mark whatever it shows.
            self._mark_slot.set_child(prmenu.status_icon(pr))
            self._marked = pr
        self._number.set_label(pr.slug)
        title = pr.title or pr.repository or _("Pull request")
        self._title.set_label(title)
        self._title.set_tooltip_text(title)
        detail = self._detail
        if detail is None:
            return
        self._sub.set_visible(True)
        # base ← head, the way GitHub draws the merge direction.
        self._branches.set_label(f"{detail.base_ref} ← {detail.head_ref}")
        self._branches.set_tooltip_text(
            _("Merges {head} into {base}").format(head=detail.head_ref, base=detail.base_ref)
        )
        self._additions.set_label(f"+{detail.additions}")
        self._deletions.set_label(f"−{detail.deletions}")
        self._files.set_label(
            ngettext("{n} file", "{n} files", detail.changed_files).format(
                n=detail.changed_files
            )
        )
        if detail.labels == self._pills:
            return
        self._pills = detail.labels
        child = self._labels.get_first_child()
        while child is not None:
            self._labels.remove(child)
            child = self._labels.get_first_child()
        for name in detail.labels:
            pill = Gtk.Label(label=name)
            pill.add_css_class("pr-label-pill")
            pill.add_css_class("caption")
            self._labels.append(pill)

    # -- content --------------------------------------------------------------

    def _show_loading(self) -> None:
        spinner = Gtk.Spinner(spinning=True)
        spinner.set_size_request(24, 24)
        spinner.set_halign(Gtk.Align.CENTER)
        spinner.set_margin_top(24)
        self._content_slots.clear()
        self._content_slots.plan([("loading", None, lambda: spinner)]).commit()

    def _show_empty(self) -> None:
        label = Gtk.Label(label=_("Nothing loaded yet."))
        label.add_css_class("dim-label")
        label.set_margin_top(24)
        self._content_slots.clear()
        self._content_slots.plan([("empty", None, lambda: label)]).commit()

    def _park_focus(self, *going: Gtk.Widget) -> Gtk.Widget | str | None:
        """Get the keyboard out of *going* — widgets a patch is about to
        remove — before it does, and say what should have it back once the
        patch has landed (`_restore_focus`).

        Unparenting the focused widget doesn't drop the focus: GTK re-places
        it after the next paint, walking up from the removed widget's parent
        — or, for a widget still unparented then, from the top of the window
        down the focus-child chain to the first thing in the column that
        will take it. Here that is the description's first label, and a
        selectable label handed the focus by anything but a click selects
        every character it holds (`gtk-label-select-on-focus`). So a click
        on "Show more", in the description, or on a thread's Reply, followed
        by any background re-read, painted the whole description selected.
        Parking the focus on the view's scroller first (the page's own home
        for it, see `grab_page_focus`) means nothing focused is ever
        unparented, so GTK has nothing to re-place.

        Only what is going is a reason to move: a patch that swaps one card
        leaves the keyboard alone everywhere else on the page, the composer
        and every unchanged card included. Two things among the going get
        the keyboard back: the composer, which only ever goes on a reset and
        comes straight back as itself (returned as the focused widget), and
        a thread's reply editor, whose replacement is built with its draft
        (returned as the thread's id). Anything else was a button or a label
        that no longer exists, and the scroller is where it ends up.
        """
        root = self.get_root()
        focus = root.get_focus() if root is not None else None
        if focus is None or not any(focus is w or focus.is_ancestor(w) for w in going):
            return None
        kept: Gtk.Widget | str | None = None
        if focus.is_ancestor(self._composer):
            kept = focus
        else:
            card = focus.get_parent()
            while card is not None and not isinstance(card, _ThreadCard):
                card = card.get_parent()
            if card is not None and card.holds_reply(focus):
                kept = card.thread_id
        self.grab_page_focus()
        return kept

    @staticmethod
    def _restore_focus(kept: Gtk.Widget | str | None, cards: list[_ThreadCard]) -> None:
        """Hand the keyboard back after a patch: to the widget `_park_focus`
        named, or to the reply editor of whichever of *cards* now stands for
        the thread it named. A card whose editor didn't come back open (no
        draft was typed) leaves the focus where it was parked."""
        if isinstance(kept, str):
            for card in cards:
                if card.thread_id == kept:
                    card.focus_reply()
                    return
        elif kept is not None:
            kept.grab_focus()

    def _sync_conversation(self, reset: bool = False) -> None:
        """Bring the Conversation column up to `_detail`, touching only what
        changed (see `_Slots`). *reset* throws every card away first — for
        a setting that changes how an unchanged reply renders."""
        detail = self._detail
        kept: Gtk.Widget | str | None = None
        if reset:
            # Everything goes, so the keyboard leaves first — the same step
            # a patch takes for the few things it drops.
            kept = self._park_focus(*self._content_slots.widgets)
            self._content_slots.clear()
        # Drafts for threads that no longer exist have nowhere to go back to.
        alive = {thread.id for thread in detail.threads}
        for gone in [key for key in self._thread_drafts if key not in alive]:
            del self._thread_drafts[gone]
        plans: list[_Plan] = []
        items: list[tuple[object, object, Callable[[], Gtk.Widget]]] = [
            (
                "description",
                (detail.author, detail.created_at, detail.body),
                lambda: self._description_card(detail),
            )
        ]
        if detail.checks:
            items.append(("checks", None, lambda: self._checks))
            plans.extend(self._checks.plan(detail.checks, self._repair_action(), self._repair_button))
        threads: list[tuple[prdetail.PrThread, int]] = []
        if detail.timeline:
            items.append(("heading", None, lambda: _heading(_("Conversation"))))
            for entry in detail.timeline:
                if isinstance(entry, prdetail.PrThread):
                    threads.append((entry, len(items)))
                    items.append((("thread", entry.id), entry, lambda e=entry: self._thread_card(e)))
                elif isinstance(entry, prdetail.PrReview):
                    key = ("review", entry.author, entry.created_at)
                    items.append((key, entry, lambda e=entry: self._review_card(e)))
                else:
                    key = ("comment", entry.url or (entry.author, entry.created_at))
                    items.append((key, entry, lambda e=entry: self._comment_card(e)))
        else:
            items.append(("empty", None, lambda: _dim(_("No comments yet."))))
        items.append(("composer", None, lambda: self._composer))
        plan = self._content_slots.plan(items)
        plans.append(plan)
        kept = self._park_focus(*(w for p in plans for w in p.dropped)) or kept
        self._pin(self._scroller, plan.kept)
        for each in plans:
            each.commit()
        self._thread_cards = [(thread, plan.widgets[index]) for thread, index in threads]
        self._composer.sync(self._pr, detail.viewer_is_author)
        self._restore_focus(kept, [card for _thread, card in self._thread_cards])

    def _host(self) -> prmenu.ActionHost:
        """The session beside this page. With its tab put away it is the last
        one asked for, which is the one the write in flight was started on:
        what is left to do for that session once the write lands (its list read
        again, its archive) needs no tab."""
        host = self._host_factory()
        if host is not prmenu.NO_HOST:
            self._last_host = host
        return self._last_host

    def _acted(self) -> None:
        """Something the page did just landed on GitHub — a comment, a review,
        or one of the header buttons' actions: re-read everything that shows
        this PR, the page itself (whose fetch re-absorbs into the summary
        cache) and the summary the tab's own poll holds."""
        remoteprs.invalidate(self.pr_url)
        self._host().refresh()
        self.refresh()

    def _description_card(self, detail: prdetail.PullRequestDetail) -> Gtk.Widget:
        """The description as a card — folded, and open if the one this
        replaces was: an edit to the description is news, the reader
        having unfolded it isn't."""
        previous = self._description_fold
        self._description_fold = None
        card = _card(detail.author, detail.created_at)
        if detail.body:
            body = _folded_body(
                detail.body, self._inline_images, self._pr.url, self._body_scheme(), self._refs()
            )
            if isinstance(body, _Fold):
                self._description_fold = body
                if previous is not None:
                    body.set_expanded(previous.expanded)
            card.append(body)
        else:
            none = Gtk.Label(label=_("No description provided."), xalign=0.0)
            none.add_css_class("dim-label")
            card.append(none)
        return card

    def _repair_action(self) -> practions.Action | None:
        """The offer to make the agent clear whatever is blocking the merge —
        or None where nothing is. Under the Checks list rather than beside
        the row it is about: a PR can fail several checks and conflict as
        well, and one button asking for all of it in the right order
        (practions.repair_action) is the offer, not one per red row."""
        return practions.repair_action(self._pr, self._host().prompt_block())

    def _repair_button(self, action: practions.Action) -> Gtk.Widget:
        """*action* (see `_repair_action`) as the Checks list's button.

        It says the action's `short` wording, with the prompt it would send
        in full on its tooltip, and wears Claude's mark like the composer's
        own agent button — this is the session's work, not gh's.

        Greyed with the reason when the session can't be typed into just now,
        the blocked action rows' treatment: the tooltip goes on a sensitive
        wrapper, since GTK skips insensitive widgets when it picks what the
        pointer is over.
        """
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        content.append(Gtk.Image.new_from_icon_name("agent-claude-symbolic"))
        content.append(Gtk.Label(label=action.short or action.label))
        button = Gtk.Button(child=content)
        button.add_css_class("flat")
        button.set_sensitive(not action.blocked)
        weakly.connect(button, "clicked", self._on_repair, action.prompt)
        wrap = Gtk.Box()
        wrap.append(button)
        wrap.set_halign(Gtk.Align.START)
        wrap.set_margin_top(4)
        wrap.set_tooltip_text(
            "\n".join(part for part in (action.tooltip, action.blocked) if part)
        )
        return wrap

    def _on_repair(self, _button: Gtk.Button, prompt: str) -> None:
        host = self._host()
        if host.prompt_block():  # sampled again: the section was built a fetch ago
            return
        host.send_prompt(prompt)

    @staticmethod
    def _check_row(check: prdetail.PrCheck) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.append(prmenu.check_image(check.state))
        name = Gtk.Label(label=check.name, xalign=0.0, hexpand=True)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        row.append(name)
        if not check.url:
            row.add_css_class("pr-check-row")
            return row
        # The row is the link: logs and details stay on GitHub in v1.
        button = Gtk.Button(child=row)
        button.add_css_class("flat")
        button.add_css_class("pr-check-row")
        button.set_tooltip_text(open_tooltip(check.url))
        button.connect("clicked", lambda b, url=check.url: open_uri(b, url))
        return button

    def _comment_card(self, comment: prdetail.PrComment) -> Gtk.Widget:
        card = _card(comment.author, comment.created_at, url=comment.url)
        card.append(
            _body_label(
                comment.body,
                self._inline_images,
                comment.url or self._pr.url,
                self._body_scheme(),
                self._refs(),
            )
        )
        return card

    def _review_card(self, review: prdetail.PrReview) -> Gtk.Widget:
        icon_name, css_class, verdict_text = _verdict(review.state)
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(prmenu.MERGED_ICON_PX)
        verdict = Gtk.Label(label=verdict_text, xalign=0.0)
        verdict.add_css_class("caption")
        if css_class is not None:
            icon.add_css_class(css_class)
            verdict.add_css_class(css_class)
        else:
            icon.add_css_class("dim-label")
            verdict.add_css_class("dim-label")
        card = _card(review.author, review.created_at, trailing=[icon, verdict])
        if review.body:
            card.append(
                _body_label(
                    review.body, self._inline_images, self._pr.url, self._body_scheme(), self._refs()
                )
            )
        return card

    def _thread_card(self, thread: prdetail.PrThread) -> _ThreadCard:
        """One review thread as a card, wired to this page's PR, drafts and
        post-refresh. Built per view — a widget has one parent, and a thread
        shows in both — so the shared draft dict is what keeps the copies
        agreeing on a half-typed reply, and the shared busy set what keeps
        them from mutating the same thread twice."""
        return _ThreadCard(
            thread,
            self._pr,
            self._thread_drafts,
            self._thread_busy,
            weakly.callback(self._acted),
            self._inline_images,
            self._body_scheme(),
            self._refs(),
        )

    def _body_scheme(self) -> GtkSource.StyleScheme | None:
        """The style scheme a body's code blocks wear: the editor's, as the
        diff buffers wear it (`_apply_scheme` follows a change)."""
        return style_scheme(self._scheme_setting, self._dark)

    def _refs(self) -> mdblocks.RepoContext | None:
        """Where a body's ``#123`` / ``@user`` / commit references point:
        this PR's own repository on its own host, and its head commit for
        relative links — the page's knowledge, never the body's. None (no
        reference links) until the summary names the repository."""
        detail = self._detail
        return mdblocks.repo_context(
            self._pr.repository,
            urlsplit(self._pr.url).hostname or "",
            detail.head_oid if detail is not None else "",
        )

    # -- the files view --------------------------------------------------------

    def _files_message_show(self, widget: Gtk.Widget) -> None:
        """Stand *widget* (a placeholder, the first load's spinner) in for
        the diff, the list emptied beside it."""
        self._list_slots.clear()
        self._list_paths = []
        self._files_message.set_child(widget)
        self._files_stack.set_visible_child_name("message")

    def _files_placeholder(self, text: str) -> None:
        self._files_message_show(_placeholder(text))

    def _files_loading(self) -> None:
        """The Conversation column's first-load spinner, Files flavored —
        so a slow first fetch doesn't leave this tab looking idle."""
        spinner = Gtk.Spinner(spinning=True)
        spinner.set_size_request(24, 24)
        spinner.set_halign(Gtk.Align.CENTER)
        spinner.set_valign(Gtk.Align.START)
        spinner.set_margin_top(24)
        self._files_message_show(spinner)

    def _diff_load(self) -> tuple:
        """The Loaded the view is handed for this PR: its URL, commits and
        head repository (where an image's blobs come from), and whether
        pictures render — a new push or a flipped setting is news for an
        image's preview, a reload of the same reply is not. Opaque to the
        view (see DiffView.review)."""
        detail = self._detail
        return (
            "pr",
            self._pr.url,
            detail.base_oid if detail is not None else "",
            detail.head_oid if detail is not None else "",
            detail.head_repository if detail is not None else "",
            self._inline_images,
        )

    def _image_preview(self, file) -> Gtk.Widget | None:
        """The view's image previewer: the PR's own before / after pictures
        (prfileimages, fetched from the commits' blobs), None for a file
        that isn't an image or with the setting off."""
        detail = self._detail
        if detail is None or not self._inline_images:
            return None
        pr_file = self._pr_files.get(file.path)
        return prfileimages.preview(pr_file, detail) if pr_file is not None else None

    def _sync_files(self, reset: bool = False) -> None:
        """Bring the Files view up to `_detail`: the diff (the native view
        patches by stable key, so an untouched hunk keeps its widget, its
        selection and its notes), the threads hanging under each file, and
        the navigation list, each patched in place (see `_Slots`); the
        threads under a file are patched on their own, so a reply landing
        on a file leaves that file's diff exactly where it was.

        Runs after `_sync_conversation`, always: the page's list of every
        live thread card, both views' copies, is gathered here from both.
        """
        detail = self._detail
        kept: Gtk.Widget | str | None = None
        if reset:
            going = [*self._list_slots.widgets]
            for _footer, slots in self._footer_slots.values():
                going.extend(slots.widgets)
            kept = self._park_focus(*going)
            self._list_slots.clear()
            for _footer, slots in self._footer_slots.values():
                slots.clear()
        self._pr_files = {f.path: f for f in detail.files}
        files = prdiff.diff_files(detail.files)
        seen = self._seen_paths

        def defer(file) -> bool:
            # A long patch starts folded with its hunks unbuilt, as it always
            # did here: building it up front would stall the main loop, and
            # the PR's other files shouldn't sit thousands of lines away.
            # Only the first time the file shows: after that its section is
            # kept, folded or not as the reader left it.
            return file.path not in seen and sum(len(h.lines) for h in file.hunks) > _LARGE_PATCH_LINES

        self._diffview.load(
            files,
            self._diff_load(),
            None,
            repo=self._pr.repository,
            image_previewer=weakly.callback(self._image_preview),
            defer=defer,
        )
        seen.update(file.path for file in files)
        if files:
            self._files_stack.set_visible_child_name("diff")
        else:
            self._files_message_show(_placeholder(_("No changed files.")))
        rows = [
            (file.path, (file.additions, file.deletions), lambda f=file: self._file_row(f))
            for file in detail.files
        ]
        plans = [self._list_slots.plan(rows)]
        self._list_paths = [file.path for file in detail.files]
        footers: dict[str, tuple[Gtk.Box, _BoxSlots]] = {}
        for file in files:
            footer = self._diffview.file_footer(file.path)
            if footer is None:
                continue
            entry = self._footer_slots.get(file.path)
            if entry is None or entry[0] is not footer:
                entry = (footer, _BoxSlots(footer))
            footers[file.path] = entry
            # The file's threads hang under its diff, top of the file first —
            # visible even while the file is folded.
            threads = prdetail.file_threads(detail.threads, file.path)
            footer.set_visible(bool(threads))
            plans.append(
                entry[1].plan([(t.id, t, lambda t=t: self._thread_card(t)) for t in threads])
            )
        self._footer_slots = footers
        # The list's rows take focus too (a click on one), and go the same way.
        kept = self._park_focus(*(w for p in plans for w in p.dropped)) or kept
        for each in plans:
            each.commit()
        # Every card built for this page, both views' copies: a mutation holds
        # its card until the re-read it asked for lands, and the page is what
        # tells them it did (see `_landed`).
        self._cards = [card for _thread, card in self._thread_cards]
        self._cards.extend(self.file_thread_cards())
        self._restore_focus(kept, [c for c in self._cards if c.is_ancestor(self._diffview)])

    def file_thread_cards(self, path: str | None = None) -> list[_ThreadCard]:
        """The thread cards hanging under the Files view's diffs (of
        *path*), top of each file first — also the e2e's probe."""
        cards: list[_ThreadCard] = []
        for key, (_footer, slots) in self._footer_slots.items():
            if path is None or key == path:
                cards.extend(w for w in slots.widgets if isinstance(w, _ThreadCard))
        return cards

    @property
    def diff_view(self) -> diffview.DiffView:
        """The Files view's diff (the e2e's door to its probes)."""
        return self._diffview

    def _install_diff_actions(self) -> None:
        """The `git.*` chords that mean something in a read-only diff — the
        hunk, file, cursor and note walks, `c` / `E` for a note, `?` — on
        the page's own `git` group; the staging, layout and page chords
        have no action here, so their keys fall through to nothing."""
        group = Gio.SimpleActionGroup()
        plain: dict[str, Callable[[PrViewPage], object]] = {
            "next-hunk": lambda page: page._diffview.focus_hunk(1),
            "prev-hunk": lambda page: page._diffview.focus_hunk(-1),
            "next-file": lambda page: page._diffview.focus_file(1),
            "prev-file": lambda page: page._diffview.focus_file(-1),
            "cursor-down": lambda page: page._diffview.step_cursor(1),
            "cursor-up": lambda page: page._diffview.step_cursor(-1),
            "next-note": lambda page: page._diffview.focus_annotated(1),
            "prev-note": lambda page: page._diffview.focus_annotated(-1),
            "add-note": lambda page: page._diffview.add_note_at_cursor(),
            "edit-note": lambda page: page._diffview.edit_first_note(),
            "help": lambda page: page.activate_action(
                "win.keyboard-bindings-group", GLib.Variant("s", keybindings.GROUP_GIT)
            ),
        }
        for name, handler in plain.items():
            action = Gio.SimpleAction.new(name, None)
            weakly.connect_fn(action, "activate", self, handler, drop=True)
            group.add_action(action)
        self._diff_actions = group
        self.insert_action_group("git", group)

    def _on_note_editing_changed(self, _view, editing: bool) -> None:
        """A note editor opened or closed: the `git.*` chords go quiet
        meanwhile, so `c` and `]` type into the note (see GitPage's twin)."""
        for name in self._diff_actions.list_actions():
            action = self._diff_actions.lookup_action(name)
            if action is not None:
                action.set_enabled(not editing)

    def _file_row(self, file: prdetail.PrFile) -> Gtk.ListBoxRow:
        """One navigation-list row: the path, then its +/− counts."""
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        path = Gtk.Label(label=file.path, xalign=0.0, hexpand=True)
        path.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        path.set_tooltip_text(file.path)
        path.add_css_class("caption")
        row.append(path)
        row.append(_count_label(f"+{file.additions}", "pr-checks-passed"))
        row.append(_count_label(f"−{file.deletions}", "pr-checks-failed"))
        return Gtk.ListBoxRow(child=row)

    def _on_file_row(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        index = row.get_index()
        if not 0 <= index < len(self._list_paths):
            return
        # A folded big patch was asked for by name: reveal unfolds it.
        self._diffview.reveal(self._list_paths[index], focus=False)

    @staticmethod
    def _pin(scroller: Gtk.ScrolledWindow, kept: list[Gtk.Widget]) -> None:
        """Keep what the reader is looking at where it is across a patch
        (keyedslots.pin_scroll: called before the patch commits, with the
        column's children that survive it)."""
        keyedslots.pin_scroll(scroller, kept)

    def _scroll_to(self, scroller: Gtk.ScrolledWindow, widget: Gtk.Widget | None) -> None:
        """Put *widget*'s top at the top of *scroller* — or, with None, land
        at the very end of the scroll (keyedslots.scroll_to)."""
        keyedslots.scroll_to(scroller, widget)

    # -- appearance ------------------------------------------------------------

    def _on_dark_changed(self, manager: Adw.StyleManager, _pspec) -> None:
        self._dark = manager.get_dark()
        if not self._scheme_setting:  # "" = following the app's scheme
            self._apply_scheme()
        self.emit("title-changed")  # the tab's mark is baked per scheme

    def _apply_scheme(self) -> None:
        scheme = style_scheme(self._scheme_setting, self._dark)
        self._diffview.set_scheme(scheme, self._dark)
        # The bodies' code blocks wear the same scheme, in both views.
        mdwidgets.restyle_code(self, scheme)

    def _on_hub_status_changed(self, _hub, url: str) -> None:
        """What is known about a PR moved — if it is this one, re-read the page.

        Most often the footer's poll: a probe between fetches saw a check
        finish and the full fetch that followed landed a new status (see
        prstatus.probe). A fetch of our own reports through here too — the
        detail reply is absorbed as status before `_landed` runs — and is
        told apart by the read still being in flight: re-reading on its
        account would be asking the same question twice. The page must be on
        screen to bother; an unmapped one re-reads when it is next shown.
        """
        if self._rail.get_visible() and self._rail_shows(url):
            # A neighbour's status moved: its node's mark follows, from the
            # cache alone (the fetch → absorb → hub loop rule).
            self._rail.sync()
        if url != self.pr_url or self._fetching or not self.get_mapped():
            return
        self._fetch(force=True)

    # -- the stack rail -------------------------------------------------------

    def _rail_shows(self, url: str) -> bool:
        stack = self._rail.stack
        # The rail's own comparison (owner and name ignoring case), so the
        # page's URL finds its node whatever case either was written in.
        return stack is not None and prstack.index_of(stack, url) >= 0

    def _sync_stack(self) -> None:
        """Show the stack the landed detail says the PR is in.

        An unanswered question (`stack_known` False: no gh, a GitHub without
        stacks, an older service) leaves the rail as it is: stale beats
        blank, and "couldn't ask" is not "in no stack". A known absence
        hides it.
        """
        detail = self._detail
        if detail is None or not detail.stack_known:
            return
        if detail.stack is None:
            self._rail.set_visible(False)
            self._rail.load(None, self.pr_url, self._pr.repository)
            return
        self._rail.load(detail.stack, self.pr_url, self._pr.repository)
        self._rail.set_visible(True)

    def _stack_entry_pr(self, entry: prstack.StackEntry) -> PullRequest:
        """*entry* as the rail draws it (`StackRail.entry_pr`)."""
        return self._rail.entry_pr(entry)

    def _header_stack(self) -> tuple[prstack.PrStack | None, int]:
        """The stack the header's button reads, and this page's place in it
        (`practions.header_actions`): ``(None, -1)`` for a PR in none.

        The landed detail's when it could say (`stack_known`), else the one
        the rail still shows: an unanswered stack question leaves the rail
        as it was (`_sync_stack`), and the button must not fall back to the
        plain merge beside it. That merge would land a stacked PR in the
        branch below it, and the rail's popover would still be offering the
        stack's.
        """
        detail = self._detail
        if detail is not None and detail.stack_known:
            stack = detail.stack
        else:
            stack = self._rail.stack
        if stack is None:
            return None, -1
        return stack, prstack.index_of(stack, self.pr_url)

    def _set_stack_busy(self, busy: bool) -> None:
        """A stack merge started from this page is running, or no longer
        is: the rail is held insensitive meanwhile, whichever of the header
        button and a popover started it (`_ActionBar`'s one gate)."""
        self._rail.set_busy(busy)

    def _stack_acted(self) -> None:
        """What follows a stack merge, landed or failed: every live PR of
        the stack is due a fresh status, then the page re-reads itself
        (`_acted`, with the stack's PRs marked due beside the page's own).

        Every live entry, not only the merged span: GitHub retargets the PR
        above a merged span to the base, so its status moved too. Marking
        them due is all this does; the fetches are the re-read's, on the
        service (`prdetail._enrich_neighbours`: the ones left open are
        enriched as on any load, and the merged ones are exactly the
        neighbours the stack and the cache now disagree about).

        After a failure as well: the client cannot tell a refusal (nothing
        merged) from a timeout, a wait that ran out or a link that dropped
        (the merge may have landed), and after a refusal the fresh read is
        what shows why.
        """
        stack = self._rail.stack
        live = [
            entry.url
            for entry in (stack.entries if stack is not None else ())
            if entry.state in practions.LIVE
        ]
        # `_acted` with the page's own PR in the same request: each is a
        # blocking round trip on this thread, and the failure this follows
        # may be a service that is slow to answer.
        remoteprs.invalidate_all(dict.fromkeys([*live, self.pr_url]))
        self._host().refresh()
        self.refresh()

    def _open_stack_entry(self, entry: prstack.StackEntry) -> None:
        """Open a neighbour's own page beside the session — a beat later:
        the click that asks is a page's in the same dock, and dock surgery
        from inside a handler there is what the dock's rule defers.
        `view_pr` is None where the host shows no page; the click does
        nothing then."""
        view = self._host().view_pr
        if view is None:
            return
        pr = self._stack_entry_pr(entry)

        def open_page() -> bool:
            view(pr)
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(0, open_page)

    def _stack_popover(self, entry: prstack.StackEntry, index: int) -> Gtk.Popover:
        """A node's popover: the PR's title and status, the ways to open it
        (its page here, unless it is this page; GitHub), and what the
        `gh stack` extension can do from here: merge the stack up to this
        PR, and ask the session to rebase it. Without the extension a
        stack that still has something live says so in one line; nothing
        is shown greyed for it."""
        pr = self._stack_entry_pr(entry)
        popover = Gtk.Popover()
        popover.set_has_arrow(False)
        popover.add_css_class("pr-stack-popover")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)
        # Plain text throughout: a title is the repository's words.
        title = Gtk.Label(label=pr.title or entry.title or _("Pull request"), xalign=0.0)
        title.add_css_class("heading")
        title.set_wrap(True)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title.set_max_width_chars(34)
        box.append(title)
        line = Gtk.Label(label=prstack.status_line(pr), xalign=0.0)
        line.add_css_class("dim-label")
        line.add_css_class("caption")
        line.set_wrap(True)
        line.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        line.set_max_width_chars(34)
        box.append(line)
        stack = self._rail.stack
        own = stack is not None and index == prstack.index_of(stack, self.pr_url)
        open_btn = Gtk.Button(label=_("Open"))
        open_btn.add_css_class("flat")
        open_btn.set_visible(not own)
        # Every button here sits in the popover, and none may hold it.
        weakly.connect(open_btn, "clicked", self._on_stack_open, weakly.ref(popover), entry)
        box.append(open_btn)
        github_btn = Gtk.Button(label=_("Open on GitHub"))
        github_btn.add_css_class("flat")
        weakly.connect_fn(github_btn, "clicked", popover, _on_stack_github, entry.url)
        box.append(github_btn)
        if stack is not None:
            self._stack_popover_actions(popover, box, stack, entry, index, pr)
        popover.set_child(box)
        return popover

    def _on_stack_open(self, _button: Gtk.Button, popover_ref, entry: prstack.StackEntry) -> None:
        _popdown(popover_ref())
        self._open_stack_entry(entry)

    def _on_stack_merge(self, _button: Gtk.Button, popover_ref, entry: prstack.StackEntry) -> None:
        # Sampled again: the popover outlives a refetch, and the
        # stack it was built for may not be the one shown now.
        now = self._rail.stack
        at = prstack.index_of(now, entry.url) if now is not None else -1
        if self._actions.running:
            # Another of the page's actions is in flight and the bar
            # would drop this one: the popover stays, so the press
            # is not swallowed with nothing to show for it.
            return
        _popdown(popover_ref())
        if now is None or not now.extension or not prstack.mergeable_through(now, at):
            return
        self._actions.run(
            self._stack_entry_pr(now.entries[at]),
            practions.stack_merge_action(now, at, self._pr.repository or ""),
        )

    def _on_stack_rebase(self, _button: Gtk.Button, popover_ref, prompt: str) -> None:
        host = self._host()
        if host.prompt_block():  # sampled again: built a while ago
            return
        _popdown(popover_ref())
        host.send_prompt(prompt)

    def _stack_popover_actions(
        self,
        popover: Gtk.Popover,
        box: Gtk.Box,
        stack: prstack.PrStack,
        entry: prstack.StackEntry,
        index: int,
        pr: PullRequest,
    ) -> None:
        """The stack's actions under a node popover's two buttons."""
        live = any(each.state in practions.LIVE for each in stack.entries)
        if not stack.extension:
            if live:
                hint = Gtk.Label(label=_("Stack actions need the gh stack extension."), xalign=0.0)
                hint.add_css_class("dim-label")
                hint.add_css_class("caption")
                hint.set_wrap(True)
                hint.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                hint.set_max_width_chars(34)
                box.append(hint)
            return
        if prstack.mergeable_through(stack, index):
            merge_btn = Gtk.Button(label=_("Merge up to {number}").format(number=entry.number))
            merge_btn.add_css_class("suggested-action")
            weakly.connect(merge_btn, "clicked", self._on_stack_merge, weakly.ref(popover), entry)
            box.append(merge_btn)
        if live:
            action = practions.stack_rebase_action(pr, self._host().prompt_block())
            rebase_btn = Gtk.Button(label=action.label, hexpand=True)
            rebase_btn.add_css_class("flat")
            rebase_btn.set_sensitive(not action.blocked)
            weakly.connect(
                rebase_btn, "clicked", self._on_stack_rebase, weakly.ref(popover), action.prompt
            )
            # The tooltip on a sensitive wrapper: GTK skips insensitive
            # widgets when it picks what the pointer is over, and a greyed
            # button is the one that has to say why.
            wrap = Gtk.Box()
            wrap.append(rebase_btn)
            wrap.set_tooltip_text(
                "\n".join(part for part in (action.tooltip, action.blocked) if part)
            )
            box.append(wrap)


def _popdown(popover: Gtk.Popover | None) -> None:
    if popover is not None:
        popover.popdown()


def _on_stack_github(popover: Gtk.Popover, button: Gtk.Button, url: str) -> None:
    open_uri(button, url)
    popover.popdown()


def _page_of(widget: Gtk.Widget) -> PrViewPage | None:
    """The page *widget* is a part of (none in a check that shows it alone)."""
    return widget.get_ancestor(PrViewPage)


def _until_landed(widget: Gtk.Widget, landed: Callable) -> Callable:
    """*landed*, a method of *widget*'s, for the worker that runs one of the
    page's writes (a merge, a comment, a reply): *widget* and its page are kept
    until it is called, once. A page closed meanwhile, or gone with its tab,
    still has to mark the PR due, have the session's list read again and, after a
    merge-and-archive, put the session away: whose, is settled here (`_host`)."""
    page = _page_of(widget)
    if page is not None:
        page._host()

    def land(*answer) -> bool:
        nonlocal page
        result = landed(*answer)
        page = None
        return result

    return weakly.landing(land)


# The keyed-children patching (`_Slots.plan` / `_Plan.commit`) grew up here and
# moved to keyedslots when the native diff view needed the same machinery;
# the private names stay for the page's own readers (and the e2e scripts
# that name them).
_Plan = keyedslots.Plan
_Slots = keyedslots.Slots
_BoxSlots = keyedslots.BoxSlots
_ListSlots = keyedslots.ListSlots


class _ChecksSection(Gtk.Box):
    """The rollup as a list, folded past _CHECK_ROWS_SHOWN rows — one widget
    for the page's life, taking each new rollup a row at a time.

    A repository can put fifty contexts on one pull request, and fifty rows
    here would push the description off the top of the panel and the
    conversation off the bottom — this section says how the checks stand,
    it isn't where they are all read. Past the cap the rest waits behind
    "Show more" (`_fold`, the same step the description takes) and the
    heading starts carrying the count, since a list cut short with nothing
    saying so reads as a list that short.

    A folded list also reorders, blockers first (`prdetail.by_urgency`):
    the rows that get folded away should be the ones with nothing to say,
    not the two failures that happened to be numbered eleven and nineteen.
    An unfolded one keeps gh's own order — every row is on screen, so
    there is nothing for a reshuffle to rescue.

    The heading and the repair button stay outside the fold: what is
    offered about the checks must not hide with them.

    This is the part of the page a refresh most often has news for — the
    hub re-reads the page precisely when a check changes state — so it is
    patched with the most care: the row that changed is the row that is
    swapped (keyed by the check's name, in both the preview and the whole
    list), the fold stays as the reader left it, and the repair button is
    built again only when what it offers moved. Only the fold itself
    flipping — a rollup growing past the cap, or shrinking under it —
    starts the rows over.
    """

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self._heading = Gtk.Label(xalign=0.0)
        self._heading.add_css_class("caption-heading")
        self._heading.set_margin_bottom(2)
        self.append(self._heading)
        # The rows, under one of two shapes keyed by whether they fold: the
        # preview's box alone, or that box and the whole list behind _fold.
        self._body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.append(self._body)
        self._shape = _BoxSlots(self._body)
        self._shown: _BoxSlots | None = None
        self._all: _BoxSlots | None = None
        # The fold, while the list has one: a fold built for a list that
        # grew opens itself to match (see _build_shape).
        self._fold: _Fold | None = None
        # The repair button's slot: one child, or none.
        self._repair_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.append(self._repair_box)
        self._repair = _BoxSlots(self._repair_box)

    def plan(
        self,
        checks: tuple[prdetail.PrCheck, ...],
        repair: practions.Action | None,
        build_repair: Callable[[practions.Action], Gtk.Widget],
    ) -> list[_Plan]:
        """What it takes to show *checks* and *repair* (the button's action,
        or None for no button) — every plan the page has to commit, once it
        has moved the keyboard out of their dropped (see `_Slots.plan`)."""
        folded = len(checks) > _CHECK_ROWS_SHOWN
        self._heading.set_label(
            _("Checks ({n})").format(n=len(checks)) if folded else _("Checks")
        )
        plans = [self._shape.plan([("shape", folded, lambda: self._build_shape(folded))])]
        ordered = prdetail.by_urgency(checks) if folded else checks
        plans.append(self._shown.plan(_check_items(ordered[:_CHECK_ROWS_SHOWN])))
        if self._all is not None:
            # The full list is its own rows rather than the preview's grown:
            # a widget has one parent, and the fold swaps whole boxes.
            plans.append(self._all.plan(_check_items(ordered)))
        plans.append(
            self._repair.plan(
                [] if repair is None else [("repair", repair, lambda: build_repair(repair))]
            )
        )
        return plans

    def _build_shape(self, folded: bool) -> Gtk.Widget:
        previous = self._fold
        self._fold = None
        shown = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=_CHECK_ROW_GAP)
        self._shown = _BoxSlots(shown)
        if not folded:
            self._all = None
            return shown
        everything = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=_CHECK_ROW_GAP)
        self._all = _BoxSlots(everything)
        self._fold = _fold(shown, everything)
        if previous is not None:
            self._fold.set_expanded(previous.expanded)
        return self._fold


def _check_items(checks) -> list[tuple[object, object, Callable[[], Gtk.Widget]]]:
    """*checks* as slot items: keyed by name, valued by the whole record."""
    return [(check.name, check, lambda c=check: PrViewPage._check_row(c)) for check in checks]


class _WrapLayout(Gtk.LayoutManager):
    """A horizontal box's layout, but one that wraps onto further lines.

    Children keep their natural width and their order; what changes is that a
    line too narrow to hold the rest starts a new one. Space left over on a
    line goes to whatever on it expands (a `Gtk.Box(hexpand=True)` used as a
    spacer, exactly as in a `Gtk.Box`), and to the line's end when nothing
    does — these are action rows, and buttons hug that edge. Every line is
    laid out from the start edge and mirrored whole under an RTL direction,
    which is the mirroring a box would have done for free.

    The point is the minimum: a box's is the sum of its children's, which is
    how a row of four buttons ends up dictating how narrow a whole panel page
    can be squeezed (see _MIN_PAGE_WIDTH). Wrapping makes it the *widest
    single child* instead, and pays for it in height, which a scrolling column
    has to spare.

    Hand-rolled rather than `Adw.WrapBox` on purpose: that arrived in
    libadwaita 1.7, and the oldest distribution Collins targets (noble, which
    the PPA builds for) ships 1.5. Don't "simplify" this into it.
    """

    __gtype_name__ = "CollinsPrWrapLayout"

    def __init__(self, spacing: int = 6, row_spacing: int = 6) -> None:
        super().__init__()
        self._spacing = spacing
        self._row_spacing = row_spacing

    def _lines(self, widget: Gtk.Widget, width: int) -> list[list[tuple[Gtk.Widget, int]]]:
        """The visible children packed greedily into lines of *width*, each
        paired with the width it asked for. A child wider than the line gets
        one to itself rather than being dropped."""
        lines: list[list[tuple[Gtk.Widget, int]]] = []
        line: list[tuple[Gtk.Widget, int]] = []
        used = 0
        for child in widget:
            if not child.get_visible():
                continue
            natural = child.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
            if line and used + self._spacing + natural > width:
                lines.append(line)
                line, used = [], 0
            used += natural + (self._spacing if line else 0)
            line.append((child, natural))
        if line:
            lines.append(line)
        return lines

    def _line_height(self, line: list[tuple[Gtk.Widget, int]]) -> int:
        return max((c.measure(Gtk.Orientation.VERTICAL, w)[1] for c, w in line), default=0)

    def do_get_request_mode(self, _widget: Gtk.Widget) -> Gtk.SizeRequestMode:
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(
        self, widget: Gtk.Widget, orientation: Gtk.Orientation, for_size: int
    ) -> tuple[int, int, int, int]:
        children = [child for child in widget if child.get_visible()]
        if orientation == Gtk.Orientation.HORIZONTAL:
            # Every line holds at least one child, so the narrowest the row can
            # be drawn is the widest child's own minimum; the natural width is
            # still the whole row on one line.
            minimum = max(
                (c.measure(orientation, -1)[0] for c in children),
                default=0,
            )
            natural = sum(c.measure(orientation, -1)[1] for c in children)
            natural += self._spacing * max(len(children) - 1, 0)
            return (minimum, max(natural, minimum), -1, -1)
        width = for_size
        if width < 0:  # asked height-for-any-width: answer for one line
            width = self.do_measure(widget, Gtk.Orientation.HORIZONTAL, -1)[1]
        lines = self._lines(widget, width)
        height = sum(self._line_height(line) for line in lines)
        height += self._row_spacing * max(len(lines) - 1, 0)
        return (height, height, -1, -1)

    def do_allocate(self, widget: Gtk.Widget, width: int, height: int, _baseline: int) -> None:
        rtl = widget.get_direction() == Gtk.TextDirection.RTL
        y = 0
        for index, line in enumerate(self._lines(widget, width)):
            if index:
                y += self._row_spacing
            line_height = self._line_height(line)
            spare = width - sum(w for _, w in line) - self._spacing * (len(line) - 1)
            spare = max(spare, 0)
            growers = [child for child, _ in line if child.get_hexpand()]
            # Nothing to expand: the line's slack goes in front of it, which
            # pins the buttons to its end the way the un-wrapped row's own
            # spacer does. The remainder rides the last grower, so the row
            # still ends flush against that edge.
            x = 0 if growers else spare
            share = spare // len(growers) if growers else 0
            for child, natural in line:
                child_width = natural
                if child in growers:
                    child_width += share
                    if child is growers[-1]:
                        child_width += spare - share * len(growers)
                child_width = max(child_width, child.measure(Gtk.Orientation.HORIZONTAL, -1)[0])
                # RTL mirrors the line about its middle, first child at the
                # right edge — what Gtk.Box does with the same children.
                left = width - x - child_width if rtl else x
                transform = Gsk.Transform().translate(Graphene.Point().init(left, y))
                child.allocate(child_width, line_height, -1, transform)
                x += child_width + self._spacing
            y += line_height


class _WrapRow(Gtk.Widget):
    """A button row under _WrapLayout — `append` in order, as with a box."""

    __gtype_name__ = "CollinsPrWrapRow"

    def __init__(self, spacing: int = 6) -> None:
        super().__init__()
        self.set_layout_manager(_WrapLayout(spacing))

    def append(self, child: Gtk.Widget) -> None:
        child.set_parent(self)

    def do_dispose(self) -> None:
        # A plain Gtk.Widget doesn't unparent its children for us, and GTK
        # warns loudly about the ones still parented when it finalizes.
        child = self.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            child.unparent()
            child = following
        Gtk.Widget.do_dispose(self)


class _BusyButton(Gtk.Button):
    """A button that spins in place of its own word while its action runs.

    The word and the spinner are two pages of one Stack, which measures as the
    larger of the two whichever is showing: the button keeps the width it had
    when it was pressed, so the row it sits on doesn't reshuffle under the
    pointer for the second or two gh takes. And the press reads as *this*
    button working — which a lone spinner parked at the end of the row never
    quite said.

    *child* is for the buttons whose word comes with something else (the
    Claude button's icon): the whole of it swaps for the spinner, and
    `set_word` is then the caller's own business.
    """

    __gtype_name__ = "CollinsPrBusyButton"

    def __init__(self, label: str = "", child: Gtk.Widget | None = None) -> None:
        super().__init__()
        self._word = Gtk.Label(label=label) if child is None else child
        self._spinner = Gtk.Spinner()
        self._spinner.set_halign(Gtk.Align.CENTER)
        self._spinner.set_valign(Gtk.Align.CENTER)
        self._stack = Gtk.Stack()
        self._stack.add_named(self._word, "word")
        self._stack.add_named(self._spinner, "busy")
        self.set_child(self._stack)

    def set_word(self, label: str) -> None:
        """Say *label* — `set_label` would throw the stack away."""
        self._word.set_label(label)

    def set_busy(self, busy: bool) -> None:
        self._stack.set_visible_child_name("busy" if busy else "word")
        self._spinner.set_spinning(busy)


class _ActionBar(Gtk.Box):
    """The button that moves the pull request along, beside the view switcher.

    Whatever `practions.header_actions` says the PR's state offers — one
    action at a time, or none at all: a merged PR, a closed one, a
    conflicting one, or one nothing has been fetched for yet show no button
    rather than a dead one. What is shown is what Collins recommends doing
    next about this PR (the merge that fits its checks, not both merges to
    choose between), so it wears the accent — except the merges, immediate and
    auto alike, which wear GitHub's own merge green (app.py's _SCHEME_CSS), the
    color that button has on the pull request's page, and "Disable Auto-Merge",
    which wears neither: it takes a decision back rather than moving the pull
    request anywhere.

    The button is `practions.perform` on a worker thread behind the merge's
    own confirmation dialog, spinning where its word was and the bar held
    insensitive until the answer lands (one press, one merge). A failure is
    gh's own sentence in a dialog; success is quiet, and *on_done* re-reads
    the PR — which is what takes the button away, since the state it was
    offered for has just changed. The spinner outlives the merge itself and
    stops on that re-read (`settled`): the button is the same width all the
    way through, and never comes back live for the moment between the two.

    It says the action's `short` wording — "Merge", not "Merge pull request" —
    with the full sentence on its tooltip: this row shares a line with the
    view switcher, and what it can afford there is a word.

    A right-click on it opens what the button deliberately isn't offering
    (`practions.alternate_actions`): closing the pull request instead of
    landing it, merging and archiving the session that opened it, where
    the button says "Disable Auto-Merge" the immediate merge that button has
    stopped offering, and where it says "Ready" the shortcut straight to
    landed — ready-and-merged as one pick, with the archive behind it too.
    All are the *end* of this pull request, which
    is what makes them belong on this button rather than anywhere else on the
    page, and none is one to hand a stray click: they ask first, they open
    behind a right-click, and the tooltip says the menu is there. The
    archive-merges archive only once gh comes back without an error — the
    merge is GitHub's half and the archive is the app's, in that order (see
    `_landed`).

    On a stacked pull request with an open one below it, or with members of
    its stack hidden below the rail (one of which may be open), the button is
    the stack merge ("Merge stack", `practions.STACK_MERGE`), and what the button
    would otherwise have said leads the right-click's menu. The rail's
    popovers run the same action for any PR of the stack through `run`, so
    one stack merge runs at a time whichever place started it. A stack merge
    takes several seconds; the rail is told while one runs (*on_stack_busy*),
    and whatever comes of it, a failure included, *on_stack_done* re-reads the
    page in place of *on_done*. The right-click's merge-and-archive there is
    the stack's too (`practions.STACK_MERGE_ARCHIVE`): the same run in every
    respect (`practions.STACK_MERGES`), with the archive behind it once it
    has landed, as for the plain one. Pressed on a pull request that is not
    the top of its stack, its question is a warning that is asked whatever
    the merges' setting says (`practions.Confirm.always`); that is
    `practions.confirmation`'s to know, not this bar's.

    A state can offer alternates and no button to hang them off: an open pull
    request whose branch conflicts is offered no merge at all, and it is the
    likeliest one of all to be closed. There the bar draws a flat ellipsis in
    the button's place, opening the same menu on a plain click — the only way
    "close this pull request" is reachable for as long as `alternate_actions`
    says it is offered.

    The row is a _WrapRow for the same reason the composer's is: its minimum
    is its widest single child rather than the sum, so nothing on it can
    become a width the whole panel page can't go under (_MIN_PAGE_WIDTH).
    """

    def __init__(
        self,
        host_factory,
        on_done: Callable[[], None],
        on_stack_done: Callable[[], None] | None = None,
        on_stack_busy: Callable[[bool], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._host_factory = host_factory
        self._on_done = on_done
        # A stack merge's two: what re-reads the page after one, landed or
        # failed (the stack's other PRs moved with it), and who to tell
        # while one runs (the rail goes insensitive).
        self._on_stack_done = on_stack_done or on_done
        self._on_stack_busy = on_stack_busy
        self._stack_running = False
        self._pr: PullRequest | None = None
        self._actions: dict[str, practions.Action] = {}
        # What a right-click offers instead, as the last sync worked it out.
        self._alternates: list[practions.Action] = []
        self._running = False
        # Whether the bar is waiting on the page's re-read of an action of its
        # own that landed — what `settled` is allowed to let go of. A fetch
        # that lands for any other reason (the page came back into view while
        # a merge is still running) must not.
        self._holding = False

        # No spacer at the head of the row: the switcher's CenterBox already
        # pins the whole bar to the page's end, and a wrapped line with nothing
        # expanding on it is laid out flush to that same edge (_WrapLayout).
        row = _WrapRow()
        # Built once and shown by key, rather than rebuilt per sync: the set is
        # closed (five actions, at most one of them showing at a time), and a
        # button that only ever changes its visibility can't lose a click to a
        # rebuild landing under the pointer.
        self._buttons: dict[str, _BusyButton] = {}
        for key in (
            practions.READY,
            practions.AUTO_MERGE,
            practions.MERGE,
            practions.DISABLE_AUTO_MERGE,
            practions.STACK_MERGE,
        ):
            button = _BusyButton()
            # Either merge is green rather than accent-colored (app.py's
            # _SCHEME_CSS), the way both are on the pull request's own page —
            # auto-merge included, since it is the same act on a delay.
            # "Ready for review" is the one recommendation left wearing the
            # accent: it is what moves a draft along, not what lands it.
            # Turning auto-merge back off wears neither: it takes a decision
            # back rather than moving the pull request anywhere, and a plain
            # button is what an undo looks like.
            if key in practions.MERGE_LIKE:
                button.add_css_class("pr-merge-action")
            elif key != practions.DISABLE_AUTO_MERGE:
                button.add_css_class("suggested-action")
            weakly.connect(button, "clicked", self._on_clicked, key)
            # GtkButton answers the primary button and only that, so this
            # never doubles up with the click above it.
            self._add_menu_gesture(button)
            row.append(button)
            self._buttons[key] = button
        # Where the alternates go when the state offers no button to hang them
        # off: an open PR whose branch conflicts is offered no merge anywhere
        # (GitHub would refuse it), and that is the state closing the pull
        # request is most often the answer to. Flat and quiet — it is not a
        # course Collins is recommending, it is the way to the ones it keeps
        # behind the button that isn't there.
        self._more = _BusyButton(child=Gtk.Image.new_from_icon_name("view-more-symbolic"))
        self._more.add_css_class("flat")
        self._more.set_tooltip_text(_("More actions"))
        weakly.connect(self._more, "clicked", self._open_menu)
        self._add_menu_gesture(self._more)
        row.append(self._more)
        self.append(row)
        self.set_visible(False)

    def _add_menu_gesture(self, button: _BusyButton) -> None:
        """Open the alternates on a right-click. GtkButton answers the primary
        button and only that, so this never doubles up with a plain click."""
        secondary = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        weakly.connect(secondary, "pressed", self._on_secondary)
        button.add_controller(secondary)

    def sync(
        self, pr: PullRequest, stack: prstack.PrStack | None = None, index: int = -1
    ) -> None:
        """Show what *pr*'s state offers now, as freshly fetched. *stack*
        and *index* are the stack the page knows it to be in and its place
        there: with them the one button may be the stack merge, the plain
        one moving behind the right-click (see practions.header_actions)."""
        self._pr = pr
        self._actions = {
            action.key: action for action in practions.header_actions(pr, stack, index)
        }
        self._alternates = practions.alternate_actions(
            pr,
            can_archive=self._host_factory().archive is not None,
            stack=stack,
            index=index,
        )
        for key, button in self._buttons.items():
            action = self._actions.get(key)
            button.set_visible(action is not None)
            if action is None:
                continue
            button.set_word(action.short or action.label)
            tooltip = action.tooltip
            if self._alternates:
                # A context menu nothing points at is a context menu nobody
                # finds: the tooltip that already says what the button does
                # says where the rest of it is.
                tooltip += "\n" + _("Right-click for more actions")
            button.set_tooltip_text(tooltip)
        # The ellipsis only stands in for a button that isn't there: with one
        # showing, the alternates are a right-click away from it and a second
        # control saying the same thing is one control too many.
        self._more.set_visible(not self._actions and bool(self._alternates))
        self.set_visible(bool(self._actions) or self._more.get_visible())

    def settled(self) -> None:
        """The page's re-read has landed: the pressed button lets its word
        back and the bar goes live again.

        Called by the page rather than by the action's own landing, and that
        is the point — a merge that worked is followed by the fetch that takes
        the button away, and a bar that came back to life in between offered a
        second press of an action that had already happened. Only a read this
        bar is waiting on releases it: any other fetch may land mid-merge."""
        if self._holding:
            self._release()

    def _release(self) -> None:
        self._holding = False
        self._running = False
        self.set_sensitive(True)
        for button in (*self._buttons.values(), self._more):
            button.set_busy(False)
        if self._stack_running:
            self._stack_running = False
            if self._on_stack_busy is not None:
                self._on_stack_busy(False)

    @property
    def running(self) -> bool:
        """Whether one of the page's actions is in flight (or its dialog's
        answer has started one): `run` would drop another."""
        return self._running

    def run(self, pr: PullRequest, action: practions.Action) -> None:
        """Run *action* on *pr* through the bar's one path, for a caller
        that is none of its buttons: the stack rail's popover, whose merge
        targets the popover's own PR rather than the page's.

        The same ask, the same hold, the same worker and the same landing
        as a press of the button, so `_running` is the one gate: one action
        at a time per page, whichever place started it. What spins is the
        bar's button for that action when it is showing, otherwise nothing
        (the rail going insensitive is what says a stack merge is running).
        """
        if self._running:
            return
        button = self._buttons.get(action.key)
        if button is not None and not (self.get_visible() and button.get_visible()):
            button = None
        self._pick(button, pr, action)

    def _on_clicked(self, button: Gtk.Button, key: str) -> None:
        pr = self._pr
        action = self._actions.get(key)
        if pr is None or action is None or self._running:
            return
        self._pick(button, pr, action)

    def _on_secondary(
        self, gesture: Gtk.GestureClick, _n_press: int, _x: float, _y: float
    ) -> None:
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._open_menu(gesture.get_widget())

    def _open_menu(self, button: Gtk.Widget) -> None:
        """Show the alternates under *button* — the courses it isn't taking.

        Built fresh on each opening and let go of when it closes, like the
        footer chips' menus: what the alternates are follows the PR's state,
        and a popover outliving the sync that changed them would be offering
        yesterday's answer.
        """
        pr = self._pr
        if pr is None or self._running or not self._alternates:
            return
        popover = prmenu.new_popover(Gtk.PositionType.BOTTOM)
        popover_ref, button_ref = weakly.ref(popover), weakly.ref(button)
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for action in self._alternates:
            row = prmenu.action_button(action)
            weakly.connect(row, "clicked", self._on_alternate, popover_ref, pr, action, button_ref)
            rows.append(row)
        popover.set_child(rows)
        contextmenu.popup_from(popover, button)

    def _on_alternate(
        self,
        _row: Gtk.Button,
        popover_ref: Callable[[], Gtk.Popover | None],
        pr: PullRequest,
        action: practions.Action,
        button_ref: Callable[[], _BusyButton | None],
    ) -> None:
        """An alternate was picked: the menu goes first, then the same
        confirm-and-run the button itself takes. The menu can't stay either
        way — a dialog takes the pointer grab a popover is holding."""
        _popdown(popover_ref())
        self._pick(button_ref(), pr, action)

    def _pick(
        self, button: _BusyButton | None, pr: PullRequest, action: practions.Action
    ) -> None:
        """Ask, if *action* asks, and then run it — spinning in *button*,
        which is the one that was pressed however the action was reached
        (None when no button of the bar's stands for it, see `run`).

        Whether it asks is `practions.confirmation`'s answer, the same one the
        menus take: the merges' dialog can be turned off in Preferences, and
        the page's button and a chip's menu must not disagree about that."""
        if self._running:
            return
        confirm = practions.confirmation(action, self._host_factory().confirm_merges())
        if confirm is None:
            self._start(pr, action, button)
            return
        # The question keeps the page, on purpose: a yes to one whose page has
        # closed behind it runs like any other (`_until_landed`).
        page = _page_of(self)

        def confirmed() -> None:
            nonlocal page
            self._start(pr, action, button)
            page = None

        dialogs.confirm_dialog(
            (button or self).get_root(),
            confirm.heading,
            confirm.body,
            confirm.label,
            confirmed,
            destructive=confirm.destructive,
            confirm_class=(
                practions.MERGE_CONFIRM_CSS if action.key in practions.MERGE_LIKE else None
            ),
        )

    def _start(
        self, pr: PullRequest, action: practions.Action, button: _BusyButton | None
    ) -> None:
        """Run *action* off the main loop — gh takes a second or two over a
        merge (several over a stack's), and the bar says so meanwhile rather
        than looking ignored."""
        if self._running:  # the dialog's answer could be the second one
            return
        self._running = True
        self.set_sensitive(False)
        if button is not None:
            button.set_busy(True)
        if action.key in practions.STACK_MERGES:
            # Held until `_release`: at the landing when it failed, at the
            # page's re-read when it worked.
            self._stack_running = True
            if self._on_stack_busy is not None:
                self._on_stack_busy(True)
        landed = _until_landed(self, self._landed)

        def work() -> None:
            try:
                error = remoteprs.perform(action.key, pr)
            except Exception:  # a button must never take the app down with it
                log.debug("prview: %s on %s failed", action.key, pr.url, exc_info=True)
                error = _("Collins couldn't run that action.")
            GLib.idle_add(landed, action, error, priority=GLib.PRIORITY_DEFAULT)

        threading.Thread(target=work, name="pr-view-action", daemon=True).start()

    def _landed(self, action: practions.Action, error: str | None) -> bool:
        stack_merge = action.key in practions.STACK_MERGES
        if error:
            self._release()  # the bar is not waiting on a re-read: let go here
            root = self.get_root()
            if root is not None:
                dialogs.error_dialog(
                    root, _("{action} failed").format(action=action.label), error
                )
            if stack_merge:
                # The one failure that still re-reads the page, with the bar
                # already let go: a stack merge that timed out, or whose
                # reply was lost, may have landed all the same, and after a
                # refusal the fresh read is what shows why.
                self._on_stack_done()
            return GLib.SOURCE_REMOVE
        # Still spinning, still held: _on_done re-reads the PR, and what this
        # bar offers next is that read's answer (see `settled`).
        self._holding = True
        if stack_merge:
            self._on_stack_done()
        else:
            self._on_done()
        if action.key in practions.MERGE_ARCHIVES:
            # The merge landed, so the session behind it can go — this and no
            # sooner (see practions.merge_archive_action; a stack's is the
            # same, and a refused one never gets here). Last, after the
            # re-read has been asked for: archiving closes the session's tab,
            # and this page goes down with it.
            archive = self._host_factory().archive
            if archive is not None:
                archive()
        return GLib.SOURCE_REMOVE


class _Composer(Gtk.Box):
    """The Conversation view's write half: a comment box and its verdicts.

    One per page, created once and re-appended across rebuilds — the rebuild
    that lands a background refresh must not eat a half-typed comment. The
    buttons run practions' write calls on a worker thread, the pressed one
    spinning where its word was and the whole composer held insensitive until
    the answer lands (one press, one post): Comment posts the text as an issue
    comment, Approve / Request changes submit a review with the text along.
    Comment and Request changes need words to go — GitHub refuses both bare —
    so they grey out over an empty box; Approve stands alone. A failure comes
    back as gh's own sentence in a dialog, the text kept where it was typed;
    success clears the box and re-reads the PR, the spinner running on until
    that read lands (`settled`) so the row holds still while the timeline
    above it is still catching up with what was just posted.

    The two verdicts are only there to be pressed on somebody else's pull
    request: GitHub won't take a review of your own, so on a PR the signed-in
    account opened (see prdetail's `viewer_is_author`) they aren't drawn at
    all — a button whose only possible answer is a refusal is worse than no
    button. Commenting is the half that is always yours to do.

    The Claude button beside them is the complement, not a competitor, and
    which complement depends on who is waiting: "Address comments" while
    somebody's word is unanswered, typing the COMMENTS prompt into the owning
    session (greyed with the reason whenever it can't take a prompt right now
    — the blocked action rows' treatment, tooltip on a sensitive wrapper and
    all), and "Request review" when nobody is, which posts `@claude review`
    on the PR and so needs no session at all. See `_sync_claude`.

    Its buttons sit in a row that wraps (_WrapRow): they read the same at any
    width the panel is dragged to, and none of them may quietly become the
    minimum width of the whole page.
    """

    def __init__(
        self, host_factory: Callable[[], prmenu.ActionHost], on_posted: Callable[[], None]
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class("pr-card")
        self._host_factory = host_factory
        self._on_posted = on_posted
        self._pr: PullRequest | None = None
        self._posting = False
        # The button whose press is in flight — the one wearing the spinner,
        # until `settled` gives it its word back.
        self._busy_btn: _BusyButton | None = None
        # Whether the composer is waiting on the page's re-read of a post of
        # its own — what `settled` may release. A fetch landing for any other
        # reason while a post is still in flight must not.
        self._holding = False
        # Which of its two jobs the Claude button is doing, as one of
        # practions' keys — set by every sync, and "" until the first one.
        self._claude_key = ""

        heading = Gtk.Label(label=_("Add a comment"), xalign=0.0)
        heading.add_css_class("caption-heading")
        self.append(heading)

        self._text = Gtk.TextView()
        self._text.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._text.set_top_margin(6)
        self._text.set_bottom_margin(6)
        self._text.set_left_margin(8)
        self._text.set_right_margin(8)
        weakly.connect(self._text.get_buffer(), "changed", self._sync_buttons, drop=True)
        keys = Gtk.EventControllerKey()
        weakly.connect(keys, "key-pressed", self._on_key)
        self._text.add_controller(keys)
        entry = Gtk.ScrolledWindow(child=self._text)
        entry.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        entry.set_has_frame(True)
        # Room enough to read a few lines back; grows with the text between
        # the two bounds, then scrolls rather than pushing the buttons away.
        entry.set_min_content_height(64)
        entry.set_max_content_height(220)
        entry.set_propagate_natural_height(True)
        self._height_hold = growbox.HeightHold(self._text, entry, 64, 220)
        self.append(entry)

        # Wrapping rather than a box: four buttons side by side would otherwise
        # be the page's minimum width, and a panel could never be squeezed
        # narrower than they are wide (see _WrapLayout, _MIN_PAGE_WIDTH).
        row = _WrapRow()
        claude = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        claude.append(Gtk.Image.new_from_icon_name("agent-claude-symbolic"))
        self._claude_label = Gtk.Label()
        claude.append(self._claude_label)
        self._reply_btn = _BusyButton(child=claude)
        self._reply_btn.add_css_class("flat")
        weakly.connect(self._reply_btn, "clicked", self._on_claude)
        # Insensitive widgets are skipped when GTK picks what the pointer is
        # over (the blocked action rows' lesson): the reason a greyed button
        # is grey lives on this wrapper, which stays sensitive.
        self._reply_wrap = Gtk.Box()
        self._reply_wrap.append(self._reply_btn)
        self._reply_wrap.set_visible(False)  # until a sync says which job it has
        row.append(self._reply_wrap)
        row.append(Gtk.Box(hexpand=True))
        self._request_btn = _BusyButton(label=_("Request changes"))
        weakly.connect_fn(
            self._request_btn,
            "clicked",
            self,
            lambda composer, button: composer._post(
                button,
                _("Request changes"),
                lambda pr, body: remoteprs.review(pr, practions.REQUEST_CHANGES, body),
            ),
        )
        row.append(self._request_btn)
        self._approve_btn = _BusyButton(label=_("Approve"))
        weakly.connect_fn(
            self._approve_btn,
            "clicked",
            self,
            lambda composer, button: composer._post(
                button,
                _("Approve"),
                lambda pr, body: remoteprs.review(pr, practions.APPROVE, body),
            ),
        )
        row.append(self._approve_btn)
        self._comment_btn = _BusyButton(label=_("Comment"))
        self._comment_btn.add_css_class("suggested-action")
        weakly.connect_fn(
            self._comment_btn,
            "clicked",
            self,
            lambda composer, button: composer._post(button, _("Comment"), remoteprs.comment),
        )
        row.append(self._comment_btn)
        self.append(row)
        self._sync_buttons()

    def sync(self, pr: PullRequest, viewer_is_author: bool = False) -> None:
        """Point the composer at *pr* as freshly fetched, and re-read the
        session behind it. Verdicts only show for a live PR that somebody else
        opened — GitHub refuses a review on a merged or closed one, and
        refuses your own pull request's approval whatever state it is in.
        Commenting stays open in every case."""
        self._pr = pr
        verdicts = pr.state in practions.LIVE and not viewer_is_author
        self._approve_btn.set_visible(verdicts)
        self._request_btn.set_visible(verdicts)
        self._comment_btn.set_tooltip_text(_("Comment on {slug}").format(slug=pr.slug))
        self._approve_btn.set_tooltip_text(_("Approve {slug}").format(slug=pr.slug))
        self._request_btn.set_tooltip_text(
            _("Request changes on {slug}").format(slug=pr.slug)
        )
        self._sync_claude(pr)
        self._sync_buttons()

    def _sync_claude(self, pr: PullRequest) -> None:
        """Point the Claude button at whichever of its two jobs this PR is in
        want of — and hide it when neither is.

        Someone waiting on a reply is what the button is most often for, and
        that one is the session's work: it types the COMMENTS prompt into the
        terminal, greyed with the reason whenever the session can't take a
        prompt right now. With nobody waiting, the useful ask is the other
        direction — a review, which lives on the PR as `@claude review` and so
        goes through gh rather than the session (practions.review_action), and
        needs no terminal at all.

        Neither applies to a settled PR, and the review doesn't apply while
        Claude's own review is still the newest thing here — the menu's rule
        (see practions.actions_for), for the same reason: asking twice under
        an unanswered answer is the app repeating itself.
        """
        self._claude_key = ""
        if pr.state not in practions.LIVE:
            self._reply_wrap.set_visible(False)
            return
        if pr.awaiting_reply:
            prompt = practions.COMMENTS_PROMPT.format(number=pr.number)
            block = self._host_factory().prompt_block()
            self._claude_key = practions.COMMENTS
            self._claude_label.set_label(_("Address comments"))
            self._reply_btn.set_sensitive(not block)
            tooltip = _("Send “{prompt}” to this session").format(prompt=prompt)
            self._reply_wrap.set_tooltip_text(
                "\n".join(part for part in (tooltip, block) if part)
            )
            self._reply_wrap.set_visible(True)
            return
        if pr.claude_had_the_last_word:
            self._reply_wrap.set_visible(False)
            return
        action = practions.review_action(pr)
        self._claude_key = practions.REVIEW
        self._claude_label.set_label(_("Request review"))
        self._reply_btn.set_sensitive(True)  # gh's business; no session needed
        self._reply_wrap.set_tooltip_text(action.tooltip)
        self._reply_wrap.set_visible(True)

    def peek_text(self) -> str:
        """What the comment box holds, left where it is."""
        return self._body()

    def _body(self) -> str:
        buffer = self._text.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

    def _sync_buttons(self) -> None:
        has_body = bool(self._body().strip())
        self._comment_btn.set_sensitive(has_body)
        self._request_btn.set_sensitive(has_body)

    def _on_key(self, _controller, keyval: int, _keycode: int, state) -> bool:
        # Ctrl+Enter comments, as on GitHub itself; a bare Enter stays a newline.
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and state & Gdk.ModifierType.CONTROL_MASK:
            if self._comment_btn.get_sensitive():
                self._post(self._comment_btn, _("Comment"), remoteprs.comment)
            return Gdk.EVENT_STOP
        return Gdk.EVENT_PROPAGATE

    def _on_claude(self, *_args) -> None:
        pr = self._pr
        if pr is None:
            return
        if self._claude_key == practions.REVIEW:
            # Posted on the PR, not typed at the session — and the box keeps
            # whatever is in it: asking for a review isn't sending a comment.
            self._post(
                self._reply_btn,
                _("Request review"),
                lambda pr, _body: remoteprs.perform(practions.REVIEW, pr),
                clear=False,
            )
            return
        host = self._host_factory()
        if host.prompt_block():  # sampled again: sync was a fetch ago
            return
        host.send_prompt(practions.COMMENTS_PROMPT.format(number=pr.number))

    def _post(
        self,
        button: _BusyButton,
        label: str,
        run: Callable[[PullRequest, str], str | None],
        clear: bool = True,
    ) -> None:
        """Run one write call off the main loop, the composer held insensitive
        and *button* spinning until it lands. *label* is the button's own word,
        for the failure dialog's heading; *clear* is whether landing it empties
        the box — true for everything that posts what was typed there, false
        for the calls that only happen to be run from the same row."""
        pr = self._pr
        if pr is None or self._posting:
            return
        body = self._body().strip()
        self._posting = True
        self.set_sensitive(False)
        self._busy_btn = button
        button.set_busy(True)
        landed = _until_landed(self, self._landed)

        def work() -> None:
            try:
                error = run(pr, body)
            except Exception:  # a text box must never take the app down
                log.debug("prview: posting to %s failed", pr.url, exc_info=True)
                error = _("Collins couldn't run that action.")
            GLib.idle_add(landed, label, error, clear, priority=GLib.PRIORITY_DEFAULT)

        threading.Thread(target=work, name="pr-post", daemon=True).start()

    def _landed(self, label: str, error: str | None, clear: bool) -> bool:
        if error:
            self._release()  # nothing is re-reading the page: let go here
            root = self.get_root()
            if root is not None:
                dialogs.error_dialog(root, _("{action} failed").format(action=label), error)
            return GLib.SOURCE_REMOVE
        if clear:
            self._text.get_buffer().set_text("")  # posted: the box has done its job
        # Still spinning, still held: _on_posted re-reads the PR, and the
        # word this posted only shows up in the timeline when that lands.
        self._holding = True
        self._on_posted()
        return GLib.SOURCE_REMOVE

    def settled(self) -> None:
        """The page's re-read has landed (or gave up): the pressed button
        takes its word back and the composer goes live again. Only a read this
        composer is waiting on releases it — any other fetch may land while a
        post of its own is still in flight."""
        if self._holding:
            self._release()

    def _release(self) -> None:
        self._holding = False
        self._posting = False
        self.set_sensitive(True)
        if self._busy_btn is not None:
            self._busy_btn.set_busy(False)
            self._busy_btn = None


class _ThreadCard(Gtk.Box):
    """One review thread as a card: where it anchors, who said what, and the
    thread's write half.

    The header names the anchor (``path:line`` — the line is GitHub's, gone
    when the code moved on) with an Outdated pill when it did; a resolved
    thread collapses whole behind an expander wearing a green Resolved pill,
    the way GitHub folds them. Under the comments sit Reply — a composer
    behind a revealer, posting through `practions.reply_in_thread` — and
    Resolve/Unresolve. One press, one mutation: the card holds insensitive
    with the pressed button spinning in place of its own word until the answer
    lands *and* the page's re-read behind it has (`settled`) — usually the
    read that replaces this card with one saying the new thing. A failure
    comes back as gh's own sentence with the text kept, released on the spot
    since no read is coming; success hands off to the page's posted path,
    which re-reads everything. A fetch that says the thread changed swaps
    its card for a new one (and each thread gets one per view), so the
    per-thread state lives in the page's containers rather than in this
    widget — the reply draft in *drafts* and the in-flight guard in *busy*,
    both keyed by thread id: the composer's own lesson, thread-sized, with
    the guard held where a twin card in the other view (or the card a
    mid-flight fetch swapped in) checks it too.
    """

    def __init__(
        self,
        thread: prdetail.PrThread,
        pr: PullRequest,
        drafts: dict[str, str],
        busy: set[str],
        on_posted: Callable[[], None],
        images: bool = False,
        scheme: GtkSource.StyleScheme | None = None,
        refs: mdblocks.RepoContext | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class("pr-card")
        self._thread = thread
        self._pr = pr
        self._drafts = drafts
        self._busy = busy
        self._on_posted = on_posted
        self._posting = False
        # The button whose press is in flight — the one wearing the spinner.
        self._busy_btn: _BusyButton | None = None
        # Whether this card is waiting on the page's re-read of a mutation of
        # its own — what `settled` may release (see the composer's twin flag).
        self._holding = False

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, hexpand=True)
        anchor = thread.path if thread.line is None else f"{thread.path}:{thread.line}"
        where = Gtk.Label(label=anchor, xalign=0.0, hexpand=True)
        where.add_css_class("caption-heading")
        where.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        where.set_tooltip_text(anchor)
        header.append(where)
        if thread.is_outdated:
            outdated = Gtk.Label(label=_("Outdated"))
            outdated.add_css_class("caption")
            outdated.add_css_class("dim-label")
            outdated.set_tooltip_text(_("The code this thread commented on has changed"))
            header.append(outdated)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for comment in thread.comments:
            block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            block.append(_byline(comment.author, comment.created_at, url=comment.url))
            block.append(_body_label(comment.body, images, comment.url or pr.url, scheme, refs))
            body.append(block)
        body.append(self._write_row())
        body.append(self._reply_editor())

        if thread.is_resolved:
            check = Gtk.Image.new_from_icon_name("check-circle-fill-symbolic")
            check.set_pixel_size(prmenu.MERGED_ICON_PX)
            check.add_css_class("pr-checks-passed")
            resolved = Gtk.Label(label=_("Resolved"))
            resolved.add_css_class("caption")
            resolved.add_css_class("pr-checks-passed")
            header.append(check)
            header.append(resolved)
            expander = Gtk.Expander(label_widget=header)
            expander.set_expanded(False)
            body.set_margin_top(6)
            expander.set_child(body)
            self.append(expander)
        else:
            self.append(header)
            self.append(body)

        draft = drafts.get(thread.id, "")
        if draft:
            # A half-typed reply from before the rebuild: back where it was,
            # composer open.
            self._text.get_buffer().set_text(draft)
            self._reveal.set_reveal_child(True)
        self._sync_post()
        if thread.id in busy:
            # Built while this thread's mutation is still in flight (a fetch
            # rebuilt the cards under it): look as held as the original did.
            self.set_sensitive(False)

    @property
    def thread_id(self) -> str:
        return self._thread.id

    def holds_reply(self, widget: Gtk.Widget) -> bool:
        """Whether *widget* is this card's reply editor, or something in it
        — the one part of a card a rebuild's twin can pick up where it was
        (see the page's `_park_focus`)."""
        return widget is self._reveal or widget.is_ancestor(self._reveal)

    def focus_reply(self) -> None:
        """Put the keyboard in the reply editor, if it came back open — where
        a rebuild found it on the card this one replaced."""
        if self._reveal.get_reveal_child():
            self._text.grab_focus()

    def _write_row(self) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        reply = Gtk.Button(label=_("Reply"))
        reply.add_css_class("flat")
        reply.set_tooltip_text(_("Reply in this thread"))
        weakly.connect(reply, "clicked", self._on_reply_toggled)
        row.append(reply)
        row.append(Gtk.Box(hexpand=True))
        resolved = self._thread.is_resolved
        self._resolve_btn = _BusyButton(label=_("Unresolve") if resolved else _("Resolve"))
        self._resolve_btn.add_css_class("flat")
        self._resolve_btn.set_tooltip_text(
            _("Reopen this thread") if resolved else _("Mark this thread resolved")
        )
        weakly.connect(self._resolve_btn, "clicked", self._set_resolved, not resolved, drop=True)
        row.append(self._resolve_btn)
        return row

    def _reply_editor(self) -> Gtk.Widget:
        self._text = Gtk.TextView()
        self._text.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._text.set_top_margin(6)
        self._text.set_bottom_margin(6)
        self._text.set_left_margin(8)
        self._text.set_right_margin(8)
        weakly.connect(self._text.get_buffer(), "changed", self._on_draft_changed)
        keys = Gtk.EventControllerKey()
        weakly.connect(keys, "key-pressed", self._on_key)
        self._text.add_controller(keys)
        entry = Gtk.ScrolledWindow(child=self._text)
        entry.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        entry.set_has_frame(True)
        entry.set_min_content_height(48)
        entry.set_max_content_height(160)
        entry.set_propagate_natural_height(True)
        self._height_hold = growbox.HeightHold(self._text, entry, 48, 160)
        self._post_btn = _BusyButton(label=_("Post reply"))
        self._post_btn.add_css_class("suggested-action")
        weakly.connect(self._post_btn, "clicked", self._post_reply, drop=True)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.append(Gtk.Box(hexpand=True))
        buttons.append(self._post_btn)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.append(entry)
        box.append(buttons)
        self._reveal = Gtk.Revealer(child=box)
        self._reveal.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        return self._reveal

    def _on_reply_toggled(self, *_args) -> None:
        show = not self._reveal.get_reveal_child()
        self._reveal.set_reveal_child(show)
        if show:
            self._text.grab_focus()

    def _on_draft_changed(self, *_args) -> None:
        self._drafts[self._thread.id] = self._body()
        self._sync_post()

    def _body(self) -> str:
        buffer = self._text.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

    def _sync_post(self) -> None:
        self._post_btn.set_sensitive(bool(self._body().strip()))

    def _on_key(self, _controller, keyval: int, _keycode: int, state) -> bool:
        # Ctrl+Enter posts, as in the page's own composer.
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and state & Gdk.ModifierType.CONTROL_MASK:
            if self._post_btn.get_sensitive():
                self._post_reply()
            return Gdk.EVENT_STOP
        return Gdk.EVENT_PROPAGATE

    def _post_reply(self) -> None:
        body = self._body().strip()
        if not body:
            return
        # What runs on the worker holds values, never the card.
        self._post(
            self._post_btn,
            _("Reply"),
            partial(remoteprs.reply_in_thread, self._pr, self._thread.id, body),
            sent_draft=True,
        )

    def _set_resolved(self, resolved: bool) -> None:
        self._post(
            self._resolve_btn,
            _("Resolve") if resolved else _("Unresolve"),
            partial(remoteprs.set_thread_resolved, self._pr, self._thread.id, resolved),
        )

    def _post(
        self,
        button: _BusyButton,
        label: str,
        run: Callable[[], str | None],
        sent_draft: bool = False,
    ) -> None:
        """One thread mutation off the main loop, this card held insensitive
        and *button* spinning until it lands. *label* is the button's own word,
        for the failure dialog's heading; *sent_draft* says success should
        clear the reply."""
        if self._posting or self._thread.id in self._busy:
            return  # this card, its twin in the other view, or a rebuilt copy
        self._posting = True
        self._busy.add(self._thread.id)
        self.set_sensitive(False)
        self._busy_btn = button
        button.set_busy(True)
        landed, url = _until_landed(self, self._landed), self._pr.url

        def work() -> None:
            try:
                error = run()
            except Exception:  # a card must never take the app down
                log.debug("prview: thread action on %s failed", url, exc_info=True)
                error = _("Collins couldn't run that action.")
            GLib.idle_add(landed, label, error, sent_draft, priority=GLib.PRIORITY_DEFAULT)

        threading.Thread(target=work, name="pr-thread-post", daemon=True).start()

    def _landed(self, label: str, error: str | None, sent_draft: bool) -> bool:
        self._posting = False
        # Out of the shared set as soon as gh answers, whether or not this
        # card is still holding: the set is the guard on the call, and a copy
        # of this card that a mid-flight fetch orphaned would never come back
        # to clear it — the thread would be locked for the rest of the page.
        self._busy.discard(self._thread.id)
        if error:
            self._release()  # nothing is re-reading the page: let go here
            root = self.get_root()
            if root is not None:
                dialogs.error_dialog(root, _("{action} failed").format(action=label), error)
            return GLib.SOURCE_REMOVE
        # Still spinning, still held: _on_posted re-reads the PR, and this
        # card only says what it did once that read lands (see `settled`).
        self._holding = True
        if sent_draft:
            self._text.get_buffer().set_text("")
            self._drafts.pop(self._thread.id, None)  # after set_text re-added it
        self._on_posted()
        return GLib.SOURCE_REMOVE

    def settled(self) -> None:
        """The page's re-read has landed (or gave up): the pressed button
        takes its word back and the card goes live again. A successful
        mutation usually replaces this card outright — this is what happens
        when the read that would have replaced it failed."""
        if self._holding:
            self._release()

    def _release(self) -> None:
        self._holding = False
        self.set_sensitive(True)
        if self._busy_btn is not None:
            self._busy_btn.set_busy(False)
            self._busy_btn = None


def _byline(
    author: str,
    created_at: str,
    url: str = "",
    trailing: list[Gtk.Widget] | None = None,
) -> Gtk.Widget:
    """A card's byline: avatar, author, age (absolute stamp in the tooltip),
    then any *trailing* widgets — a review's verdict rides there. With a
    *url*, the age is a link to the entry on GitHub."""
    byline = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    face = avatars.avatar(author, _AVATAR_PX)
    face.set_valign(Gtk.Align.CENTER)
    byline.append(face)
    who = Gtk.Label(label=author or _("unknown"), xalign=0.0)
    who.add_css_class("caption-heading")
    byline.append(who)
    if url:
        escaped = GLib.markup_escape_text(url)
        when = Gtk.Label(xalign=0.0)
        when.set_markup(
            f'<a href="{escaped}">{GLib.markup_escape_text(format_relative(created_at))}</a>'
        )
    else:
        when = Gtk.Label(label=format_relative(created_at), xalign=0.0)
    when.add_css_class("caption")
    when.add_css_class("dim-label")
    when.set_tooltip_text(format_timestamp(created_at))
    byline.append(when)
    byline.append(Gtk.Box(hexpand=True))
    for widget in trailing or []:
        byline.append(widget)
    return byline


def _card(
    author: str,
    created_at: str,
    url: str = "",
    trailing: list[Gtk.Widget] | None = None,
) -> Gtk.Box:
    """One conversation card: a byline, then whatever the caller appends."""
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    card.add_css_class("pr-card")
    card.append(_byline(author, created_at, url=url, trailing=trailing))
    return card


def _folded_body(
    text: str,
    images: bool = False,
    page_url: str = "",
    scheme: GtkSource.StyleScheme | None = None,
    refs: mdblocks.RepoContext | None = None,
) -> Gtk.Widget:
    """The description's body, folded to `_FOLD_LINES` lines behind "Show
    more" — a long description shouldn't push the conversation off screen.

    A body that plainly fits the fold comes back without a toggle at all.
    The expanded half is `_body_label`, so a pathological body keeps the
    render cap's own second "Show more" step. The preview is truncated
    *content*, not just an ellipsized label: `set_lines` is Pango's negative
    height, a per-paragraph cap, so on a many-paragraph body the label alone
    would show six lines of every paragraph. The line cap stays on as the
    bound for the other shape — one huge paragraph.

    The one thing the fold never hides is every picture: a preview carries
    the body's first image row even when the text ran out of budget before
    reaching it (`keep_first_image`). A description whose screenshots all
    sat behind "Show more" would have made rendering them pointless for
    exactly the bodies this is for.
    """
    segments, fill = _segments(text, images, page_url, scheme, refs)
    preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
    if fill(preview, segments, _FOLD_CHARS, _FOLD_LINES, preview=True):
        return preview
    return _fold(preview, _body_widget(segments, fill))


class _Fold(Gtk.Box):
    """*preview* over a "Show more" toggle that swaps it for *full* — the
    step a description and a long Checks list both take, so the two fold
    the same way: one flat button, the word and a caret, that turns into
    "Show less" once the whole thing is out.

    A widget of its own so that whether it is open can be read and carried:
    a fetch that changes the description — or grows the Checks list past
    the cap — builds a new fold, and one that came back closed over a body
    the reader had just opened is the refresh taking something from them
    (see the module's note on patching).
    """

    __gtype_name__ = "CollinsPrFold"

    def __init__(self, preview: Gtk.Widget, full: Gtk.Widget) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._preview = preview
        self._full = full
        self._word = Gtk.Label(label=_("Show more"))
        self._caret = Gtk.Image.new_from_icon_name("pan-down-symbolic")
        inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        inner.append(self._word)
        inner.append(self._caret)
        toggle = Gtk.Button(child=inner)
        toggle.add_css_class("flat")
        toggle.set_halign(Gtk.Align.START)
        weakly.connect_fn(toggle, "clicked", self, lambda fold, _b: fold.set_expanded(not fold.expanded))
        full.set_visible(False)
        self.append(preview)
        self.append(full)
        self.append(toggle)

    @property
    def expanded(self) -> bool:
        return self._full.get_visible()

    def set_expanded(self, expanded: bool) -> None:
        self._full.set_visible(expanded)
        self._preview.set_visible(not expanded)
        self._word.set_label(_("Show less") if expanded else _("Show more"))
        self._caret.set_from_icon_name("pan-up-symbolic" if expanded else "pan-down-symbolic")


def _fold(preview: Gtk.Widget, full: Gtk.Widget) -> _Fold:
    """See `_Fold`."""
    return _Fold(preview, full)


def _body_label(
    text: str,
    images: bool = False,
    page_url: str = "",
    scheme: GtkSource.StyleScheme | None = None,
    refs: mdblocks.RepoContext | None = None,
) -> Gtk.Widget:
    """A markdown body as selectable wrapped text — with the images it
    embeds rendered in place when *images* is on (the `pr_inline_images`
    setting; off, an image stays the alt-text link md_to_pango makes of
    it). Past the render cap the rest waits behind "Show more" (the whole
    text is already bounded by prdetail; this cap is about Pango layout
    cost, which the main loop pays). *page_url* is the body's own place on
    GitHub — the comment's anchor, or the PR — where a capped table's
    "more" link leads; *scheme* is the style scheme its code blocks wear
    (the page's, the one its diff buffers wear too); *refs* is the
    repository its ``#123`` / ``@user`` / commit references link into
    (`PrViewPage._refs`; None leaves them text)."""
    return _body_widget(*_segments(text, images, page_url, scheme, refs))


# The body renderer, lent out: the git page's commit card draws a commit
# message's body the way this page draws a PR body (commitcard.py) — whole,
# behind a handle of the card's own.
body_label = _body_label


def _segments(
    text: str,
    images: bool,
    page_url: str = "",
    scheme: GtkSource.StyleScheme | None = None,
    refs: mdblocks.RepoContext | None = None,
) -> tuple[list, Callable]:
    """A body as the list its renderer walks and the walker for it: the
    block tree with `_fill_blocks` when the block layer parses it, else
    the regex pipeline's segments with `_fill_body` — the fallback ladder's
    first two rungs (a missing markdown-it, then a body it refuses; the
    third is per label, in `_set_md`). The two shapes never mix in one
    call."""
    if mdblocks.available():
        try:
            blocks = mdblocks.parse_blocks(text, images=images, refs=refs)
            return blocks, partial(_fill_blocks, page_url=page_url, scheme=scheme, refs=refs)
        except Exception as exc:  # noqa: BLE001 — this body alone falls back
            log.debug("block parse failed, body falls back to the regex renderer: %s", exc)
    return (split_body(text) if images else [text]), _fill_body


def _body_widget(segments: list, fill: Callable | None = None) -> Gtk.Widget:
    """Every segment that fits the render cap, and a "Show more" for the
    rest. Split out from `_body_label` because the fold's expanded half is
    this same widget over the same already-split segments."""
    fill = fill or _fill_body
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
    if fill(box, segments, _RENDER_CAP, None):
        return box
    more = Gtk.Button(label=_("Show more"))
    more.add_css_class("flat")
    more.set_halign(Gtk.Align.START)

    def show_all(button: Gtk.Button) -> None:
        child = box.get_first_child()
        while child is not None:
            box.remove(child)
            child = box.get_first_child()
        fill(box, segments, None, None)
        button.set_visible(False)

    more.connect("clicked", show_all)
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    outer.append(box)
    outer.append(more)
    return outer


def _fill_body(
    box: Gtk.Box,
    segments: list,
    chars: int | None,
    lines: int | None,
    preview: bool = False,
    keep_first_image: bool = True,
) -> bool:
    """Append the segments that fit *chars*/*lines* to *box*; return whether
    all of them did.

    Budgets are spent as the segments are walked, so what a reader gets is
    the front of the body rather than a sample of it. An image row spends
    `_IMAGE_FOLD_LINES` of the line budget — a picture is worth several
    lines of a preview's height, and a body that opens with five of them
    shouldn't unfold itself by being mostly pictures.
    """
    spent = False  # budgets exhausted; from here only a first image may pass
    shown_image = False
    complete = True
    for segment in segments:
        if isinstance(segment, tuple):
            if spent and not (keep_first_image and not shown_image):
                complete = False
                continue
            box.append(_image_row(segment))
            shown_image = True
            if lines is not None:
                lines -= _IMAGE_FOLD_LINES
                spent = spent or lines <= 0
            continue
        if spent:
            complete = False
            continue
        head, whole = body_head(segment, chars, lines)
        label = Gtk.Label(xalign=0.0, selectable=True, wrap=True, hexpand=True)
        label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        if preview and not whole:
            # The backstop for the shape a character budget can't size: the
            # cut paragraph's front wraps to however many lines the panel's
            # width makes of it. Only on the cut segment — a label that holds
            # all its text must not ellipsize, or a body that fits the fold
            # in a narrow panel would hide its tail with no "Show more" to
            # press.
            label.set_lines(_FOLD_LINES)
            label.set_ellipsize(Pango.EllipsizeMode.END)
        # rstrip: an "…" after a kept blank line would render as its own line.
        _set_md(label, head if whole else head.rstrip() + "…")
        box.append(label)
        if not whole:
            spent = True
            complete = False
            continue
        if chars is not None:
            chars -= len(segment)
            spent = spent or chars <= 0
        if lines is not None:
            lines -= segment.count("\n") + 1
            spent = spent or lines <= 0
    return complete


def _fill_blocks(
    box: Gtk.Box,
    blocks: list,
    chars: int | None,
    lines: int | None,
    preview: bool = False,
    keep_first_image: bool = True,
    page_url: str = "",
    scheme: GtkSource.StyleScheme | None = None,
    refs: mdblocks.RepoContext | None = None,
) -> bool:
    """`_fill_body` over mdblocks' tree: append the blocks that fit
    *chars*/*lines* to *box*; return whether all of them did. *page_url*
    reaches the widgets that link back to GitHub (a capped table's rest);
    *scheme* the code blocks' GtkSource views; *refs* the re-render of a
    cut paragraph, so its references link as the whole one's did.

    Same walk, same budgets, same rules — spent front to back, an image
    row costing `_IMAGE_FOLD_LINES`, the first picture always kept — with
    each block costing its estimated lines (`mdblocks.line_cost`). The
    paragraph that overruns the budget is cut on its source with
    `body_head` (a word boundary, never inside an inline span), the front
    re-rendered through the same inline walker, and that label alone gets
    the `set_lines` + ellipsize backstop and a trailing …. A list or a
    table that overruns shows the items or rows that fit
    (`mdblocks.cut_block`); any other block that doesn't fit whole waits
    for "Show more".

    The widget budget (`mdwidgets.Budget`) is the third bound, on layout:
    once it runs dry the blocks left become one plain label of their
    source — as many of them as the character and line budgets still
    allow, the rest waiting for "Show more" like any other block. Nothing
    is ever dropped: pressing it fills again with fresh budgets, and the
    tail past the widget budget is that same one label.
    """
    spent = False
    shown_image = False
    complete = True
    budget = mdwidgets.Budget()
    for index, block in enumerate(blocks):
        if budget.left <= 0:
            if not spent:
                rest, chars, lines, whole = _rest_head(blocks[index:], chars, lines)
                if rest:
                    box.append(mdwidgets.plain_label(rest))
                complete = complete and whole
            else:
                complete = False
            break
        if isinstance(block, mdblocks.ImageRow):
            if spent and not (keep_first_image and not shown_image):
                complete = False
                continue
            budget.take()
            box.append(_image_row(block.images))
            shown_image = True
            if lines is not None:
                lines -= _IMAGE_FOLD_LINES
                spent = spent or lines <= 0
            continue
        if spent:
            complete = False
            continue
        if isinstance(block, mdblocks.Text):
            head, whole = body_head(block.source, chars, lines)
            if whole:
                label = mdwidgets.text_label(block.markup, block.source)
            else:
                # rstrip: an "…" after a kept blank line would render as
                # its own line. The cut front re-parses as inline markdown
                # (body_head backed the cut out of any span it would split).
                label = mdwidgets.text_label(
                    _cut_markup(head.rstrip(), refs) + "…", head.rstrip() + "…"
                )
                if preview:
                    # The backstop for the shape a character budget can't
                    # size: the cut paragraph wraps to however many lines
                    # the panel's width makes of it. Only on the cut label —
                    # one holding all its text must not ellipsize, or a body
                    # that fits the fold in a narrow panel would hide its
                    # tail with no "Show more" to press.
                    label.set_lines(_FOLD_LINES)
                    label.set_ellipsize(Pango.EllipsizeMode.END)
            budget.take()
            box.append(label)
            if not whole:
                spent = True
                complete = False
                continue
            cost = mdblocks.line_cost(block, _IMAGE_FOLD_LINES)
        else:
            cost = mdblocks.line_cost(block, _IMAGE_FOLD_LINES)
            if (chars is not None and len(block.source) > chars) or (
                lines is not None and cost > lines
            ):
                # A list or a table gets the paragraph's treatment: its
                # front — the items or rows that fit — shows, the rest
                # waits for "Show more". Any other block waits whole.
                front = mdblocks.cut_block(block, chars, lines)
                if front is not None:
                    box.append(
                        mdwidgets.build_one(front, budget, _image_row, page_url=page_url, scheme=scheme)
                    )
                spent = True
                complete = False
                continue
            box.append(
                mdwidgets.build_one(block, budget, _image_row, page_url=page_url, scheme=scheme)
            )
        if chars is not None:
            chars -= len(block.source)
            spent = spent or chars <= 0
        if lines is not None:
            lines -= cost
            spent = spent or lines <= 0
    return complete


def _rest_head(
    blocks: list, chars: int | None, lines: int | None
) -> tuple[str, int | None, int | None, bool]:
    """The front of *blocks* that fits *chars*/*lines* as one source text,
    the budgets left after it, and whether every block fit — the shape
    the tail past the widget budget takes (whole blocks only: a plain
    label of half a table is no better than none)."""
    taken: list = []
    whole = True
    for block in blocks:
        cost = mdblocks.line_cost(block, _IMAGE_FOLD_LINES)
        if (chars is not None and len(block.source) > chars) or (
            lines is not None and cost > lines
        ):
            whole = False
            break
        taken.append(block)
        if chars is not None:
            chars -= len(block.source)
        if lines is not None:
            lines -= cost
    return mdwidgets.rest_source(taken), chars, lines, whole


def _cut_markup(head: str, refs: mdblocks.RepoContext | None = None) -> str:
    """The cut front of a paragraph as markup — through the block layer's
    inline walker, or escaped plain text if it refuses (the ladder's last
    rung, per label)."""
    try:
        return mdblocks.render_inline(head, refs)
    except Exception as exc:  # noqa: BLE001
        log.debug("inline re-render failed: %s", exc)
        return GLib.markup_escape_text(head)


def _image_row(row: tuple) -> Gtk.Widget:
    """One row of body images. Images the body kept on one line stay on one
    line here (a badge strip, a before/after pair); each still shrinks on
    its own, so a narrow panel scales them down rather than clipping."""
    if len(row) == 1:
        return bodyimages.image(row[0])
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    for entry in row:
        box.append(bodyimages.image(entry))
    return box


# Lent out like `body_label`: the editor's Markdown preview (mdpreview.py).
image_row = _image_row


def _heading(text: str) -> Gtk.Label:
    """A column's section heading."""
    label = Gtk.Label(label=text, xalign=0.0)
    label.add_css_class("caption-heading")
    return label


def _dim(text: str) -> Gtk.Label:
    """A column's nothing-here note, in its place."""
    label = Gtk.Label(label=text, xalign=0.0)
    label.add_css_class("dim-label")
    return label


def _placeholder(text: str) -> Gtk.Label:
    """A whole view's nothing-here note, centered under some air."""
    label = Gtk.Label(label=text)
    label.add_css_class("dim-label")
    label.set_margin_top(24)
    return label


def _count_label(text: str, css_class: str) -> Gtk.Label:
    """A +n/−n caption in the checks-passed green or checks-failed red."""
    label = Gtk.Label(label=text)
    label.add_css_class("caption")
    label.add_css_class(css_class)
    return label


# The text-scale provider all PR pages share, display-wide: a provider added
# to one widget's style context styles that widget alone in GTK4, so the only
# way a scale can cascade through a page is a display rule keyed off the
# page's css class. Bounds keep a corrupt setting from rendering the page
# unreadable or absurd.
_FONT_SCALE_MIN = 50
_FONT_SCALE_MAX = 300
_font_provider: Gtk.CssProvider | None = None
_font_scale = 0  # percent last loaded into the provider


def _apply_font_scale(display: Gdk.Display, percent: object) -> None:
    """Load the pr_font_scale setting into the shared display provider.

    Idempotent per value — every page calls this on every settings fan-out.
    Font-size percentages compound through CSS inheritance, so scaling the
    page root scales every label, text view and diff buffer while captions
    keep their relative smallness; buttons and menus get the inverse scale,
    canceling back to the app size — verdicts and menu rows shouldn't grow
    with reading text (and are how the page is asked to *stop* being big).
    The inverse is taken once on the way down: a popover hung on a button
    (a stack node's) and a button inside a popover would each take it
    again, and a button in a popover on a button came out at a little
    over half the app's size, so those two stay at what they inherit.
    """
    global _font_provider, _font_scale
    try:
        percent = int(percent)  # settings files are user-editable text
    except (TypeError, ValueError):
        percent = 100
    percent = min(max(percent, _FONT_SCALE_MIN), _FONT_SCALE_MAX)
    if percent == _font_scale:
        return
    if _font_provider is None:
        _font_provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(
            display, _font_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
    _font_scale = percent
    # Check rows are content that happens to be clickable (the row is the
    # link), so they keep the reading scale — else a linked check would
    # render smaller than a linkless one right below it.
    inverse = 100.0 * 100.0 / percent
    _font_provider.load_from_string(
        f".pr-view-page {{ font-size: {percent}%; }}\n"
        f".pr-view-page button:not(.pr-check-row), .pr-view-page popover"
        f" {{ font-size: {inverse:.2f}%; }}\n"
        ".pr-view-page button:not(.pr-check-row) popover,"
        " .pr-view-page popover button:not(.pr-check-row)"
        " { font-size: 100%; }\n"
    )


def _set_md(label: Gtk.Label, text: str) -> None:
    """Markdown onto a label. md_to_pango answers with well-formed markup or
    the escaped plain text — never something the label refuses. That is the
    only fallback there can be: GTK 4's set_markup does not raise on bad
    markup, it warns and leaves the label blank, so a try/except here
    guarded nothing (a PR description once vanished exactly that way)."""
    label.set_markup(md_to_pango(text, links=True))
