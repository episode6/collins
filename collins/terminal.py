# Modified from the original agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
# fork. Last modified: 2026-12-28. Full change history: git log for this file.

"""A tab hosting a VTE terminal running the user's shell with an agent CLI inside."""

from __future__ import annotations

import logging
import shlex
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Vte", "3.91")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango, Vte  # noqa: E402

from . import (  # noqa: E402
    apilink,
    apppicker,
    attachpanel,
    attachrecords,
    checkouts,
    clientsession,
    composerkeys,
    contextmenu,
    dialogs,
    dropimages,
    editor,
    editorfiles,
    footerapps,
    gitloads,
    keybindings,
    keymap,
    modelmenu,
    newchat,
    panelhistory,
    panellayout,
    panelsizing,
    prmenu,
    ptyclient,
    quitrules,
    reachchip,
    reachstatus,
    remotediffs,
    remotefiles,
    remoteprs,
    remoteuploads,
    sandboxchip,
    sandboxstatus,
    themes,
    transcriptlinks,
    vtekeys,
    weakly,
)
from .api import protocol  # noqa: E402
from .api.protocol import RequestRefused  # noqa: E402
from .claudemodels import short_name  # noqa: E402
from .clientsession import ClientSession  # noqa: E402
from .composer import ComposerPage, ComposerView  # noqa: E402
from .copylabel import copy_tooltip, enable_copy_on_click  # noqa: E402
from .flash import flash  # noqa: E402
from .formatting import display_path  # noqa: E402
from .gitinfo import (  # noqa: E402
    change_summary,
    current_branch,
    github_url,
    has_changes,
    parent_branch,
    repo_root,
)
from .gitpage import ICON as GIT_PAGE_ICON  # noqa: E402
from .gitpage import GitPage  # noqa: E402
from .i18n import _, ngettext  # noqa: E402
from .lightbox import show_image  # noqa: E402
from .linkpatterns import (  # noqa: E402
    FILE_PATTERN,
    STITCH_URL_ROWS,
    URL_PATTERN,
    Exists,
    bare_names_pattern,
    resolve_file_reference,
    resolve_wrapped_reference,
    resolve_wrapped_url,
    scheme_is_remote_safe,
    token_at_column,
    uri_scheme,
)
from .localterminal import LocalTerminal  # noqa: E402
from .newchatview import NewChatView  # noqa: E402
from .panedsizer import PanedSizer  # noqa: E402
from .paneldock import PanelDock  # noqa: E402
from .panelstrip import PanelStrip  # noqa: E402
from .providers import (  # noqa: E402
    EnteredPrompt,
    Provider,
    get_provider,
)
from .prstatus import (  # noqa: E402
    PullRequest,
    describe,
    from_records,
    known,
    parse_pr_url,
    to_records,
)
from .prview import PrViewPage  # noqa: E402
from .service.session import agent_environment, bracketed_paste  # noqa: E402
from .shellinput import shell_command  # noqa: E402

# What a prompt is wrapped in when it must land as one paste (see
# Session.inject_prompt_unfocused); kept under its old name here for the
# checks that test its sanitizing directly.
_bracketed_paste = bracketed_paste
_PR_REFRESH_ICON_PX = 12  # the refresh button sits with them, not above them
_PR_CHIP_SPACING = 8  # between chips; their own parts sit 4 apart
# How long a coming-back-into-view refresh (window refocused, tab selected)
# vouches for the chips before another one is allowed to hit `gh` again.
# Focus comes and goes much faster than CI does — alt-tabbing past the window
# must not turn into a flurry of subprocesses.
_PR_FOCUS_REFRESH_MIN_US = 10 * 1_000_000
# How long an auto-opened PR page waits for the arrival that prompted it to
# finish laying out (see _on_hub_pr_attached). Long enough to be a different
# frame from the chip that just appeared, short enough to read as "and the
# page opened".
_PR_PAGE_SETTLE_MS = 250
# And how long the attachments panel waits after a tab is shown before asking
# whether there is room for it beside the terminal (see
# TerminalTab._consider_attachments_dock): a tab that has just been switched
# to measures 0 until the frame that allocates it, and a width of 0 has room
# for nothing.
_ATTACH_ROOM_SETTLE_MS = 250

# PCRE2 flags for the find bar: multiline, case-insensitive.
_PCRE2_CASELESS = 0x00000008
_PCRE2_MULTILINE = 0x00000400
_SEARCH_FLAGS = _PCRE2_CASELESS | _PCRE2_MULTILINE

# Adw.Clamp's maximum-size when "terminal_max_width" is 0 (no limit): larger
# than any real window, so the clamp never actually constrains the terminal.
_UNLIMITED_CLAMP_WIDTH = 1_000_000
# How long the CLI's side panel has to stay gone before the room made for it is
# taken back: a repaint can miss it for a moment, and each change of width is
# another repaint.
_SIDE_PANEL_GONE_MS = 400

# The cwd tick (service.session.CWD_POLL_MS): the footer's branch and the
# git page's freshness check ride it on the client, over the agent's cwd
# the service's own poll publishes (PR-1.12a).
_CWD_TICK_MS = 2000



_log = logging.getLogger(__name__)


def _pty_unknown(refusal: RequestRefused) -> bool:
    """Whether a refusal says the service no longer has the pty, as against
    the link being gone again. A prefix, since a service of an earlier build
    says which pty after the same words."""
    return refusal.error == protocol.ERROR_GONE and refusal.msgid.startswith(protocol.PTY_GONE_MSGID)


def _in_english(refusal: RequestRefused) -> str:
    """A refusal's sentence for the agent, untranslated; "" for one without."""
    try:
        return refusal.msgid.format_map(refusal.details)
    except (KeyError, IndexError, ValueError):
        return refusal.msgid




def _keeps_shells() -> bool:
    """Whether the service keeps a session's panel shells until the session is
    stopped or put away (`shells-kept`), and says which there are
    (`panel.list`). Without it a tab that goes ends its shells, as nothing else
    ever would."""
    return apilink.has(protocol.CAP_SHELLS) and apilink.has(protocol.CAP_SHELLS_KEPT)


def _pty_client(on_output, on_event):
    """A tab's or a panel shell's client of the service (spec §3.20): a
    `api.client.PtyClient` on the app's link (`apilink.current`; an e2e
    check driving the widget alone sets one of its own through
    scripts/e2e_service.py). Without a link there is no service to spawn
    on, which is a programming error, not a condition to fail soft on."""
    link = apilink.current()
    if link is None or not hasattr(link, "pty_client"):
        raise RuntimeError("no service link: the app's connection manager has not connected")
    return link.pty_client(on_output, on_event, ptyclient.device_name())


def _reach_client():
    """What this device lends sessions (`App.reach_client`), None with no
    app behind the widget (a check of a bare tab)."""
    return getattr(Gio.Application.get_default(), "reach_client", None)


def _reach_memory():
    """Which sessions this device goes on lending its network to
    (`App.reach_memory`), None as above."""
    return getattr(Gio.Application.get_default(), "reach_memory", None)


# The environment an agent tab's shell spawns with — the app's own plus the
# two declarations that coax the CLI's progress announcements out for VTE —
# is the session's now (service.session.agent_environment, which says why);
# kept under its old name for what refers to it.
_agent_tab_environment = agent_environment


def _service_term(theme_name: str | None, terminal: Vte.Terminal) -> dict:
    """The hello's ``term`` for *terminal*, drawn in *theme_name*: the
    colours the service answers the program's colour queries with (the
    session tab's and the panel shells' alike). No ``scheme``: the service
    answers the colour-scheme query from the background's luminance, as
    VTE does (`check_termstream_answers`), and VTE's Default theme is grey
    on black whatever the desktop's scheme."""
    term: dict = {"vte": Vte.get_major_version() * 10000 + Vte.get_minor_version() * 100}
    theme = themes.get_theme(theme_name)
    if theme is not None:
        term["fg"] = "#" + theme["fg"]
        term["bg"] = "#" + theme["bg"]
        palette = [f"#{c}" for c in theme.get("palette", ())]
        if len(palette) == 16:
            # What the service judges the box's dim ghost text against
            # (termscreen's tail_is_faint, PR-1.12a).
            term["palette"] = palette
    else:
        # VTE's defaults: the foreground it draws plain text in, the
        # background as it is drawn now.
        term["fg"] = "#c0c0c0"
        bg = terminal.get_color_background_for_draw()
        term["bg"] = f"#{round(bg.red * 255):02x}{round(bg.green * 255):02x}{round(bg.blue * 255):02x}"
    return term


def _setup_links(terminal: Vte.Terminal) -> _RootNameLinks:
    """Give links GNOME Terminal's behaviour: underline on hover, open on
    Ctrl+click.

    Covers three kinds of link a terminal shows: OSC 8 hyperlinks (what agent
    CLIs emit for file references — VTE ignores the escape entirely until
    allow-hyperlink is switched on), plain URLs in the output matched by regex
    the way GNOME Terminal matches them, and path-shaped file references
    (`collins/foo.py:12`) matched by a second regex and validated against the
    filesystem only at click time — VTE has no per-match callback, so the
    hover underline can't know whether the file exists, and since the
    filesystem is the service's the click is claimed on a candidate and
    resolved afterwards (D40): a candidate that resolves nowhere is
    swallowed, never handed to the terminal. Root-level files carry no slash, so the path
    grammar can't take them; _RootNameLinks keeps one more regex built from
    the names actually at the project root, so `README.md` underlines too.

    No regex can see past a newline the CLI itself wrote, so a reference too
    long for one row matches only in halves — each half underlining on its
    own. The click stitches them back together (_resolve_wrapped_at for
    paths, _resolve_wrapped_url_at for URLs) before deciding what it opens;
    when the geometry can't say, the session's transcript — which has the
    link unwrapped — is asked next (_resolve_from_transcript_at).

    Answers the bare names' half, whose end is the caller's to say (`retire`).
    """
    terminal.set_allow_hyperlink(True)
    tag_kinds: dict[int, str] = {}
    for pattern, kind in ((URL_PATTERN, "url"), (FILE_PATTERN, "file")):
        try:
            regex = Vte.Regex.new_for_match(
                pattern, len(pattern.encode()), _PCRE2_MULTILINE
            )
        except GLib.Error:
            continue  # VTE built without PCRE2: OSC 8 links still work
        tag = terminal.match_add_regex(regex, 0)
        terminal.match_set_cursor_name(tag, "pointer")
        tag_kinds[tag] = kind
    names = weakly.keep(terminal, _RootNameLinks(terminal, tag_kinds))

    def on_pressed(gesture: Gtk.GestureClick, _n_press, x: float, y: float) -> None:
        if not gesture.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK:
            return
        terminal = gesture.get_widget()
        kind = "url"
        uri = terminal.check_hyperlink_at(x, y)
        # An OSC 8 hyperlink carries its target in the escape sequence, whole
        # however the visible text wrapped; only regex matches read off the
        # screen can be a fragment of something longer.
        from_screen = uri is None
        if uri is None and tag_kinds:
            match, tag = terminal.check_match_at(x, y)
            if match is not None:
                kind = tag_kinds.get(tag, "url")
            uri = match
        # Everything the resolution reads off the widget is read here, on the
        # main loop; the resolution itself (`_click_target`) asks the
        # service whether a path is there and for the transcript's links
        # (§3.23), so it runs on a worker and the open lands when it is done.
        tab = terminal.get_ancestor(TerminalTab)
        roots = _reference_roots(terminal)
        screen = _screen_at(terminal, x, y)
        session_id = tab.session_id if tab is not None else None
        if not uri and screen is None:
            return
        if uri:
            # A candidate under the pointer is the click's, claimed before the
            # service answers: whether a path resolves is no longer known
            # here, so a candidate that resolves nowhere is swallowed instead
            # of falling through to the terminal. A click on no candidate at
            # all (the token under the pointer stands in) is left unclaimed.
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        # The click's number, taken here in click order: its resolution and
        # its stat land whenever they land (`_present_image`).
        number = tab.link_clicks.take() if tab is not None else 0
        remotefiles.off_main(
            lambda: _click_target(kind, uri, from_screen, screen, roots, session_id),
            weakly.fn(terminal, _on_click_resolved, number),
            name="link-click",
        )

    # Capture phase, so Ctrl+click opens the link even when the running app
    # has turned on mouse reporting (same trick as the context menu).
    click = Gtk.GestureClick(button=1)
    click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    click.connect("pressed", on_pressed)
    terminal.add_controller(click)
    return names


def _is_file_uri(uri: str) -> bool:
    """Whether *uri*'s scheme is `file`, however it is cased: `FILE:///…`
    is a file URI to GIO (and to `urlsplit`, which `path_from_file_uri`
    parses with), so a prefix test would let one past the local extras'
    gate and on to `Gtk.UriLauncher`."""
    return uri_scheme(uri) == "file"


def _launch_uri(terminal: Vte.Terminal, uri: str, click: int = 0) -> None:
    """Open a clicked link the way its scheme deserves (*click*: the
    click's number, see `_present_image`): a web or mail address on any
    client (`_launch_web`), anything else only on the service's machine
    (`_launch_local_uri`, PR-3.0 item 8)."""
    if uri.startswith("www."):
        uri = "http://" + uri  # the bare-host grammar's half of a URL
    if _is_file_uri(uri):
        # A file: URI (or OSC 8 file: hyperlink) behaves exactly like a
        # matched path reference — lightbox for images, editor inside the
        # project, default app otherwise — however the CLI happened to emit
        # it. path_from_file_uri sheds any #L10-style fragment.
        path = editorfiles.path_from_file_uri(uri)
        if path is not None:
            _open_file_reference(terminal, path, None, None, click)
            return
    if scheme_is_remote_safe(uri):
        _launch_web(terminal, uri)
    else:
        _launch_local_uri(terminal, uri)


def _launch_web(terminal: Vte.Terminal, uri: str) -> None:
    """An http(s) or mailto address, on any client: it names nothing of
    the service's machine, so this device's browser or mail app takes it."""
    if not scheme_is_remote_safe(uri):
        return
    Gtk.UriLauncher.new(uri).launch(terminal.get_root(), None, _on_link_launched)


def _launch_local_uri(terminal: Vte.Terminal, uri: str) -> None:
    """Any other scheme (a `file:` URI with no path the click could open,
    `ssh:`, an editor's or a desktop's own handler): a local extra
    (§3.12, PR-3.0 item 8), since the program it starts on this device may
    read it as a path of this machine's. Nothing for a client that is not
    on the service's machine."""
    if not apilink.is_local():
        return
    if _is_file_uri(uri):
        launcher = Gtk.FileLauncher.new(Gio.File.new_for_uri(uri))
    else:
        launcher = Gtk.UriLauncher.new(uri)
    launcher.launch(terminal.get_root(), None, _on_link_launched)


def _on_link_launched(launcher: Gtk.UriLauncher | Gtk.FileLauncher, result) -> None:
    try:
        launcher.launch_finish(result)
    except GLib.Error:
        pass  # no handler for the scheme/type, or the user dismissed the chooser


def _reference_roots(terminal: Vte.Terminal) -> list[str | None]:
    """Where a relative file reference may be rooted: the running agent's cwd
    first (Claude often works from a worktree or subdirectory), then the
    tab's project root. Trying both catches the common cases cheaply."""
    tab = terminal.get_ancestor(TerminalTab)
    if tab is None:
        return []
    return [tab.current_agent_cwd(), tab.editor_root]


def _screen_at(
    terminal: Vte.Terminal, x: float, y: float
) -> tuple[list[str], int, int, int] | None:
    """The visible screen as a list of screen-row texts, plus the row and
    column the click landed on and the row width — the shared half of both
    stitchers, which need neighbour rows rather than a single match.

    Row texts come from the *visible screen* snapshot, indexed by screen
    row, never from grid-row reads: the grid APIs address VTE's internal
    ring, and under a repaint-style renderer (claude's own UI) the ring
    drifts a full page away from what the adjustment describes, so every
    adjustment-derived get_text_range read comes back empty — discovered
    live."""
    ch = terminal.get_char_height()
    cw = terminal.get_char_width()
    if ch <= 0 or cw <= 0:
        return None
    text = terminal.get_text_format(Vte.Format.TEXT) or ""
    cols = int(terminal.get_column_count())
    rows: list[str] = []
    for line in text.split("\n"):
        if len(line) <= cols:
            rows.append(line)
        else:
            # VTE returns soft-wrapped screen rows joined into one logical
            # line; a soft-wrapped row is by definition full-width, so
            # fixed-size chunks reconstruct the screen rows exactly.
            rows.extend(line[i : i + cols] for i in range(0, len(line), cols))
    # With pixel scrolling the viewport may start mid-row; the snapshot's
    # first line is that partial row, so shift y by the fraction cut off.
    vadj = terminal.get_vadjustment()
    frac = 0.0
    if vadj is not None and terminal.get_scroll_unit_is_pixels():
        frac = vadj.get_value() % ch
    return rows, int((y + frac) // ch), int(x // cw), cols


def _row_reader(rows: list[str]) -> Callable[[int], str]:
    def row_text(r: int) -> str:
        return rows[r] if 0 <= r < len(rows) else ""

    return row_text


# The clicked row is probed with a ±1 slop in both stitchers: the y→row
# division ignores VTE's inner border, so a click near a row's edge can land
# a row out. The geometry gates reject the wrong rows on their own for
# paths; the URL side narrows the slop further (see _resolve_wrapped_url_at).
_ROW_SLOP = (0, -1, 1)


Screen = tuple[list[str], int, int, int]


def _resolve_wrapped_at(
    screen: Screen | None,
    candidate: str | None,
    roots: list[str | None],
    exists: Exists,
) -> tuple[str, int | None, int | None] | None:
    """Stitch a failed path candidate with its neighbour rows (see
    linkpatterns.resolve_wrapped_reference), over the *screen* snapshot the
    click took (`_screen_at`). With *candidate* None (nothing under the
    pointer matched at all), the whitespace-delimited token at the clicked
    cell stands in as the candidate."""
    if screen is None:
        return None
    rows, row, col, _cols = screen
    row_text = _row_reader(rows)
    for r in (row + slop for slop in _ROW_SLOP):
        row_txt = row_text(r)
        cand = candidate if candidate is not None else token_at_column(row_txt, col)
        if not cand:
            continue
        resolved = resolve_wrapped_reference(
            cand,
            row_txt,
            [row_text(r - 1), row_text(r - 2)],
            [row_text(r + 1), row_text(r + 2), row_text(r + 3)],
            roots,
            exists,
        )
        if resolved is not None:
            return resolved
    return None


def _resolve_wrapped_url_at(screen: Screen | None, candidate: str | None) -> str | None:
    """Stitch a clicked URL fragment with its neighbour rows (see
    linkpatterns.resolve_wrapped_url), or None to open what was clicked.

    The terminal's column count stands in for the emitter's wrap column, and
    is an upper bound on it: a CLI wrapping to a narrower measure only makes
    the row-full gate stricter, which costs a stitch and never buys a wrong
    one. Claude Code's own renderer stops a column or two short, which is
    what linkpatterns' slack is for."""
    if screen is None:
        return None
    rows, row, col, cols = screen
    row_text = _row_reader(rows)
    for r in (row + slop for slop in _ROW_SLOP):
        row_txt = row_text(r)
        cand = candidate if candidate is not None else token_at_column(row_txt, col)
        if not cand:
            continue
        stitched = resolve_wrapped_url(
            cand,
            row_txt,
            [row_text(r - n) for n in range(1, STITCH_URL_ROWS + 1)],
            [row_text(r + n) for n in range(1, STITCH_URL_ROWS + 1)],
            cols,
        )
        if stitched is not None:
            return stitched
        if candidate is None:
            # The slop is for a click the row division put on the wrong side
            # of a row boundary, which shows up as an empty cell where the
            # click was. A cell that *did* hold a token settles which row was
            # clicked, and a neighbour row's token is then not the user's
            # click at all — prose one row under a wrapped link would
            # otherwise open the link.
            break
    return None


def _resolve_from_transcript_at(
    screen: Screen | None,
    candidate: str | None,
    roots: list[str | None],
    exists: Exists,
    links_of: Callable[[], list[str]],
) -> tuple[str, object] | None:
    """Finish the clicked fragment off the session's transcript (see
    transcriptlinks): ``("url", uri)`` or ``("file", (path, line, col))``,
    or None when the session has no transcript, the transcript has no link
    the fragment is part of, or the screen around the click doesn't spell
    that link out. *links_of* is the service's answer
    (`store.transcript-tail`, asked once per click, and only when a click
    gets this far). File completions are existence-checked like any other
    path reference; a longer candidate that resolves nowhere yields to a
    shorter one that does. Same row slop and same token-settles-the-row rule
    as the URL stitcher."""
    if screen is None:
        return None
    rows, row, col, _cols = screen
    links = links_of()
    if not links:
        return None
    row_text = _row_reader(rows)
    for r in (row + slop for slop in _ROW_SLOP):
        cand = candidate if candidate is not None else token_at_column(row_text(r), col)
        if not cand:
            continue
        for kind, text in transcriptlinks.completions(cand, rows, r, col, links):
            if kind == "url":
                return "url", text
            resolved = resolve_file_reference(text, roots, exists)
            if resolved is not None:
                return "file", resolved
        if candidate is None:
            break
    return None


def _click_target(
    kind: str,
    uri: str | None,
    from_screen: bool,
    screen: Screen | None,
    roots: list[str | None],
    session_id: str | None,
) -> tuple[str, object] | None:
    """What a Ctrl+click opens: ``("url", uri)`` or ``("file", (path, line,
    col))``, or None (a worker thread's: it asks the service). *kind* and
    *uri* are the match under the pointer (*from_screen*: a regex match
    read off the screen, as against an OSC 8 hyperlink, which is whole);
    *screen* is the snapshot `_screen_at` took on the main loop.

    The order is the click's: a stitched whole before the bare candidate (a
    fragment of a reference the CLI hard-wrapped can resolve on its own,
    the head of a wrapped path often being an existing directory), the
    transcript's unwrapped text behind both screen stitchers, and the
    direct reading last. Every path is checked by the service (`fs.stat`,
    remembered for this click), every URL needs nothing but the screen."""
    seen: dict[str, str | None] = {}

    def exists(path: str) -> str | None:
        # Where the service found it (a `~` expanded there), or None.
        if path not in seen:
            seen[path] = remotefiles.locate(path)
        return seen[path]

    fetched: list[list[str]] = []

    def links_of() -> list[str]:
        # Nothing for a click in no session (a fresh tab), or a link still
        # streaming in: the stitchers' and the direct readings keep their say.
        if not fetched:
            fetched.append(transcriptlinks.fetch(session_id) if session_id else [])
        return fetched[0]

    def from_transcript(cand: str | None) -> tuple[str, object] | None:
        return _resolve_from_transcript_at(screen, cand, roots, exists, links_of)

    if not uri:
        # A wrapped reference's continuation fragment often contains no
        # slash (`o.py:7)`) and so matches nothing — the half holding the
        # file *name* offers no click candidate at all. Hand the stitcher the
        # raw token under the pointer instead; its geometry gates and
        # existence check keep prose clicks inert. A URL's continuation half
        # (`03/files`) is just as matchless, so the URL stitcher gets the same
        # token when no file comes of it.
        resolved = _resolve_wrapped_at(screen, None, roots, exists)
        if resolved is not None:
            return "file", resolved
        stitched = _resolve_wrapped_url_at(screen, None)
        if stitched is None:
            return from_transcript(None)
        return "url", stitched
    if kind == "file":
        # Stitching runs before direct resolution: the stitched whole is the
        # truer reading. The stitcher only ever returns geometry-gated,
        # existence-checked joins. Mid-row references fail its edge gates
        # immediately; a reference alone on its row does probe its
        # neighbours before the direct fallback wins.
        resolved = _resolve_wrapped_at(screen, uri, roots, exists)
        if resolved is None:
            hit = from_transcript(uri)
            if hit is not None:
                return hit
            resolved = resolve_file_reference(uri, roots, exists)
        if resolved is not None:
            return "file", resolved
        # The path grammar takes the tail of a wrapped URL for a relative
        # path (`303/files`), and it resolves nowhere; before the click gives
        # up, ask whether the row above hands it a scheme.
        stitched = _resolve_wrapped_url_at(screen, None)
        if stitched is None:
            return None  # over-matched prose
        return "url", stitched
    if from_screen:
        # The visible match may be only as much of the URL as fit on its row;
        # the rest is on the next one, past a newline no regex over screen
        # text can see. A stitch that isn't clearly a wrap comes back None
        # and the match opens as it stands.
        stitched = _resolve_wrapped_url_at(screen, uri)
        if stitched is None:
            hit = from_transcript(uri)
            if hit is not None:
                return hit
        uri = stitched or uri
    return "url", uri


def _on_click_resolved(
    terminal: Vte.Terminal, status: str, target: object, click: int = 0
) -> None:
    """The click's answer landed on the main loop (`PRIORITY_DEFAULT`): open
    it, unless the terminal went while the service answered. *click* is
    the number the press took (`_present_image`)."""
    if status != "ok" or not target or terminal.get_root() is None:
        return
    kind, value = target
    if kind == "file":
        path, line, col = value
        _open_file_reference(terminal, path, line, col, click)
    else:
        _launch_uri(terminal, value, click)


class _RootNameLinks:
    """_setup_links' bare-filename grammar: one extra match tag holding an
    alternation of the names actually sitting at the tab's project root
    (bare_names_pattern), so `README.md` underlines without the slash the
    path grammar demands. Files only — root directory names (docs, tests)
    are everyday prose words, and `docs/` is already the path grammar's.

    The root is a directory on the service's machine, so the names are the
    service's answer (`fs.names`, asked off the main loop and landed at
    `GLib.PRIORITY_DEFAULT`) and the watch that keeps them honest is a
    `fs.watch {kind: dir}` held on the root, whose `dir-changed` asks again
    (§3.23, PR-2.6).

    The root lives on the ancestor TerminalTab, which isn't an ancestor yet
    while either terminal kind is being constructed — so the tag is built on
    first map and not re-resolved on later ones (panel bottom↔right swaps
    re-map without reparenting tabs). The tab does push a new root in when
    its editor follows the session's working directory somewhere else, which
    is the only way this moves (`set_root`). On a change the names are asked
    for again and the tag swapped only when the set really changed.
    Change events coalesce on a 500ms timer armed by the first one — a
    leading-edge throttle, deliberately not a trailing-edge debounce, so an
    agent churning root files steadily can't starve the refresh; a rebuild
    that lands mid-burst is harmless (the next event re-arms the timer, and
    most events are content writes that leave the set alone anyway). An
    answer for a root this has since left, or one an asked-again has
    overtaken, is dropped. A service that cannot answer leaves the names
    as they were, and a reconnect asks again (`Watcher.on_reset`). A root
    the service refused (outside every root it knows: a tab whose
    session's row has not reached the store yet) is asked about again,
    names and watch, when a `rows` event lists a session there
    (`remotefiles.covers`, on the store's `refreshed`; PR-3.2).
    Between snapshots the usual guarantees hold: a deleted file's click is
    claimed, resolves nowhere on the service and is swallowed (D40). The
    terminal keeps the instance (`weakly.keep`), which holds neither it nor the
    tab. `retire` is its end: a shell page calls it as it closes."""

    def __init__(self, terminal: Vte.Terminal, tag_kinds: dict[int, str]) -> None:
        self._terminal_ref = weakly.ref(terminal)
        self._tag_kinds = tag_kinds
        self._tab_ref: Callable[[], TerminalTab | None] | None = None
        self._root: str | None = None
        self._names: frozenset[str] | None = None
        self._tag: int | None = None
        # The handle of the `fs.watch` on the root (`remotefiles.Watcher`);
        # None when there is none.
        self._monitor: str | None = None
        self._refresh_source: int | None = None
        self._asked = 0  # the newest `fs.names` ask: older answers are dropped
        self._retired = False
        # The service refused the root's names (outside every root it
        # knows), and the store's handler that asks again once a row lists
        # a session there: (store, handler id) while it is connected.
        self._refused = False
        self._rows_handler: tuple[GObject.Object, int] | None = None
        weakly.connect(terminal, "map", self._on_map)
        # A reconnect re-sends the watch but not what changed meanwhile.
        remotefiles.watcher().on_reset(self._on_reconnect)

    @property
    def _terminal(self) -> Vte.Terminal | None:
        return self._terminal_ref()

    @property
    def _tab(self) -> TerminalTab | None:
        return self._tab_ref() if self._tab_ref is not None else None

    def _on_reconnect(self) -> None:
        if self._root is not None and not self._retired:
            self._apply()

    def _on_map(self, _terminal: Vte.Terminal) -> None:
        if self._root is not None or self._retired:
            return  # re-mapped (panel swap); the tag and watch live on
        tab = self._terminal.get_ancestor(TerminalTab)
        if tab is None:
            return
        self._tab_ref = weakly.ref(tab)
        tab.register_root_name_links(self)
        self._rebuild(tab.link_root)

    def set_root(self, root: str) -> None:
        """Re-point at a different project root — the tab's editor followed the
        session's working directory somewhere new. Only ever called after the
        first map, so a root of None here means this instance never resolved a
        tab at all and has nothing to re-point."""
        if self._root is None or root == self._root:
            return
        self._rebuild(root)

    def _rebuild(self, root: str) -> None:
        self._unwatch()
        self._refused = False
        self._root = root
        self._apply()
        self._monitor = remotefiles.watcher().watch(
            root, self._on_root_changed, kind=protocol.WATCH_DIR
        )

    def _unwatch(self) -> None:
        if self._monitor is not None:
            remotefiles.watcher().unwatch(self._monitor)
            self._monitor = None

    def _on_root_changed(self, _event: dict) -> None:
        if self._refresh_source is None and not self._retired:
            self._refresh_source = GLib.timeout_add(500, weakly.callback(self._refresh))

    def _refresh(self) -> bool:
        self._refresh_source = None
        self._apply()
        return GLib.SOURCE_REMOVE

    def _apply(self) -> None:
        """Ask the service for the root's names; `_landed` applies them."""
        root = self._root
        if root is None or self._retired:
            return
        self._asked += 1
        remotefiles.off_main(
            lambda: remotefiles.root_names(root),
            weakly.callback(self._landed, self._asked, root),
            name="root-names",
        )

    def _landed(self, status: str, value: object, asked: int, root: str) -> None:
        if self._terminal is None or self._retired or asked != self._asked or root != self._root:
            return
        if status == "ok":
            names = frozenset(value[0])
            if value[1]:
                _log.debug("root names of %s truncated at %d", root, len(names))
        elif isinstance(value, RequestRefused) and value.error == protocol.ERROR_GONE:
            names = frozenset()  # the root is not there (any more)
        elif isinstance(value, RequestRefused) and value.error == protocol.ERROR_REFUSED:
            # Outside every root the service knows (yet): asked about again
            # when a row lists a session there (`_on_rows`).
            self._refused = True
            self._hear_rows()
            return
        else:
            return  # the service could not say: keep what was known
        self._refused = False
        self._set_names(names)

    def _hear_rows(self) -> None:
        if self._rows_handler is not None:
            return
        store = getattr(Gio.Application.get_default(), "store", None)
        if store is None or not hasattr(store, "row_ids"):
            return
        self._rows_handler = (store, weakly.connect(store, "refreshed", self._on_rows))

    def _drop_rows(self) -> None:
        if self._rows_handler is not None:
            store, handler = self._rows_handler
            self._rows_handler = None
            store.disconnect(handler)

    def _on_rows(self, store, _order_changed: bool) -> None:
        """A `rows` event landed: a refused root that a listed session now
        covers is asked about again, its watch sent again with it (the
        watch was refused by the same rule)."""
        root = self._root
        if not self._refused or root is None or self._retired:
            self._drop_rows()
            return
        sessions = store.known_sessions
        cwds = [getattr(sessions.get(sid), "cwd", None) for sid in store.row_ids()]
        if remotefiles.covers(root, cwds):
            self._drop_rows()
            self._rebuild(root)

    def _set_names(self, names: frozenset[str]) -> None:
        if names == self._names:
            return
        self._names = names
        if self._tag is not None:
            self._terminal.match_remove(self._tag)
            del self._tag_kinds[self._tag]
            self._tag = None
        pattern = bare_names_pattern(names)
        if pattern is None:
            return
        try:
            regex = Vte.Regex.new_for_match(pattern, len(pattern.encode()), _PCRE2_MULTILINE)
        except GLib.Error:
            return  # VTE built without PCRE2 (the static tags are gone too)
        self._tag = self._terminal.match_add_regex(regex, 0)
        self._terminal.match_set_cursor_name(self._tag, "pointer")
        self._tag_kinds[self._tag] = "file"

    def retire(self) -> None:
        """The terminal is over: what the service watches for it, and the tab's
        record of it, go. Idempotent. One that is never retired loses its watch
        at the root's next change (`remotefiles.Watcher` holds it weakly)."""
        if self._retired:
            return
        self._retired = True
        remotefiles.watcher().off_reset(self._on_reconnect)
        self._drop_rows()
        if (tab := self._tab) is not None:
            tab.unregister_root_name_links(self)
        self._tab_ref = None
        self._unwatch()
        if self._refresh_source is not None:
            GLib.source_remove(self._refresh_source)
            self._refresh_source = None


def _open_file_reference(
    terminal: Vte.Terminal, path: str, line: int | None, col: int | None, click: int = 0
) -> None:
    """Open a resolved file reference the way the reference deserves: images
    in the lightbox (any readable path, even outside the project — its own
    "Open in Editor" button handles the editor handoff), files inside the
    clicking tab's project in that tab's editor at the referenced line, and
    everything else — directories, outside-project files, no editor — in the
    default app, as `file:` URIs always opened. A window that is not on the
    service's machine has no default app for the service's files (a local
    extra), so there a file outside the project goes to the window's
    `view-in-editor`: another tab's project's editor when one holds it,
    else this tab's editor, read-only (a binary file is refused there with
    the editor's own notice).

    Which of those it is, is one `fs.stat` of the service's (§3.23): the
    kind, and `inside` of the tab's editor root, asked off the main loop;
    the open lands when it is answered (a service that cannot say is the
    default app, as a path nothing is at always was)."""
    tab = terminal.get_ancestor(TerminalTab)
    root = tab.editor_root if tab is not None else None

    def landed(terminal: Vte.Terminal, status: str, found: object) -> None:
        if terminal.get_root() is None:
            return  # the terminal went while the service answered
        tab = terminal.get_ancestor(TerminalTab)
        if status != "ok" or not found.is_file:
            _launch_default(terminal, path)
            return
        inside = tab is not None and found.inside
        if editorfiles.is_image_path(path):
            _present_image(terminal, path, inside, click)
            return
        if not inside:
            if tab is not None and not apilink.is_local():
                terminal.activate_action(
                    "win.view-in-editor", GLib.Variant("(sii)", (path, line or 0, col or 0))
                )
                return
            _launch_default(terminal, path)
            return
        # The window's action, not the tab directly: it also presents a
        # popped-out editor window and applies the pop-out-on-small-
        # screen policy. Line/col travel 1-based; 0 means none.
        terminal.activate_action(
            "win.open-in-editor", GLib.Variant("(sii)", (path, line or 0, col or 0))
        )

    remotefiles.off_main(
        lambda: remotefiles.stat_path(path, root), weakly.fn(terminal, landed), name="link-stat"
    )


def _launch_default(terminal: Vte.Terminal, path: str) -> None:
    """Hand a clicked path (a directory, a file outside the project) to the
    desktop's default app: a local extra (§3.12), since the app is this
    device's and the path the service's. A window that is not on the
    service's machine opens nothing for such a click (`apilink.is_local`,
    which is `app.local`); a file inside the project still opens in the
    editor, an image in the lightbox, a URL in the browser."""
    if not apilink.is_local():
        return
    launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(path))
    launcher.launch(terminal.get_root(), None, _on_link_launched)


def _present_image(terminal: Vte.Terminal, path: str, can_edit: bool, click: int = 0) -> None:
    """A clicked file reference turned out to be an image: lightbox over the
    window instead of handing it to the default app. Its "Open in Editor"
    button only appears when the click's own tab could actually open the
    file (*can_edit*: an editor exists and the path is inside its project,
    the service's answer `_open_file_reference` already holds) — routed
    through the window's `open-in-editor` action, which also handles a
    popped-out editor window.

    *click* is the number the press took on the main loop. A click is two
    asynchronous steps before it gets here (its resolution, then the
    stat), so two clicks close together land in either order: one older
    than a click already presented presents nothing (`editorfiles.
    ClickOrder`), and the newest click's picture is the one left up."""
    tab = terminal.get_ancestor(TerminalTab)
    if tab is not None:
        # No caption to record: a clicked reference is a path, not something
        # anyone described. The line it was printed on almost always says
        # what it is, and the transcript's own snippet fills the label in
        # later (attachrecords lets context land in an empty slot). Recorded
        # before the click order is judged: the gallery is what the user
        # clicked, whether or not this click's lightbox lands.
        tab.record_attachment(path)
        if not tab.link_clicks.presents(click):
            return
    on_open = None
    if can_edit:
        # The lightbox keeps it, and may be up when the tab has gone.
        on_open = weakly.fn(
            terminal,
            lambda terminal: terminal.activate_action(
                "win.open-in-editor", GLib.Variant("(sii)", (path, 0, 0))
            ),
        )

    if tab is not None:
        # The answer is already here (the click's own `fs.stat`), so nothing
        # is asked; an older lightbox ask still out must not replace this.
        tab._image_asks.take()
    # The picture is the service's blob (`kind=file`, PR-2.7), fetched
    # before the lightbox floats.
    show_image(
        terminal,
        path,
        session=tab.image_session() if tab is not None else "",
        can_open_in_editor=can_edit,
        on_open_in_editor=on_open,
    )


def _capture_contents(terminal: Vte.Terminal) -> str:
    """*terminal*'s current text contents including scrollback (plain text
    — VTE's dump carries no colors or attributes)."""
    stream = Gio.MemoryOutputStream.new_resizable()
    try:
        terminal.write_contents_sync(stream, Vte.WriteFlags.DEFAULT, None)
        stream.close(None)
    except GLib.Error:
        return ""
    data = stream.steal_as_bytes().get_data()
    return (data or b"").decode("utf-8", errors="replace")


class PrChipRow(Gtk.Widget):
    """The footer's PR chips: as many as fit, and the newest ones are the ones.

    A box would insist on its full width and push the footer's buttons off the
    end of the window; this drops whole chips off the *front* of the row when
    it is short of room, so what's left still reads oldest-to-newest and still
    ends with the PR the session is working on now. A dropped chip comes back
    the moment the window is wide enough for it again.

    It only ever holds a handful of small labels, so measuring them on every
    allocation is cheaper than caching would be.

    Whether any chip is currently dropped is reported through
    *on_overflow_changed*, so the footer can show a way to the full list
    exactly when the row isn't it.
    """

    def __init__(self, spacing: int, on_overflow_changed: Callable[[bool], None]) -> None:
        super().__init__()
        self._spacing = spacing
        self._on_overflow_changed = on_overflow_changed
        self._overflowing = False

    def set_chips(self, chips: list[Gtk.Widget]) -> None:
        """Replace the row's chips, oldest first.

        Resets overflow without reporting: the caller is rebuilding the row
        and hides its overflow button itself; the next allocation reports
        again if the new chips don't fit either.
        """
        self._overflowing = False
        while (child := self.get_first_child()) is not None:
            child.unparent()
        for chip in chips:
            chip.set_parent(self)

    def _chips(self) -> list[Gtk.Widget]:
        chips, child = [], self.get_first_child()
        while child is not None:
            chips.append(child)
            child = child.get_next_sibling()
        return chips

    @staticmethod
    def _natural(chip: Gtk.Widget, orientation: Gtk.Orientation) -> int:
        return chip.measure(orientation, -1)[1]

    def do_measure(self, orientation, _for_size):
        chips = self._chips()
        sizes = [self._natural(chip, orientation) for chip in chips]
        if orientation != Gtk.Orientation.HORIZONTAL:
            return max(sizes, default=0), max(sizes, default=0), -1, -1
        # The newest chip alone is the least this row is worth keeping; every
        # chip, spaced, is what it would like. Anything between is a row with
        # its oldest chips dropped.
        return (
            sizes[-1] if sizes else 0,
            sum(sizes) + self._spacing * max(len(sizes) - 1, 0),
            -1,
            -1,
        )

    def do_size_allocate(self, width, height, baseline):
        chips = self._chips()
        keep: list[Gtk.Widget] = []
        used = 0
        for chip in reversed(chips):  # newest first: it is the one that stays
            needed = self._natural(chip, Gtk.Orientation.HORIZONTAL)
            if keep:
                needed += self._spacing
            if keep and used + needed > width:
                break
            keep.append(chip)
            used += needed
        self._report_overflow(len(keep) < len(chips))
        x = 0
        for chip in chips:
            chip.set_child_visible(chip in keep)
            if chip not in keep:
                continue
            chip_width = self._natural(chip, Gtk.Orientation.HORIZONTAL)
            rect = Gdk.Rectangle()
            rect.x, rect.y, rect.width, rect.height = x, 0, chip_width, height
            chip.size_allocate(rect, baseline)
            x += chip_width + self._spacing

    def _report_overflow(self, overflowing: bool) -> None:
        if overflowing == self._overflowing:
            return
        self._overflowing = overflowing
        # From inside an allocation, where a sibling's visibility must not
        # change (the box would allocate again mid-allocation) — so the report
        # waits for idle. Reading the flag then, not capturing it now, keeps a
        # stale queued report from contradicting a newer one.
        GLib.idle_add(weakly.callback(self._deliver_overflow))

    def _deliver_overflow(self) -> bool:
        self._on_overflow_changed(self._overflowing)
        return GLib.SOURCE_REMOVE

    def do_dispose(self) -> None:
        while (child := self.get_first_child()) is not None:
            child.unparent()
        Gtk.Widget.do_dispose(self)


# The page kinds a saved dock layout can name that this build rebuilds.
_PAGE_KINDS = frozenset({"shell", "pr", "composer", "attachments", "git"})


class PanelTerminal(Gtk.Box):
    """The tab's secondary terminal: a plain shell with no agent auto-launched.

    Spawns lazily the first time it is shown and survives hide/show and
    bottom↔right swaps; the shell is only lost when the tab itself closes.
    The shell kind of PanelPage (see panelstrip): *number* is the 1-based
    ordinal its tab title shows.

    As the tab does (spec §3.15, PR-1.8), the terminal has no child and
    shows a pty of kind ``shell`` on the service's pty server, through its
    own pty client: output frames fed, commits sent back as input, the
    redraw guard, resize and focus as events, `pty-exited` for
    `child-exited` (ptyclient.ClientTerminal). Everything that reads or
    writes the shell goes through the service: its text is the screen model's capture, the
    foreground, the inner shell of a box and the cwd are the pty server's
    reads, typing is input frames, a note and the restored history are
    painted into the stream, and the panel history is written by the
    service from the model (TerminalTab.save_panel_history). `_view` is
    the glue."""

    page_kind = "shell"

    __gsignals__ = {
        # Emitted when the panel's shell exits (e.g. the user typed `exit`).
        "shell-exited": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # Emitted when the shell's terminal rings BEL (a PanelPage may emit
        # this; the strip re-emits it for the window's visual bell).
        "bell": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # Emitted when the title or icon this page gives moved (PanelPage): a
        # Network terminal whose network ended, or a page whose shell is
        # another kind than it was built as.
        "title-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(
        self,
        number: int = 1,
        plan_lookup: Callable[[], str | None] | None = None,
        box_lookup: Callable[[], str] | None = None,
        history_lookup: Callable[[], str | None] | None = None,
        handle_lookup: Callable[[], str | None] | None = None,
        on_ordinal: Callable[[int], None] | None = None,
        network: bool = False,
        offer_lookup: Callable[[], bool] | None = None,
        routes_lookup: Callable[[], list[str]] | None = None,
        on_open_new: Callable[[PanelTerminal], None] | None = None,
    ) -> None:
        """Every callable is the tab's, handed over through `weakly`. Whether the
        shell ends or runs on is said to the page by whoever takes it away
        (`release_pty`, `detach_pty`); nothing happens to it when the widget is
        freed. *on_ordinal* hears the ordinal the service filed the
        shell under. *handle_lookup* (`() -> the tab's session's handle`) names the
        agent session this shell is a panel of, so the service re-files its
        history when that session resolves (`PanelShells.rekey`,
        PR-1.12a). *history_lookup* (`() -> the key the tab's panel history is
        filed under`, None for none) names the history file the service
        writes this shell's scrollback to when its child exits (`spawn`'s
        ``history``, PR-1.11). *plan_lookup* makes this the **sandboxed** kind: `() -> the
        session's sandbox plan path` (or None while there is none), and
        the service spawns the shell as `bwrap <plan> -- $SHELL` through the same
        launcher the session's own typed line starts with — so it runs
        inside exactly the box the agent does, and is what the agent's
        run_in_terminal / read_terminal reach from inside one (see
        mcptools.tool_shells). Titled "Sandboxed shell N"; the same
        scrollback persistence as any shell. *box_lookup* (`() -> the
        session's box id`) is what names the box to the service:
        the service spawns the shell on the plan its own records hold for
        that box (service.core).

        *network* builds a **Network terminal**: a shell in the network
        namespace of its session's running agent, whose connections to the lent
        networks go through the client (client reach). It is started there or
        not at all, so with nowhere to join the page waits. Of a shell that
        runs, the service says which kind it is, whatever the page was built
        as (`_take_reach`), and the three that follow serve either way:
        *offer_lookup* whether one can be started now, *routes_lookup* the
        networks this device lends, *on_open_new* opens another in place of one
        whose network has ended (*Open New*)."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._number = number
        self._plan_lookup = plan_lookup
        self._box_lookup = box_lookup
        self._history_lookup = history_lookup
        self._handle_lookup = handle_lookup
        self._on_ordinal = on_ordinal
        self._offer_lookup = offer_lookup
        self._routes_lookup = routes_lookup
        self._on_open_new = on_open_new
        self._network = network
        self._ended = False  # the network this shell joined is over, for good
        # No shell was started, for want of a network to start it in: asked for
        # again when that may have changed (`retry_reach`), in this directory.
        self._waiting = False
        self._waiting_cwd: str | None = None
        self._restored = ""  # the history it was opened with
        # The plan file this shell's box was actually built from, once it
        # has spawned. A box outlives the plan it was built from: after the
        # session's *Restart to apply* the tab holds a new plan, and a
        # shell still running in the old box may hold a directory the user
        # has since revoked -- so the agent is handed only the shells that
        # run in the box it runs in itself (see mcptools.tool_shells).
        self._spawn_plan: str | None = None
        # The persistent panel-history ordinal this shell saves its
        # scrollback under (see panelhistory), which is also what finds the
        # shell again when its session is opened next. The dock's shell
        # factory proposes one, a layout restore the saved one, and the
        # service settles it (`_file_under`). Never renumbered here — pages
        # move between strips, so a positional key would drift.
        self.hist = 0
        self._child_pid: int | None = None
        self._spawned = False
        self._ever_spawned = False  # panel was used at some point in this tab's life
        self._cd_seq = 0  # the newest `cd` asked of the service's `fs.stat` (_sync_cwd)
        # Where the service started this shell (D39; `spawn`'s `cwd`).
        self.started_cwd: str | None = None
        self._easy_copy_paste = False
        self._keys = keymap.KeyMatcher(keybindings.current())
        # Agent input (run_command) that arrived while the shell was still
        # spawning, fed the moment the pty is up. Cleared on spawn failure
        # and on exit — a queued command must never surprise a later shell.
        self._pending_input: list[bytes] = []
        # When `run_in_terminal` last typed here (time.monotonic(), 0.0 never):
        # what toolclient._tool_busy holds the shell by for a moment.
        self.tool_typed_at = 0.0
        # No shell was started here and none is coming: the service refused it,
        # with its sentence in English. The terminal tools pass such a page over.
        self._spawn_refused, self._spawn_refusal = False, ""

        # The glue to the service (see the class docstring), and the saved
        # panel history waiting to be painted into the stream of the shell's
        # pty ahead of its first byte (shown on the widget meanwhile: a
        # sandboxed shell with no plan yet has no pty to paint into).
        self._history_paint: str | None = None
        self.terminal = ptyclient.ClientVte()
        self._client = _pty_client(
            weakly.callback(self._on_service_output), weakly.callback(self._on_service_event)
        )
        self._view = ptyclient.ClientTerminal(
            self.terminal,
            self._client,
            on_exited=weakly.callback(self._on_pty_exited),
            on_pty_event=weakly.callback(self._on_pty_event),
        )
        self.terminal.set_scrollback_lines(10_000)
        self.terminal.set_scroll_on_output(False)
        self.terminal.set_scroll_on_keystroke(True)
        self.terminal.set_mouse_autohide(True)
        # The sound belongs to the window, not to VTE (see Window._on_bell);
        # all this terminal does with a BEL is say that one arrived.
        self.terminal.set_audible_bell(False)
        weakly.connect_fn(self.terminal, "bell", self, lambda page, _terminal: page.emit("bell"))
        self._name_links = _setup_links(self.terminal)
        vtekeys.setup_smooth_scroll(self.terminal)
        vtekeys.setup_scroll_zoom(self.terminal)

        # The scrolled terminal in the frame that pins it while another
        # device owns the size (PR-3.5).
        self._frame = ptyclient.TerminalFrame(self._view)
        self.append(self._frame)

        keys = Gtk.EventControllerKey()
        weakly.connect(keys, "key-pressed", self._on_key_pressed)
        self.terminal.add_controller(keys)
        weakly.connect(self, "map", self._on_map)

    @property
    def ever_spawned(self) -> bool:
        return self._ever_spawned

    @property
    def pty_id(self) -> int | None:
        """The service pty this page shows; None before the spawn, after the
        exit and once released or detached."""
        return self._view.pty if self._has_pty() else None

    @property
    def number(self) -> int:
        """The 1-based ordinal this shell's tab title shows ("Terminal N") —
        how the read_terminal tool names one to the agent."""
        return self._number

    @property
    def sandboxed(self) -> bool:
        """Whether this shell runs inside the session's sandbox — the kind
        a sandboxed session's terminal tools may reach, and the kind Ctrl+J
        never binds to (see paneldock)."""
        return self._plan_lookup is not None

    @property
    def sandbox_plan(self) -> str | None:
        """The plan file this shell's box was built from, or None while it
        hasn't spawned one (it takes the session's plan of the moment when
        it does). What tells a shell left over from the box before a
        *Restart to apply* from one running in the session's current box."""
        return self._spawn_plan

    @property
    def network(self) -> bool:
        """Whether this is a Network terminal: a shell in its session's client
        network, or a page that waits to start one. Ctrl+J never binds to it
        and it stays in its session's dock (see paneldock, tabguard)."""
        return self._network

    @property
    def network_ended(self) -> bool:
        """Whether the network this shell was started in is over: the agent it
        was opened beside restarted or left. The shell runs on without one."""
        return self._ended

    @property
    def unstarted(self) -> bool:
        """A Network terminal with no shell in it."""
        return self._network and not self._has_pty()

    def note(self, text: str) -> None:
        """Feed a dim one-line note into this shell's scrollback — said to
        the user, never to the shell (nothing is typed). It is painted into
        the pty's stream (rule 2 of §3.1), so the model, the history and
        every client have it; with no pty, the widget alone shows it."""
        line = f"\r\n\x1b[2m{text}\x1b[0m\r\n"
        if not self._paint(line):
            self.terminal.feed(line.encode())

    def open_shell(
        self, cwd: str | None, restore_text: str | None = None, attach: int | None = None
    ) -> None:
        """Spawn the shell on first show; on later shows follow the agent's
        cwd (it may have moved into a worktree) if the shell sits idle.
        `restore_text` (first spawn only) is replayed into the scrollback
        before the shell starts — the previous tab's saved panel history.
        *attach* is a shell of the session that is running already
        (`panel.list`): it is shown instead, with the scrollback the service
        holds, and the text only serves if it has ended meanwhile."""
        if self._spawned:
            self._sync_cwd(cwd)
        elif attach is None or not self._attach_running(attach):
            self._spawn(cwd, restore_text)

    def _attach_running(self, pty: int) -> bool:
        """Show the running shell on *pty*, as the session tab shows a running
        agent (`TerminalTab._service_attach`): at the pty's own grid, which
        this terminal's allocation then resizes. False when the service no
        longer has it."""
        view, client = self._view, self._client
        client.claim(pty)
        info: dict = {}
        try:
            info = client.request({"t": "pty.info", "pty": pty})
            if info.get("cols") and info.get("rows"):
                self.terminal.set_size(int(info["cols"]), int(info["rows"]))
            self._take_reach(view.attach(pty))
        except RequestRefused as refusal:
            if _pty_unknown(refusal):
                view.pty = None
                return False
            # The link went under it: the pty stays claimed, and the next
            # `connected` attaches it (`reattach`).
            _log.info("panel shell %s could not be attached yet: %s", pty, refusal)
            view.pty = pty
        except ValueError:
            view.pty = None
            return False
        self._spawned = True
        self._ever_spawned = True
        self._take_facts(info)
        return True

    def _take_facts(self, info: dict) -> None:
        """What a spawn's reply says and an attach has to read off the pty's
        `pty.info`, and the names this tab has for the shell's session: the
        handle is new to it, and a shell filed under no key gets the
        session's."""
        self._child_pid = info.get("child_pid")
        self._spawn_plan = info.get("plan") if self.sandboxed else None
        self.started_cwd = info.get("cwd")
        self.set_history_key(
            self._history_lookup() if self._history_lookup is not None else None,
            self._handle_lookup() if self._handle_lookup is not None else None,
        )

    # -- a Network terminal --------------------------------------------------

    def _take_reach(self, reply: dict) -> None:
        """What the service says of the shell just attached: which kind it is
        and, of one in its session's network, whether that network stands. Its
        word and never this page's: one built as a Network terminal over an
        ordinary shell shows an ordinary shell. It says what the shell was
        started for, not that a shell runs."""
        said = reply.get("reach")
        self._waiting = False
        self._show_network(said is not None, said == "ended")

    def _on_pty_event(self, event: dict) -> None:
        """`ended` as it happens. Nothing takes it back."""
        if event.get("reach") == "ended":
            self._show_network(True, True)

    def _show_network(self, network: bool, ended: bool) -> None:
        moved = (network, ended) != (self._network, self._ended)
        self._network, self._ended = network, ended
        self._sync_network_banner()
        if moved:
            self.emit("title-changed")

    def _can_open_network(self) -> bool:
        return self._offer_lookup is not None and self._offer_lookup()

    def _sync_network_banner(self) -> None:
        if self._ended:
            self._frame.set_network_banner(
                _("This terminal's network ended with the agent it was opened beside"),
                _("Open New") if self._can_open_network() else None,
                weakly.callback(self._open_new),
            )
        elif self._waiting:
            self._frame.set_network_banner(_("Waiting for this session's client network"))
        else:
            self._frame.set_network_banner(None)

    def _open_new(self) -> None:
        if self._on_open_new is not None:
            self._on_open_new(self)

    def _wait_for_network(self, cwd: str | None) -> None:
        """No shell was started: say what the page waits for."""
        self._spawned = False
        self._pending_input.clear()  # it was for a shell of now
        self._waiting, self._waiting_cwd = True, cwd
        self._sync_network_banner()

    def sync_network(self, retry: bool) -> None:
        """What the tab's session can reach, or is lent, moved; *retry*: a
        Network terminal can be opened now that could not be, as far as this
        window knew."""
        if retry:
            self.retry_reach()
        self._sync_network_banner()

    def retry_reach(self) -> None:
        """Start the shell of a page that waits, if it is on screen: one that
        is not tries as it is shown (`_on_map`)."""
        if self._waiting and not self._client.closed and self.get_mapped():
            self.open_shell(self._waiting_cwd)

    def _on_map(self, _widget) -> None:
        if not self._waiting:
            return
        # Not from here: a page is mapped in the middle of dock surgery.
        GLib.idle_add(weakly.callback(self.retry_reach), priority=GLib.PRIORITY_DEFAULT)

    def _close_plain_shell(self, pty: int) -> None:
        """The service lists `reach-shell` and started an ordinary shell when
        asked for one in the session's network: it goes unseen, and the page
        says so. Not asked for again."""
        self._spawned = False
        self._pending_input.clear()
        if apilink.has(protocol.CAP_SHELLS):
            try:
                self._client.request({"t": "panel.key", "pty": pty, "history": None})
                self._client.request({"t": "close", "pty": pty, "mode": "kill"})
            except (RequestRefused, ValueError) as exc:
                _log.warning("the plain shell on pty %s was not closed: %s", pty, exc)
        self._waiting = False
        self._sync_network_banner()
        self.terminal.feed(_("This service started a plain shell — it was closed").encode() + b"\r\n")

    def _file_under(self, ordinal: object) -> None:
        """Take the ordinal the service filed this shell under. It is the one
        every later save has to name (the shell's own exit writes its history
        there), and what finds the shell again."""
        if isinstance(ordinal, int) and not isinstance(ordinal, bool):
            self.hist = ordinal
        if self._on_ordinal is not None:
            self._on_ordinal(self.hist)

    @property
    def spawn_refused(self) -> bool:
        """Whether this page has no shell since the service refused to start
        one, which nothing but `retry_spawn` tries again. A page that waits (a
        Sandboxed shell with no plan yet, a Network terminal) is not refused,
        nor one whose shell runs and could not be attached yet."""
        return self._spawn_refused

    @property
    def spawn_refusal(self) -> str:
        """Why, in the service's own words and in English, or ""."""
        return self._spawn_refusal

    def retry_spawn(self, cwd: str | None) -> None:
        """Ask again for the shell the service refused, in the same page. The
        history it was restored with still waits for the shell's stream."""
        if self._spawn_refused:
            self.terminal.feed(b"\r\n")  # what it is told now, on a line of its own
            self._spawned = False
            self.open_shell(cwd)

    def _spawn(self, cwd: str | None, restore_text: str | None = None) -> None:
        self._spawn_refused, self._spawn_refusal = False, ""
        self._spawned = True
        self._ever_spawned = True
        if restore_text:
            self._restored = restore_text
            self.terminal.feed(restore_text.replace("\n", "\r\n").encode())
            marker = _("── restored panel history ──")
            self.terminal.feed(f"\r\n\x1b[2m{marker}\x1b[0m\r\n".encode())
            # The same bytes go into the pty's stream once it exists,
            # ahead of the shell's first (§3.15): the attach resets this
            # widget and the model is what everything else reads.
            self._history_paint = (
                restore_text.replace("\n", "\r\n") + f"\r\n\x1b[2m{marker}\x1b[0m\r\n"
            )
        # D39: the cwd goes to the service as the tab has it; whether it is
        # a directory there, and where the shell starts when it is not (the
        # service's home), is the service's to say (`spawn`'s `cwd`).
        cwd = cwd or str(Path.home())
        sandboxed = False
        if self._plan_lookup is not None:
            plan = self._plan_lookup()
            if not plan:
                # No box to run in (the session came up unsandboxed, or its
                # plan isn't written yet): nothing is spawned rather than a
                # shell that would run unconfined under this title. The
                # next show tries again (open_shell).
                self._spawned = False
                self.terminal.feed(
                    _("no sandbox plan for this session — the shell was not started").encode()
                )
                return
            sandboxed = True
        if self._network and not self._can_open_network():
            # In the session's network or nowhere. The history stays on the
            # widget, and goes into the pty of the spawn that finds one.
            self._wait_for_network(cwd)
            return
        # The service runs the launcher on the plan its records hold for
        # the session's box, and queues the `cd` (core).
        self._service_spawn(cwd, sandboxed=sandboxed, reach=self._network)

    # -- the service (see the class docstring) -----------------------------

    def _service_spawn(self, cwd: str, sandboxed: bool, reach: bool = False) -> None:
        """Ask the service for a ``shell`` pty in *cwd* at this terminal's
        grid (a sandboxed one by the session's box), show it, paint the
        restored history into it before the shell has said anything, and
        hand it the input queued meanwhile. A refusal is fed to the widget
        where VTE's spawn error was. The service's spawn returns once the
        child has exec'd, so the pid is known here, as VTE's callback knew
        it. *reach* asks for it in the session's client network: the service
        starts it there or refuses, and the page then waits, its ordinal and
        its restored history as they were."""
        if not apilink.has(protocol.CAP_SHELLS):
            # Every way to a shell page is hidden on such a service (D5).
            self._pending_input.clear()
            self._spawn_refused, self._spawn_refusal = True, "This service has no terminal panel"
            self.terminal.feed(_("This service has no terminal panel").encode())
            return
        view, client = self._view, self._client
        cols, rows = view.grid()
        request: dict = {"t": "spawn", "kind": "shell", "cwd": cwd, "cols": cols, "rows": rows}
        history = self._history_lookup() if self._history_lookup is not None else None
        if history:
            # The service writes the scrollback here when the shell exits.
            request["history"] = history
        # Said with no key too: the shells of a new-chat screen that is no
        # draft yet are told apart by it.
        request["ordinal"] = self.hist
        handle = self._handle_lookup() if self._handle_lookup is not None else None
        if handle:
            request["handle"] = handle
        if sandboxed:
            request["sandbox"] = True
            box = self._box_lookup() if self._box_lookup is not None else ""
            if box:
                request["sandbox_box"] = box
        if reach and apilink.has(protocol.CAP_REACH_SHELL):
            request["reach"] = True
        elif reach:
            # It would drop the field, and start a plain shell.
            self._wait_for_network(cwd)
            return
        pty = None
        try:
            reply = client.request(request)
            pty = int(reply["pty"])
            if reach and reply.get("reach") != "joined":
                self._close_plain_shell(pty)
                return
            # One that another shell of the session has is not granted; a
            # service from before `shells-kept` says nothing, and took it.
            self._file_under(reply.get("ordinal"))
            self._take_reach(view.attach(pty))
            # Where the service started it (D39): *cwd*, or its fallback.
            self.started_cwd = reply.get("cwd") or cwd
        except RequestRefused as exc:
            reason = _(exc.msgid).format_map(exc.details) if exc.msgid else _("failed to start shell")
            self._pending_input.clear()
            self.terminal.feed(reason.encode())
            if reach and pty is None:
                self.terminal.feed(b"\r\n")  # it may be asked for, and refused, again
                self._wait_for_network(cwd)
            elif pty is None:  # else it runs, and the next `connected` attaches it
                self._spawn_refused, self._spawn_refusal = True, _in_english(exc)
            return
        except (ValueError, KeyError) as exc:
            self._pending_input.clear()
            self._spawn_refused = pty is None
            self.terminal.feed(_("failed to start shell: {msg}").format(msg=str(exc)).encode())
            return
        found = self._pty_info()
        self._child_pid = found.get("child_pid") if found is not None else None
        if sandboxed and found is not None:
            self._spawn_plan = found.get("plan")
        history, self._history_paint = self._history_paint, None
        if history:
            self._paint(history)
        if reach:
            # "Joining": the launcher has yet to, and says so itself if it can't.
            routes = ", ".join(self._routes_lookup() if self._routes_lookup is not None else ())
            self.note(_("joining the session's client network: {routes}").format(routes=routes))
        pending, self._pending_input = self._pending_input, []
        for data in pending:
            client.send_input(pty, data)
        if pending and self.tool_typed_at:
            self.tool_typed_at = time.monotonic()  # typed now, and not at the call

    @property
    def has_pending_input(self) -> bool:
        """A command waits for this shell to be up (`run_command`)."""
        return bool(self._pending_input)

    def _pty_info(self) -> dict | None:
        """The service's word on this shell's pty (`pty.info`: its child,
        the shell inside a box, the foreground, the shell's cwd, its
        plan), or None: before the spawn, after the exit, once released."""
        view = self._view
        # `exited`: between `pty-exited` and the next spawn the view still
        # names the old pty, whose id the service has dropped (or, in the
        # beat before the reap lands, holds a finished pty with no master):
        # nothing is read from or written to it.
        if view.pty is None or view.exited or self._client.closed:
            return None
        try:
            return self._client.request({"t": "pty.info", "pty": view.pty})
        except (RequestRefused, ValueError):
            return None

    def _has_pty(self) -> bool:
        view = self._view
        return view.pty is not None and not view.exited and not self._client.closed

    def _paint(self, text: str) -> bool:
        """Paint *text* into the stream of this shell's pty (the service's
        `paint`, rule 2 of §3.1), in pieces the protocol takes. False when
        there is no pty to paint into: the caller
        feeds the widget instead."""
        if not self._has_pty():
            return False
        pty = self._view.pty
        step = protocol.TEXT_MAX
        try:
            for start in range(0, len(text), step):
                self._client.request({"t": "paint", "pty": pty, "text": text[start : start + step]})
        except (RequestRefused, ValueError):
            return False
        return True

    def _write(self, data: bytes) -> None:
        """Type *data* into the shell: an input frame to the service's pty."""
        if self._view.pty is not None:
            self._client.send_input(self._view.pty, data)

    def _on_service_output(self, pty: int, data: bytes, flags: int) -> None:
        self._view.on_output(pty, data, flags)

    def _on_service_event(self, event: dict) -> None:
        self._view.on_event(event)

    def _on_pty_exited(self, _status: int | None) -> None:
        # `pty-exited` is what `child-exited` was (§3.4).
        self._spawned = False  # a fresh shell is spawned on the next show
        self._child_pid = None
        self._spawn_plan = None  # the next spawn takes the plan of its day
        self._ended, self._restored = False, ""  # both the shell's that is gone
        self._sync_network_banner()
        self._pending_input.clear()
        self.terminal.reset(True, True)
        self.emit("shell-exited")

    def history_source(self) -> int | str:
        """What the panel history is written from for this shell (the tab's
        save, `ServiceCore.write_panel_history`): its
        pty's id, so the service captures its model, or the widget's text
        when it has no pty (a sandboxed shell that never found a plan
        still holds the history it was restored with). A Network terminal
        that waits keeps the history it came with, and none of what the page
        was told meanwhile."""
        if self._has_pty():
            return int(self._view.pty)
        if self._network:
            return self._restored
        return _capture_contents(self.terminal)

    def release_pty(self) -> None:
        """The page is closing for good, or its tab is: end the shell on the
        service and let the pty client go — what the widget's finalize
        did to its VTE child. A no-op once done."""
        view, client = self._view, self._client
        if client.closed:
            return
        if view.pty is not None and not view.exited and apilink.has(protocol.CAP_SHELLS):
            try:
                # Filed under no key first: a page closed for good takes its
                # history with it (the tab's saves wrote what a tab closing
                # keeps), so the exit this close causes writes nothing.
                client.request({"t": "panel.key", "pty": view.pty, "history": None})
                client.request({"t": "close", "pty": view.pty, "mode": "kill"})
            except (RequestRefused, ValueError):
                pass
        self._let_go()

    def _let_go(self) -> None:
        """This page shows no shell any more, whatever became of the shell."""
        self._view.detach()
        self._client.close()
        self._name_links.retire()

    def detach_pty(self) -> None:
        """Stop showing the shell and leave it running on the service, where
        its session finds it again (as `TerminalTab.detach_pty` leaves an
        agent). Idempotent, and nothing for a page released already."""
        if not self._client.closed:
            self._let_go()

    def close_pty(self) -> None:
        """End the shell's pty on the service and keep its history (the
        app's quit where the service keeps no shells:
        `TerminalTab.close_panel_ptys`)."""
        view, client = self._view, self._client
        if client.closed:
            return
        if view.pty is not None and not view.exited:
            try:
                client.request({"t": "close", "pty": view.pty, "mode": "kill"})
            except (RequestRefused, ValueError):
                pass
        self._let_go()

    def reattach(self) -> None:
        """The link came back (spec §3.20): show the shell's pty again; a
        pty the service no longer has reads as the shell's exit, so the
        next show spawns a fresh one."""
        view, client = self._view, self._client
        if client.closed or view.pty is None or view.exited:
            return
        client.claim(view.pty)
        try:
            self._take_reach(view.attach(view.pty))
            if self._child_pid is None:  # the link went under its first attach
                self._take_facts(self._pty_info() or {})
        except RequestRefused as refusal:
            if _pty_unknown(refusal):
                self._on_pty_exited(None)
            # Any other refusal (the link gone again, a timeout): the pty
            # stays claimed for the next `connected`.
        except ValueError:
            pass

    def set_history_key(self, key: str | None, handle: str | None = None) -> None:
        """Re-file this shell's history on the service under *key* (the
        tab's key moved: its session resolved, a draft became one or
        stopped being one), and name the session it belongs to (*handle*:
        a shell opened on the new-chat screen learns it at the spawn). A
        no-op with no pty."""
        view, client = self._view, self._client
        if client.closed or view.pty is None or view.exited or not apilink.has(protocol.CAP_SHELLS):
            return
        message: dict = {"t": "panel.key", "pty": view.pty, "history": key or None}
        if handle:
            message["handle"] = handle
        try:
            client.request(message)
        except (RequestRefused, ValueError):
            pass

    def page_closed(self) -> None:
        """PanelPage hook: the page's X (or a stowed shell's exit) closed it
        for real, not a transfer between strips."""
        self.release_pty()

    def _shell_pid(self) -> int | None:
        """The pid whose process group is "the shell at its prompt": the
        spawned child for a plain shell; for a sandboxed one the shell
        inside the box, which the pty server finds below the launcher and
        bubblewrap. None until it exists."""
        found = self._pty_info()
        return found.get("shell_pid") if found is not None else None

    def _shell_cwd(self, shell_pid: int) -> str | None:
        """The shell's working directory now: the service's ``/proc`` read
        of its pty's shell (Pty.process_cwd)."""
        found = self._pty_info()
        return found.get("process_cwd") if found is not None else None

    def cwd_now(self) -> str | None:
        """Where this shell is, else where it was started."""
        found = self._pty_info() or {}
        return found.get("process_cwd") or self.started_cwd

    def follow_cwd(self, cwd: str | None) -> bool:
        """Ask for this shell to be `cd`ed to *cwd* if it is sitting idle
        at its prompt — what the tab offers for the shells that were open
        beside a new-chat screen when its session started in a worktree
        (see TerminalTab._offer_shells_follow). False when the shell is
        busy and was left alone, or already there. True means the ask
        went out, not that the `cd` was typed: since PR-2.8 `_sync_cwd`
        types it only once the service's `fs.stat` says *cwd* is a
        directory, and only if the shell is still idle and elsewhere
        then (D39); `_follow_shells` counts the shells left alone, so
        nothing reads True as "moved"."""
        shell_pid = self._shell_pid()
        if not cwd or shell_pid is None:
            return False
        if self.has_running_command():
            return False
        if self._shell_cwd(shell_pid) == cwd:
            return False
        self._sync_cwd(cwd)
        return True

    def _sync_cwd(self, cwd: str | None) -> None:
        """`cd` the idle shell to *cwd*, once the service has said *cwd* is
        a directory on its machine (D39: this device's disk is not asked;
        `fs.stat`, off the main loop). The `cd` is typed when the answer
        lands, if the shell is still idle and still elsewhere; a path that
        is no directory there, or a service that cannot say, types
        nothing, as a missing directory never did."""
        shell_pid = self._shell_pid()
        if not cwd or shell_pid is None:
            return
        if self.has_running_command():
            return  # don't interrupt whatever the user left running
        if self._shell_cwd(shell_pid) == cwd:
            return
        self._cd_seq += 1
        landed = weakly.callback(self._cwd_landed, self._cd_seq, cwd)
        remotefiles.off_main(lambda: remotefiles.stat_path(cwd), landed, name="shell-cwd-stat")

    def _cwd_landed(self, status: str, found: object, seq: int, cwd: str) -> None:
        if seq != self._cd_seq or status != "ok" or not found.is_dir:
            return  # a newer move, or nowhere to move to
        pid = self._shell_pid()
        if pid is None or self.has_running_command() or self._shell_cwd(pid) == cwd:
            return  # it exited, got busy or got there while the service answered
        # The line reset clears any half-typed input before the cd; see
        # shellinput for what else can be sitting on that line.
        self._write(shell_command(f"cd {shlex.quote(cwd)}\n").encode())

    def has_running_command(self) -> bool:
        """True when something other than the shell owns the terminal's
        foreground. For a sandboxed shell the comparison is against the
        shell *inside* the box, not the launcher the terminal spawned:
        the inside shell takes the foreground for itself, and the kernel
        reports its process group in host pid numbers, so a bwrap-wrapped
        shell at its prompt reads idle like a plain one. The pty server
        answers (Pty.has_running_command), from the master it holds."""
        found = self._pty_info()
        return bool(found.get("running_command")) if found is not None else False

    def run_command(self, command: str) -> None:
        """Type *command* into this shell and run it — behind a line reset,
        so nothing already sitting on the input line joins it (see
        shellinput). The Enter is supplied; embedded newlines run as further
        commands, one Enter each. Input for a shell still spawning queues
        and is fed the moment the pty is up (the spawn answers on the
        main loop, like the callers here, so the flush can't be raced)."""
        data = shell_command(command.rstrip("\n") + "\n").encode()
        if self._child_pid is None:
            self._pending_input.append(data)
        else:
            self._write(data)

    def clear(self) -> None:
        """Wipe the screen and scrollback; a running shell keeps running and
        is nudged to repaint its prompt (\\x0c = Ctrl+L). The service wipes
        its model (what the history and the terminal tools read) and this
        terminal is redrawn from it."""
        if self._has_pty() and apilink.has(protocol.CAP_SHELLS):
            pty = self._view.pty
            try:
                self._client.request({"t": "clear", "pty": pty})
                self._take_reach(self._view.attach(pty))
            except (RequestRefused, ValueError):
                self.terminal.reset(False, True)
            self._write(b"\x0c")
            return
        self.terminal.reset(False, True)

    def page_state(self) -> dict:
        """This shell's slot in a serialized dock layout (see panellayout):
        its kind plus the history ordinal its scrollback file is keyed by,
        and whether it ran inside the sandbox or in the session's client
        network — restored as the same kind."""
        state = {"kind": "shell", "hist": self.hist}
        if self.sandboxed:
            state["sandboxed"] = True
        if self._network:
            state["reach"] = True
        return state

    def capture_contents(self) -> str:
        """The panel's current text contents including scrollback (plain text
        — VTE's dump carries no colors or attributes). The service's screen
        model is the text of record (§3.3): its capture, the same text the
        panel history is written from; the widget's own text before a pty
        exists."""
        if self._has_pty():
            try:
                return str(self._client.request({"t": "pty.capture", "pty": self._view.pty}).get("text", ""))
            except (RequestRefused, ValueError):
                return ""
        return _capture_contents(self.terminal)

    def apply_settings(self, settings: dict) -> None:
        font = settings.get("font") or ""
        self.terminal.set_font(Pango.FontDescription.from_string(font) if font else None)
        try:
            self.terminal.set_scrollback_lines(int(settings.get("scrollback") or 10_000))
        except (TypeError, ValueError):
            pass
        themes.apply_terminal_theme(self.terminal, settings.get("terminal_theme"))
        # What the service answers this shell's colour queries with.
        self._view.set_term(_service_term(settings.get("terminal_theme"), self.terminal))
        self._easy_copy_paste = bool(settings.get("easy_copy_paste"))
        self._keys = keymap.KeyMatcher.from_settings(settings)

    # -- PanelPage protocol (see panelstrip) -------------------------------

    def page_title(self) -> str:
        if self.sandboxed:
            return _("Sandboxed shell {number}").format(number=self._number)
        if self._network:
            # Short, or a tab of ordinary width fades out before the number.
            title = _("Network {number} (ended)") if self._ended else _("Network {number}")
            return title.format(number=self._number)
        return _("Terminal {number}").format(number=self._number)

    def page_icon(self) -> str | None:
        if self.sandboxed:
            return sandboxchip.ICON
        return reachchip.ICON if self._network else None

    def grab_page_focus(self) -> None:
        self.terminal.grab_focus()

    def page_busy(self) -> bool:
        return self.has_running_command()

    def holds_escape(self) -> bool:
        """Whether Escape belongs to this shell rather than to the dock's
        "put the maximized page back down" (see paneldock._on_max_key).

        It does whenever something owns the terminal's foreground: vim,
        less and every other full-screen program reads Escape, and a
        maximized one losing the key would be unusable. A shell sitting at
        its prompt has no use for a bare Escape, so there the restore wins
        — the same foreground test the close confirmation asks."""
        return self.has_running_command()

    def _on_key_pressed(self, ctrl, _keyval: int, _keycode: int, _state: Gdk.ModifierType) -> bool:
        event = ctrl.get_current_event()
        return event is not None and vtekeys.handle_panel_key(
            self.terminal, self._keys, self._easy_copy_paste, event
        )


class TerminalTab(Gtk.Box):
    """Embeds Vte.Terminal (with a find bar) and spawns an agent CLI into it."""

    __gsignals__ = {
        # Emitted when the agent process exits (int = exit status).
        "process-exited": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
        # Emitted when a tab started without a session id (new / continue)
        # discovers which session it is running (str = session id).
        "session-resolved": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # A sandboxed fork tab found the transcript the CLI minted for the
        # forked conversation: its id, for the sticky sandboxed set. The
        # tab itself stays bound to the id it was opened with.
        "fork-resolved": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # A short message for the user, to float over the window as a toast
        # (the tab has no overlay of its own): the sandbox chip's refusal of
        # a directory, and the like. Plain text — the window escapes it.
        "toast": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # Emitted (debounced) when a panel divider is moved: (scope, mode,
        # size) where scope is "home" (the shells' panel) | "page" (the
        # strip PR views and the other docked pages open into), mode is
        # "bottom" | "right", and size the new panel px size, so the window
        # can persist each as its own app-wide default.
        "panel-size-changed": (GObject.SignalFlags.RUN_FIRST, None, (str, str, int)),
        # Emitted when rotating a tab re-homed the panel: "bottom" | "right",
        # the edge the window persists as the app-wide default (as it does
        # for the whole-panel swap win.swap-panel fires).
        "panel-position-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # Emitted when either of the tab's terminals rings BEL, for the
        # window's visual bell.
        "bell": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # Emitted when the images this session has seen change (object = their
        # attachrecords records, newest first), so the window can save them
        # against the session. Guarded like the tab's PR writes: a sighting of
        # an image already on the list that changes nothing about it says
        # nothing.
        "attachments-changed": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        # The service's activity verdicts for this tab's session, keyed by
        # its handle (the placeholder row's, before the session has a row;
        # a row's own flags travel on its item): busy went on or off, and a
        # run finished (PR-1.12a, D29).
        "activity-changed": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
        "run-finished": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # The graceful close's budget ran out on the service: the window
        # decides (a forced close). str = the phase ("agent" | "shell").
        "close-budget": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # Emitted when this tab's stashed composer draft changes (str = the
        # draft, "" when it has been taken back or emptied), so the window
        # can save it against the session. See _stash_draft.
        "draft-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # The new-chat screen (a tab opened with new_chat=True, before its
        # first prompt is sent — see begin_session). "new-chat-changed" says
        # the draft's parts moved: text typed, the worktree box toggled, a
        # panel page opened or closed — the window debounces it into a
        # persisted draft. "new-chat-send" is the screen's Send: the prompt,
        # whether the worktree box is ticked, whether the Sandboxed box is,
        # the model picked ("" for the CLI's default) and the effort level
        # likewise; the window turns them into launch options (trust, the
        # flags) and calls begin_session.
        "new-chat-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "new-chat-send": (GObject.SignalFlags.RUN_FIRST, None, (str, bool, bool, str, str)),
        # The prompt the screen's Send left with the service is no longer
        # waited for: typed, or back in this tab's composer stash (see
        # prompt_owed).
        "prompt-typed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # Whether nobody has used the session yet (`unstarted_thread`) moved:
        # its CLI came to its empty box, or something was typed into it.
        "unstarted-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # Emitted (debounced) when the editor panel's divider is moved: the
        # new panel px size, so the window can persist it as the app-wide
        # default. Mirrors panel-size-changed, minus the mode — the editor
        # panel only ever has the one position.
        "editor-size-changed": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
        # The editor pane's detach button was clicked. The window owns the
        # pop-out (it has the application and AppState the new window needs),
        # so the tab just forwards the pane's request upward.
        "editor-pop-out-requested": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(
        self,
        cwd: str | None,
        session_id: str | None = None,
        fork: bool = False,
        settings: dict | None = None,
        provider: Provider | None = None,
        jsonl_path: str | Path | None = None,
        options=None,
        continue_recent: bool = False,
        initial_size: tuple[int, int] | None = None,
        new_chat: bool = False,
        worktree_default: bool = False,
        sandbox_default: bool = False,
        attach_pty: int | None = None,
    ) -> None:
        """*attach_pty* is an agent pty the service already runs (a session
        nobody here was showing, D31): the tab attaches to it instead of
        spawning one, and the session's facts arrive with the attach; a pty
        gone in the meantime leaves `attach_refused` set for the window to
        resume the session instead (§3.21).

        *new_chat* opens the tab on the new-chat screen instead of the
        agent's console: nothing is spawned until `begin_session`, which
        the screen's Send (the "new-chat-send" signal, via the window)
        reaches. *worktree_default* is what its worktree checkbox starts
        on, *sandbox_default* what its Sandboxed box starts on. Only a
        fresh session (no id, no continue) is ever a new chat.
        *continue_recent* asks the service for a --continue of the newest
        conversation in *cwd*: the service assembles that command, as it
        does every launch, from its own claude (PR-3.0 item 1).
        *options* carries a resumed session's sandbox decision too (see
        MainWindow.open_session): the plan is written here, at spawn."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        # The colour plain text is drawn in, once a theme has been applied;
        # None while the terminal is following the system colours. Read when
        # telling an agent's dim ghost text from typing (_theme_colours).
        self._terminal_fg: tuple[int, int, int] | None = None
        self._theme_name: str | None = None
        # The terminal has no child: it shows a pty of the service's pty
        # server over the socket (spec §3.4): fed by output frames, its
        # commits sent back as input, the session reading the service's
        # screen model. `_view` is the glue.
        self.terminal = ptyclient.ClientVte()
        self._client = _pty_client(
            weakly.callback(self._on_service_output), weakly.callback(self._on_service_event)
        )
        self._view = ptyclient.ClientTerminal(
            self.terminal, self._client, on_exited=weakly.callback(self._on_pty_exited)
        )
        # The session's logic is the service's (service/session.py, hosted
        # by service/hosting.py since PR-1.12a): everything the tab's
        # terminal is *for* — launching the agent, reading and writing its
        # input box, the resolver, the transcript, activity, the close. The
        # tab holds its mirror (clientsession.ClientSession): the last
        # `session` event's facts, read with no round trip, and the requests
        # the tab makes of it. The tab's names for all of it forward there.
        self.session = ClientSession(
            request=self._client.request,
            send=self._client.send,
            provider=provider or get_provider("claude"),
            session_id=session_id,
            fork=fork,
            options=options,
            continue_recent=continue_recent,
            cwd=cwd,
            jsonl_path=str(jsonl_path) if jsonl_path else None,
        )
        # What the spawn request carries besides the identity above: a
        # sandboxed fork's resolver mode (begin_session and the constructor
        # tail decide).
        self._fork_resolve = False
        # A tab opened over a running pty whose attach the service refused
        # (the pty ended between the sidebar's word and the click): the
        # window resumes the session instead (MainWindow.open_session).
        self.attach_refused = False
        # The open-cuts in flight, by the handle the service gave each: the
        # composer that asked, for as long as it is still this tab's and
        # still up (`_on_cut_event`).
        self._cuts: dict[str, ComposerView] = {}
        # The client's cwd tick while mapped (see _on_cwd_polled).
        self._cwd_tick: int | None = None
        # The tick's `cwd.settle` still out (one at a time), and the cwd the
        # editor last followed with no service to judge it (`_maybe_follow_editor`).
        self._settling_cwd = False
        self._followed_cwd: str | None = None
        # The saved records this tab shows less of than they hold, because a
        # family was missing as it opened (spec D5, ruling 20: a family-less
        # hello never shrinks a record). What this tab captures is then the
        # record as it was given, never its view of it, until a hello lists
        # the family and the view is still as it opened: then it is restored
        # whole and dropped (`_sync_saved_records`). `_layout_seed` is what
        # the dock captured as that view.
        self._layout_record: dict | None = None
        self._layout_seed: dict | None = None
        self._editor_record: dict | None = None
        # Whether this tab restored a saved layout, a saved editor state: one
        # emptied since is empty because it was closed, and is saved as such,
        # where in a tab that restored none it is one nobody used.
        self._layout_restored = False
        self._editor_restored = False
        # The session's shells that ran before this tab opened (`panel.list`)
        # and that no page shows yet, and the timer that opens pages for them.
        self._live_shells: list[dict] = []
        self._shells_listed = False  # the service answered the last ask for them
        # `ReachChip.network_standing` when the Network terminals last heard.
        self._network_standing: tuple = ()
        self._found_source = 0
        # The one of them the service marked `front`, until the beat after
        # which its page is brought forward (`_front_found_shell`).
        self._front_pty: int | None = None
        self._front_source = 0
        self._records_source: int | None = None
        # The new-chat screen, while the tab is one (None after begin_session
        # or for a tab that never was), and the draft id its panel history is
        # filed under meanwhile (see _history_id). The prompt Send hands over
        # waits in the session (Session.hold_new_chat_prompt).
        self._new_chat: NewChatView | None = None
        # Whether the new-chat screen's directory is a git checkout, as the
        # service answered (None until it does), and what waits for it.
        self._is_git_checkout: bool | None = None
        self._checkout_waiters: list[Callable[[bool | None], None]] = []
        self._checkout_asking = False  # an ask is out (`_ask_checkout`)
        self._checkout_reask_armed = False  # a reconnect will ask again (`_arm_checkout_reask`)
        self._history_key: str | None = None
        # Every _RootNameLinks watching a terminal inside this tab — the agent's
        # and one per panel shell — so a re-root can re-point them all. They
        # register themselves the first time they map, which is after this
        # constructor returns; it exists this early only so the _setup_links
        # calls below can never race it.
        self._root_name_links: list[_RootNameLinks] = []

        if initial_size is not None:
            # A tab whose page is never selected is never allocated, so its
            # child would otherwise come up at VTE's default 80x24 and stay
            # there — see Window.start_background_session. set_size reaches
            # the child's winsize with no allocation at all, but only if it
            # runs *before* the spawn at the end of this constructor: a
            # post-hoc call would let the CLI paint its first frame at 80
            # columns. Selecting the tab later hands allocation the wheel
            # back, which is an ordinary SIGWINCH the CLI redraws through.
            self.terminal.set_size(*initial_size)
        self.terminal.set_scrollback_lines(10_000)
        self.terminal.set_scroll_on_output(False)
        self.terminal.set_scroll_on_keystroke(True)
        self.terminal.set_mouse_autohide(True)
        # The sound belongs to the window, not to VTE (see Window._on_bell);
        # all this terminal does with a BEL is say that one arrived.
        self.terminal.set_audible_bell(False)
        self._name_links = _setup_links(self.terminal)
        vtekeys.setup_smooth_scroll(self.terminal)
        vtekeys.setup_scroll_zoom(self.terminal)
        weakly.connect_fn(self.terminal, "bell", self, lambda tab, _t: tab.emit("bell"))

        # Clicking into the terminal lowers whatever is raised over it —
        # the composer and the attachments gallery both ride the overlay as
        # stand-ins, and a click aimed past them at the terminal means
        # "back to the CLI". Capture phase, like the link and context-menu
        # gestures above, so it fires even when the running app has turned
        # on mouse reporting; the sequence is never claimed, so the click
        # still lands in VTE (focus, selection, links) as usual.
        dismiss = Gtk.GestureClick(button=0)
        dismiss.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        weakly.connect(dismiss, "pressed", self.dismiss_raised_panels, drop=True)
        self.terminal.add_controller(dismiss)

        self._easy_copy_paste = False
        self._keys = keymap.KeyMatcher(keybindings.current())
        self._setup_context_menu()
        self._setup_image_drop()

        self._search_bar = self._build_search_bar()
        self.append(self._search_bar)

        # The scrolled terminal, in the frame that pins it to the pty's grid
        # under "Sized for <device>" while another device owns the size
        # (ptyclient.TerminalFrame, PR-3.5).
        scrolled = ptyclient.TerminalFrame(self._view)
        # Where the terminal's menu lands (`contextmenu`), and looks its
        # actions up from.
        scrolled.insert_action_group("term", self._term_actions)

        # Floating composer button over the terminal's bottom-left corner —
        # opens the composer panel (a GUI prompt box, see collins/composer.py)
        # right where the CLI's own input box lives. Overlaid on the
        # scrolled terminal itself, inside the width clamp below, so it hugs
        # the corner of the terminal *content* — not the tab — when the clamp
        # centers a width-limited terminal between gutters. Shown only for
        # providers with an input box Collins can cut a prompt out of (the
        # clear_prompt_keys probe; base agents return None); whether the
        # agent is actually running is checked at click time, like "Add to
        # chat" (see add_file_to_chat).
        self._composer_overlay_btn = Gtk.Button(
            icon_name="document-edit-symbolic",
            halign=Gtk.Align.START,
            valign=Gtk.Align.END,
            margin_start=5,
            margin_bottom=5,
            tooltip_text=keybindings.with_hint(_("Open composer"), "win.toggle-composer"),
        )
        self._composer_overlay_btn.add_css_class("attach-overlay")
        weakly.connect(self._composer_overlay_btn, "clicked", self.open_composer, drop=True)
        # The user setting behind the button (default on); the docked state
        # and provider gate join it in _sync_composer_overlay_btn. Held
        # separately so a dock/undock can recompute without settings in hand.
        self._composer_overlay_setting = True
        self._composer_overlay_btn.set_visible(self._provider_has_prompt_box())
        # The composer itself is built lazily on first open (_ensure_composer);
        # only its future overlay slot exists up front.
        self._composer: ComposerView | None = None
        self._composer_revealer: Gtk.Revealer | None = None
        self._composer_page: ComposerPage | None = None  # set while docked
        self._prompt_owed = ""  # a new chat's first prompt, until it is typed
        self._prompt_handle = ""  # ...and the session it was given to, by handle
        self.orphan_draft_kept = False  # its unfiled text is a draft already (MainWindow)
        # What a new-chat screen last restored of its draft, or wrote to it
        # (newchat.draft_content); None for neither (MainWindow).
        self.draft_stated: list | None = None
        # This tab started a new session, with no prompt, and nothing yet says
        # that somebody used it. One of the things `untouched` asks.
        self._fresh_spawn = False
        self._composer_enter_sends = True
        self._composer_spell_click = True
        self._composer_font = ""
        self._composer_on_typing = False
        # The confirm_merges setting, at its shipped default until the first
        # apply_settings lands: a merge asks before it goes ahead. Read by the
        # PR actions this tab hosts (see _pr_action_host).
        self._confirm_merges = True
        # The git_parent_branch setting — the default parent branch name
        # the git page measures against when no PR names one ("" =
        # automatic); at its shipped default until apply_settings lands.
        # Read on every resolution (see _git_parent_branch).
        self._git_parent_setting = ""
        # An open that has been asked for but hasn't reached the screen yet:
        # the panel is revealed from an idle, so two keys pressed in the same
        # frame both find a composer that isn't open (see open_composer).
        self._composer_opening = False
        # A draft a close couldn't hand back to the CLI's input box (the
        # agent had left the terminal, where typing it back would have run
        # it as commands): re-seeded into the next composer this tab opens
        # (see _stash_draft), and saved against the session by the window,
        # so it outlives the tab and the app too.
        self._composer_stash = ""
        # The saved draft the composer was seeded with, while its saved copy
        # stands: until it is spent (see _spend_draft).
        self._filed_draft = ""
        # A saved draft came with the session and its composer has yet to be
        # raised for it (see _reopen_for_draft).
        self._draft_reopen_owed = False

        # The attachments handle: a slim pill on the terminal's right edge,
        # the composer button's counterpart on the other axis, opening the
        # gallery of images this session has seen (collins/attachpanel.py).
        # Always there, empty list or not — a panel nobody can find until it
        # is already full is a panel nobody finds — and it toggles: a second
        # click on the handle that raised the panel lowers it again.
        # It also lights up: while pictures have landed that the panel wasn't
        # on screen to show, the pill itself goes the app's attention orange
        # (the ".unseen" class, painted in themes.py) rather than growing a
        # badge of its own. On something this size that is the legible move —
        # a dot in the corner of an 18px pill is a smudge, and a numeral on
        # it is a numeral nobody reads, so the count goes in the tooltip and
        # the handle carries the signal with its whole surface.
        self._attachments_btn = Gtk.Button(
            icon_name="mail-attachment-symbolic",
            halign=Gtk.Align.END,
            valign=Gtk.Align.CENTER,
            margin_end=5,
            tooltip_text=_("Images and files this session has seen"),
        )
        self._attachments_btn.add_css_class("attach-overlay")
        self._attachments_btn.add_css_class("attachments-handle")
        weakly.connect(self._attachments_btn, "clicked", self.toggle_attachments, drop=True)
        # Built lazily on first open, like the composer; only the slot it
        # will ride in exists up front.
        self._attachments_view: attachpanel.AttachmentsView | None = None
        self._attachments_revealer: Gtk.Revealer | None = None
        self._attachments_page: attachpanel.AttachmentsPage | None = None  # docked
        self._git_page: GitPage | None = None  # one per tab, nulled by _on_git_page_closed
        # An open asked for but not yet on screen: the panel is revealed from
        # an idle, so without this a second click in the same frame reads as
        # "not open yet" and opens it again instead of closing it.
        self._attachments_opening = False
        # The images the badge is counting, and the moment the list was last
        # accounted for — this tab's opening, and thereafter every time the
        # panel was on screen. Everything dated before it has had its chance
        # to be seen and is not news (see attachrecords.unseen).
        self._attachments_unseen: set[str] = set()
        self._attachments_since = time.time()
        self._sync_attachments_handle()
        # And the pictures that have been up in the lightbox this run, which
        # the handle never lights for: whoever it would be alerting watched
        # them arrive full-screen (see _behold_attachment).
        self._attachments_beheld: set[str] = set()
        # The panel opening by itself: whether it still may (armed until the
        # panel is opened, however it was opened — see
        # _consider_attachments_dock), whether one is on its way to the
        # screen, and the moment this tab opened, which is what separates a
        # picture landing now from the history a resumed session hands over.
        self._attachments_autodock = True  # the setting; apply_settings pushes it in
        self._attachments_armed = True
        self._attachments_docking = False
        self._attachments_remap = False
        self._attachments_born = self._attachments_since
        # Room is a thing only a tab on screen has: an unmapped one measures
        # 0 and can never be found wide enough, so every tab switch re-asks
        # for the tab being switched to.
        weakly.connect(self, "map", self._recheck_attachments_room, drop=True)

        self._content_overlay = Gtk.Overlay(child=scrolled)
        content_overlay = self._content_overlay
        content_overlay.add_overlay(self._composer_overlay_btn)
        content_overlay.add_overlay(self._attachments_btn)

        self._terminal_max_width = 0
        self._side_panel_extra = 0  # columns past it, while the CLI shows a side panel
        self._side_panel_basis = (0, 0)  # the maximum and the cell width that was worked out for
        self._side_panel_gone = 0  # the timer that takes them back
        weakly.connect(self.terminal, "char-size-changed", self._apply_width_clamp, drop=True)
        # Past "terminal_max_width", the clamp stops growing the terminal and
        # centers it instead; see _apply_terminal_max_width. Unset until
        # apply_settings runs, so it must start unconstrained rather than at
        # Adw.Clamp's own default (600px).
        self._width_clamp = Adw.Clamp(
            child=content_overlay,
            hexpand=True,
            vexpand=True,
            maximum_size=_UNLIMITED_CLAMP_WIDTH,
            tightening_threshold=_UNLIMITED_CLAMP_WIDTH,
        )

        # The terminal is the single live view. The "terminal-gutter" class
        # paints the space the clamp leaves beside the terminal, kept in step
        # with the terminal's own theme (themes.py).
        self._overlay = Gtk.Overlay()
        self._overlay.set_vexpand(True)
        self._overlay.add_css_class("terminal-gutter")
        self._overlay.set_child(self._width_clamp)
        # The visual bell over the terminal itself: a veil the window tints
        # for a beat when this tab's terminal rings (flash_bell, from
        # MainWindow._flash_session). The header bar, the tab header and the
        # sidebar row flash too, but for the tab the user is looking at
        # those are the wrong places — the tab bar is hidden by default and
        # the selected row is already the accent colour — so the flash
        # lands where their eyes are. Transparent at rest and never a
        # pointer target, so it costs the terminal nothing between bells.
        self._bell_veil = Gtk.Box(can_target=False)
        self._bell_veil.add_css_class("bell-veil")
        self._overlay.add_overlay(self._bell_veil)
        # The terminal *and* its gutters, as one widget: where the window
        # hangs the "user is at this tab" click gesture (see
        # MainWindow._wire_tab), so a click beside a width-limited terminal
        # counts as presence the same as a click into it.
        self.terminal_area: Gtk.Widget = self._overlay
        # A click that lands on the gutter itself — not the terminal, nor a
        # panel raised over it — puts the keyboard in the terminal, as the
        # click would have if it had been a few pixels further in. Bubble
        # phase, so a click the composer's text view took stays there.
        gutter_click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
        weakly.connect(gutter_click, "pressed", self._on_gutter_click)
        self._overlay.add_controller(gutter_click)

        # What the dock's fixed leaf holds: the terminal (and its gutters),
        # or — for a tab opened as a new chat — a stack that shows the
        # new-chat screen in its place until the first prompt is sent, when
        # `begin_session` flips it to the terminal. The screen sits *inside*
        # the dock's leaf on purpose: Ctrl+J's terminal and every other panel
        # page open beside it exactly as they would beside the console, and
        # stay put through the flip. A tab that isn't a new chat skips the
        # stack — the console is the leaf, as it always was.
        stage: Gtk.Widget = self._overlay
        if new_chat and session_id is None and not continue_recent:
            self._new_chat = NewChatView(
                cwd=cwd or str(Path.home()),
                pick_attach=weakly.callback(self._pick_file_for_composer),
                file_reference=weakly.fn(self, lambda tab, name: tab.provider.file_reference(name, cwd)),
                notify=weakly.callback(self.feed_message),
                worktree_default=worktree_default,
                # Whether `cwd` is a checkout is the service's answer, asked
                # below; the checkbox stays out until it lands, and a Send
                # before then carries the hidden box's wish (None).
                is_git=None,
                model=(options.model if options else "") or "",
                pick_model=bool(self.provider.session_models()),
                effort=(options.effort if options else "") or "",
                pick_effort=self._can_switch_effort(),
                sandbox_default=sandbox_default,
                # The service's verdict as this client last heard it — never
                # a probe of our own; the app refreshes the box when it lands.
                sandbox_available=sandboxstatus.probe_reason() == "",
            )
            weakly.connect_fn(self._new_chat, "changed", self, lambda tab, _v: tab.emit("new-chat-changed"))
            self._ask_checkout()
            weakly.connect_fn(
                self._new_chat,
                "send-requested",
                self,
                lambda tab, _v, text, worktree, sandbox, model, effort: tab.emit(
                    "new-chat-send", text, worktree, sandbox, model, effort
                ),
            )
            self._stage = Gtk.Stack(vexpand=True, hexpand=True)
            self._stage.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
            self._stage.add_named(self._overlay, "terminal")
            self._stage.add_named(self._new_chat, "new-chat")
            self._stage.set_visible_child_name("new-chat")
            stage = self._stage
            self.terminal_area = stage

        # The panel dock — strips of panel pages (shells, for now) split
        # around the agent terminal in a tree of fixed-axis paneds. Pages
        # move between strips by reparenting, so shells keep running; the
        # old bottom↔right orientation flip is gone (swap now *moves* the
        # shells to the other home edge). Divider sizes ride per-paned
        # PanedSizers inside the dock; the home strip's re-emits here as
        # panel-size-changed so the window can persist app-wide defaults.
        panel_right = bool(settings) and settings.get("panel_position") == "right"
        self._dock = PanelDock(
            terminal=stage,
            strip_factory=weakly.callback(self._make_panel_strip),
            home_position="right" if panel_right else "bottom",
        )
        weakly.connect_fn(self._dock, "bell", self, lambda tab, _dock: tab.emit("bell"))
        weakly.connect_fn(
            self._dock,
            "size-changed",
            self,
            lambda tab, _dock, scope, mode, size: tab.emit("panel-size-changed", scope, mode, size),
        )
        weakly.connect_fn(
            self._dock,
            "home-changed",
            self,
            lambda tab, _dock, mode: tab.emit("panel-position-changed", mode),
        )
        self._dock.set_focus_terminal(weakly.callback(self.grab_terminal_focus))
        self._dock.set_page_factory(weakly.callback(self._make_panel_page))

        # Editor panel: a full-height right column beside the terminal↔shell
        # split above, in a new outer paned. Built now (but hidden) rather
        # than on first toggle, so per-session restore can reopen it without
        # a construct-on-demand race.
        # The cwd the tab was handed, as it is (D39): whether it is still a
        # directory is the service's to say, and where the session starts
        # when it is not comes back in the `spawn` reply (or, for a pty the
        # tab attaches to, in its row); `_land_where_the_service_says`
        # moves the editor there.
        editor_root = cwd or str(Path.home())
        # Where bare root-name links look (_RootNameLinks): the directory the
        # editor opens at. That includes the service's fallback,
        # deliberately: when a project dir is gone this whole tab is
        # rooted where the session started instead — the editor, quick open,
        # and click-time resolution — so bare names follow suit (the
        # editor's `root-changed`) rather than becoming the one link kind
        # that goes dark.
        self.link_root: str = editor_root
        self._editor = editor.EditorPane(editor_root)
        self._sync_follow_judge()
        self._editor.image_session = weakly.callback(self.image_session, dead="")
        self._editor_detached = False  # pane reparented into its own EditorWindow
        self._image_asks = editorfiles.LatestAsk()  # the lightbox's opens, newest wins
        # Ctrl+clicks, numbered at the press: of two that end in the
        # lightbox the newer click's picture stays (`ClickOrder`).
        self.link_clicks = editorfiles.ClickOrder()
        self._outer = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, vexpand=True)
        self._outer.set_wide_handle(True)
        self._outer.set_resize_start_child(True)
        self._outer.set_shrink_start_child(False)
        self._outer.set_resize_end_child(False)
        self._outer.set_shrink_end_child(False)
        self._outer.set_start_child(self._dock)
        self._editor.set_visible(False)
        self._outer.set_end_child(self._editor)
        weakly.connect_fn(
            self._editor, "request-pop-out", self, lambda tab, _e: tab.emit("editor-pop-out-requested")
        )
        weakly.connect(self._editor, "add-to-chat", self._on_editor_add_to_chat)
        weakly.connect(self._editor, "root-changed", self._on_editor_root_changed)
        # The editor paned's counterpart to the dock's sizers — one fixed key,
        # since the editor column only ever has the one position. Its
        # size-changed re-emits as editor-size-changed (minus the key).
        self._outer_sizer = PanedSizer(
            self._outer,
            key=lambda: "editor",
            occupied=weakly.fn(self, lambda tab: tab.editor_visible, dead=False),
        )
        weakly.connect_fn(
            self._outer_sizer,
            "size-changed",
            self,
            lambda tab, _s, _key, size: tab.emit("editor-size-changed", size),
        )
        # A panel tab the dock maximizes floats over the *whole* tab, so its
        # overlay wraps the outer paned (dock plus editor column) rather
        # than living inside the dock; the dock only decides what goes in
        # it. The footer below stays out: a status bar the overlay covered
        # would take this tab's PR chips and cwd off screen with it.
        self._max_overlay = Gtk.Overlay(child=self._outer, vexpand=True)
        self._dock.set_maximize_host(self._max_overlay)
        self.append(self._max_overlay)

        self._footer_cwd: str | None = None  # last value shown in the footer
        self._footer_branch: str | None = None
        self._footer_model: str | None = None  # model id, as the transcript writes it
        self._footer_effort: str | None = None  # effort level, likewise
        # What the chips currently show — the newest of the PRs the session
        # tracks (Session.tracked_prs), with their status.
        self._footer_prs: list[PullRequest] = []
        self._saved_pr_records: list[dict] = []  # last records written to the hub
        # The app-wide PR hub (see prstore), handed over by the window as the
        # tab is added. The tab writes its footer list through it and follows
        # everyone else's writes and fetches from it; a tab without one (unit
        # tests, mostly) keeps its chips to itself.
        self._pr_store = None
        self._pr_store_handlers: list[int] = []
        # Whether a PR joining this session opens its page unbidden (the
        # open_pr_panel_on_attach setting, pushed in by apply_settings).
        self._auto_open_prs = False
        # Every image this session has been shown, key -> the sighting (see
        # attachrecords). Kept apart from anything a poll produces and folded
        # in on collection, for the reason attach_pr gives: a sighting lands
        # from a tool call or a click at a moment of its choosing, and a
        # transcript update already in flight replaces what it collected
        # wholesale when it finishes. Replaced wholesale here too, never
        # mutated, so the update thread never reads a half-written dict.
        self._attachments: dict[str, attachrecords.Attachment] = {}
        self._restored_attachments: list[attachrecords.Attachment] = []  # from a previous run
        # And the polled source those are kept apart from: the images the
        # transcript scan noticed, replaced wholesale by every update.
        self._scanned_attachments: list[attachrecords.Attachment] = []
        self._struck_attachments: set[str] = set()  # removed from the panel by hand
        self._saved_attachment_records: list[dict] = []  # last records handed to the window
        self._pr_focus_refresh_at = 0  # last time coming into view forced a refetch
        self.append(self._build_footer())

        # The terminal.* chords — copy, paste, find, newline, zoom — read
        # by hand rather than as GTK shortcuts (see keymap.KeyMatcher).
        keys = Gtk.EventControllerKey()
        weakly.connect(keys, "key-pressed", self._on_key_pressed)
        self.terminal.add_controller(keys)

        if settings:
            self.apply_settings(settings)
        if self._new_chat is not None:
            return  # nothing runs until the screen's Send (begin_session)
        # A fork keeps the original's id for the tab, but the CLI mints a
        # new one for the conversation — and that one must be sticky too,
        # or resuming the fork's own row later runs unboxed. The service's
        # resolver finds its transcript and reports the id on
        # "fork-resolved" instead of binding the tab to it.
        self._fork_resolve = bool(fork and self.sandboxed)
        weakly.connect_fn(self, "map", self, lambda tab, _w: tab.session.arm_resolver())
        if attach_pty is not None:
            self._service_attach(int(attach_pty))
        else:
            self._service_spawn(cwd)

    # -- the session, forwarded ------------------------------------------------
    #
    # What the tab's callers (the window, the app, the MCP handlers, the e2e
    # checks) have always read and written on a tab, now held by its Session.

    @property
    def session_id(self) -> str | None:
        """The session this tab runs, None until a fresh one resolves."""
        return self.session.session_id

    @property
    def fork(self) -> bool:
        """Whether the tab forked the session it was opened with, and has no
        id of its own to file anything under."""
        return self.session.fork

    @fork.setter
    def fork(self, fork: bool) -> None:
        self.session.fork = fork

    @property
    def provider(self) -> Provider:
        return self.session.provider

    @property
    def _options(self):
        return self.session.options

    @property
    def _cwd(self) -> str | None:
        return self.session.cwd

    # -- the probe (D27): the e2e checks' door past the protocol ----------------

    def probe(self, name: str):
        """A session attribute on the service by (dotted) name, JSON-encoded
        (`debug.session.get`): what the checks read where they read the
        session's privates. Served only by a service running with
        ``COLLINS_DEBUG_API=1``."""
        return self.session.probe(name)

    def probe_set(self, name: str, value) -> None:
        self.session.probe_set(name, value)

    def probe_call(self, name: str, *args):
        return self.session.probe_call(name, *args)

    # -- the new-chat screen -------------------------------------------------

    @property
    def is_new_chat(self) -> bool:
        """Whether the tab is still on its new-chat screen: no agent, no
        shell, a draft. False from `begin_session` on, and for every tab that
        was opened straight onto a console."""
        return self._new_chat is not None

    @property
    def start_cwd(self) -> str | None:
        """The directory the tab was handed to start in — what a draft is
        filed against, and what its Send launches in."""
        return self._cwd

    @property
    def launch_options(self):
        """The SessionOptions the tab was opened with (a start_session
        caller's model and permission mode), or None."""
        return self._options

    @property
    def sandboxed(self) -> bool:
        """Whether this tab's agent runs inside a sandbox — as launched, not
        as the settings now say. What the /bg and attach guards ask."""
        return self.session.sandboxed

    @property
    def sandbox_plan_path(self) -> str | None:
        """The plan file the running box was built from (None for an
        unsandboxed tab, or before the launch settled): what the footer
        chip reads back, what a sandboxed panel shell spawns through, and
        what a sibling's plan is derived from."""
        return self.session.sandbox_plan_path

    @property
    def sandbox_box(self) -> str:
        """The id of the box this tab's session runs in, "" for an
        unsandboxed tab or before the launch settled (the service records
        it against the session id once the resolver binds it)."""
        return self.session.sandbox_box or ""

    def new_chat_text(self) -> str:
        return self._new_chat.text() if self._new_chat is not None else ""

    def seed_new_chat_text(self, text: str) -> None:
        """Put *text* in the screen's composer, cursor at the end — a
        screenshot's staged prompt, or anything else that wants the box
        filled without restoring a whole draft (restore_new_chat)."""
        if self._new_chat is not None:
            self._new_chat.set_text(text)

    @property
    def is_git_checkout(self) -> bool:
        """Whether the new-chat screen's directory is a git checkout, the
        service's answer (`checkouts.ask`); False until it lands."""
        return bool(self._is_git_checkout)

    def when_checkout_known(self, then: Callable[[bool | None], None]) -> None:
        """`then(answer)` once the service has answered whether the new-chat
        screen's directory is a git checkout: at once when it has, else when
        it lands. A Send that beats the answer (a round trip to a service
        on another machine is long enough to type a line in) waits here:
        the screen sends the hidden box's wish until then (`newchat.
        worktree_wish`), so a default-on project is not launched plain.

        *answer* is True, False, or None when the service could not be
        asked (`checkouts.ask_answer`: a refusal, no link, or nothing
        within its ANSWER_TIMEOUT_S). None is not remembered: the box
        stays out, the screen keeps its wish, and the next caller asks
        again, so a Send after a failed answer is a fresh question. A
        screen whose own first ask failed (built while the link was down
        or the service stalled: a *Restart service*, a reconnect after
        sleep) would otherwise never show its box in a project whose
        default is off, since no Send there asks; so a failed ask arms
        one re-ask on the next reconnect (`remotefiles.Watcher.on_reset`,
        the `_RootNameLinks` idiom) while the screen stands."""
        if self._is_git_checkout is not None:
            then(self._is_git_checkout)
            return
        self._checkout_waiters.append(then)
        self._ask_checkout()

    def _ask_checkout(self) -> None:
        """Ask the service about the screen's directory, one ask at a time."""
        if self._checkout_asking:
            return
        self._checkout_asking = True
        checkouts.ask_answer(self.start_cwd or "", weakly.callback(self._on_new_chat_checkout))

    def _on_new_chat_checkout(self, answer: bool | None) -> None:
        self._checkout_asking = False
        if answer is not None:
            self._is_git_checkout = bool(answer)
            self._disarm_checkout_reask()
            if self._new_chat is not None:
                self._new_chat.set_is_git(bool(answer))
        elif self._new_chat is not None:
            self._arm_checkout_reask()
        waiters, self._checkout_waiters = self._checkout_waiters, []
        for then in waiters:
            then(answer)

    def _arm_checkout_reask(self) -> None:
        """The next reconnect asks `_ask_checkout` again, once."""
        if not self._checkout_reask_armed:
            self._checkout_reask_armed = True
            remotefiles.watcher().on_reset(self._reask_checkout)

    def _disarm_checkout_reask(self) -> None:
        if self._checkout_reask_armed:
            self._checkout_reask_armed = False
            remotefiles.watcher().off_reset(self._reask_checkout)

    def _reask_checkout(self) -> None:
        self._disarm_checkout_reask()
        if self._new_chat is not None and self._is_git_checkout is None:
            self._ask_checkout()

    def set_new_chat_held(self, held: bool) -> None:
        """A Send is waiting for the checkout answer (`MainWindow.
        _on_new_chat_send`): the whole screen (the box, the pickers, the
        checkboxes, Send) is insensitive for the wait, so nothing typed or
        picked after the Send is thrown away by the launch it is waiting
        on, and a dead-looking Send is not pressed again. Undone when the
        hold ends without a launch; a launch hides the screen for good."""
        if self._new_chat is None:
            return
        self._new_chat.set_sensitive(not held)
        if not held and self.get_mapped():
            self._new_chat.focus()

    @property
    def new_chat_held(self) -> bool:
        return self._new_chat is not None and not self._new_chat.get_sensitive()

    def new_chat_worktree_choice(self) -> bool | None:
        """The screen's worktree box as the user left it, None while it still
        follows the project's default (see NewChatView.worktree_choice)."""
        return self._new_chat.worktree_choice() if self._new_chat is not None else None

    def set_sandbox_available(self, available: bool, default: bool) -> None:
        """Hand the new-chat screen the probe's verdict once it lands (see
        NewChatView.set_sandbox_available); a no-op off the screen."""
        if self._new_chat is not None:
            self._new_chat.set_sandbox_available(available, default)

    def new_chat_sandbox_choice(self) -> bool | None:
        """The screen's Sandboxed box as the user left it, None while it
        still follows the project's default (see NewChatView.sandbox_choice)."""
        return self._new_chat.sandbox_choice() if self._new_chat is not None else None

    def new_chat_model(self) -> str:
        """The screen's model pick, "" while it stands on the CLI's default
        (see NewChatView.model)."""
        return self._new_chat.model() if self._new_chat is not None else ""

    def new_chat_effort(self) -> str:
        """The screen's effort pick, "" while it stands on the CLI's default
        (see NewChatView.effort)."""
        return self._new_chat.effort() if self._new_chat is not None else ""

    def new_chat_worthy(self) -> bool:
        """Whether the screen holds anything worth keeping as a draft: text,
        or a panel page open beside it (see newchat.draft_worthy). A Local
        terminal is none: it would not come back with the draft."""
        if self._new_chat is None:
            return False
        kept = any(getattr(page, "page_kind", None) != "local" for page in self._dock.pages())
        return newchat.draft_worthy(self._new_chat.text(), kept)

    def restore_new_chat(
        self,
        draft_id: str,
        text: str,
        worktree: bool | None,
        layout: dict | None,
        model: str = "",
        effort: str = "",
        sandbox: bool | None = None,
    ) -> None:
        """Put a kept draft back on the screen: its text, its checkboxes, its
        model and effort picks, and the dock the way it was left — shells
        and their scrollback included, which are filed under the draft id
        until the session starts (see _history_id)."""
        if self._new_chat is None:
            return
        self._history_key = draft_id
        self._rekey_panel_shells()
        self._new_chat.set_text(text)
        self._new_chat.set_worktree_choice(worktree)
        self._new_chat.set_sandbox_choice(sandbox)
        self._new_chat.set_model(model)
        self._new_chat.set_effort(effort)
        if layout:
            self.restore_panel_layout(layout)

    def set_new_chat_history_key(self, draft_id: str) -> None:
        """File this screen's panel scrollback under *draft_id* from now on —
        what a fresh new chat gets the moment it becomes a draft."""
        if self._new_chat is not None:
            self._history_key = draft_id
            self._rekey_panel_shells()

    def begin_session(self, options, prompt: str) -> None:
        """The screen's Send, once the window has settled the launch options
        (trust written where the CLI reads it, the worktree flag decided):
        spawn the shell and the agent as a console tab would have at open,
        show the console, and type *prompt* in the moment the CLI is at its
        input box (`Session._new_chat_prompt_tick`) — the background spawn's
        prompt-poll, done in the foreground. An empty *prompt* is the
        screen's *Empty Session*: the agent is left at its own input box,
        with no poll waiting to type anything in. The dock's pages ride
        along: they hang off the leaf the stack sits in, not off the screen.

        The screen widget stays in the stack, hidden, rather than being torn
        down: its composer may be mid-drop when Send is clicked, and a
        destroyed drop target is a crash, not a no-op.
        """
        view = self._new_chat
        if view is None:
            return
        self._new_chat = None
        self._disarm_checkout_reask()
        self._history_key = None
        self._rekey_panel_shells()
        self.session.options = options
        self._stage.set_visible_child_name("terminal")
        self._prompt_owed = prompt
        self._service_spawn(self._cwd, prompt=prompt)
        self._prompt_handle = (self.session.handle or "") if prompt else ""
        if self.pty_id is None:
            self._settle_prompt(lost=True)  # refused: nobody will type it
            self._reach_chip.forget()  # nor is there a session to lend to
        # Shells open right now, at a launch that will move into a worktree,
        # get the offer to move with it once the worktree exists.
        if bool(options and options.worktree) and bool(self._dock.shell_pages()):
            self.session.set_shells_follow_armed(True)
        self.grab_terminal_focus()

    def prompt_owed(self) -> bool:
        """Whether the new-chat screen's prompt is still to be typed. The
        service types it once the CLI is at its input box, and hands it back
        to an attached tab when the CLI never gets there, so a switch leaves
        this one open until then (`MainWindow._make_room`)."""
        return bool(self._prompt_owed)

    def _settle_prompt(self, lost: bool = False) -> None:
        """The wait for the prompt is over. *lost*: it was neither typed nor
        handed back (a refused spawn, a shell that ended first, a service
        restarted before it was typed), so it goes to the stash as the
        service would have sent it. A shell that ended closes its tab next,
        and the window makes the stash a draft
        (`MainWindow._keep_orphan_draft`). The copy stays even when the
        session's id comes after all: a restart can have typed the prompt
        unheard, but the id proves nothing of it (another session in the
        folder can hold it, `Session._resolve_transcript`)."""
        prompt, self._prompt_owed, self._prompt_handle = self._prompt_owed, "", ""
        if not prompt:
            return
        if lost and not self._composer_stash:
            self._stash_draft(prompt)
        self.emit("prompt-typed")

    def unsent_text(self) -> bool:
        """Whether this tab holds something a person wrote and has not sent
        that a detach would lose: a comment or a reply on a PR page, a note
        being written on the git page, or a composer's text while there is
        no session id to file it under (`MainWindow._save_composer_draft`).
        A session with an id keeps its composer's text across a detach."""
        if any(
            page.unsent() for page in self._dock.pages() if getattr(page, "page_kind", None) == "pr"
        ):
            return True
        if self._git_page is not None and self._git_page.diff_view.unsaved_note():
            return True
        return (self.fork or not self.session_id) and quitrules.has_text(
            [self.capture_composer_draft()]
        )

    def untouched(self) -> bool:
        """Whether this tab started a new session that nobody has used: no
        prompt was handed over with it, nothing a person did went to its
        terminal from here, no other client ever took it over, and it sits at
        an empty box with nothing in the composer. A switch ends such a
        session as a quit does (`MainWindow._make_room`). Any doubt is False:
        the session is then left running, which costs a row and never
        somebody's work."""
        return (
            self._fresh_spawn
            and not self.session.touched
            and not self._view.touched
            and not self._view.lost_role
            and self.session.unstarted_thread()
            and not self.session.busy
            and not quitrules.has_text([self.capture_composer_draft()])
        )

    def _note_new_chat_change(self) -> None:
        """A dock change that may make (or unmake) the screen a draft."""
        if self._new_chat is not None:
            self.emit("new-chat-changed")

    # -- spawning ----------------------------------------------------------
    #
    # The launch — the command, the sandbox plan, the reaped worktree put
    # back, the worktree launch watched, the restart — is the session's,
    # on the service (Session.spawn and what follows it, built by the
    # service's `spawn` for an agent); the tab asks and shows.

    def _service_spawn(self, cwd: str | None, prompt: str = "") -> None:
        """Ask the service for this tab's session: a `spawn` of kind agent
        carrying what the session is built from (the id to resume, the
        fork, the options, a --continue, the transcript, a
        new-chat *prompt* to type once the CLI is at its box) at this
        terminal's grid; then show its pty. The service builds the shell's
        environment, progress declarations included, from its own, and the
        session types. A refusal is painted where the spawn error goes."""
        view, session = self._view, self.session
        cols, rows = view.grid()
        fresh = not (session.session_id or session.fork or session.continue_recent or prompt)
        request: dict = {"t": "spawn", "kind": "agent", "cols": cols, "rows": rows}
        request["cwd"] = cwd or str(Path.home())
        request["provider"] = session.provider.id
        if session.session_id:
            request["session"] = session.session_id
        if session.fork:
            request["fork"] = True
        if session.continue_recent:
            request["continue_recent"] = True
        if session.transcript_path:
            request["jsonl_path"] = session.transcript_path
        if self._fork_resolve:
            request["fork_resolve"] = True
        if prompt:
            request["prompt"] = prompt
        options = session.options
        if options is not None:
            request.update(
                model=options.model,
                effort=options.effort,
                permission_mode=options.permission_mode,
                add_dirs=list(options.add_dirs),
                worktree=bool(options.worktree),
                worktree_name=options.worktree_name,
                sandbox=bool(options.sandbox),
            )
            if options.sandbox_box:
                request["sandbox_box"] = options.sandbox_box
            if options.sandbox_plan:
                request["sandbox_plan"] = options.sandbox_plan
        # The new-chat screen's ticks, spent however the spawn ends: they were
        # for the session this starts, never for one found running already.
        # With Network ticked it is launched able to use it; without, the
        # service's own setting decides that, and lends nothing.
        ahead = self._reach_chip.take_ahead()
        if ahead.net:
            request["reach"] = True
        try:
            reply = self._client.request(request)
            session.pty = int(reply["pty"])
            session.handle = str(reply.get("handle") or "")
            view.attach(session.pty)
            self._fresh_spawn = fresh
            # Sent behind this call. The prompt waits for the CLI's start-up,
            # not for the offer, which a slow reach channel can hold up.
            self._reach_start(net=ahead.net, exec_=ahead.exec)
            self._land_where_the_service_says(request["cwd"], reply.get("cwd"))
            # The shells opened before the spawn (the new-chat screen's)
            # learn the session they belong to, so the service re-files
            # their history when it resolves (`PanelShells.rekey`).
            self._rekey_panel_shells()
        except RequestRefused as exc:
            running = (exc.details or {}).get("pty")
            if (
                exc.msgid == protocol.ALREADY_RUNNING_MSGID
                and isinstance(running, int)
                and not self.fork  # a fork never stands in for its origin
            ):
                # The service runs this session already (a sidebar that had
                # not heard yet): show that pty instead (D31).
                self._service_attach(running)
                if not self.attach_refused:
                    return
            reason = _(exc.msgid).format_map(exc.details) if exc.msgid else _("failed to start shell")
            self.feed_message(reason)
            return
        except (ValueError, KeyError) as exc:
            self.feed_message(_("failed to start shell: {msg}").format(msg=str(exc)))
            return

    def _land_where_the_service_says(self, asked: str | None, started: object) -> None:
        """D39: the session's shell started in *started* (the `spawn`
        reply's `cwd`), which is *asked* unless that was no directory on
        the service's machine: then the service fell back (its home; the
        repository of a worktree that is gone), and the tab lands there
        with it — the editor, and through its `root-changed` the bare
        root-name links and the click-time resolver. Only the tab's own
        root moves: an editor already re-rooted elsewhere (a follow into a
        worktree) is left where it is. The tab's own cwd is the session
        mirror's, which takes the service's from the `session` event."""
        landing = editorfiles.service_landing(self.editor_root, asked, started)
        if landing is not None:
            self._editor.request_root(landing)

    def _land_where_the_pty_started(self, started: object) -> None:
        """The same for a pty the tab attaches to (D31): its row's `cwd`
        is where the service started it. The tab's own cwd stands when it
        is a directory there (`fs.stat`, off the main loop); when it is
        not, the tab lands where the pty started, as a spawn's would."""
        asked = self.editor_root
        if not isinstance(started, str) or not started or started == asked:
            return

        def landed(tab: TerminalTab, status: str, found: object) -> None:
            if status != "ok" or found.is_dir or tab._editor is None or tab.editor_root != asked:
                return
            tab._editor.request_root(started)

        remotefiles.off_main(
            lambda: remotefiles.stat_path(asked), weakly.fn(self, landed), name="tab-cwd-stat"
        )

    def _service_attach(self, pty: int) -> None:
        """Show an agent pty the service already runs (D31: a tab is a view
        over a pty): `attach` and its redraw, the session's facts whole in
        the `session` event that comes with it — its handle, its id, its
        options. Nothing is spawned and nothing typed."""
        self.session.pty = pty
        self._client.claim(pty)
        try:
            # At the pty's own grid: an attach at another one is applied
            # before the redraw (the newcomer is the active client), and
            # the model does not reflow (D19), so a terminal not yet
            # allocated (VTE's 80x24) would cut the rows the screen holds.
            # The tab's allocation resizes it as any tab's does, after.
            info = self._client.request({"t": "pty.info", "pty": pty})
            if info.get("cols") and info.get("rows"):
                self.terminal.set_size(int(info["cols"]), int(info["rows"]))
            self._view.attach(pty)
            self._reach_start()
            self._land_where_the_pty_started(info.get("cwd"))
        except (RequestRefused, ValueError) as exc:
            _log.info("pty %s could not be attached: %s", pty, exc)
            self.session.pty = None
            self._view.pty = None
            self.attach_refused = True

    def _theme_colours(self) -> tuple:
        """(foreground, background, palette) of the theme the terminal is
        drawn in, each None while it follows the system colours: what the
        service's screen model is asked to read ghost text with."""
        theme = themes.get_theme(self._theme_name)
        if theme is None:
            return self._terminal_fg, None, None
        return (
            self._terminal_fg,
            themes.hex_rgb(theme["bg"]),
            tuple(themes.hex_rgb(c) for c in theme["palette"]),
        )

    def _term_for_service(self) -> dict:
        """The hello's ``term`` for this terminal (`_service_term`)."""
        return _service_term(self._theme_name, self.terminal)

    def _on_service_output(self, pty: int, data: bytes, flags: int) -> None:
        self._view.on_output(pty, data, flags)

    def _on_service_event(self, event: dict) -> None:
        """An event of this tab's connection: the session's (`session`,
        `cut`, `composer`, `focus`, `shells`, `close`: §3.19) here, the
        pty's to the view."""
        kind = event.get("t")
        if kind == "session":
            self._on_session_event(event)
        elif kind == "cut":
            self._on_cut_event(event)
        elif kind == "composer":
            self._on_composer_event(event)
        elif kind == "focus.terminal":
            if event.get("pty") == self.session.pty:
                self.grab_terminal_focus()
        elif kind == "shells":
            if event.get("pty") == self.session.pty and event.get("what") == "stale":
                self._mark_stale_sandboxed_shells()
        elif kind == "close":
            if (
                event.get("pty") == self.session.pty
                and self.session.close_action(event.get("state")) == "force"
            ):
                self.emit("close-budget", str(event.get("phase") or ""))
        elif kind == "reach":
            if event.get("pty") == self.session.pty:
                self._reach_chip.on_reach_event(event)
                self._sync_network_shells()
        else:
            self._view.on_event(event)

    def _on_session_event(self, event: dict) -> None:
        """A `session` event: the mirror takes the fields, and what the tab
        showed off the old values follows — the chips, labels, attachments
        and agent files off a transcript landing, the footer's cwd, the
        sandbox chip, and the signals the window's handlers stay on."""
        if event.get("pty") != self.session.pty:
            return
        changed = self.session.apply(event)
        if "new_chat_prompt" in event:
            # Judged by the session the prompt was given to: after a restart
            # of the service the first event to say none waits comes from
            # another one, and with the subscription, before `reattach`.
            outcome = clientsession.prompt_outcome(
                held=self.session.new_chat_prompt is not None,
                handle_before=self._prompt_handle,
                handle_now=self.session.handle,
            )
            if outcome != clientsession.PROMPT_OWED:
                self._settle_prompt(lost=outcome == clientsession.PROMPT_LOST)
        if not changed:
            return
        if "handle" in changed:
            # A tab opened on a running session learns its handle here, and
            # every session of a restarted service has a new one: its shells
            # are named to it again, or their programs are nobody's.
            self._rekey_panel_shells()
        if "reset" in changed:
            self._on_transcript_reset()
        if "landed" in changed:
            self._on_transcript_landed(
                from_records(self.session.prs), bool(event.get("lookup_empty"))
            )
        if "agent_cwd" in changed:
            self._on_cwd_polled(self.session.agent_cwd)
        if changed & {"sandboxed", "sandbox_plan_path", "sandbox_box", "options"}:
            self._sync_sandbox_chip()
        if "side_panel" in changed:
            self._sync_side_panel()
        if "unstarted" in changed:
            self.emit("unstarted-changed")
        if "busy" in changed:
            self.emit("activity-changed", bool(self.session.busy))
        if "finished" in changed:
            self.emit("run-finished")
        if "session_id" in changed and self.session.session_id:
            if self.session.continue_recent:
                # Which session a --continue goes on with is known only now,
                # and it may have shells from before.
                self.find_live_shells()
            self.emit("session-resolved", self.session.session_id)
        if "forked" in changed and self.session.forked:
            self.emit("fork-resolved", self.session.forked)
        self._reopen_for_draft()

    def _on_cut_event(self, event: dict) -> None:
        """A `cut` event: the open-cut the service ran for one of this
        tab's composers landed (`seeded`: the box's text, appended), was
        refused (the box holds a paste no read can recover: whatever the
        composer gathered meanwhile goes back to the stash, the composer
        is lowered without restoring, and the terminal says why), or was
        called off."""
        if event.get("pty") != self.session.pty:
            return
        handle = str(event.get("handle") or "")
        composer = self._cuts.pop(handle, None)
        text = str(event.get("text") or "")
        up = composer is not None and composer is self._composer and self.composer_open()
        action = self.session.cut_action(event.get("state"), up, known=composer is not None)
        if action == clientsession.CUT_SEED:
            composer.seed_text(text)
        elif action == clientsession.CUT_STASH:
            # The cut landed after the composer closed, or under a handle
            # this tab never learnt (its reply still in flight): the box was
            # erased, so what the cut took goes where a closing composer's
            # text goes — after this cut's chain is called off (by handle: a
            # stale seed must not end a newer composer's cut), or its verify
            # rounds would erase the restored text as a leftover.
            self.session.cancel_cut(handle or None)
            self._restore_or_stash(text)
        elif action == clientsession.CUT_REFUSE:
            self._stash_draft(composer.peek_text())
            self.close_composer(restore=False)
            self.feed_message(_("Composer: the input box holds a paste Collins can't read"))

    def _on_composer_event(self, event: dict) -> None:
        """A `composer` event: the session asks this client's composer for
        something — the keyboard back once the popover that asked for a
        switch has closed (an idle later: popovers undo a grab made during
        their own action), a send that waited out a cut re-sent with what
        the composer holds now, or a draft the terminal wouldn't take kept
        as the tab's stash."""
        if event.get("pty") != self.session.pty:
            return
        what = event.get("what")
        if what == "refocus":
            GLib.idle_add(weakly.callback(self._refocus_composer))
        elif what == "resend":
            if self._composer is not None and self.composer_open():
                self._on_composer_send(None, self._composer.peek_text())
        elif what == "stash":
            self._stash_draft(str(event.get("text") or ""))

    def _on_pty_exited(self, status: int | None) -> None:
        # `pty-exited` is what `child-exited` was (§3.4): the shell on the
        # service's pty is gone, and the session's clean-up ran there
        # (Session.shell_exited). *status* is an exit code, or minus the
        # signal number (os.waitstatus_to_exitcode), not VTE's raw wait
        # status; one the service does not know (a keeper crash, PR-3.6)
        # is shown as a signal exit nothing names.
        self._reach_forget()
        self.session.exit()
        self._sync_side_panel()
        self._cuts.clear()
        self._settle_prompt(lost=True)
        self.emit("process-exited", -1 if status is None else int(status))

    def release_pty(self) -> None:
        """The tab is closing for good: end its pty on the service (closing
        a tab ends the session, D12) and let the client go. What the
        widget's finalize did to its VTE child, done where the window
        closes the page. *Detach* is `detach_pty`."""
        if self._client.closed:
            return
        self._reach_forget()
        pty = self._view.pty
        if pty is not None and not self._view.exited:
            try:
                self._client.request({"t": "close", "pty": pty, "mode": "kill"})
            except (RequestRefused, ValueError):
                pass
        self._view.detach()
        self._client.close()

    def detach_pty(self) -> None:
        """Stop showing the pty and leave it running on the service: the
        session goes on with no tab here (*Detach*, a plain *Quit*; §3.21,
        D12), and with what this device lends it: the
        sidebar row says so from here on. Idempotent; a tab already released
        or detached sends nothing."""
        if self._client.closed:
            return
        self._reach_chip.forget()
        self._view.detach()
        self._client.close()

    @property
    def pty_id(self) -> int | None:
        """The agent pty this tab shows, None before the spawn, after the
        exit or once released."""
        if self._client.closed or self._view.exited:
            return None
        return self._view.pty

    def reattach(self) -> None:
        """The link came back (spec §3.20): show the pty again (a redraw
        from the service's model); a pty the service no longer has ends
        the tab the way its exit would, and the row stays resumable."""
        pty = self._view.pty
        if self._client.closed or pty is None or self._view.exited:
            return
        self._fresh_spawn = False  # another client may have used it meanwhile
        self._client.claim(pty)
        try:
            self._view.attach(pty)
            self._reach_start()
        except RequestRefused as refusal:
            if _pty_unknown(refusal):
                _log.info("pty %s is gone after the reconnect: %s", pty, refusal.msgid)
                # By the view, as the exit's own event goes: it is what
                # `pty_id` reads to say this tab shows no pty any more.
                self._view.on_event({"t": "pty-exited", "pty": pty})
            else:
                # The link went again under the reattach: the pty stays
                # claimed for the next `connected`.
                _log.info("reattach of pty %s deferred: %s", pty, refusal.msgid)
        except ValueError:
            pass

    def close_panel_ptys(self) -> None:
        """The app is quitting with this tab still in its window: its panel
        shells are left running as its agent is (§3.10: quitting ends
        nothing), where the service keeps them. Elsewhere, and for a tab with
        no session to find them by, they end; the service writes the history
        of each as it exits, under the key the tab's saves filed it by."""
        if self.keeps_shells():
            self.detach_panel_ptys()
            return
        self._end_local_terminals()
        for shell in self._dock.shell_pages():
            close = getattr(shell, "close_pty", None)
            if close is not None:
                close()

    def can_restart_sandboxed(self) -> bool:
        """Whether *Restart to apply* is on offer (the service's
        `Session.can_restart_sandboxed`, as the mirror has it)."""
        return self.session.can_restart_sandboxed()

    def restart_sandboxed(self) -> bool:
        """The footer chip's *Restart to apply* (`sandbox.restart`): the CLI
        asked to exit, and this session resumed in the same shell with a
        plan rebuilt from the state now. False when nothing can be
        restarted."""
        return self.session.restart_sandboxed()

    # -- copy & paste ------------------------------------------------------

    def _setup_context_menu(self) -> None:
        actions = Gio.SimpleActionGroup()
        self._copy_action = Gio.SimpleAction.new("copy", None)
        weakly.connect_fn(
            self._copy_action,
            "activate",
            self,
            lambda tab, *_: tab.terminal.copy_clipboard_format(Vte.Format.TEXT),
        )
        actions.add_action(self._copy_action)
        paste = Gio.SimpleAction.new("paste", None)
        weakly.connect_fn(paste, "activate", self, lambda tab, *_: tab.terminal.paste_clipboard())
        actions.add_action(paste)
        select_all = Gio.SimpleAction.new("select-all", None)
        weakly.connect_fn(select_all, "activate", self, lambda tab, *_: tab.terminal.select_all())
        actions.add_action(select_all)
        self._term_actions = actions

        # Capture phase, so the menu wins over apps that request mouse events
        # (matching GNOME Terminal's right-click behaviour).
        right_click = Gtk.GestureClick(button=3)
        right_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        weakly.connect(right_click, "pressed", self._on_right_click)
        self.terminal.add_controller(right_click)

    def _on_gutter_click(self, _gesture, _n_press: int, x: float, y: float) -> None:
        target = self._overlay.pick(x, y, Gtk.PickFlags.DEFAULT)
        if target is not None and target.is_ancestor(self._content_overlay):
            return  # the terminal, or something riding it, has the click
        self.grab_terminal_focus()

    def _on_right_click(self, gesture: Gtk.GestureClick, _n_press, x: float, y: float) -> None:
        if not self._easy_copy_paste:  # leave the click to VTE / the running app
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._copy_action.set_enabled(self.terminal.get_has_selection())

        menu = Gio.Menu()
        menu.append(_("Copy"), "term.copy")
        menu.append(_("Paste"), "term.paste")
        menu.append(_("Select All"), "term.select-all")

        contextmenu.popup_at(Gtk.PopoverMenu.new_from_model(menu), self.terminal, x, y)

    # -- search bar --------------------------------------------------------

    def _build_search_bar(self) -> Gtk.SearchBar:
        bar = Gtk.SearchBar()
        self._search_entry = Gtk.SearchEntry(hexpand=True, placeholder_text=_("Find in terminal…"))
        weakly.connect(self._search_entry, "search-changed", self._on_search_changed)
        weakly.connect(self._search_entry, "activate", self._search_step, False, drop=True)
        weakly.connect(self._search_entry, "next-match", self._search_step, True, drop=True)
        weakly.connect(self._search_entry, "previous-match", self._search_step, False, drop=True)
        weakly.connect(self._search_entry, "stop-search", self.hide_search, drop=True)

        prev_btn = Gtk.Button(icon_name="go-up-symbolic", tooltip_text=_("Previous match"))
        weakly.connect(prev_btn, "clicked", self._search_step, False, drop=True)
        next_btn = Gtk.Button(icon_name="go-down-symbolic", tooltip_text=_("Next match"))
        weakly.connect(next_btn, "clicked", self._search_step, True, drop=True)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.append(self._search_entry)
        box.append(prev_btn)
        box.append(next_btn)
        bar.set_child(box)
        bar.connect_entry(self._search_entry)
        bar.set_show_close_button(True)
        weakly.connect(bar, "notify::search-mode-enabled", self._on_search_mode_changed)
        self.terminal.search_set_wrap_around(True)
        return bar

    def _on_search_mode_changed(self, bar: Gtk.SearchBar, _pspec) -> None:
        if not bar.get_search_mode():  # cleared via the close button or Escape
            self.terminal.search_set_regex(None, 0)
            self.grab_terminal_focus()

    def toggle_search(self) -> None:
        if self._search_bar.get_search_mode():
            self.hide_search()
        else:
            self._search_bar.set_search_mode(True)
            self._search_entry.grab_focus()

    def hide_search(self) -> None:
        # _on_search_mode_changed clears the regex and refocuses the terminal.
        self._search_bar.set_search_mode(False)

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        query = entry.get_text()
        if not query:
            self.terminal.search_set_regex(None, 0)
            return
        pattern = GLib.Regex.escape_string(query, -1)
        try:
            regex = Vte.Regex.new_for_search(pattern, len(pattern.encode()), _SEARCH_FLAGS)
        except GLib.Error:
            return
        self.terminal.search_set_regex(regex, 0)
        self._search_step(forward=False)  # nearest match above the prompt

    def _search_step(self, forward: bool) -> None:
        if forward:
            self.terminal.search_find_next()
        else:
            self.terminal.search_find_previous()

    # -- footer ------------------------------------------------------------

    def _build_footer(self) -> Gtk.Widget:
        """Slim status row under the terminal: the tab's live working
        directory and git branch, plus the buttons controlling the terminal
        panel."""
        # Which model the session is answering with — the first thing the row
        # says about the session itself, ahead of where it is working. Read
        # off the transcript, which stamps every reply with its model, so a
        # `/model` switch mid-session shows up here within a poll; the short
        # name is what shows and the id itself is the tooltip.
        # Its divider trails it, so a session too new to have replied yet
        # leaves neither a label nor a gap behind (see _sync_footer_seps).
        self._model_label = Gtk.Label(xalign=0.0)
        # A name is a couple of words; an id Collins can't shorten (a model
        # newer than this build) is the long case, and it gives up its tail
        # rather than the working directory's.
        self._model_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._model_label.set_max_width_chars(20)
        self._model_label.add_css_class("caption")
        self._model_label.add_css_class("dim-label")
        # The chip that carries the name into the row and takes its visibility:
        # the name label itself when there is nothing to switch, or a menu
        # button wrapping it when there is.
        self._model_chip: Gtk.Widget
        if self._can_switch_model():
            # A menu button, like the PR chips beside it: a click opens the
            # switch menu, and the copy its neighbours answer clicks with
            # lives on as that menu's own copy row. A MenuButton (not a
            # hand-parented popover) because the catalog fills in on show and
            # arrives fully only from a worker thread: a MenuButton
            # re-measures its popover as the list grows, where a popover
            # popped up by hand keeps the size it had over the empty menu and
            # strands the rows in a one-line scroller.
            popover = modelmenu.new_model_popover(
                weakly.fn(self, lambda tab: tab._footer_model), weakly.callback(self.switch_model)
            )
            # It sits at the bottom of the tab: open upwards.
            popover.set_position(Gtk.PositionType.TOP)
            model_btn = Gtk.MenuButton(popover=popover)
            model_btn.set_child(self._model_label)
            model_btn.add_css_class("flat")
            self._model_chip = model_btn
        else:
            enable_copy_on_click(
                self._model_label, weakly.fn(self, lambda tab: tab._footer_model), short_name
            )
            self._model_chip = self._model_label
        self._model_chip.set_visible(False)
        # The effort level rides beside the model — the other dial on what
        # the session answers with, read off the same transcript lines — as
        # a chip of the same make: a menu button over its switch menu when
        # the provider has one, the bare label otherwise. The two share the
        # model's divider; neither shows until the session has answered.
        self._effort_label = Gtk.Label(xalign=0.0)
        self._effort_label.add_css_class("caption")
        self._effort_label.add_css_class("dim-label")
        self._effort_chip: Gtk.Widget
        if self._can_switch_effort():
            effort_popover = modelmenu.new_effort_popover(
                weakly.fn(self, lambda tab: tab._footer_effort),
                weakly.fn(self, lambda tab: tab._footer_model),
                weakly.callback(self.switch_effort),
            )
            effort_popover.set_position(Gtk.PositionType.TOP)
            effort_btn = Gtk.MenuButton(popover=effort_popover)
            effort_btn.set_child(self._effort_label)
            effort_btn.add_css_class("flat")
            self._effort_chip = effort_btn
        else:
            self._effort_chip = self._effort_label
        self._effort_chip.set_visible(False)
        # The sandbox chip leads the row when the session runs inside a box
        # (see sandboxchip): what is inside, the workspace's grants, and a
        # restart when they changed. Hidden on every other tab, and shown
        # only once the launch settled with a plan (_sync_sandbox_chip).
        # A client of the service's sandbox.* requests (service.sandbox):
        # what the box holds, its grants and tools, its restart.
        self._sandbox_chip = sandboxchip.SandboxChip(
            box=weakly.fn(self, lambda tab: tab.session.sandbox_box, dead=""),
            link=apilink.current,
            handle=weakly.fn(self, lambda tab: tab.session.handle, dead=""),
            on_open_shell=weakly.callback(self.open_sandboxed_shell),
            on_toast=weakly.fn(self, lambda tab, text: tab.emit("toast", text)),
        )
        self._sandbox_chip.set_visible(False)
        # What this device lends the session (reachchip): its network and its
        # commands, for a client that is not on the service's machine
        # (_sync_reach_chip).
        self._reach_chip = reachchip.ReachChip(
            pty=weakly.fn(self, lambda tab: tab.pty_id),
            session=weakly.callback(self._reach_session),
            client=_reach_client,
            memory=_reach_memory,
            on_toast=weakly.fn(self, lambda tab, text: tab.emit("toast", text)),
            upcoming=weakly.fn(self, lambda tab: tab.is_new_chat, dead=False),
            on_open_shell=weakly.callback(self.open_network_shell),
            on_open_local=weakly.callback(self.open_local_terminal),
        )
        self._reach_chip.set_visible(False)
        self._model_sep = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        self._model_sep.set_visible(False)

        self._cwd_label = Gtk.Label(xalign=0.0)
        self._cwd_label.set_ellipsize(Pango.EllipsizeMode.START)
        self._cwd_label.add_css_class("caption")
        self._cwd_label.add_css_class("dim-label")
        enable_copy_on_click(self._cwd_label, weakly.fn(self, lambda tab: tab._footer_cwd))

        # dividers flanking the branch label; the 8px box spacing on each
        # side of them matches the footer's own 8px edge padding
        self._branch_seps = tuple(
            Gtk.Separator(orientation=Gtk.Orientation.VERTICAL) for _ in range(2)
        )
        for sep in self._branch_seps:
            sep.set_visible(False)

        self._branch_label = Gtk.Label()
        self._branch_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._branch_label.set_max_width_chars(24)
        self._branch_label.add_css_class("caption")
        self._branch_label.add_css_class("dim-label")
        self._branch_label.set_visible(False)
        # A click opens the git page (the diff of this tree); the copy the
        # label used to be moves to the right button, so nothing is lost.
        enable_copy_on_click(
            self._branch_label,
            weakly.fn(self, lambda tab: tab._footer_branch),
            lambda b: f"⎇ {b}",
            button=Gdk.BUTTON_SECONDARY,
        )
        open_git = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
        weakly.connect(open_git, "released", self.open_git_page, drop=True)
        self._branch_label.add_controller(open_git)

        # The PR chips trail the branch, sharing its leading divider — one per
        # PR the session has opened, oldest first, so the row reads in the
        # order the work happened. Unlike their neighbours they act rather
        # than copy: a click opens the PR's actions, and its page on GitHub
        # is a right-click (or the menu's own "Open on GitHub" row) away.
        self._pr_chips = PrChipRow(_PR_CHIP_SPACING, weakly.callback(self._on_pr_overflow_changed))
        # Leading the row, where the oldest dropped chip would be: an ellipsis
        # opens the full list, titles and all. It only shows once the row has
        # had to drop a chip (PrChipRow reports that), because that is when
        # the list holds something the chips don't — with every chip on show
        # it would only repeat them.
        # The list itself is shared with the sidebar's own PR button (prmenu);
        # the footer is at the bottom of the tab, so this copy opens upwards.
        self._pr_menu = prmenu.new_popover(Gtk.PositionType.TOP)
        menu_icon = Gtk.Image.new_from_icon_name("view-more-horizontal-symbolic")
        menu_icon.set_pixel_size(_PR_REFRESH_ICON_PX)
        menu_icon.add_css_class("dim-label")
        self._pr_menu_btn = Gtk.MenuButton(child=menu_icon, popover=self._pr_menu)
        self._pr_menu_btn.add_css_class("flat")
        self._pr_menu_btn.set_tooltip_text(_("Every pull request this session has opened"))
        self._pr_menu_btn.set_create_popup_func(weakly.callback(self._fill_pr_menu))
        self._pr_menu_btn.set_visible(False)
        # The ellipsis stands in for chips, so it sits with them in a box of
        # their own, tighter than the footer's 8px rhythm: the button's
        # min-width already leaves ~6px of air around its dots, and the full
        # spacing on top of that read as a hole in the row. The box is what
        # comes and goes with the PR list — one visibility for the group,
        # so an empty group never costs the footer a spacing gap.
        self._pr_group = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self._pr_group.set_visible(False)
        self._pr_group.append(self._pr_menu_btn)
        self._pr_group.append(self._pr_chips)
        # Sibling of the chips, never inside them: a chip opens its menu on
        # click, and a button in there would open the menu along with itself.
        # It shows whether or not a PR does — with none, it is the way to go
        # looking for one (see _on_pr_refresh).
        refresh_icon = Gtk.Image.new_from_icon_name("view-refresh-symbolic")
        refresh_icon.set_pixel_size(_PR_REFRESH_ICON_PX)
        refresh_icon.add_css_class("dim-label")
        self._pr_refresh_btn = Gtk.Button(child=refresh_icon)
        self._pr_refresh_btn.add_css_class("flat")
        weakly.connect(self._pr_refresh_btn, "clicked", self._on_pr_refresh)
        self._sync_pr_refresh_tooltip()
        self._pr_sep = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)

        # The same folder the cwd label names, one click away in the desktop's
        # file manager. Left of the panel toggles: it opens something outside
        # Collins, while everything to its right rearranges the tab itself.
        files_btn = Gtk.Button(icon_name="folder-symbolic")
        files_btn.add_css_class("flat")
        files_btn.set_tooltip_text(_("Open this folder in your file manager"))
        weakly.connect(files_btn, "clicked", self._on_open_file_manager)
        # The footer's three ways out of Collins (this button, the app
        # launchers, the toggle's right-click) are local extras (§3.12):
        # they run this device's apps on the service's folder, so a window
        # that is not on the service's machine has none of them.
        local = apilink.is_local()
        files_btn.set_visible(local)
        self._files_btn = files_btn  # (the e2e reads its visibility)

        # Only the selected tab is visible (and thus clickable), so routing
        # through the window's actions still targets the right tab.
        toggle_btn = Gtk.Button(icon_name="utilities-terminal-symbolic")
        self._panel_toggle_btn = toggle_btn
        toggle_tip = keybindings.with_hint(_("Show/hide terminal panel"), "win.toggle-panel")
        if local:
            toggle_tip += "\n" + _("Right-click to open this folder in your terminal")
        toggle_btn.set_tooltip_text(toggle_tip)
        toggle_btn.set_action_name("win.toggle-panel")
        # The button already means "a shell here"; a right-click asks for the
        # same thing outside Collins, in the terminal the desktop nominates —
        # for the times the panel isn't enough (a full-screen TUI, a second
        # monitor). Its own gesture, so the panel never toggles on the way.
        if local:
            open_external = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
            weakly.connect(open_external, "pressed", self._on_open_external_terminal)
            toggle_btn.add_controller(open_external)

        # The git page, one click away beside the panel toggles: the same
        # glyph the page's own tab wears, so the button and what it opens
        # read as one thing. The footer's ⎇ branch label opens it too, but a
        # label doesn't look pressable; this is the way in you can see.
        # Greyed outside a repository (rechecked with the branch each tick)
        # rather than hidden — a button that comes and goes is one you never
        # learn the place of.
        self._git_toggle_btn = Gtk.Button(icon_name=GIT_PAGE_ICON)
        self._git_toggle_btn.add_css_class("flat")
        self._git_toggle_btn.set_action_name("win.toggle-git")
        self._git_toggle_btn.set_tooltip_text(
            keybindings.with_hint(_("Show/hide git page"), "win.toggle-git")
        )
        self._git_toggle_btn.set_sensitive(False)
        self._sync_family_surfaces()
        self._sync_reach_chip()

        # model, effort, cwd, branch and PRs sit together on the left; the
        # wrapper box (not the cwd label) takes the slack so the buttons stay
        # pinned right even while the model, branch and PR labels are hidden.
        left = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, hexpand=True)
        left.append(self._sandbox_chip)
        left.append(self._reach_chip)
        left.append(self._model_chip)
        left.append(self._effort_chip)
        left.append(self._model_sep)
        left.append(self._cwd_label)
        left.append(self._branch_seps[0])
        left.append(self._branch_label)
        left.append(self._branch_seps[1])
        left.append(self._pr_group)
        left.append(self._pr_refresh_btn)
        left.append(self._pr_sep)

        # User-configured app launchers sit just left of the panel buttons;
        # populated from settings via _set_footer_apps.
        self._footer_apps_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)

        # The editor toggle closes the row, right of the git toggle — a
        # page-with-a-folded-corner glyph, not the panel-split
        # icon `toggle_btn` uses two along from it. One click means one of three
        # things depending on state: re-attach a detached editor, else open
        # the panel, else close it (see the window's _toggle_editor); the
        # tooltip always names whichever it is.
        self._editor_toggle_btn = Gtk.Button(icon_name="text-x-generic-symbolic")
        self._editor_toggle_btn.add_css_class("flat")
        self._editor_toggle_btn.set_action_name("win.toggle-editor")
        self._editor_toggle_btn.set_tooltip_text(_("Show editor panel"))

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        footer.add_css_class("tab-footer")
        footer.append(left)
        footer.append(self._footer_apps_box)
        footer.append(files_btn)
        toggle_btn.add_css_class("flat")
        footer.append(toggle_btn)
        footer.append(self._git_toggle_btn)
        footer.append(self._editor_toggle_btn)
        # The service polls the agent's cwd for every live session and
        # publishes it when it moves (the `session` event's agent_cwd,
        # landing in _on_cwd_polled at once); the branch and the git page's
        # freshness ride a tick of the tab's own, only while on screen, and
        # a tab switch refreshes at once.
        weakly.connect(self, "map", self._start_cwd_tick, drop=True)
        return footer

    def _sync_family_surfaces(self) -> None:
        """The footer's ways to a family's surface, as the last hello lists
        the families (D5: hidden, not disabled): at build, and again on
        every hello (`apply_families`). What is drawn from the session's own
        data (the PR chips, the sandbox chip, the branch) has nothing to
        draw without its family, so it hides by itself."""
        self._panel_toggle_btn.set_visible(apilink.has(protocol.CAP_SHELLS))
        self._git_toggle_btn.set_visible(apilink.has(protocol.CAP_GIT))
        prs = apilink.has(protocol.CAP_PRS)
        # The refresh button is `transcript.update {discover}`: the PR's own
        # family and the service's.
        self._pr_refresh_btn.set_visible(prs and apilink.has(protocol.CAP_INTERNAL))
        self._pr_sep.set_visible(prs)

    def _sync_follow_judge(self) -> None:
        """A move the editor queued while its follow dialog was up is judged
        again by the service (`cwd.settle` with `judge`, PR-2.4). With no
        `internal` there is nobody to judge it, and it is only offered."""
        # The session weakly: it holds the tab, which the editor would then
        # hold from inside it.
        judge = weakly.callback(self.session.judge_cwd) if apilink.has(protocol.CAP_INTERNAL) else None
        self._editor.set_follow_judge(judge)

    def apply_families(self) -> None:
        """A hello listed the service's families (the app's `_on_connected`,
        a reconnect's service possibly another build's): every `apilink.has`
        read as this tab was built, again. The dock's strips too, whose pages
        it opens and closes nothing of."""
        self._sync_family_surfaces()
        self._sync_reach_chip()
        self._sync_attachments_handle()
        self._sync_follow_judge()
        self._dock.apply_families()
        self._sync_network_shells()
        self._sync_saved_records()

    def _start_cwd_tick(self) -> None:
        self._on_cwd_polled(self.session.current_agent_cwd())
        if self._cwd_tick is None:
            self._cwd_tick = GLib.timeout_add(_CWD_TICK_MS, weakly.callback(self._on_cwd_tick))

    def _on_cwd_tick(self) -> bool:
        if not self.get_mapped():  # hidden/closed tab → resume on next map
            self._cwd_tick = None
            return GLib.SOURCE_REMOVE
        self._on_cwd_polled(self.session.current_agent_cwd())
        return GLib.SOURCE_CONTINUE

    def _on_cwd_polled(self, cwd: str | None) -> None:
        """One tick of the session's cwd poll: the footer's cwd and branch,
        the editor following a move, and the git page's freshness check."""
        self._maybe_follow_editor(cwd)
        if cwd != self._footer_cwd:
            self._footer_cwd = cwd
            self._cwd_label.set_text(display_path(cwd) if cwd else "")
            self._cwd_label.set_tooltip_text(copy_tooltip(cwd) if cwd else None)
        branch = current_branch(cwd)  # rechecked every tick: checkouts don't change the cwd
        if branch != self._footer_branch:
            self._footer_branch = branch
            self._branch_label.set_text(f"⎇ {branch}" if branch else "")
            self._branch_label.set_tooltip_text(self._branch_tooltip(branch) if branch else None)
            self._branch_label.set_visible(branch is not None)
            self._git_toggle_btn.set_sensitive(branch is not None)
            # The chips are the session's history, so a checkout doesn't retire
            # any of them; it only makes the button worth pressing again.
            self._sync_pr_refresh_tooltip()
        self._sync_footer_seps()
        # The git page's root check (the agent's cwd moving to another tree,
        # the tree going or coming) rides this same 2 s tick — but only for
        # a page somebody can see. Its signatures' compare is the service's
        # `git-changed` (PR-2.2); a page hidden when one came compares on
        # its next map.
        page = self._git_page
        if page is not None and page.get_mapped():
            page.poll_tick()

    @staticmethod
    def _branch_tooltip(branch: str) -> str:
        """The branch label's tooltip: the branch, then both things a click
        can do to it (see the footer's gestures)."""
        return f"⎇ {branch}\n" + _("Click to open the git page") + "\n" + _("Right-click to copy")

    def _maybe_follow_editor(self, cwd: str | None) -> None:
        """Keep the editor pointed at wherever the agent is actually working.

        Rides the cwd poll, and acts only on a move that has held still
        across polls, once (`Session.settle_cwd`, which says why). Where the
        agent went decides how far this goes: still inside the same project
        (a worktree, most often) and the editor simply follows; anywhere
        else and it only offers. See `projectfiles.follow_scope`.

        The answer is asked with no wait and lands on the main loop: this
        runs on a 2 s tick, and a server that does not answer must not
        freeze the window (spec §2.3). One ask at a time per tab; a tick
        that finds one out is skipped. With no `internal` nothing is asked:
        the editor roots at the agent's cwd directly, once per move (D5)."""
        root = str(self._editor.root)
        if not apilink.has(protocol.CAP_INTERNAL):
            if cwd and cwd != root and cwd != self._followed_cwd:
                self._followed_cwd = cwd
                self._editor.request_root(cwd)
            return
        if self._settling_cwd:
            return
        self._settling_cwd = True

        def landed(tab: TerminalTab, scope) -> None:
            tab._settling_cwd = False
            tab._on_cwd_settled(cwd, scope)

        self.session.settle_cwd(cwd, root, weakly.fn(self, landed))

    def _on_cwd_settled(self, cwd: str | None, scope) -> None:
        """How a settled move of the agent's cwd is taken (`cwd.settle`'s
        answer; None for no move)."""
        if scope is None or self._editor is None:
            return
        if scope is editorfiles.FollowScope.AUTO:
            self._editor.request_root(cwd)
        else:
            self._editor.offer_root(cwd)
        # The shells' offer rides the same settled move, whichever scope the
        # editor gave it: NONE (which settle_cwd answers None for) is never
        # a worktree (it means "not a move at all" — no cwd, a missing
        # directory, or the root itself), and a worktree under the
        # repository is AUTO, so every move the launch could have made
        # reaches here.
        self._maybe_offer_shells_follow(cwd)

    def _maybe_offer_shells_follow(self, cwd: str) -> None:
        """The session a new-chat screen just started has settled into its
        worktree, and shells were open beside the screen when Send was
        pressed: offer to move them there too.

        Offered, not done: those shells were opened against the project
        directory on purpose — a build running there, a log being tailed —
        and a `cd` typed into them uninvited would be a surprise. Only the
        launch that asked for a worktree arms this (see begin_session), and
        only once: the first settled move after the launch is the worktree
        being entered, and the answer given then stands.
        """
        if not self.session.shells_follow_armed:
            return
        self.session.set_shells_follow_armed(False)
        shells = [shell for shell in self._dock.shell_pages() if shell.ever_spawned]
        if not shells:
            return
        dialogs.confirm_dialog(
            self,
            _("Move terminals to {name}?").format(name=Path(cwd).name),
            ngettext(
                "This session started in a worktree at {path}. The terminal "
                "open beside it is still in the project directory — change "
                "its directory to the worktree? A terminal running a command "
                "is left alone.",
                "This session started in a worktree at {path}. The {count} "
                "terminals open beside it are still in the project directory "
                "— change their directory to the worktree? A terminal running "
                "a command is left alone.",
                len(shells),
            ).format(path=display_path(cwd), count=len(shells)),
            _("Change Directory"),
            lambda: self._follow_shells(shells, cwd),
            default_response="confirm",
            destructive=False,
        )

    def _follow_shells(self, shells: list, cwd: str) -> None:
        skipped = 0
        for shell in shells:
            if shell.get_root() is None:
                continue  # closed while the question was up
            if not shell.follow_cwd(cwd) and shell.has_running_command():
                skipped += 1
        if skipped:
            self.feed_message(
                ngettext(
                    "{n} terminal is running a command and stayed where it was",
                    "{n} terminals are running commands and stayed where they were",
                    skipped,
                ).format(n=skipped)
            )

    def register_root_name_links(self, links: _RootNameLinks) -> None:
        """Called by a `_RootNameLinks` the first time it resolves this tab, so
        a later re-root can reach every one of them — the agent terminal's and
        one per shell in the panel."""
        if links not in self._root_name_links:
            self._root_name_links.append(links)

    def unregister_root_name_links(self, links: _RootNameLinks) -> None:
        if links in self._root_name_links:
            self._root_name_links.remove(links)

    def _on_editor_root_changed(self, _pane, root: str) -> None:
        """The editor moved to a new project directory: everything else in the
        tab that was rooted at the old one moves with it — bare root-name link
        matching, and the fallback the click-time path resolver and quick open
        read (`link_root`)."""
        self.link_root = root
        for links in list(self._root_name_links):
            links.set_root(root)

    def _refresh_model_label(self) -> None:
        """Name the model the session last answered with, or hide the label
        until it has. Called wherever the transcript has just been read.
        The composer's picker button names the same read, so the two never
        disagree about what the session is answering with."""
        model = self.session.model
        if model == self._footer_model:
            return
        self._footer_model = model
        self._model_label.set_text(short_name(model) if model else "")
        if model is None:
            tooltip = None
        elif self._can_switch_model():
            tooltip = model + "\n" + _("Click to switch the model")
        else:
            tooltip = copy_tooltip(model)
        self._model_chip.set_tooltip_text(tooltip)
        self._model_chip.set_visible(model is not None)
        if self._composer is not None:
            self._composer.set_model_name(short_name(model) if model else None)
        self._sync_footer_seps()

    def _refresh_effort_label(self) -> None:
        """Name the effort level the session last answered at, or hide the
        chip until it has — the model label's twin, off the same read, and
        pushed to the composer's effort button the same way."""
        effort = self.session.effort
        if effort == self._footer_effort:
            return
        self._footer_effort = effort
        name = modelmenu.effort_label(effort) if effort else ""
        self._effort_label.set_text(name)
        if effort is None:
            tooltip = None
        elif self._can_switch_effort():
            tooltip = _("Effort: {level}").format(level=name) + "\n" + _(
                "Click to switch the effort level"
            )
        else:
            tooltip = _("Effort: {level}").format(level=name)
        self._effort_chip.set_tooltip_text(tooltip)
        self._effort_chip.set_visible(effort is not None)
        if self._composer is not None:
            self._composer.set_effort_name(name or None)
        self._sync_footer_seps()

    def _sync_sandbox_chip(self) -> None:
        """Show the footer's Sandboxed chip exactly when this tab's agent
        runs inside a box — after the launch settled with a plan, and
        never on an unsandboxed tab (or one whose box couldn't be built)."""
        self._sandbox_chip.set_visible(self.sandboxed and self.sandbox_plan_path is not None)
        self._sync_footer_seps()

    # -- what this device lends the session (client reach) -----------------------

    def _sync_reach_chip(self) -> None:
        """Show the footer's Client access chip to a client on another
        machine than the service (§3.8: one on it has nothing to lend) whose
        service has the family. Without `reach-exec` its popover holds the
        Network box alone."""
        shown = apilink.has(protocol.CAP_REACH) and not apilink.is_local()
        self._reach_chip.set_visible(shown)
        if shown and self.is_new_chat:
            # Which networks a tick would lend is on the chip before it is
            # opened: whether there is one decides whether the box moves.
            self._reach_chip.read_networks()
        self._reach_chip.sync()
        self._sync_footer_seps()

    def _reach_session(self) -> str | None:
        """The id of the session this tab's pty runs, for the records of what
        it is lent: a fork's own, never its origin's."""
        return (self.session.forked or None) if self.fork else self.session_id

    def _reach_start(self, net: bool = False, exec_: bool = False) -> None:
        """This tab has just attached its pty, first or again after a
        reconnect. What the session is lent on this connection already (an
        earlier tab's boxes, a parent's access) stands and is only drawn. With
        nothing said of it yet it is lent the network if the person left that
        on for this run of it (`reachnet`), and no commands until they say so
        (D3: a lost link leaves none standing); the service is told so. *net*
        and *exec_* are that word given ahead, on the new-chat screen this pty
        was spawned from (`ReachChip.take_ahead`), and nothing else's."""
        client, memory, pty = _reach_client(), _reach_memory(), self.pty_id
        if client is not None and memory is not None and pty is not None and not client.has(pty):
            session = memory.session_of(pty, self._reach_session())
            client.set_session(pty, session, net=net or memory.stored(session, pty), exec_=exec_)
        self._reach_chip.sync()

    def _reach_forget(self) -> None:
        """This tab's pty is over (it exited, or the tab's close ends it):
        what its session was lent goes, the commands it runs here end, and
        the chip knows of nobody serving it. Never for a detach: what is lent
        to a session outlives its tab (client reach)."""
        client, memory, pty = _reach_client(), _reach_memory(), self._view.pty
        if client is not None and memory is not None and pty is not None:
            memory.over(pty)
            client.forget(pty)
        self._reach_chip.forget()

    def sync_reach(self) -> None:
        """What this session is lent moved outside its chip (the sidebar
        row's *Stop Client Access*), or on it, which this hears of too."""
        self._reach_chip.sync()
        self._sync_network_shells()

    def reach_link_lost(self) -> None:
        """The connection went, and what was lent over it."""
        self._reach_chip.forget()
        self._sync_network_shells()

    def _shell_offer(self) -> bool:
        """Whether a Network terminal can be opened here now: on every way to
        one, never on the way back to one that runs."""
        return self._reach_chip.offers_shell()

    def _sync_network_shells(self) -> None:
        """Each Network terminal's banner, and the start of one that waits:
        when one can be opened, and again when who serves the network has moved
        since it was refused."""
        standing = self._reach_chip.network_standing
        retry = standing[0] and standing != self._network_standing
        self._network_standing = standing
        for shell in self.panel_shells():
            shell.sync_network(retry)

    def _can_switch_model(self) -> bool:
        """Whether this provider can switch a running session's model — the
        gate on the footer label's menu and the composer's picker alike,
        probed with an alias the way _provider_has_prompt_box probes."""
        return self.provider.model_switch_command("sonnet") is not None

    def _can_switch_effort(self) -> bool:
        """Whether this provider has an effort dial at all — the gate on the
        footer chip's menu, the composer's picker and the new-chat screen's,
        probed the way _can_switch_model probes."""
        return self.provider.effort_switch_command("low") is not None

    def _sync_footer_seps(self) -> None:
        """Show only the dividers that separate two visible chips.

        The PR group ends in a button that is always there, so its own dividers
        never come and go; the model and the branch are the chips that do, and
        each is paired with the divider on the side away from the start of the
        row — so the run never opens or closes with a stray divider. The one
        ahead of the branch does double duty, standing in for the cwd's own.
        """
        branch = self._footer_branch is not None
        cwd = self._footer_cwd is not None
        self._model_sep.set_visible(
            self._footer_model is not None
            or self._footer_effort is not None
            or self._sandbox_chip.get_visible()
            or self._reach_chip.get_visible()
        )
        self._branch_seps[0].set_visible(cwd)
        self._branch_seps[1].set_visible(branch)

    def _build_pr_chip(self, pr: PullRequest) -> Gtk.Widget:
        """One PR's chip: its state-and-status mark, then its number.

        The mark is the same two-icon overlay the menus use (see
        prmenu.status_icon) — the base icon's color is what the eye picks up
        without reading the row, and the badge on its corner is the one thing
        the PR needs doing. Icon before number, the way GitHub writes a PR.

        Every part of a chip answers for that PR and nothing else — the chips
        are siblings on the row, so each number carries its own page (on a
        click) and its own menu (on a right-click). Reading the PR is what a
        chip is usually clicked for, so it is what the plain click does; the
        things to *do* about it — the browser among them — sit one right-click
        away, the way a context menu sits behind anything else on the row.
        """
        number = Gtk.Label(label=f"#{pr.number}")
        number.add_css_class("caption")
        number.add_css_class("dim-label")
        chip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        # Centered, not stretched: the badge sits at the bottom of the mark's
        # allocation, and a mark left to fill the footer row would put it flush
        # against the window's bottom edge. The base icon draws centered either
        # way, so only the badge moves — up, off the edge.
        mark = prmenu.status_icon(pr)
        mark.set_valign(Gtk.Align.CENTER)
        chip.append(mark)
        chip.append(number)
        chip.set_tooltip_text(
            describe(pr) + "\n" + pr.url + "\n"
            + _("Click to view in Collins") + "\n" + _("Right-click for actions")
        )
        # The chip is the shortest way to read a PR: its page docked beside the
        # session, on a plain click.
        prmenu.attach_view(chip, pr, weakly.callback(self.open_pr_page))
        # And the shortest way to do something about it: the same actions the
        # footer's PR list offers, opened on the chip itself.
        prmenu.attach_actions(chip, pr, self._pr_action_host())
        return chip

    def _pr_action_host(self) -> prmenu.ActionHost:
        """How a PR's actions reach this tab: it is the session they belong to.

        The chips and the footer's PR list are the tab's own, so "can this session
        take a prompt?" is a question the tab answers about itself — a tab
        whose agent has exited, or whose prompt is half-written, keeps its
        chips and its PRs, but is not somewhere to send anything.

        Archiving is the same kind of answer: this session is the one a PR
        page docked here would put away once its merge lands, and a tab with
        no session yet has nothing to offer that for.

        Whether a merge asks first isn't about the session at all — it is the
        app's confirm_merges setting — but it rides here for the same reason
        the rest does: this is what a PR's actions have to ask on the click.

        A menu or a page may keep it: it does not keep the tab. What is asked
        before an action, asked of a tab that is gone, is of a session with
        none. What is done **after** one goes round the tab, which may have
        been put away while `gh` ran: the re-read through the hub, the archive
        through the app, each by the session's id as it is now. A tab whose
        session has no id yet asks its session instead, as nothing else can.
        """
        session_id, hub, app = self.session_id, self._pr_store, Gio.Application.get_default()
        return prmenu.ActionHost(
            prompt_block=weakly.callback(self.prompt_block, dead=_("This session has no tab open.")),
            has_changes=weakly.fn(self, lambda tab: has_changes(tab.current_agent_cwd()), dead=False),
            send_prompt=weakly.callback(self.inject_prompt),
            refresh=partial(hub.reread, session_id)
            if hub is not None and session_id
            else weakly.callback(self._request_update),
            view_pr=weakly.callback(self.open_pr_page),
            view_unresolved=weakly.fn(self, lambda tab, pr: tab.open_pr_page(pr, unresolved=True)),
            confirm_merges=weakly.fn(self, lambda tab: tab._confirm_merges, dead=True),
            archive=partial(app.archive_session_now, session_id) if app is not None and session_id else None,
        )

    def _fill_pr_menu(self, _button: Gtk.MenuButton) -> None:
        """Build the ellipsis button's list, just before it opens.

        Nothing to fetch here, unlike the sidebar's copy of this menu: the
        footer's own poll is already refreshing every PR on the row, so what
        the tab is holding when the list is opened is current.
        """
        prmenu.fill(self._pr_menu, self._footer_prs, host=self._pr_action_host())

    def _refresh_pr_chips(self, prs: list[PullRequest]) -> None:
        """Show this session's PRs, oldest first, with the CI state each has.

        The whole row is rebuilt rather than patched: a chip's parts depend on
        its state (a badge appears, the base icon changes color), and the
        equality guard keeps the once-a-second poll from rebuilding anything
        unchanged.
        """
        if prs == self._footer_prs:
            return
        self._footer_prs = list(prs)
        self._pr_chips.set_chips([self._build_pr_chip(pr) for pr in prs])
        self._pr_group.set_visible(bool(prs))
        # Hidden until the rebuilt row reports whether these chips fit; with
        # no PRs at all the hidden group never allocates, so this is also what
        # retires the button when the last chip goes.
        self._pr_menu_btn.set_visible(False)
        # The save is what everything else follows: the hub's session-changed
        # sends the sidebar row (and anyone else showing this session) back to
        # the saved list, and the statuses these chips wear already went out
        # as status-changed when whichever fetch landed them.
        self._remember_prs(prs)
        self._sync_pr_refresh_tooltip()
        self._sync_footer_seps()

    def _on_pr_overflow_changed(self, overflowing: bool) -> None:
        """Show the ellipsis only while the chip row is short of room.

        Showing it costs the row its own width, and hiding it gives that back
        — but neither flips the answer: a row that overflowed keeps
        overflowing with less room, and one that fit still fits with more, so
        the button never oscillates.
        """
        self._pr_menu_btn.set_visible(overflowing)

    def _remember_prs(self, prs: list[PullRequest]) -> None:
        """Write the row's PRs to the hub, which saves them for this session.

        Status goes with them (see prstatus.to_record), so this fires for a
        check that turned red as well as for a PR that turned up — but only
        when the records actually differ, so a poll that came back with the
        same answer writes nothing.

        While no client has the session's tab the service saves the list
        itself (`SessionRecord._save_prs`); with one attached it leaves the
        writing to the tab.

        A fork writes nothing (its tab shares the original's session id and
        would overwrite its list), and neither does a tab whose session isn't
        resolved yet — it has nowhere to write, and its list is re-derived
        from the transcript the moment it is.
        """
        records = to_records(prs)
        if records == self._saved_pr_records:
            return
        self._saved_pr_records = records
        if self._pr_store is not None and self.session_id and not self.fork:
            self._pr_store.set_records(self.session_id, records)

    def set_pr_store(self, pr_store) -> None:
        """Join the app-wide PR hub (see prstore). The window calls this once,
        as the tab is added; `retire` leaves it. A tab moving between windows
        stays joined."""
        if self._pr_store is not None or pr_store is None:
            return
        self._pr_store = pr_store
        self._pr_store_handlers = [
            weakly.connect(pr_store, "status-changed", self._on_hub_status_changed),
            weakly.connect(pr_store, "session-changed", self._on_hub_session_changed),
            weakly.connect(pr_store, "pr-attached", self._on_hub_pr_attached),
        ]

    def retire(self) -> None:
        """The tab goes for good, closed or detached: what outlives it (the
        pull-request hub, the watcher, the link) hears no more for it, and its
        timers stop. For `MainWindow._on_close_page`, once everything that
        ends, detaches or saves something has run, and for a tab the window
        drops before it has a page (`attach_refused`); a tab handed to another
        window is not retired. Ends no process and touches no widget: whether
        the agent and the panel's shells run on is `detach_pty` or
        `release_pty`, and `detach_panel_ptys` or `release_panel_ptys`.
        Idempotent. Not the widget's `destroy` or dispose: those come after the
        last reference has gone, from the collector if need be."""
        self._dock.retire()
        self._outer_sizer.flush()
        self.release_editor()
        self._sandbox_chip.shutdown()
        self._name_links.retire()
        self._unbind_git_page_marks()  # the marks stay, for the session's next tab
        self._leave_pr_store()
        self._disarm_checkout_reask()
        self._drop_side_panel_timer()
        self._drop_front()
        self._take_found_shells()
        for timer in ("_records_source", "_cwd_tick"):
            if getattr(self, timer) is not None:
                GLib.source_remove(getattr(self, timer))
                setattr(self, timer, None)

    def moved_to_window(self) -> None:
        """Another window has taken the tab over (`MainWindow._adopt_page`)."""
        self._dock.rearm_focus_trap()

    def _leave_pr_store(self) -> None:
        if self._pr_store is None:
            return
        for handler in self._pr_store_handlers:
            self._pr_store.disconnect(handler)
        self._pr_store_handlers = []
        self._pr_store = None

    def _on_hub_status_changed(self, _hub, url: str) -> None:
        """A PR this tab shows was fetched somewhere — the sidebar's sweep, a
        row's menu, another tab's poll, a PR page's own load: put what landed
        on screen now rather than up to a poll later. `known` is a dictionary
        lookup, so both redraws are main-loop safe; the chips route through
        `_refresh_pr_chips`, whose equality guard drops the fetches that
        changed nothing this tab wears."""
        page = self._find_pr_page(url)
        if page is not None:
            page.sync_summary()
        if any(pr.url == url for pr in self._footer_prs):
            self._refresh_pr_chips([known(pr) for pr in self._footer_prs])

    def _on_hub_session_changed(self, _hub, session_id: str) -> None:
        """This session's saved list was rewritten by somebody else — the
        sweep, the first-prompt attacher, its row's menu: adopt it, or a PR
        only they knew about (a branch lookup's find, say) would be dropped
        from the saved list by this tab's next poll. The tab's own write comes
        straight back around here, and leaves again just as fast: it is
        exactly what `_saved_pr_records` already holds.

        Adoption deliberately leaves `_saved_pr_records` alone — what the tab
        will actually show isn't known until the update `restore_prs` requests
        merges the adopted list with its own sources (`Session._collect_prs`) — so
        that update ends in one more `set_records`. When the merge changed
        nothing, the hub's equality guard makes that write the no-op it
        deserves to be: no disk, no signal, one spare comparison."""
        if session_id != self.session_id or self._pr_store is None:
            return
        records = self._pr_store.records(session_id)
        if records == self._saved_pr_records:
            return
        self.restore_prs(records)

    def _on_hub_pr_attached(self, _hub, session_id: str, url: str) -> None:
        """A pull request joined this session for the first time: show it.

        Only with the setting on, and it doesn't matter which path put the PR
        there — this tab's own poll, the first-prompt attacher, the attach_pr
        tool, a row's menu — because the hub announces the association rather
        than the discovery. Once per PR per session comes free with it: the
        saved list is what "already seen" is written on, so a page closed
        again is not reopened, and a resume (whose PRs are all on that list
        before any of this runs) opens nothing at all.

        A fork's tab that sits on the original's session id would open a second
        copy of the same page beside it, so it sits this out — the same reason
        it never writes the list either. A fork with an id of its own opens
        what it picks up, and not what came with its copy of the original's
        conversation (`_inherited_pr`).

        The open is held off for a beat rather than run here or from the next
        idle. This arrives re-entrantly inside the hub write — for the tab's
        own path, inside the chip rebuild that started it — and carving a new
        strip out of the dock relayouts the whole tab. Asked for in that same
        breath, on top of the resize the new chip has just requested, GTK's
        Wayland backend segfaults; it does so reproducibly under a headless
        compositor, and neither an idle nor a low-priority one is late enough
        to escape it. `_PR_PAGE_SETTLE_MS` later the layout has settled and
        the same open is uneventful — and a panel that opens by itself is not
        something a fraction of a second is noticed in.
        """
        if not self._auto_open_prs or self.fork or session_id != self.session_id:
            return
        if self._inherited_pr(url):
            return
        GLib.timeout_add(_PR_PAGE_SETTLE_MS, weakly.callback(self._open_attached_pr_page, url))

    def _inherited_pr(self, url: str) -> bool:
        """Whether this tab's session is a fork that has *url* from the
        session it was forked from. Its transcript starts as a copy, so its
        list starts with that session's PRs, each new to it and none of them
        news (`ClientSession.inherits`)."""
        origin = self.session.fork_origin
        if not origin or self._pr_store is None:
            return False
        return self.session.inherits(url, (pr.url for pr in from_records(self._pr_store.records(origin))))

    def open_owed_pr_pages(self, urls: list[str]) -> None:
        """Open the pages of the pull requests this session picked up while
        it had no tab (`prowed.OwedPrPages`; the window hands them over once,
        as it restores the tab's PRs). Each as `_on_hub_pr_attached` opens
        one: with the setting on, not in the tab of a fork that wears its
        origin's id, not a PR a fork inherited, a beat later and without the
        keyboard. A page the restored layout already has is
        shown, not opened a second time.

        One after another, a beat apart and in the order given: each is a
        page's worth of dock surgery and a `gh` fetch. A tab put away
        before the last one is up drops the rest: the session was looked
        at, and its chips name every PR."""
        if not self._auto_open_prs or self.fork:
            return
        urls = [url for url in urls if not self._inherited_pr(url)]
        if not urls:
            return

        GLib.timeout_add(_PR_PAGE_SETTLE_MS, weakly.callback(self._open_owed_pr_page, *urls))

    def _open_owed_pr_page(self, url: str, *rest: str) -> bool:
        self._open_attached_pr_page(url)
        if rest and not self._put_away():
            GLib.timeout_add(_PR_PAGE_SETTLE_MS, weakly.callback(self._open_owed_pr_page, *rest))
        return GLib.SOURCE_REMOVE

    def _put_away(self) -> bool:
        """Whether the tab was closed or detached: it has let go of its pty,
        and of the hub (`retire`)."""
        return self._pr_store is None or self._client.closed

    def _open_attached_pr_page(self, url: str) -> bool:
        # A tab put away inside the wait has nothing left to open a page in.
        # Quiet on purpose: this open was nobody's click, and the keyboard
        # may be mid-word in the composer or the agent's input box.
        if not self._put_away():
            self.open_pr_page_url(url, focus=False)
        return GLib.SOURCE_REMOVE

    def restore_prs(self, records: object) -> None:
        """Re-adopt the PRs saved for this session (`Session.restore_prs`).

        The window calls this once the tab's session is known, and the hub's
        session-changed calls it again for every list somebody else writes
        while the tab is open."""
        self.session.restore_prs(records)

    # -- attachments --------------------------------------------------------

    def record_attachment(
        self,
        key: str,
        *,
        source: str = attachrecords.LIGHTBOX,
        caption: str | None = None,
        context: str | None = None,
        origin: str | None = None,
    ) -> None:
        """Write down an image this session put on screen.

        *key* is the absolute path it was read from, or — for one that came
        off the web — the URL itself, never the cache file it was downloaded
        into: those are pruned after a day, so the copy is not the thing
        worth remembering. A key that is neither is dropped here rather than
        by the caller, so every capture point can pass on what it has
        without first deciding whether it counts.

        Everything after the key is keyword-only, as it is on
        attachrecords.sighting: the caption is what a caller reaches for
        first, but *source* is the parameter next to the key, and a caption
        landing there is a source nothing recognizes — which is dropped
        silently, taking the whole sighting with it.
        """
        one = attachrecords.sighting(
            key, source=source, caption=caption, context=context, origin=origin
        )
        if one is None:
            return
        self._attachments = attachrecords.fold(self._attachments, one)
        if one.source == attachrecords.LIGHTBOX:
            # Before the list is offered on, so the news pass below never
            # sees this sighting as anything to light the handle for.
            self._behold_attachment(one.key)
        self._remember_attachments()

    def attachments(self) -> list[attachrecords.Attachment]:
        """Every image this session has seen and still lists, newest first."""
        return attachrecords.visible(self._all_attachments().values())

    def _all_attachments(self) -> dict[str, attachrecords.Attachment]:
        """The whole list including what has been struck off, which is what
        gets saved: a tombstone is the only thing that keeps a removed image
        removed once the transcript is read again (see attachrecords.strike).

        Three sources, folded in the order they can know things: what a
        previous run saved, what this run has been shown, and what the
        transcript scan has noticed. Order only decides tie-breaks — a
        caption may only come from a lightbox sighting and a context snippet
        only fills an empty slot, whichever arrived first.
        """
        live = attachrecords.union(self._restored_attachments, self._attachments)
        everything = attachrecords.fold(live, *self._scanned_attachments)
        return attachrecords.strike(everything, self._struck_attachments)

    def _harvest_attachments(self) -> None:
        """Take the images the last transcript update noticed. On the main
        loop, from `_on_transcript_landed`, with the scan itself already done on the
        update thread."""
        scanned = attachrecords.from_records(self.session.attachments)
        if scanned == self._scanned_attachments:
            return
        self._scanned_attachments = scanned
        self._remember_attachments()

    def restore_attachments(self, records: object) -> None:
        """Re-adopt the images saved for this session by a previous run.

        A union rather than an assignment, and for the same reason the PRs
        need one: the window calls this once the tab's session is known,
        which can be after the session has already shown something (a
        `--continue` tab resolves its id a moment into its first turn).
        """
        restored = attachrecords.from_records(records)
        if restored:
            self._restored_attachments = restored
        # Then offer the list up again from scratch, even when nothing was
        # saved and even when it reads exactly as it did a moment ago: this
        # is also the call that flushes what a tab collected *before* it knew
        # which session it was. Those sightings were emitted into a window
        # that had nowhere to write them, and the guard below would never
        # offer them a second time on their own.
        self._saved_attachment_records = []
        self._remember_attachments()

    def forget_attachment(self, key: str) -> None:
        """Strike one image off this session's list (the panel's own "Remove
        From List").

        Marked rather than deleted, because deleting it doesn't last: the
        message that mentioned the image is still in the transcript, so the
        next scan of it — this poll, or the one on the first poll of
        tomorrow's run — would hand the row straight back. The record stays
        in the file wearing a tombstone, and everything that shows the list
        passes over it.
        """
        self._struck_attachments = self._struck_attachments | {key}
        self._remember_attachments()

    def _remember_attachments(self) -> None:
        """Hand the list to the window, which saves it against the session —
        but only when it actually reads differently, so a picture shown twice
        with nothing new to say about it writes nothing to disk. An open panel
        is refreshed on the same terms: an unchanged list has nothing to
        redraw, and the diff in `set_records` keeps the rest of it in place.

        What is saved is the whole list, struck-off records included; what
        the panel is given is only what it shows."""
        everything = self._all_attachments().values()
        records = attachrecords.to_records(everything)
        if records == self._saved_attachment_records:
            return
        self._saved_attachment_records = records
        shown = attachrecords.visible(everything)
        if self._attachments_view is not None:
            self._attachments_view.set_records(shown)
        self._consider_attachments_dock(shown)
        self._note_attachment_news(shown)
        self.emit("attachments-changed", records)

    # -- what's new in it -----------------------------------------------------

    def _attachments_showing(self) -> bool:
        """Whether the panel is in front of somebody right now.

        Mapped, rather than `attachments_open`: a docked page in an
        unselected tab, in a hidden strip, or in a session tab that isn't the
        one being looked at is a panel nobody is reading, and a picture
        landing in one of those is still news. Mapped covers all three, and
        covers the plain lowered overlay too (the revealer un-occupies itself
        once its slide-out finishes).
        """
        view = self._attachments_view
        return view is not None and view.get_mapped()

    def flash_bell(self) -> None:
        """The visual bell: tint the veil over this tab's terminal once. Rung
        by the window for a BEL from this tab or its panel shells, whether
        or not the tab is the selected one — an unselected tab's veil is
        just never seen."""
        flash(self._bell_veil)

    def _note_attachment_news(self, shown: list[attachrecords.Attachment]) -> None:
        """Light the handle for pictures that landed with nobody looking, and
        flash it for the ones that landed just now.

        A picture arriving while the panel is on screen is not news — it is a
        row landing at the foot of a list somebody is already reading — so
        that case puts the handle out instead of lighting it. Which sightings
        count as new at all is `attachrecords.unseen`'s rule, and the whole
        point of it: a restored session and the first read of a long
        transcript both deliver a history all at once, and none of it
        happened while this tab was up.

        A panel already on its way to the screen counts as showing: the
        handle it would light is about to be hidden by the dock it is
        waiting for, and a pill that flashes for a quarter of a second and
        then disappears is a signal nobody can act on.
        """
        if self._attachments_docking or self._attachments_showing():
            self._clear_attachment_news()
            return
        unseen, fresh = attachrecords.unseen(
            shown,
            noted=self._attachments_unseen,
            since=self._attachments_since,
            beheld=self._attachments_beheld,
        )
        if unseen == self._attachments_unseen:
            return
        self._attachments_unseen = unseen
        self._sync_attachments_handle()
        if fresh:
            # A pill quietly changing color at the edge of a terminal
            # somebody is reading is not something anybody notices; the flash
            # is what makes them look at it, and it settles into the lit
            # color rather than draining back to the resting one — the same
            # .bell-flash class as the visual bell, a different animation
            # under it (see themes._apply_dynamic_theme_css).
            flash(self._attachments_btn)

    def _behold_attachment(self, key: str) -> None:
        """*key* has been up in the lightbox, so it can never be news here:
        a pill lighting up to say "there is a picture you haven't seen"
        about the picture filling the screen is the handle crying wolf.

        A set of keys rather than a nudge to the baseline, because the
        showing does not arrive alone: the agent's reply usually goes on to
        mention the same picture, and the transcript scan dates that
        sighting whenever the message lands — seconds, sometimes minutes,
        after the lightbox went up. A moment would be outrun by its own
        echo; the key holds for the rest of the run (a fresh run starts
        with its baseline at the tab's opening, which covers history).

        Direct, not routed through the news pass: a picture re-shown with
        nothing new to say writes no record (`_remember_attachments`'s
        guard), so a key already counted unseen has to be let go of here.
        """
        self._attachments_beheld.add(key)
        if key in self._attachments_unseen:
            self._attachments_unseen = self._attachments_unseen - {key}
            self._sync_attachments_handle()

    def _clear_attachment_news(self) -> None:
        """The panel is on screen, so nothing in it is unseen any more.

        Hung off the view's `map`, which is every way it can arrive — the
        handle raising it, a dock, its strip being revealed, its session tab
        coming back into view — rather than off the handle's click, which is
        only one of them.

        The baseline moves along with the set, and has to: the set is only
        what has been *announced*, while `attachrecords.unseen` re-reads the
        whole list on every change. A baseline left back at the tab's opening
        would hand every picture this session has shown back as news the next
        time anything landed — the handle would light for images it had
        already shown somebody, over and over, and only a session that had
        never opened the panel would ever be right.
        """
        self._attachments_since = time.time()
        if not self._attachments_unseen:
            return
        self._attachments_unseen = set()
        self._sync_attachments_handle()

    def _sync_attachments_handle(self) -> None:
        """Dress the handle for what it is holding: lit says there is
        something new, and the tooltip — the only room on an 18px pill for a
        number — says how much. It hides entirely while the panel is docked —
        a panel already on screen needs no handle to raise it."""
        self._attachments_btn.set_visible(self._attachments_page is None and apilink.has(protocol.CAP_TOOLS))
        count = len(self._attachments_unseen)
        if count:
            self._attachments_btn.add_css_class("unseen")
        else:
            self._attachments_btn.remove_css_class("unseen")
        self._attachments_btn.set_tooltip_text(
            # One form rather than an ngettext pair: po/generate.py writes
            # flat msgid/msgstr, so a plural msgid is a string no language
            # ever gets, and the number is parenthesized here anyway.
            _("Images and files this session has seen ({n} new)").format(n=count)
            if count
            else _("Images and files this session has seen")
        )

    # -- opening itself -------------------------------------------------------

    def _consider_attachments_dock(self, shown: list | None = None) -> None:
        """Dock the gallery beside this session without being asked, when
        the tab has the room to give it a column for nothing.

        Two things have to be true, and each is asked at the moment it can
        change: a picture has landed *while this tab was up* (the list, on
        every change to it), and the terminal is sitting on gutter wide
        enough for a column of its own (the dock's own `room_for_a_column`,
        asked again after every map — a tab that was too narrow when the
        picture arrived, or was never on screen to be measured, gets its
        chance when it is looked at; see `_recheck_attachments_room`). A
        history handed over by a resumed session is not a picture landing
        (see `attachrecords.landed_since`), and neither is anything at all
        on a tab with no images in it.

        Once per tab: the arming flag is put out by the panel being opened,
        whichever way it opened — this, the handle, Ctrl+', the chrome's
        dock button, a saved layout bringing one back — so a panel closed
        again is never re-opened over somebody, and a session whose images
        arrive in a burst gets one panel rather than one per picture.

        The dock itself waits `_PR_PAGE_SETTLE_MS` for the same reason the
        automatic PR page does: this can arrive inside the transcript
        update that found the picture, and carving a strip out of the dock
        in that same breath is the relayout GTK's Wayland backend segfaults
        on.
        """
        if not self._attachments_autodock or not self._attachments_armed:
            return
        if self._attachments_docking or self.attachments_open():
            return
        if not self._saved_attachment_records:
            return  # nothing to show; cheap out before folding the list
        if shown is None:
            shown = self.attachments()
        if not attachrecords.landed_since(shown, self._attachments_born):
            return
        if not self._dock.room_for_a_column():
            return  # stays armed: the next picture, or the next map, re-asks
        self._attachments_docking = True
        GLib.timeout_add(_PR_PAGE_SETTLE_MS, weakly.callback(self._autodock_attachments))

    def _recheck_attachments_room(self) -> None:
        """The map path: this tab has been switched to, so ask again — from
        a beat later, since a tab that has just been shown measures 0 until
        the frame that allocates it, and the answer now would be "no room"
        every time.

        One outstanding re-check at a time: switching back and forth between
        two tabs is a stream of maps, and each one would otherwise leave a
        timer behind it."""
        if not self._attachments_autodock or not self._attachments_armed:
            return
        if self._attachments_remap or self._attachments_docking:
            return
        self._attachments_remap = True
        GLib.timeout_add(_ATTACH_ROOM_SETTLE_MS, weakly.callback(self._reconsider_attachments_dock))

    def _reconsider_attachments_dock(self) -> bool:
        self._attachments_remap = False
        self._consider_attachments_dock()
        return GLib.SOURCE_REMOVE

    def _autodock_attachments(self) -> bool:
        """Open the panel the wait above was for, if the room and the reason
        are both still there — a tab closed inside the wait, a panel opened
        by hand, a window dragged narrow. Nothing is disarmed by giving up:
        the next picture asks again."""
        self._attachments_docking = False
        if self.get_root() is None or self.attachments_open():
            return GLib.SOURCE_REMOVE
        if not self._dock.room_for_a_column():
            return GLib.SOURCE_REMOVE
        # Focus stays in the terminal: a panel nobody asked for must not take
        # the next thing typed at the agent.
        self.dock_attachments(focus=False)
        return GLib.SOURCE_REMOVE

    # -- the attachments panel ------------------------------------------------

    def attachments_open(self) -> bool:
        """Whether the panel is up anywhere: raised over the terminal, or
        docked as a panel tab — which counts as open even while its strip is
        hidden, the same way a docked composer does. Fronting it is what the
        handle then means."""
        return (
            self._attachments_page is not None
            or self._attachments_opening
            or (
                self._attachments_revealer is not None
                and self._attachments_revealer.get_reveal_child()
            )
        )

    def toggle_attachments(self) -> None:
        """The handle: raise the panel, or lower one already up.

        A *docked* panel is fronted instead of lowered — one panel per tab,
        and this is how it is found again when another tab in its strip is
        showing (or when the whole strip is hidden). Closing it stays where
        closing a panel tab lives, on the tab itself.
        """
        if self._attachments_page is None and self.attachments_open():
            self.close_attachments()
        else:
            self.open_attachments()

    def _ensure_attachments_panel(self) -> attachpanel.AttachmentsView:
        """Build the panel and its overlay slot on first use. The revealer
        rides content_overlay — the same width-clamped overlay the composer
        and the two floating buttons use — anchored to the right edge, so the
        panel slides in over the terminal's own right margin."""
        if self._attachments_view is not None:
            return self._attachments_view
        view = attachpanel.AttachmentsView(
            open_image=weakly.callback(self._show_attachment),
            forget=weakly.callback(self.forget_attachment),
            notify=weakly.callback(self.feed_message),
            session_key=weakly.callback(self.image_session, dead=""),
            toast=weakly.fn(self, lambda tab, text: tab.emit("toast", text)),
        )
        view.set_size_request(attachpanel.PANEL_WIDTH, -1)
        weakly.connect(view, "close-requested", self.close_attachments, drop=True)
        weakly.connect(view, "dock-toggle-requested", self._toggle_attachments_dock, drop=True)
        # On screen is seen: the badge is cleared by the panel actually
        # reaching a screen, whichever way it got there.
        weakly.connect(view, "map", self._clear_attachment_news, drop=True)
        self._attachments_view = view
        revealer = Gtk.Revealer(
            # SLIDE_LEFT is where it travels, not where it comes from: the
            # panel enters moving leftward, i.e. in from the right edge.
            transition_type=Gtk.RevealerTransitionType.SLIDE_LEFT,
            halign=Gtk.Align.END,
            child=view,
            visible=False,
        )
        # Once the hide transition finishes, stop occupying the overlay: an
        # invisible-but-revealable widget would still shadow the terminal's
        # right edge from pointer events (the composer's lesson, bottom edge).
        weakly.connect(revealer, "notify::child-revealed", self._on_attachments_revealed)
        self._attachments_revealer = revealer
        self._content_overlay.add_overlay(revealer)
        return view

    def _on_attachments_revealed(self, revealer: Gtk.Revealer, _pspec) -> None:
        if not revealer.get_child_revealed():
            revealer.set_visible(False)

    def open_attachments(self) -> None:
        """Slide the gallery in over the terminal's right edge, filled with
        whatever this session has seen so far."""
        if not apilink.has(protocol.CAP_TOOLS):
            return  # the handle is hidden then (D5)
        if self._attachments_page is not None:
            # One panel per tab: docked, the handle fronts the page —
            # revealing a hidden strip if that is where it lives — rather
            # than raising a second copy of it over the terminal.
            self._dock.reveal_page(self._attachments_page)
            return
        if self.attachments_open():
            return
        self._attachments_armed = False  # opened; it never opens itself again
        view = self._ensure_attachments_panel()
        view.set_records(self.attachments())
        revealer = self._attachments_revealer
        revealer.set_visible(True)
        self._attachments_opening = True

        # Revealed from an idle after the (fresh) child maps, or the first
        # open skips its slide and just appears (the sidebar's lesson).
        def reveal(tab: TerminalTab) -> bool:
            if not tab._attachments_opening:
                return GLib.SOURCE_REMOVE  # closed again before it ever showed
            tab._attachments_opening = False
            revealer.set_reveal_child(True)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(weakly.fn(self, reveal))

    def close_attachments(self) -> None:
        """Lower the panel. Docked, the same request funnels through the
        page's tab close, whose `page_closed` hook lands in
        `_on_attachments_page_closed` and takes the view back to the overlay
        slot the handle raises."""
        if self._attachments_page is not None:
            self._dock.close_page(self._attachments_page)
            return
        if not self.attachments_open():
            return
        revealer = self._attachments_revealer
        if self._attachments_opening:
            # Never made it to the screen, so nothing will slide out and no
            # child-revealed notify is coming: un-occupy the overlay by hand,
            # or the slot shadows the terminal's right edge from then on.
            self._attachments_opening = False
            revealer.set_visible(False)
        revealer.set_reveal_child(False)
        self.grab_terminal_focus()

    def image_session(self) -> str:
        """What this tab names its session by in a blob GET (PR-2.7): its id,
        or the service's handle while unresolved — the key the service's
        registry of the paths this session's agent named is kept under
        (D38)."""
        return self.session.session_id or self.session.handle or ""

    def upload_session(self) -> str | None:
        """The session id a drop's upload is filed under, or None (no id
        yet: the pending directory, D37)."""
        return self.session.session_id or None

    def _show_attachment(
        self,
        one: attachrecords.Attachment,
        path: str,
        navigate: Callable[[int], None],
    ) -> None:
        """Open a row's picture in the lightbox, with the caption it was
        shown under. *path* is the record's key (a path on the service's
        machine or a URL), fetched as a blob. Same editor gating as every
        other image this tab opens: the button appears only for a file this
        session could edit — which a remote image never is. *navigate* is
        the panel's arrow-key hook, walking its gallery to the
        previous/next picture. Whether the session could edit it is the
        service's answer (`ask_can_open_in_editor`); a remote image is a
        URL, never the project's, so it is never asked."""

        def present(tab: TerminalTab, can_edit: bool) -> None:
            if tab.get_root() is None:
                return
            on_open = None
            if can_edit:
                # The lightbox keeps it, and may be up when the tab has gone.
                on_open = weakly.fn(
                    tab,
                    lambda tab: tab.activate_action(
                        "win.open-in-editor", GLib.Variant("(sii)", (path, 0, 0))
                    ),
                )
            show_image(
                tab,
                path,
                session=tab.image_session(),
                can_open_in_editor=can_edit,
                on_open_in_editor=on_open,
                caption=one.caption or one.context,
                origin=one.origin if one.remote else None,
                navigate=navigate,
            )

        if one.remote:
            self._image_asks.take()  # an older ask still out must not replace this
            present(self, False)
        else:
            self.ask_image_open(path, weakly.fn(self, present))

    def _toggle_attachments_dock(self) -> None:
        """The panel chrome's dock/float button."""
        if self._attachments_page is None:
            self.dock_attachments()
        else:
            self.undock_attachments()

    def dock_attachments(self, focus: bool = True) -> None:
        """Move the live panel out of the overlay into a tab of its own
        beside the terminal — the composer's dock on the other axis:
        reparented, never rebuilt, so the previews already decoded and the
        place the list was scrolled to ride along. Join-don't-split places
        it, which beside a terminal usually means the strip a pull request is
        already open in; only a bare right edge is split for it.

        *focus* False leaves the keyboard alone, which is how the panel
        docks itself (see `_consider_attachments_dock`)."""
        if self._attachments_page is not None:
            self._dock.reveal_page(self._attachments_page)
            return
        self._attachments_armed = False  # opened; it never opens itself again
        view = self._ensure_attachments_panel()
        view.set_records(self.attachments())
        revealer = self._attachments_revealer
        # A reveal still in flight is called off rather than left to fire at
        # a revealer this is about to empty (see open_attachments).
        self._attachments_opening = False
        with self._dock.focus_held():  # the view can have the keyboard as it goes
            revealer.set_reveal_child(False)
            revealer.set_visible(False)
            revealer.set_child(None)
            view.set_docked(True)
            self._attachments_page = attachpanel.AttachmentsPage(
                view, on_closed=weakly.callback(self._on_attachments_page_closed)
            )
            self._sync_attachments_handle()
            self._dock.open_page(self._attachments_page, side="right", focus=focus)

    def undock_attachments(self) -> None:
        """Raise the docked panel back over the terminal (the chrome's float
        button). The page's close then runs with the view already rescued, so
        `_on_attachments_page_closed` recognizes it as an undock and leaves
        the overlay it was just put back into alone."""
        page = self._attachments_page
        if page is None:
            return
        self._attachments_page = None
        self._sync_attachments_handle()
        revealer = self._attachments_revealer
        with self._dock.focus_held():
            view = page.take_view()
            view.set_docked(False)
            revealer.set_child(view)
            self._dock.close_page(page)
            revealer.set_visible(True)

        def reveal(_tab: TerminalTab) -> bool:
            revealer.set_reveal_child(True)
            # Unlike an open from the handle, which deliberately leaves the
            # keyboard in the terminal, this one has it: the button that was
            # just pressed is inside the panel, and the page under it is
            # going away.
            view.focus_list()
            return GLib.SOURCE_REMOVE

        GLib.idle_add(weakly.fn(self, reveal))

    def _on_attachments_page_closed(self, page: attachpanel.AttachmentsPage) -> None:
        """The docked panel's tab is closing for real (its X, a bulk close,
        or the chrome's close routed through the dock): take the live view
        back to the (lowered) overlay slot, so the handle has something to
        raise again. Nothing is rescued *out* of it, unlike the composer's
        draft — the list belongs to the session, not to the panel."""
        if page is not self._attachments_page:
            return  # an undock already rescued the view; just a close now
        self._attachments_page = None
        self._sync_attachments_handle()
        view = page.take_view()
        view.set_docked(False)
        self._attachments_revealer.set_child(view)
        self.grab_terminal_focus()

    def _sync_pr_refresh_tooltip(self, not_found: bool = False) -> None:
        """What the button offers to do, which depends on what the row shows.

        A search that came back empty says so until something changes, so a
        click that found nothing isn't indistinguishable from one that did.
        """
        if not_found:
            text = _("No pull request found for this branch")
        elif self._footer_prs:
            text = _("Re-check this branch's pull requests")
        else:
            text = _("Look for this branch's pull request")
        self._pr_refresh_btn.set_tooltip_text(text)

    def _on_pr_refresh(self, _button: Gtk.Button) -> None:
        """Ask the branch which PR it has, and refresh every chip's status.

        Always the branch, whatever the row currently shows: the transcript is
        the *automatic* path to a PR, and a manual refresh that only ever
        re-read it could never notice a PR opened by hand.

        The work lands on the update thread, so the click itself only asks; the
        button goes insensitive until the answer arrives.
        """
        if not apilink.has(protocol.CAP_INTERNAL):
            return  # hidden then (_sync_family_surfaces): nothing would answer
        self._pr_refresh_btn.set_sensitive(False)
        self._request_update(discover=True)

    def refresh_pr_statuses(self) -> None:
        """Mark every chip's status due, so the update that follows refetches it.

        The window calls this when the tab comes back into view — selected, or
        its window refocused — because that's exactly when a stale mark is
        looked at: CI that finished while the user was away should show up on
        arrival, not up to a TTL later. Only status is re-asked; discovering a
        *new* PR stays with the refresh button, whose click says to go look.

        Throttled per tab, and a tab with nothing unmerged doesn't start the
        clock — its first PR still deserves an on-arrival refresh later.
        """
        if all(pr.merged for pr in self._footer_prs):
            return
        now = GLib.get_monotonic_time()
        if now - self._pr_focus_refresh_at < _PR_FOCUS_REFRESH_MIN_US:
            return
        self._pr_focus_refresh_at = now
        for pr in self._footer_prs:
            if not pr.merged:
                remoteprs.invalidate(pr.url)
        self._request_update()

    def note_run_finished(self) -> None:
        """The agent's output stopped: re-ask GitHub about this session's PRs.

        The window calls this on the same edge that flags the row unread (see
        _on_session_finished), because a finished run is the likeliest moment
        for a pull request to have moved and the least likely one for anybody
        to be watching it: the turn that just ended is the one that pushed the
        branch, opened the PR or answered a review, and GitHub's answer — new
        checks, a comment, a mergeability verdict — lands seconds later. The
        row's mark, the chips and any PR page open beside them would otherwise
        show the pre-run answer until a TTL ran out or somebody went and asked.

        Both halves keep their own throttles (`refresh_pr_statuses` and
        `PrViewPage.refresh_if_stale`), so a session that goes quiet between
        every permission prompt costs one round of `gh` calls rather than one
        per pause. Only the *status* is re-asked, as on arrival: looking for a
        PR the transcript never mentioned stays with the refresh button, whose
        click says to go and look.
        """
        self.refresh_pr_statuses()
        for page in self._dock.pages():
            # A page in a hidden strip (or an unselected panel tab) refetches
            # when it is next shown, on its own "map" — spending gh calls on
            # a conversation nobody has in front of them is what that hook is
            # there to avoid.
            if getattr(page, "page_kind", None) == "pr" and page.get_mapped():
                page.refresh_if_stale()
        # The service's watch pushes a commit within its 2 s tick anyway;
        # asking now makes the commit the agent just made show up on the
        # finish edge instead of up to two seconds later.
        page = self._git_page
        if page is not None and page.get_mapped():
            page.check_now()

    # -- graceful close ----------------------------------------------------

    def feed_child_text(self, text: str) -> None:
        self.session.write_text(text)

    def _on_editor_add_to_chat(self, _pane, path: str, start_line: int, end_line: int) -> None:
        self.add_file_to_chat(path, start_line, end_line)

    def add_file_to_chat(self, path: str, start_line: int = 0, end_line: int = 0) -> None:
        """The editor's "Add to chat" (a right-clicked selection or file):
        type the agent's mention token for *path* into the input box —
        typed, never submitted, so the user says what they want done with
        it. The trailing space both
        terminates the CLI's mention token and leaves the cursor ready for
        that sentence; the leading one keeps the token off the end of a
        sentence already being written (Session.mention_leading_space, on
        the service).

        The path resolves against the agent's cwd right now, not the
        directory the tab started in — an agent that has cd'd into a
        worktree reads relative paths from there (see file_reference for
        the fallback when the file isn't under it). Unlike inject_prompt
        this isn't gated on takes_prompt: nothing is sent, and half-written
        input is exactly where a reference gets added mid-sentence. It IS
        gated on the agent actually being in the terminal, though — typed
        at a plain shell prompt the token isn't a mention, it's shell
        syntax, and the file name inside it is untrusted repo content.

        The new-chat screen is the one place with no agent and still an
        input box: its composer is where the prompt is being written, so
        the mention lands there (as the screen's own attach button lands
        its pick — see _on_composer_file_chosen). The path resolves
        against the project directory the session will start in."""
        # An open composer *is* the input box right now — the CLI's own was
        # emptied into it — so every attach entry point lands there instead.
        # On the new-chat screen the screen's composer is that box.
        if self._new_chat is not None or self.composer_open():
            reference = self.provider.file_reference(
                path, self.current_agent_cwd(), start_line, end_line
            )
            if reference is None:
                self.feed_message(_("Add to chat isn't available for this file"))
                return
            if self._new_chat is not None:
                self._new_chat.composer.insert_mention(reference + " ")
            else:
                self._composer.insert_mention(reference + " ")
            return
        # Into the CLI's box: the service builds the reference against the
        # agent's cwd and reads the cursor's line for the leading space
        # (`mention`), and says why when it can't.
        refused = self.session.mention(path, start_line, end_line)
        if refused:
            self.feed_message(refused)
            return
        GLib.idle_add(weakly.callback(self._focus_terminal_after_add_to_chat))

    def _focus_terminal_after_add_to_chat(self) -> bool:
        """Move focus to the agent terminal once the "Add to chat" menu is
        gone. Deferred to idle because the grab must outlive the context
        menu that triggered it: the popover closes right after its action
        runs and hands focus back to the widget that opened it (the editor
        view), which undid an immediate grab. With the editor popped out
        the grab alone can't cross windows either — first re-select this
        tab's page (the main window may be showing another tab while the
        editor floats) and present its window, then grab."""
        view = self.get_ancestor(Adw.TabView)
        page = view.get_page(self) if view is not None else None
        if page is not None:
            view.set_selected_page(page)
        root = self.get_root()
        if isinstance(root, Gtk.Window):
            root.present()
        self.grab_terminal_focus()
        return GLib.SOURCE_REMOVE

    # -- drag & drop into the agent ----------------------------------------

    def _setup_image_drop(self) -> None:
        """Dropping onto the agent terminal references the payload in the
        chat, the same way "Add to chat" does. Two payloads are claimed:

        - files (Gdk.FileList — a file manager drag): a `local` client's
          mention names the dropped file itself, wherever it lives; any
          other uploads each file to the service first (`remoteuploads`,
          PR-2.7) and mentions the copy, since the CLI reads it there;
        - raw image data (Gdk.Texture — a drag from a browser, a screenshot
          tool, an image viewer): there is no path to mention, so a PNG copy
          is uploaded first and the mention names the copy (see
          dropimages.py).

        Texture is listed first so a drag offering both — a browser image
        drag carries the source URL *and* the pixels — resolves to the
        pixels; the URL half would arrive as a Gio.File with no local path,
        referencing nothing the CLI could read.

        Everything else (plain text, and every drop while no agent is
        running — see _accept_drop) is left unclaimed on purpose: VTE's own
        drop handling pastes dropped text and file paths into the terminal,
        which is exactly right at a shell prompt.
        """
        # Constructed bare (PyGObject's DropTarget.new refuses the
        # "no type yet" GType) and given both payload types via set_gtypes.
        drop = Gtk.DropTarget(actions=Gdk.DragAction.COPY)
        drop.set_gtypes([Gdk.Texture, Gdk.FileList])
        weakly.connect(drop, "accept", self._accept_drop)
        weakly.connect(drop, "drop", self._on_drop)
        self.terminal.add_controller(drop)

    def _accept_drop(self, target: Gtk.DropTarget, drop: Gdk.Drop) -> bool:
        """Claim the drag only when the mention it would type means
        something: the payload is one of ours, the provider has a mention
        syntax at all, and the agent is actually in the terminal. Connecting
        "accept" replaces GtkDropTarget's built-in format check, so that
        check comes first — the drop's formats already carry the GTypes GDK
        can deserialize the offered mime types into, so a plain match covers
        both a real Gdk.FileList and an image/png offer. Declining here (vs
        failing in _on_drop) matters: an unclaimed drag falls through to
        VTE's path-pasting drop handling instead of dying on our target."""
        if not drop.get_formats().match(target.get_formats()):
            return False
        if self.provider.file_reference("image.png", None) is None:
            return False  # base agents: no input box to type a mention into
        return self._agent_is_running()

    def _on_drop(self, _target: Gtk.DropTarget, value, _x: float, _y: float) -> bool:
        self._fresh_spawn = False  # its mention may be typed after an upload
        if isinstance(value, Gdk.Texture):
            return self._drop_texture(value)
        if isinstance(value, Gdk.FileList):
            return self._drop_files(value.get_files())
        return False

    def _drop_texture(self, texture: Gdk.Texture) -> bool:
        """Raw image data: upload the PNG copy (PR-2.7), mention the copy
        once the service has written it. A service that takes no upload
        refuses the drop with a toast (D5)."""
        if not apilink.has(protocol.CAP_TOOLS):
            self.emit("toast", _("This service does not take dropped files"))
            return False
        try:
            data = bytes(texture.save_to_png_bytes().get_data())
        except GLib.Error:
            self.feed_message(_("couldn't save a copy of the dropped image"))
            return False

        def uploaded(tab: TerminalTab, path: str | None, error: str | None) -> None:
            if path is None:
                tab.feed_message(
                    _("couldn't save a copy of the dropped image: {reason}").format(reason=error)
                )
                return
            tab._mention_dropped_paths([path])

        remoteuploads.upload_png(
            data, dropimages.DROP_PREFIX, self.upload_session(), weakly.fn(self, uploaded)
        )
        return True

    def _drop_files(self, files: list[Gio.File]) -> bool:
        """Dropped files: mention each one directly when this client shares
        the service's machine (`local`), else upload each and mention the
        copies (PR-2.7). Skipped entries (a remote URI with no local path)
        are counted, not echoed — a URI is outside content arriving at first
        contact, and feed_message writes raw bytes to the tty."""
        local = [f for f in files if f.get_path() is not None]
        skipped = len(files) - len(local)
        if skipped:
            self.feed_message(
                ngettext(
                    "skipped {n} dropped item that isn't a local file",
                    "skipped {n} dropped items that aren't local files",
                    skipped,
                ).format(n=skipped)
            )
        if remoteuploads.is_local():
            return self._mention_dropped_paths([f.get_path() for f in local])
        if not local:
            return False
        if not apilink.has(protocol.CAP_TOOLS):
            self.emit("toast", _("This service does not take dropped files"))
            return False

        def uploaded(tab: TerminalTab, paths: list[str], errors: list[str]) -> None:
            if errors:
                tab.feed_message(
                    _("couldn't send a dropped file: {reason}").format(reason=errors[0])
                )
            if paths:
                tab._mention_dropped_paths(paths)

        remoteuploads.upload_files(local, self.upload_session(), weakly.fn(self, uploaded))
        return True

    def _mention_dropped_paths(self, paths: list[str]) -> bool:
        """Type a mention token for each path into the input box — typed,
        never submitted, mirroring "Add to chat" (see add_file_to_chat for
        why the spaces around them and the missing takes_prompt gate). Paths
        the provider refuses to reference (a control character in the name —
        see file_reference) are reported by count, not echoed: those names
        are exactly the untrusted bytes feed_message must not write to the
        tty. The focus grab is immediate rather than idle-deferred: a drop
        has no popover to hand focus back anywhere."""
        cwd = self.current_agent_cwd()
        text, failed = dropimages.mention_text(
            paths, lambda path: self.provider.file_reference(path, cwd)
        )
        if failed:
            self.feed_message(
                ngettext(
                    "couldn't reference {n} dropped file name",
                    "couldn't reference {n} dropped file names",
                    failed,
                ).format(n=failed)
            )
        if not text:
            return False
        # Drops follow the live input box: with the composer open the CLI's
        # box is empty by construction, and a mention typed into it would be
        # stranded there when the composer's text comes back over it.
        if self.composer_open():
            self._composer.insert_mention(text)
            return True
        self.session.write_mention(text)
        self.grab_terminal_focus()
        return True

    # -- composer ------------------------------------------------------------

    def dismiss_raised_panels(self) -> None:
        """Lower any panel raised *over* the terminal — the composer and/or
        the attachments gallery — the way clicking past a popover dismisses
        it. Docked pages are fixtures beside the terminal, not stand-ins in
        front of it, so they stay put; the composer's draft goes back into
        the CLI's box exactly as its own close would put it."""
        if self._composer_page is None and self.composer_open():
            self.close_composer()
        if self._attachments_page is None and self.attachments_open():
            self.close_attachments()

    def _provider_has_prompt_box(self) -> bool:
        """Whether this provider has an input box Collins can read and
        clear — what the composer's open-cut needs, probed with a dummy
        prompt (base agents answer None to any clear)."""
        probe = EnteredPrompt(text="x", rows_below=0)
        return self.provider.clear_prompt_keys(probe) is not None

    def composer_open(self) -> bool:
        """The routing predicate: attach entry points (drops, "Add to
        chat", the attach button) land mentions in the composer whenever
        it is up — raised over the terminal, or docked as a panel page."""
        return self._composer_page is not None or (
            self._composer_revealer is not None
            and self._composer_revealer.get_reveal_child()
        )

    def composer_focused(self) -> bool:
        """Whether the keyboard focus is inside an open composer right now
        — what the toggle shortcut branches on, so the chord that raises
        the panel lowers it only once the cursor has arrived there (see
        the window's `_toggle_composer`)."""
        if self._composer is None or not self.composer_open():
            return False
        root = self.get_root()
        focus = root.get_focus() if root is not None else None
        return focus is not None and (
            focus is self._composer or focus.is_ancestor(self._composer)
        )

    def _ensure_composer(self) -> ComposerView:
        """Build the composer and its overlay slot on first use. The
        revealer rides content_overlay — the same width-clamped overlay as
        the floating button — anchored to the bottom edge, so the panel
        rises exactly over the CLI's own input box."""
        if self._composer is not None:
            return self._composer
        self._composer = ComposerView(
            pick_attach=weakly.callback(self._pick_file_for_composer),
            # The view is its own drop target (see _setup_drop there); it
            # borrows this tab's provider and cwd through these, read live
            # at each call so a cwd change between drops is honored.
            file_reference=weakly.fn(
                self, lambda tab, path: tab.provider.file_reference(path, tab.current_agent_cwd())
            ),
            notify=weakly.callback(self.feed_message),
            toast=weakly.fn(self, lambda tab, text: tab.emit("toast", text)),
            # Drops and pastes are uploaded for this tab's session, and the
            # previews' blobs asked for it (PR-2.7).
            upload_session=weakly.callback(self.upload_session),
            image_session=weakly.callback(self.image_session, dead=""),
            # The chrome's model picker, persistent for the button that owns
            # it (its content refills itself each show); what a pick means —
            # posting the switch command to the chat — is this tab's business,
            # like the view's every other signal.
            model_popover=(
                modelmenu.new_model_popover(
                    weakly.fn(self, lambda tab: tab._footer_model), weakly.callback(self.switch_model)
                )
                if self._can_switch_model()
                else None
            ),
            # Its effort picker, on the same terms.
            effort_popover=(
                modelmenu.new_effort_popover(
                    weakly.fn(self, lambda tab: tab._footer_effort),
                    weakly.fn(self, lambda tab: tab._footer_model),
                    weakly.callback(self.switch_effort),
                )
                if self._can_switch_effort()
                else None
            ),
        )
        self._composer.set_enter_sends(self._composer_enter_sends)
        self._composer.set_spell_click(self._composer_spell_click)
        self._composer.set_font(self._composer_font)
        self._composer.set_model_name(
            short_name(self._footer_model) if self._footer_model else None
        )
        self._composer.set_effort_name(
            modelmenu.effort_label(self._footer_effort) if self._footer_effort else None
        )
        weakly.connect(self._composer, "send-requested", self._on_composer_send)
        weakly.connect(self._composer, "close-requested", self.close_composer, drop=True)
        weakly.connect(self._composer, "dock-toggle-requested", self._toggle_composer_dock, drop=True)
        revealer = Gtk.Revealer(
            transition_type=Gtk.RevealerTransitionType.SLIDE_UP,
            valign=Gtk.Align.END,
            child=self._composer,
            visible=False,
        )
        # Once the hide transition finishes, stop occupying the overlay:
        # an invisible-but-revealable widget would still shadow the
        # terminal's bottom edge from pointer events.
        weakly.connect(revealer, "notify::child-revealed", self._on_composer_revealed)
        self._composer_revealer = revealer
        self._content_overlay.add_overlay(revealer)
        return self._composer

    def _on_composer_revealed(self, revealer: Gtk.Revealer, _pspec) -> None:
        if not revealer.get_child_revealed():
            revealer.set_visible(False)

    def open_composer(self, unasked: bool = False) -> None:
        """The floating button: raise the composer over the terminal,
        seeded with whatever was typed-but-unsent in the CLI's input box
        (cut, not copied — the box empties so a later send can't double
        it). A box that can't be read right now — empty, or the agent
        mid-turn drawing something else — seeds nothing and opens anyway:
        composing while the agent works is half the point.

        A draft an earlier close couldn't hand back to the terminal goes in
        first (`_restore_stashed_draft`), and the cut — should there be one
        — lands after it, cursor at the end: every way into the composer
        appends, so typing carries on from the end of whatever is there.

        The seeding lands a beat after the panel does, because a cut can't
        be taken off a screen that is still moving (see _begin_cut); the
        composer opens on the spot either way.

        *unasked*: the app raises it, not the user (`_reopen_for_draft`), so
        it takes the keyboard only from the agent terminal."""
        if self._new_chat is not None:
            # The screen's composer *is* this tab's composer until the first
            # prompt goes: Ctrl+. just puts the keyboard back in it.
            self._new_chat.focus()
            return
        if self._composer_page is not None:
            # One composer per tab: docked, the button fronts the page —
            # revealing a hidden home strip if that's where it lives —
            # rather than raising a second box over the terminal.
            self._dock.reveal_page(self._composer_page)
            return
        if not self._agent_is_running():
            self.feed_message(_("Composer: the agent isn't running in this tab"))
            return
        # An open already in flight is not opened again: emptying the box a
        # second time would take with it the character that asked for the
        # first one (type_into_composer, whose keys can outrun the idle
        # below by a whole frame).
        if self.composer_open() or self._composer_opening:
            self._composer.focus_view()
            return
        # A box holding a paste the CLI folded away — one of the user's
        # own, an image — is one the open-cut can't read: cutting it would
        # cost them the paste. The composer stays down over such a box (the
        # cut's settled read checks again, for what this glance can miss).
        if self._foreign_paste_in_box():
            self.feed_message(_("Composer: the input box holds a paste Collins can't read"))
            return
        self._fresh_spawn = False  # what is dropped on it may still be on its way
        composer = self._ensure_composer()
        composer.set_text("")
        self._restore_stashed_draft(composer)
        revealer = self._composer_revealer
        revealer.set_visible(True)
        self._composer_opening = True

        # Revealed from an idle after the (fresh) child maps, or the first
        # open skips its slide and just appears (the sidebar's lesson).
        def reveal(tab: TerminalTab) -> bool:
            tab._composer_opening = False
            revealer.set_reveal_child(True)
            root = tab.get_root()
            if not unasked or (root is not None and root.get_focus() in (None, tab.terminal)):
                composer.focus_view()
            # The cut starts from here rather than above it: every round of
            # it asks whether the composer is still open before touching
            # the CLI's box, and until this line it isn't.
            tab._begin_cut(composer)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(weakly.fn(self, reveal))

    def _typing_opens_composer(self, keyval: int, state: Gdk.ModifierType) -> bool:
        """Whether this key press is the one that raises the composer, the
        composer_on_typing setting says so, and it has now been typed there
        instead of into the terminal.

        The keyboard's half of the answer is `composerkeys` (a character,
        not a chord, and not one of the input box's own openers); the
        screen's half is `takes_prompt`, the same "an empty agent input box
        is what a keystroke would land in" this app types prompts on. That
        is the whole safety gate, and it is the right one: a permission
        dialog, a menu, a line already half written and a terminal with no
        agent in it read as no, so their keys go where they were aimed —
        while an agent mid-turn with an empty box reads as yes, which is
        where a composer earns its keep (verified against the CLI: the box
        redraws empty a beat after a prompt is sent, and stays that way for
        the turn).

        Asked of every key press the terminal doesn't otherwise claim, so
        The agent-liveness check the composer's own open makes is repeated
        here rather than left to it: an open that bails has already
        swallowed the key by then. Failing here — or a `type_into_composer`
        that can't land the character after all — answers False, and a
        False lets the key carry on to VTE exactly as if none of this
        existed.

        Asked of every key press the terminal doesn't otherwise claim, so
        the two reads come last, behind the setting and a look at the key,
        neither of which touches VTE or /proc. Both are paid once per
        composer: the keys after the first go to a focused composer, not
        here.
        """
        if not self._composer_on_typing or not apilink.has(protocol.CAP_COMPOSER):
            return False  # with no `composer` a key is the CLI's own (D5)
        code = Gdk.keyval_to_unicode(keyval)
        char = chr(code) if code else ""
        if not composerkeys.typing_opens_composer(char, int(state)):
            return False
        if not self.takes_prompt() or not self._agent_is_running():
            return False
        return self.type_into_composer(char)

    def type_into_composer(self, text: str) -> bool:
        """Put *text* in the composer as typed, raising it if it isn't up,
        and answer whether it landed.

        Opening is left to `open_composer` — the docked case, the agent
        gate and the open-cut all keep their say — and the text goes in
        after it, into the box that open just emptied — or, when a close
        stashed a draft the terminal wouldn't take, after that draft. The
        cut underneath is no hazard: this is only ever reached at an empty
        input box, so it finds nothing to seed. (Were the box to fill in
        the beat it takes anyway — a mention landing, the agent redrawing —
        `seed_text` appends that too, cursor at the end.) A docked composer
        left mid-edit takes the keystroke at its end as well, not at the
        cursor: text typed at the terminal continues the box.

        Focus follows the text, docked composer included: what the keyboard
        writes into is where the rest of the keyboard — backspace, the
        arrows — has to work too.

        Whether the open took is read off the panel, never off
        `self._composer`: the view is built once and kept for the tab's
        life, so a tab that has ever opened one has a non-None view even
        while nothing is on screen. Docked or already up, it is open now;
        freshly raised, it is open an idle from now (`_composer_opening`);
        anything else means `open_composer` turned the request down — the
        agent has left the terminal — and the character belongs back in
        VTE's hands.
        """
        self.open_composer()
        if self._composer is None or not (self.composer_open() or self._composer_opening):
            return False
        self._composer.insert_typed(text)
        # A floating composer is focused by its own reveal, an idle away;
        # this is for the docked one, which the open only fronted. Asking
        # twice costs nothing, and asking too early (before the panel maps)
        # simply doesn't take — the reveal's own call is the one that does.
        self._composer.focus_view()
        return True

    def close_composer(self, restore: bool = True) -> None:
        """Lower the composer. Its text goes back where it came from —
        pasted into the CLI's box, unsubmitted, in pieces small enough that
        the CLI shows every line rather than a "[Pasted text]" stand-in
        (see `_restore_or_stash`) — unless
        *restore* is False (sending already emptied it) or the agent has
        left the terminal, which stashes it instead of typing it: what's
        there now is a shell prompt, where a pasted draft isn't a draft,
        it's commands (a shell without bracketed paste runs each line as
        it lands). The stash is not a loss — the next composer this tab
        opens is seeded with it (see `_stash_draft`).

        Docked, the same request funnels through the page's tab close
        (busy-ask and all): the strip's `page_closed` hook lands in
        `_on_composer_page_closed`, which rescues the view and applies the
        identical paste-back rules."""
        if self._composer_page is not None:
            self._dock.close_page(self._composer_page)
            return
        if not self.composer_open():
            return
        text = self._composer.take_text()
        self._cuts.clear()
        self.session.cancel_cut()  # the box is about to hold this text again
        self._composer_revealer.set_reveal_child(False)
        if restore:
            self._restore_or_stash(text)
        self.grab_terminal_focus()

    def _restore_or_stash(self, text: str) -> None:
        """A closing composer's draft goes back into the CLI's input box,
        or — when there is no agent there to take it — into the stash.

        Both closes (overlaid and docked) end here so the two can't drift:
        a draft is never dropped on the floor, whichever way the panel went
        away. How it goes back into the box — in pieces the CLI shows in
        full, and what a folded piece is recorded as — is the session's
        (`Session.restore_draft`).
        """
        if self.session.restore_draft(text):
            self._spend_draft()
        else:
            self._stash_draft(text)

    def _foreign_paste_in_box(self) -> bool:
        """Whether the CLI's box holds a paste Collins can't read — asked
        before a composer is raised over it (`Session.foreign_paste_in_box`)."""
        return self.session.foreign_paste_in_box()

    def _stash_draft(self, text: str) -> None:
        """Keep a draft the terminal wouldn't take, for the next composer.

        The stash is whatever the *last* undeliverable close held, never a
        queue of them: the one that just came off the screen is the one the
        user was writing, and a box they emptied before closing it leaves
        nothing behind to come back later.

        Announced to the window on every change, which files it under this
        tab's session (`AppState.set_session_draft`) — so the draft survives
        the tab being closed and the app being quit, and an emptying is a
        deletion there too. A tab with no session id yet keeps it in memory
        until one arrives (see `restore_composer_draft`).
        """
        stashed = composerkeys.stashable_draft(text)
        if stashed == self._composer_stash and not self._filed_draft:
            return
        self._filed_draft = ""
        self._composer_stash = stashed
        self.emit("draft-changed", stashed)

    def _restore_stashed_draft(self, composer: ComposerView) -> None:
        """Seed an opening composer with the draft an earlier close stashed.

        Taken, not copied: a draft that has made it back on screen is the
        composer's again, and a second open shouldn't resurrect it over
        whatever came after. An open that finds text already in the box
        leaves the stash where it is (`draft_to_restore`) — nothing typed
        is overwritten, and the draft keeps waiting for an empty one.

        The copy saved for the session stays until the draft is spent
        (`_spend_draft`) or saved over: a composer opens by itself for a
        draft, and looking at a session must not leave its text in this
        window alone. It is the draft as it was adopted: a window that dies
        takes the edits made since with it, a deletion included.
        """
        draft = composerkeys.draft_to_restore(
            self._composer_stash, composer.peek_text()
        )
        if not draft:
            return
        self._composer_stash = ""
        self._filed_draft = draft
        composer.set_text(draft)

    def _spend_draft(self) -> None:
        """The composer's text was sent, or is back in the CLI's own box:
        the copy saved for the session goes."""
        if self._filed_draft:
            self._filed_draft = ""
            self.emit("draft-changed", "")

    def draft_spent_elsewhere(self) -> None:
        """The session's saved draft went, and not by this tab: another
        client showing the session sent it, or put it in the CLI's box. What
        waits here goes too, and a composer still holding it word for word
        empties and lowers, or this tab would save the sent text again. One
        written in since keeps its text."""
        self._composer_stash = ""
        self._draft_reopen_owed = False
        filed, self._filed_draft = self._filed_draft, ""
        if not filed or self._composer is None or self._composer.peek_text() != filed:
            return
        self._composer.set_text("")
        if self._composer_page is None:
            had_focus = self._composer.has_focus_within()
            self._composer_revealer.set_reveal_child(False)
            if had_focus:
                self.grab_terminal_focus()

    def restore_composer_draft(self, draft: str) -> None:
        """Adopt the draft a previous run saved for this session.

        Called by the window when the tab opens, and again for a fresh tab
        the moment its session id resolves — which is why a stash already in
        hand wins and is handed straight back instead: it was written this
        run, after whatever is on disk, and until the id landed the window
        had nowhere to file it (the attachments list has the same two jobs,
        for the same reason).

        A draft adopted here also brings its composer back up
        (`_reopen_for_draft`). One already in the composer is not adopted a
        second time: its saved copy outlives the open.
        """
        if self._composer_stash:
            self.emit("draft-changed", self._composer_stash)
        elif not self._filed_draft:
            self._composer_stash = composerkeys.stashable_draft(draft)
            self._draft_reopen_owed = bool(self._composer_stash)
        self._seed_docked_composer()
        self._reopen_for_draft()

    def _reopen_for_draft(self) -> None:
        """Raise the composer for the draft this session came back with.

        Once per adopted draft, as soon as the CLI's box is on screen: at
        once on a running session, when the CLI is up on a resumed one
        (asked at every `session` event until then). A docked composer is
        on screen by itself, and one the user opened first has the draft."""
        if not self._draft_reopen_owed:
            return
        if not self._composer_stash or self._composer_page is not None or self._new_chat is not None:
            self._draft_reopen_owed = False
        elif self.session.takes_composer():
            self._draft_reopen_owed = False
            self.open_composer(unasked=True)

    def _seed_docked_composer(self) -> None:
        """A docked composer shows the draft that waits for it: the page a
        saved layout brought back is built empty, and an open only fronts
        it. Asked when the page is back and when the draft is, whichever
        comes second."""
        if self._composer_page is not None and self._composer_stash:
            self._restore_stashed_draft(self._composer)

    def capture_composer_draft(self) -> str:
        """This tab's unsent prompt, for the window's close-time save.

        An open composer is the live one — quitting with a box full of text
        is exactly the case a stash never sees, because nothing closes the
        panel on the way out — and the stash answers for every other tab.
        The two are never both filled: an open consumes the stash into the
        box it is seeding.
        """
        live = self._composer.peek_text() if self._composer is not None else ""
        return composerkeys.stashable_draft(live) or self._composer_stash

    def _on_composer_send(self, _view, text: str) -> None:
        """Send closes first, then submits — the panel is a stand-in for
        the CLI's input box, and the submitted prompt should land in view,
        not behind a panel. Nothing but whitespace just closes. The submit
        itself — re-gated on the agent still being in the terminal, waiting
        out an open-cut still settling, finishing one still proving the box
        empty — is the session's (`Session.send_composed`); an undeliverable
        send keeps the panel up with the draft in it, losing nothing.

        Docked, send never closes: the page is a fixture, not a stand-in
        raised over the input box, so the buffer clears and the page stays
        for the next prompt.

        With no `composer` the draft goes through `prompt`, into an empty
        box only (`ClientSession.send_composed`, D5): a box that holds
        something is said in a toast and the draft stays here.
        """
        docked = self._composer_page is not None
        if not text.strip():
            if not docked:
                self.close_composer()
            return

        def clear() -> None:
            self._composer.set_text("")
            self._spend_draft()
            if not docked:
                self._composer_revealer.set_reveal_child(False)
                if not apilink.has(protocol.CAP_COMPOSER):
                    self.grab_terminal_focus()  # `send` would have said `focus.terminal`

        self.session.send_composed(text, clear, composer_open=True, on_refused=self._toast_box_not_empty)

    def _toast_box_not_empty(self) -> None:
        self.emit("toast", _("The agent's input box isn't empty"))

    def _sync_composer_overlay_btn(self) -> None:
        """Show the floating composer button only when it has something to do:
        the user setting is on, the provider has a readable input box, and the
        composer isn't already docked — a panel on screen needs no button to
        raise it."""
        self._composer_overlay_btn.set_visible(
            self._composer_overlay_setting
            and self._provider_has_prompt_box()
            and self._composer_page is None
        )

    def _toggle_composer_dock(self) -> None:
        """The composer chrome's dock/float button."""
        if self._composer_page is None:
            self.dock_composer()
        else:
            self.undock_composer()

    def dock_composer(self) -> None:
        """Move the live composer view out of the overlay into its own
        panel page below the terminal — the editor pop-out's precedent:
        reparent only, nothing serialized, so text, cursor and undo
        history ride along. Join-don't-split places it: a bottom home
        strip takes the page as a tab; only an empty axis splits.

        A dock that is this tab's first composer builds the view empty, so
        a stashed draft is seeded here too — the same open by another
        door."""
        if self._composer_page is not None:
            self._dock.reveal_page(self._composer_page)
            return
        composer = self._ensure_composer()
        self._restore_stashed_draft(composer)
        revealer = self._composer_revealer
        with self._dock.focus_held():  # the view can have the keyboard as it goes
            revealer.set_reveal_child(False)
            revealer.set_visible(False)
            revealer.set_child(None)
            composer.set_docked(True)
            self._composer_page = ComposerPage(
                composer, on_closed=weakly.callback(self._on_composer_page_closed)
            )
            self._sync_composer_overlay_btn()
            self._dock.open_page(self._composer_page, side="below")

    def undock_composer(self) -> None:
        """Bring the docked composer back over the terminal, text intact
        (the chrome's float button). The page's close then runs with the
        view already rescued, so `_on_composer_page_closed` recognizes it
        as an undock and leaves the text alone."""
        page = self._composer_page
        if page is None:
            return
        self._composer_page = None
        self._sync_composer_overlay_btn()
        revealer = self._composer_revealer
        with self._dock.focus_held():
            view = page.take_view()
            view.set_docked(False)
            revealer.set_child(view)
            self._dock.close_page(page)
            revealer.set_visible(True)

        def reveal(_tab: TerminalTab) -> bool:
            revealer.set_reveal_child(True)
            view.focus_view()
            return GLib.SOURCE_REMOVE

        GLib.idle_add(weakly.fn(self, reveal))

    def _on_composer_page_closed(self, page: ComposerPage) -> None:
        """The docked composer's tab is closing for real (its X, a bulk
        close, or the chrome's close routed through the dock): rescue the
        live view back to the (lowered) overlay slot and apply the
        overlay close's paste-back semantics — the draft returns to the
        agent's input box unsubmitted, or is stashed for the next composer
        when the agent has left the terminal (see `close_composer`)."""
        if page is not self._composer_page:
            return  # an undock already rescued the view; just a close now
        self._composer_page = None
        self._sync_composer_overlay_btn()
        view = page.take_view()
        view.set_docked(False)
        self._composer_revealer.set_child(view)
        text = view.take_text()
        self._cuts.clear()
        self.session.cancel_cut()  # as in close_composer: the text goes back
        self._restore_or_stash(text)
        self.grab_terminal_focus()

    def _begin_cut(self, composer: ComposerView) -> None:
        """Take the typed-but-unsent prompt out of the CLI's input box and
        into *composer* — the open-cut, a chain of screen reads on the
        service that settle before they erase and verify after
        (`Session.begin_cut`). Its `cut` events reach the composer by the
        handle the service answers with, for as long as it is still this
        tab's and still open (`_on_cut_event`)."""
        handle = self.session.begin_cut()
        if handle:
            self._cuts[handle] = composer
        elif self.session.cut_refusal:
            # D55: the box holds more than a `cut` event can carry. Nothing
            # was erased; the composer stays empty over the intact box, and
            # the terminal says why.
            self.feed_message(_(self.session.cut_refusal))

    def _pick_file_for_composer(self) -> None:
        """The composer's attach button: pick a file, landing its mention in
        the composer's box instead of the terminal's.

        The chooser is this device's always (D56: the file the person means
        is one they have here). A `local` client's starts in the agent's cwd
        right now, not the directory the tab started in, matching where the
        mention it produces will resolve; any other client's starts where
        the desktop puts it (the agent's cwd is a folder of the service's
        machine) and its pick is uploaded, as a drop is (§3.11)."""
        dialog = Gtk.FileDialog(title=_("Attach file"))
        cwd = self.current_agent_cwd()
        if apilink.is_local() and cwd:
            dialog.set_initial_folder(Gio.File.new_for_path(cwd))
        root = self.get_root()
        parent = root if isinstance(root, Gtk.Window) else None
        dialog.open(parent, None, weakly.callback(self._on_composer_file_chosen))

    def _attach_composer(self) -> ComposerView | None:
        """The composer an attach's mention lands in, or None: the composer
        can close (or the tab die) while the dialog or the upload is under
        way, and a mention with nowhere to land is dropped. On the new-chat
        screen the screen's own composer is the one that asked."""
        if self.get_root() is None:
            return None
        if self._new_chat is not None:
            return self._new_chat.composer
        if self.composer_open():
            return self._composer
        return None

    def _on_composer_file_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return  # cancelled
        if self._attach_composer() is None:
            return
        if gfile.get_path() is None:
            return  # a remote location — nothing the CLI could read
        if remoteuploads.is_local():
            self._mention_attached(gfile.get_path())
            return
        if not apilink.has(protocol.CAP_TOOLS):
            self.emit("toast", _("This service does not take dropped files"))
            return

        # Not on the service's machine: the file goes up as a drop does
        # (`PUT /api/upload`, filed under the session, or pending before it
        # has an id: D37), and the mention names the copy the service wrote.
        def uploaded(tab: TerminalTab, paths: list[str], errors: list[str]) -> None:
            if errors:
                tab.feed_message(_("couldn't send the attached file: {reason}").format(reason=errors[0]))
            if paths:
                tab._mention_attached(paths[0])

        remoteuploads.upload_files([gfile], self.upload_session(), weakly.fn(self, uploaded))

    def _mention_attached(self, path: str) -> None:
        """The attached file's mention into the composer that asked (a path
        of the service's machine: the file itself for a `local` client, the
        uploaded copy otherwise)."""
        composer = self._attach_composer()
        if composer is None:
            return
        reference = self.provider.file_reference(path, self.current_agent_cwd())
        if reference is None:
            self.feed_message(_("Add to chat isn't available for this file"))
            return
        composer.insert_mention(reference + " ")

    def inject_prompt(self, text: str, when_empty: bool = False) -> bool:
        """Type *text* into the agent, send it, and put the tab in front —
        what the PR menu's prompt actions do (`Session.inject_prompt`).
        With *when_empty* the service types it only into a box it reads
        as empty right now. Whether it went."""
        return self.session.inject_prompt(text, when_empty=when_empty)

    def inject_prompt_unfocused(self, text: str, when_empty: bool = False) -> bool:
        """Submit *text* to the agent as one bracketed paste, without taking
        focus or the view — a background spawn's start_session prompt
        (`Session.inject_prompt_unfocused`). Whether it went."""
        return self.session.inject_prompt_unfocused(text, when_empty=when_empty)

    def switch_model(self, model_id: str) -> None:
        """Post the provider's model-switch command to the chat — what a
        pick in either model menu (the footer label's, the composer's)
        means (`Session.switch_model`; whether the composer is up decides
        the road the command takes)."""
        self.session.switch_model(model_id, self.composer_open(), on_refused=self._toast_box_not_empty)

    def switch_effort(self, effort: str) -> None:
        """Post the provider's effort-switch command to the chat — what a
        pick in either effort menu means (`Session.switch_effort`)."""
        self.session.switch_effort(effort, self.composer_open(), on_refused=self._toast_box_not_empty)

    def _refocus_composer(self) -> bool:
        if self._composer is not None and self.composer_open():
            self._composer.focus_view()
        return GLib.SOURCE_REMOVE

    def takes_prompt(self) -> bool:
        """Whether a prompt sent right now would land in an empty input box
        (`Session.takes_prompt`, as the service last read it: D28)."""
        return self.session.takes_prompt_now()

    def prompt_block(self) -> str:
        """Why a prompt sent to this tab wouldn't land, or "" when it would —
        the sentence a PR menu greys its prompt actions out with
        (`Session.prompt_block`)."""
        return self.session.prompt_block_text()

    def entered_prompt(self) -> EnteredPrompt | None:
        """The prompt typed into the agent's input box and not yet sent, or
        None (`Session.entered_prompt`)."""
        return self.session.entered_prompt()

    def unstarted_thread(self) -> bool:
        """Whether this tab is still a New Thread with nothing in it: a
        brand-new session — not resumed, forked or continued, and its first
        prompt never sent, so no transcript has appeared to resolve a
        session id — sitting at an empty input box right now. Closing one
        loses nothing, so the window skips the active-session confirmation
        for it. Anything typed into the box (takes_prompt says no) brings
        the confirmation back.

        A tab still on its new-chat screen is unstarted by definition —
        nothing is running behind it — and what is typed there is kept as a
        draft rather than lost, so the confirmation isn't owed for that
        either."""
        if self._new_chat is not None:
            return True
        return self.session.unstarted_thread()

    # -- transcript --------------------------------------------------------
    #
    # The tail itself — the file monitor, the poll, the off-thread parse, the
    # PRs it collects — and the resolver are the session's, on the service;
    # what lands is shown here (_on_transcript_reset, _on_transcript_landed,
    # off the `session` event's transcript fields).

    def _on_transcript_reset(self) -> None:
        """The session was pointed at another transcript: another session's
        images go — restored again the same way as its PRs, by the window
        once this tab's session is known; the sightings this tab collected
        itself stay, they were shown in this tab's window whichever
        transcript it was pointed at at the time — and so do the chips and
        the model and effort the old one named."""
        self._restored_attachments = []
        self._refresh_pr_chips([])
        self._refresh_model_label()
        self._refresh_effort_label()

    def _on_transcript_landed(self, prs: list[PullRequest], lookup_empty: bool) -> None:
        """A transcript read landed: *prs* is what the chips show (the newest
        MAX_PR_CHIPS the session tracks, with status), *lookup_empty* a
        branch lookup that found nothing."""
        self._pr_refresh_btn.set_sensitive(True)
        # Same pane object wherever it lives (in-tab or popped out).
        self._editor.set_agent_files(list(self.session.touched_files))
        self._harvest_attachments()
        self._refresh_model_label()
        self._refresh_effort_label()
        self._refresh_pr_chips(prs)
        if lookup_empty:  # even with PRs still showing: none of them is this branch's
            self._sync_pr_refresh_tooltip(not_found=True)

    @property
    def transcript_path(self) -> str | None:
        """The transcript this tab is tailing, or None."""
        return self.session.transcript_path

    def _request_update(self, discover: bool = False) -> None:
        """Ask the session for a transcript read (`Session.request_update`);
        *discover* also asks the branch which PR it has."""
        self.session.request_update(discover)

    def relocate_transcript(self, jsonl_path: str | Path) -> None:
        """Follow this tab's transcript to a new path — the CLI moved it on
        worktree entry (`Session.relocate_transcript`)."""
        self.session.relocate_transcript(str(jsonl_path))

    # -- secondary terminal panel ------------------------------------------

    def _make_panel_strip(self) -> PanelStrip:
        """The dock's strip factory: every strip spawns this tab's shells
        (numbered dock-wide) at the agent's current working directory."""
        strip = PanelStrip(shell_factory=weakly.callback(self._make_panel_shell))
        strip.set_cwd_lookup(weakly.callback(self.current_agent_cwd))
        # The tab menu's "New sandboxed shell", for as long as there is a
        # box to open one in.
        strip.set_sandboxed_shell_offer(
            weakly.fn(
                self,
                lambda tab: tab.session.sandbox_plan_path is not None and apilink.has(protocol.CAP_SHELLS),
            )
        )
        # And its "New network terminal", while the session has a network to
        # open one in.
        strip.set_network_shell_offer(weakly.callback(self._shell_offer))
        # And its "New local terminal", with the service on another machine.
        strip.set_local_terminal_offer(self._local_offer, weakly.callback(self._make_local_terminal))
        # A page arriving or the last one leaving is what makes (or unmakes)
        # a new-chat screen a draft worth keeping; no-ops after the session
        # starts (see _note_new_chat_change).
        weakly.connect(strip, "empty", self._note_new_chat_change, drop=True)
        weakly.connect(strip, "page-touched", self._note_new_chat_change, drop=True)
        return strip

    def _make_panel_shell(self, sandboxed: bool = False, reach: bool = False) -> PanelTerminal:
        """A new shell page, its tab-title number and its persistent
        history ordinal both dock-assigned (a layout restore gives it the
        saved ordinal before it spawns, and the service has the last word:
        `PanelTerminal._file_under`). *sandboxed* builds the
        shell that runs inside this session's box — reading the plan at
        spawn, so one restored before the launch settled retries on its
        next show, and one restored into an unsandboxed tab never starts.
        *reach* builds a Network terminal, which waits the same way for the
        session's client network. Every shell gets what one needs: the service
        can say of a shell that runs that it is one."""
        lookup = weakly.fn(self, lambda tab: tab.session.sandbox_plan_path) if sandboxed else None
        box = weakly.fn(self, lambda tab: tab.session.sandbox_box) if sandboxed else None
        shell = PanelTerminal(
            self._dock.next_shell_number(),
            plan_lookup=lookup,
            box_lookup=box,
            history_lookup=weakly.callback(self._shell_history_key),
            handle_lookup=weakly.fn(self, lambda tab: tab.session.handle),
            on_ordinal=weakly.callback(self._dock.note_ordinal),
            network=reach,
            offer_lookup=weakly.callback(self._shell_offer),
            routes_lookup=weakly.callback(self._reach_chip.lent_routes, dead=()),
            on_open_new=weakly.callback(self._reopen_network_shell),
        )
        shell.hist = self._dock.next_hist_ordinal()
        return shell

    # -- the native PR page --------------------------------------------------

    def open_pr_page(
        self, pr: PullRequest, unresolved: bool = False, focus: bool = True
    ) -> None:
        """Show *pr*'s native page in a strip beside this session.

        One page per URL per tab: asking for a PR whose page is already open
        fronts that page (revealing its strip if hidden) and re-reads it,
        rather than opening a twin. With *unresolved*, the page lands on its
        first unresolved thread — the badge's deep link — which a fresh page
        honors as soon as its first fetch does.

        *focus* False shows the page without moving the keyboard, for the
        one caller nobody clicked (`_open_attached_pr_page`): a page that
        opens by itself must not take the next word typed at the agent —
        or into the composer — the same bargain the attachments autodock
        makes.
        """
        if not apilink.has(protocol.CAP_PRS):
            return
        page = self._find_pr_page(pr.url)
        if page is None:
            page = self._make_pr_page(pr)
            self._dock.open_page(page, focus=focus)
        else:
            self._dock.reveal_page(page, focus=focus)
            page.refresh()
        if unresolved:
            page.reveal_unresolved()

    def open_pr_page_url(
        self, url: str, unresolved: bool = False, focus: bool = True
    ) -> None:
        """`open_pr_page` from a bare URL — the sidebar's way in, where the
        window action carries only strings. The tab's own copy of the PR is
        preferred (it has the title and status); a URL the tab isn't
        tracking starts from what the summary cache knows."""
        pr = next((p for p in self._footer_prs if p.url == url), None)
        if pr is None:
            pr = parse_pr_url(url)
            if pr is None:
                return
            pr = known(pr)
        self.open_pr_page(pr, unresolved=unresolved, focus=focus)

    def open_latest_pr_page(self) -> bool:
        """F7: show the page for the pull request this session linked most
        recently, fronting it when it is already open.

        The footer's chip row is the list and it runs oldest first (see
        `Session._collect_prs`), so the last of them is the newest thing this session
        got itself involved with — the same PR a tab with
        `open_pr_panel_on_attach` on would have opened by itself. False when
        the session has no pull request at all yet, which the caller says out
        loud: a shortcut that silently does nothing is indistinguishable from
        one that was never installed.
        """
        if not self._footer_prs:
            return False
        self.open_pr_page(self._footer_prs[-1])
        return True

    def _find_pr_page(self, url: str) -> PrViewPage | None:
        for page in self._dock.pages():
            if getattr(page, "page_kind", None) == "pr" and page.pr_url == url:
                return page
        return None

    def _make_pr_page(self, pr: PullRequest) -> PrViewPage:
        page = github_url(self._cwd)
        return PrViewPage(
            pr,
            host_factory=weakly.callback(self._pr_action_host, dead=prmenu.NO_HOST),
            pr_store=self._pr_store,
            home_repository=page.removeprefix("https://github.com/") if page else None,
        )

    # -- the git page ------------------------------------------------------

    def open_git_page(self, mode: str | None = None, focus: bool = True) -> bool:
        """Open — or front — this session's git page: the diff view beside
        the terminal, over the agent's working tree.

        One page per tab: a second ask fronts the page (revealing its strip
        if hidden) rather than opening a twin. *mode* None means a page
        already open keeps what it shows, and a new one opens on what the
        tree suggests — unstaged while anything in the tree is dirty, staged
        when only the index is (`gitloads.initial_mode`, fed by one `git
        status` on the click; the poll never pays for one). An explicit
        *mode* is loaded either way.

        False, doing nothing, when the agent's cwd is not inside a git
        repository — the caller announces it (the footer's branch label,
        the other way in, is already hidden then). *focus* False shows the
        page without moving the keyboard, for a caller nobody clicked.
        """
        cwd = self.current_agent_cwd()
        if repo_root(cwd) is None:
            return False
        page = self._git_page
        if page is None:
            if mode is None:
                mode = gitloads.initial_mode(*change_summary(cwd))
            page = GitPage(
                cwd_provider=weakly.callback(self.current_agent_cwd),
                parent_provider=weakly.callback(self._git_parent_branch),
                on_closed=weakly.callback(self._on_git_page_closed),
                loaded=mode,
            )
            self._git_page = page
            self._bind_git_page_marks(page)
            self._dock.open_page(page, focus=focus)
        else:
            self._dock.reveal_page(page, focus=focus)
            if mode is not None:
                page.load(mode)
            else:
                page.recheck_tree()  # a page on the not-a-repo card: the tree is back (the check above)
        return True

    @property
    def git_page(self) -> GitPage | None:
        """This tab's git page while one is open (in the dock, shown or
        not), else None. What a caller that opened it through
        `open_git_page` drives afterwards (the show_diff tool)."""
        return self._git_page

    def toggle_git_page(self) -> bool:
        """F6: close the git page when the keyboard is in it, else open or
        front it. False only when there is no repository to open a page for
        (see `open_git_page`)."""
        if self.git_page_focused():
            self._dock.close_page(self._git_page)
            return True
        return self.open_git_page()

    def git_page_focused(self) -> bool:
        """Whether the git page exists and holds the focus."""
        page = self._git_page
        return page is not None and page.has_page_focus()

    def _git_parent_branch(self, cwd: str | None) -> str | None:
        """The branch the current one is measured against — what the page's
        "vs" load diffs HEAD from — when git itself shows no stack under
        HEAD (the page reads that first, gitops.stack_branches; see
        GitPage._resolve_parent): the host's rung, three deep. The
        attached PR's base first (a stacked PR whose base isn't a local
        branch is still measured against it, not trunk), then the default
        parent branch from Preferences → Git when the repository has it,
        then the repository's default branch (gitinfo.parent_branch).

        The tab's own PR records (prstatus.PullRequest) carry no base ref —
        only a fetched PR page does (prdetail's `baseRefName`) — so the base
        is what the newest PR's open page has learned, and only when the
        tree can name it (`resolve_branch`: a local or remote-tracking ref);
        a base nothing here can diff against — or a Preferences name this
        repository doesn't have — falls through rather than disabling the
        load. Until the git page fetches the base itself (the spec's second
        phase), a tab with no PR page open measures against the setting or
        the default branch."""
        return parent_branch(cwd, (self._pr_base_ref(), self._git_parent_setting))

    def _pr_base_ref(self) -> str | None:
        """The base branch of this session's newest PR, as its open page has
        fetched it; None with no PR, no page for it, or a page still loading."""
        if not self._footer_prs:
            return None
        page = self._find_pr_page(self._footer_prs[-1].url)
        return page.base_ref if page is not None else None

    def _on_git_page_closed(self, page: GitPage) -> None:
        """The page's `page_closed` hook: drop the reference, guarded on
        identity so a stale page closing late can't null a newer one."""
        if page is self._git_page:
            self._git_page = None
            self._unbind_git_page_marks(clear=True)

    def _restore_git_page(self, page: dict) -> GitPage | None:
        """A saved layout's git page, rebuilt on what it was saved showing —
        a mode, a commit or a range — with its native sidebar shown or
        hidden as it was (anything the saved dict can't name reads as
        unstaged or the sidebar shown — the layout is a preference, so
        restore never refuses on it; a "parent" key from before git alone
        named the stack is ignored). One page per tab: a duplicate entry (a
        hand-edited layout file) is refused, which drops it from the
        restored strip. The page reads its diff on its first map, so a
        restored page in a hidden strip costs nothing until it is shown."""
        if self._git_page is not None:
            return None
        self._git_page = GitPage(
            cwd_provider=weakly.callback(self.current_agent_cwd),
            parent_provider=weakly.callback(self._git_parent_branch),
            on_closed=weakly.callback(self._on_git_page_closed),
            loaded=gitloads.decode_state(page),
            sidebar=gitloads.decode_sidebar(page),
        )
        self._bind_git_page_marks(self._git_page)
        return self._git_page

    # -- the diff's marks, mirrored (PR-1.11) ------------------------------------

    def _marks_key(self) -> tuple[str, bool]:
        """What this session's marks are kept under on the service: its id,
        or its handle before the id resolves."""
        if self.session_id:
            return self.session_id, True
        return self.session.handle, False

    def _bind_git_page_marks(self, page: GitPage) -> None:
        """The page's store mirrors the service's (service.diffs): seeded
        from the copy, its changes sent whole, the service's changes loaded
        into it."""
        mirror = remotediffs.mirror_for(apilink.current())
        if mirror is None:
            return
        view = page.diff_view
        key, _session = self._marks_key()
        saved = mirror.marks(key)
        if saved:
            view.load_marks(*saved)

        def send(self: TerminalTab, view, *_args) -> None:
            key, session = self._marks_key()
            mirror.send(key, session, *view.export_marks())

        page_ref = weakly.ref(page)

        def load(self: TerminalTab, marks) -> None:
            page = page_ref()
            if page is not None and self._git_page is page:
                page.diff_view.load_marks(*marks)

        weakly.connect_fn(view, "notes-changed", self, send)
        loaded = weakly.fn(self, load)
        mirror.listen(key, loaded)
        self._marks_binding = (mirror, key, loaded)

    def _unbind_git_page_marks(self, clear: bool = False) -> None:
        """The page went: its marks go with it, as they always went with the
        page (the service drops what it kept for the session)."""
        binding = getattr(self, "_marks_binding", None)
        if binding is None:
            return
        self._marks_binding = None
        mirror, key, loaded = binding
        mirror.unlisten(key, loaded)
        if clear:
            current, session = self._marks_key()
            mirror.send(current, session, [], [])

    def _make_panel_page(self, page: dict):
        """The dock's non-shell factory for layout restore (see
        paneldock.set_page_factory). A pr page's URL is persisted state and
        therefore untrusted, so it re-passes the same gate every PR URL
        passes before reaching gh; a composer entry conjures a fresh empty
        docked composer (placement persists, drafts never), an attachments
        entry a panel over this session's own saved list, and a git entry
        the page in the mode it was saved in."""
        if page.get("kind") == "composer":
            return self._restore_composer_page()
        if page.get("kind") == "attachments":
            return self._restore_attachments_page()
        if page.get("kind") == "git":
            return self._restore_git_page(page)
        if page.get("kind") != "pr":
            return None
        pr = parse_pr_url(page.get("url"))
        if pr is None:
            return None
        return self._make_pr_page(known(pr))

    def _restore_composer_page(self) -> ComposerPage | None:
        """A saved layout's docked composer, rebuilt around the draft that
        waits for it, if that is known yet (_seed_docked_composer). One
        composer per tab: a duplicate entry (a hand-edited layout file) is refused,
        which drops it from the restored strip."""
        if self._composer_page is not None or self.composer_open():
            return None
        composer = self._ensure_composer()
        self._composer_revealer.set_child(None)
        composer.set_docked(True)
        self._composer_page = ComposerPage(
            composer, on_closed=weakly.callback(self._on_composer_page_closed)
        )
        self._sync_composer_overlay_btn()
        self._seed_docked_composer()
        return self._composer_page

    def _restore_attachments_page(self) -> attachpanel.AttachmentsPage | None:
        """A saved layout's docked attachments panel, rebuilt around whatever
        this session has seen. The list is not part of the layout — it is
        saved against the session (state.json) and reaches the panel the same
        way it does in any other tab, so a restored page is filled here with
        what is known now and topped up by `_remember_attachments` once the
        tab knows which session it is. One panel per tab: a duplicate entry
        (a hand-edited layout file) is refused, which drops it from the
        restored strip."""
        if self._attachments_page is not None or self.attachments_open():
            return None
        self._attachments_armed = False  # this session's answer, already given
        view = self._ensure_attachments_panel()
        view.set_records(self.attachments())
        self._attachments_revealer.set_child(None)
        view.set_docked(True)
        self._attachments_page = attachpanel.AttachmentsPage(
            view, on_closed=weakly.callback(self._on_attachments_page_closed)
        )
        self._sync_attachments_handle()
        return self._attachments_page

    @property
    def panel_visible(self) -> bool:
        """Whether Ctrl+J's terminal is on screen — the state it toggles.
        The shortcut speaks for one shell page (the dock's
        `panel_terminal`), not for a strip: every other panel tab is
        visible whenever its own strip is."""
        return self._dock.panel_terminal_showing

    def toggle_panel(self, default_mode: str | None = None) -> None:
        if self.panel_visible:
            self.hide_panel()
        else:
            self.show_panel(default_mode)

    def show_panel(self, default_mode: str | None = None, focus: bool = True) -> None:
        """Put Ctrl+J's terminal on screen, starting (or re-pointing) its
        shell at the agent's current working directory. `default_mode`
        ("bottom" | "right") opens a new one at the app-wide last-used home
        edge; None keeps the tab's own. `focus=False` leaves keyboard focus
        where it is (session restore). Nothing on a service with no `shells`
        (D5: the button is hidden, the chord does nothing)."""
        if not apilink.has(protocol.CAP_SHELLS):
            return
        # Freshly opened — no terminal bound to the shortcut at all — takes
        # the app-wide edge. One that exists keeps the edge it is on: an
        # existing terminal being brought back (or merely fronted in a row
        # showing something else) is no reason to move the panel.
        if self._dock.panel_terminal is None and default_mode in ("bottom", "right"):
            self._dock.set_home_position(default_mode)
        self._show_found_shells()  # those first: the terminal asked for may be one of them
        restore = None
        if not self._dock.ever_spawned:
            texts = self._load_panel_history()
            # First open with no saved layout: one shell per saved history
            # file, oldest ordinal first (the shells take fresh ordinals —
            # the files re-key to them on the next save).
            restore = [texts[ordinal] for ordinal in sorted(texts)] or None
        self._dock.show_panel_terminal(restore, focus=focus)
        if focus:
            GLib.idle_add(weakly.callback(self._dock.focus_panel_terminal))
        self._note_new_chat_change()

    def hide_panel(self) -> None:
        self._dock.hide_panel_terminal()

    def panel_has_running_command(self) -> bool:
        """True when a command is running in any terminal page of any strip —
        even a hidden strip's job is protected by the close confirmation."""
        return self._dock.has_running_command()

    def keeps_panel_commands(self) -> bool:
        """Whether what runs in the panel runs on when this tab goes and its
        session does not: the shells do where the service keeps them
        (`keeps_shells`), a command in a Local terminal never does."""
        return self.keeps_shells() and not any(
            page.page_kind == "local" and page.page_busy() for page in self._dock.terminal_pages()
        )

    def select_busy_panel_tab(self) -> None:
        """Front the shell page whose command is live, so the close
        confirmation's "will be terminated" points at something visible."""
        self._dock.select_busy_shell()

    def _mark_stale_sandboxed_shells(self) -> None:
        """Say so in every sandboxed shell still running in the box the
        session had before this restart. Their boxes outlive the plan they
        were built from (--die-with-parent ties one to its own pty, not to
        the session), so a grant the user has just revoked stays bound in
        them; the agent is no longer handed them (mcptools.tool_shells),
        and the user, whose scrollback they are, is told why."""
        for shell in self.panel_shells():
            if not getattr(shell, "sandboxed", False):
                continue
            plan = getattr(shell, "sandbox_plan", None)
            if plan is not None and plan != self.sandbox_plan_path:
                shell.note(
                    _("the session's sandbox was restarted — this shell still runs in the "
                      "box it was opened in, and the agent can no longer reach it")
                )

    def panel_shells(self) -> list:
        """Every shell page in this tab's dock, in spatial-then-tab order —
        maximized and stowed pages included (see PanelDock.shell_pages).
        What the read_terminal tool reads."""
        return self._dock.shell_pages()

    def open_panel_shell(self, sandboxed: bool = False):
        """A fresh shell page for the run_in_terminal tool: the Ctrl+J
        panel when the dock has no shells at all — saved history restored,
        exactly as the footer button would open it — else a new tab beside
        the last shell page. Neither takes the keyboard: the agent typing
        is not the user typing. None when no shell could be opened.

        *sandboxed* — what a sandboxed session gets — opens the shell that
        runs inside its box instead (open_sandboxed_shell, quietly), and
        never the user's own Ctrl+J shell. None on a service with no
        `shells` (D5)."""
        if not apilink.has(protocol.CAP_SHELLS):
            return None
        self._show_found_shells()  # numbered before the one that opens here
        if sandboxed:
            return self.open_sandboxed_shell(focus=False)
        if not self._dock.shell_pages():
            self.show_panel(focus=False)
            return self._dock.panel_terminal
        shell = self._dock.open_shell_page()
        self._note_new_chat_change()
        return shell

    def open_sandboxed_shell(self, focus: bool = True):
        """A fresh *sandboxed* shell page — `bwrap <this session's plan>
        -- $SHELL` — beside the last shell page, or in a strip of its own
        when the dock has none: the panel menu's and the footer chip's
        "Sandboxed shell", and what run_in_terminal from inside the box
        opens (with *focus* False: the agent typing is not the user
        typing). None when this tab runs no box, or the service has no
        `shells` (D5)."""
        if self.sandbox_plan_path is None or not apilink.has(protocol.CAP_SHELLS):
            return None
        shell = self._dock.open_shell_page(sandboxed=True)
        if shell is None:
            shell = self._make_panel_shell(sandboxed=True)
            side = "below" if self._dock.home_position == "bottom" else "right"
            self._dock.open_page(shell, side=side, focus=focus)
            shell.open_shell(self.current_agent_cwd())
        else:
            self._dock.reveal_page(shell, focus=focus)
        self._note_new_chat_change()
        return shell

    def open_network_shell(self) -> None:
        """A fresh Network terminal, a shell in this session's client network,
        beside the last shell page or in a strip of its own, with the keyboard:
        the Client access chip's button. Nothing where none can be started."""
        if not self._shell_offer():
            return
        self._show_found_shells()  # numbered before the one that opens here
        shell = self._dock.open_shell_page(reach=True)
        if shell is None:
            shell = self._make_panel_shell(reach=True)
            side = "below" if self._dock.home_position == "bottom" else "right"
            self._dock.open_page(shell, side=side)
            shell.open_shell(self.current_agent_cwd())
        else:
            self._dock.reveal_page(shell)

    @staticmethod
    def _local_offer() -> bool:
        """Whether a terminal of this device is another thing than a panel
        shell: on the service's own machine every shell is one. It asks for
        nothing else, neither a box of the Client access chip nor a family:
        it is no part of the session (`localterminal`)."""
        return not apilink.is_local()

    def _make_local_terminal(self) -> LocalTerminal:
        taken = [page.number for page in self._dock.terminal_pages() if page.page_kind == "local"]
        return LocalTerminal(max(taken, default=0) + 1)

    def open_local_terminal(self) -> None:
        """A terminal of this device beside the session, with the keyboard:
        the Client access chip's button."""
        if self._local_offer():
            side = "below" if self._dock.home_position == "bottom" else "right"
            self._dock.open_page(self._make_local_terminal(), side=side)

    def _end_local_terminals(self) -> None:
        """The tab goes, whatever its session does: nothing else could show
        them again."""
        for page in self._dock.terminal_pages():
            if page.page_kind == "local":
                page.end()

    def _reopen_network_shell(self, old: PanelTerminal) -> None:
        """*Open New* over a Network terminal whose network has ended: another
        beside it, where that one is now. The old one goes with its history, as
        any shell closed, unless a command runs in it."""
        if not self._shell_offer():
            return
        new = self._dock.open_network_shell_beside(old, old.cwd_now())
        if new is not None and not old.has_running_command():
            self._dock.close_page(old)

    def reveal_panel_shell(self, shell) -> None:
        """Put *shell* on the user's screen without moving keyboard focus
        (PanelDock.reveal_page, on its quiet setting)."""
        self._dock.reveal_page(shell, focus=False)

    def move_focused_panel_page(self) -> None:
        """Cycle the focused panel page to the next strip (win.move-panel-page)."""
        self._dock.move_focused_page_next()

    def rotate_recent_panel_page(self) -> None:
        """Send the focused (or last-touched) panel tab to the dock's other
        axis (win.rotate-panel-page)."""
        self._dock.rotate_recent_page()

    def close_recent_panel_page(self) -> bool:
        """Close the focused (or last-touched) visible panel tab, as its own X
        would. False when this tab's dock has no page on show — Ctrl+W's cue to
        close the session tab instead (win.close-tab)."""
        return self._dock.close_recent_page()

    def _load_panel_history(self) -> dict[int, str]:
        """Saved shell scrollbacks by history ordinal for this session —
        forks don't restore (their panel would clash with the original
        tab's) and never save."""
        history_id = self._history_id()
        if self.fork or not history_id:
            return {}
        return panelhistory.load_all(history_id)

    def _shell_history_key(self) -> str | None:
        """What a shell's history is filed under on the service: the
        tab's key, none for a fork (forks never save)."""
        return None if self.fork else self._history_id()

    def _rekey_panel_shells(self) -> None:
        """The tab's history key moved: tell the service, for every shell
        it holds (the key and the moment are the service's to act on when
        a shell exits, §3.15)."""
        key = self._shell_history_key()
        handle = self.session.handle or None
        for shell in self._dock.shell_pages():
            rekey = getattr(shell, "set_history_key", None)
            if rekey is not None:
                rekey(key, handle)

    def _history_id(self) -> str | None:
        """What this tab's panel scrollback is filed under: the session id,
        or — on the new-chat screen, where there is no session yet — the
        draft id the window assigned (None until it did: a screen that is
        not yet a draft has nothing on disk to restore or write)."""
        if self._new_chat is not None:
            return self._history_key
        return self.session_id

    def save_panel_history(self) -> None:
        """Persist each panel tab's scrollback so re-opening this session
        restores them. A panel never opened in this tab leaves prior history
        untouched; tabs closed along the way drop out of the saved set.

        The service writes it, from each shell's
        screen model (spec §3.15, the `panel.history` request): the
        tab names the key and the shells, the moment being the same three
        (a draft save, the tab's close before its shells end, the quit)."""
        history_id = self._history_id()
        if self.fork or not history_id or not self._dock.ever_spawned:
            return
        if self._layout_record is not None:
            return  # the mapping is the keep-set, and this dock's is a view's
        # The app's link and not this tab's own client: the tab's close has
        # let that one go by the time it saves.
        link = apilink.current()
        if link is None:
            return
        shells = []
        for shell in self._dock.shell_pages():
            source = shell.history_source()
            entry: dict = {"ordinal": int(shell.hist)}
            if isinstance(source, str):
                entry["text"] = source[-protocol.TEXT_MAX :]  # the tail: what a reopen shows last
            else:
                entry["pty"] = int(source)
            shells.append(entry)
        # The mapping is the keep-set, so it goes in one request when it
        # fits the frame; larger, the texts follow one per request
        # (panelhistory.history_requests).
        try:
            for message in panelhistory.history_requests(history_id, shells):
                link.call(message)
        except (RequestRefused, ValueError) as exc:
            _log.warning("panel history of %s not written: %s", history_id, exc)

    def release_editor(self) -> None:
        """The tab is closing for good: the editor's file watches on the
        service go with it (`EditorPane.shutdown`, PR-2.3); after the
        window captured the editor's state."""
        self._editor.shutdown()

    def release_panel_ptys(self) -> None:
        """The tab is closing for good: end every panel shell's pty on the
        service, one it found running and has not shown yet included. After
        `save_panel_history`, which reads their models."""
        self._drop_front()
        self._end_local_terminals()
        link = apilink.current()
        for entry in self._take_found_shells():
            if link is not None and apilink.has(protocol.CAP_SHELLS):
                try:
                    # Under no key first, as `PanelTerminal.release_pty`: the
                    # save has pruned the files of every shell no page shows,
                    # and this one's exit would write its own again.
                    link.call({"t": "panel.key", "pty": entry["pty"], "history": None})
                    link.call({"t": "close", "pty": entry["pty"], "mode": "kill"})
                except (RequestRefused, ValueError):
                    pass
        for shell in self._dock.shell_pages():
            release = getattr(shell, "release_pty", None)
            if release is not None:
                release()

    # -- panel shells that outlive the tab (panel-shells-survive-detach.md) --

    def keeps_shells(self) -> bool:
        """Whether this tab's panel shells run on when it goes away: the
        service keeps them, there is a session to find them by (an id that is
        its own and not a fork's origin's, else a live agent pty), and its CLI
        has not exited. The shells of a session that is over end with its tab
        (L1): the service ends none for an agent that left by itself. Asked of
        the session's facts and never of the view, which `detach_pty` clears
        before the shells are seen to."""
        session = self.session
        if not _keeps_shells() or self.is_new_chat or session.cli_exited():
            return False
        return bool(self._shell_history_key()) or session.pty is not None

    def detach_panel_ptys(self) -> None:
        """The tab goes and its session runs on: so do its panel shells, for
        the next tab on the session (`find_live_shells`). Where nothing would
        keep them, or nobody could find them, they end (`release_panel_ptys`)."""
        if not self.keeps_shells():
            self.release_panel_ptys()
            return
        self._drop_front()
        self._end_local_terminals()
        self._take_found_shells()
        for shell in self._dock.shell_pages():
            detach = getattr(shell, "detach_pty", None)
            if detach is not None:
                detach()

    def find_live_shells(self) -> None:
        """This tab opened a session, running or resumed, or its link came
        back: ask the service which panel shells the session has. One a page
        shows already keeps it. Those a page of the saved layout
        names are attached as `restore_panel_layout` rebuilds it; the rest
        (another device opened them, `run_in_terminal` did with no tab here, a
        window died before it saved) get a page each a beat later. The one the
        agent last typed into while no client showed the session (`front`) is
        brought forward then, whichever way it got its page. A list that could
        not be read changes nothing. A fork and a new chat have none to find."""
        waiting = self._take_found_shells()
        self._shells_listed = False
        if self.fork or self.is_new_chat or not apilink.has(protocol.CAP_SHELLS_KEPT):
            return
        if not apilink.has(protocol.CAP_SHELLS):
            return
        ask: dict = {"t": "panel.list"}
        if self.session_id:
            ask["session"] = self.session_id
        elif self.session.pty is not None:
            ask["pty"] = self.session.pty
        else:
            return
        try:
            entries = self._client.request(ask).get("shells") or []
        except (RequestRefused, ValueError) as exc:
            _log.info("the panel shells of %s could not be listed: %s", self.session_id, exc)
            self._await_found_shells(waiting)  # what an earlier list named still gets its pages
            return
        self._shells_listed = True
        front = next((entry["pty"] for entry in entries if entry.get("front") is True), None)
        if front is not None:
            self._front_pty = front
            if not self._front_source:
                self._front_source = GLib.timeout_add(
                    _PR_PAGE_SETTLE_MS, weakly.callback(self._front_found_shell)
                )
        shown = {shell.pty_id: shell for shell in self._dock.shell_pages()}
        found = []
        for entry in entries:
            page = shown.get(entry["pty"])
            if page is not None:
                page._file_under(entry["ordinal"])  # filed under another key since
                continue
            found.append(entry)
            self._dock.note_ordinal(entry["ordinal"])
        self._await_found_shells(found)

    def _await_found_shells(self, entries: list[dict]) -> None:
        """Have *entries* wait for their pages until the beat is over."""
        self._live_shells = entries
        if entries:
            self._found_source = GLib.timeout_add(
                _PR_PAGE_SETTLE_MS, weakly.callback(self._found_shells_settled)
            )

    def _take_found_shells(self) -> list[dict]:
        """The shells found running that no page shows yet, the wait to show
        them called off."""
        if self._found_source:
            GLib.source_remove(self._found_source)
            self._found_source = 0
        found, self._live_shells = self._live_shells, []
        return found

    def _found_shells_settled(self) -> bool:
        self._found_source = 0
        self._show_found_shells()
        return GLib.SOURCE_REMOVE

    def _show_found_shells(self) -> None:
        """A page for each shell found running that the layout did not know,
        without the keyboard: a beat after the tab opened, as any dock surgery
        nobody asked for (`_open_attached_pr_page`), or at once when the
        person asks for the panel meanwhile."""
        for entry in self._take_found_shells():
            self._dock.open_running_shell(entry)

    def _front_found_shell(self) -> bool:
        """The shell the agent last ran something in while no client showed the
        session: on screen, as `run_in_terminal` leaves it with a tab there,
        and the keyboard where it is. Once for each `front` the service said:
        the attach of its page has taken the mark off."""
        self._front_source = 0
        pty, self._front_pty = self._front_pty, None
        if pty is None or self.get_root() is None:
            return GLib.SOURCE_REMOVE
        self._show_found_shells()  # its page may be one of those
        shell = next((s for s in self._dock.shell_pages() if s.pty_id == pty), None)
        if shell is not None:  # none: it ended meanwhile
            self.reveal_panel_shell(shell)
        return GLib.SOURCE_REMOVE

    def settle_front(self) -> None:
        """The tab closes, and its layout is about to be saved: a shell still
        waiting to be brought forward is so now, for the layout to carry it to
        the next tab. The attach of its page has spent the service's mark. One
        with no page yet was not attached and is marked still: no page is
        opened for it here."""
        pty = self._front_pty
        self._drop_front()
        if pty is None:
            return
        shell = next((s for s in self._dock.shell_pages() if s.pty_id == pty), None)
        if shell is not None:
            self.reveal_panel_shell(shell)

    def _drop_front(self) -> None:
        """The tab goes: nothing is brought forward in it any more."""
        if self._front_source:
            GLib.source_remove(self._front_source)
            self._front_source = 0
        self._front_pty = None

    def clear_panel_history(self) -> None:
        """Wipe every panel tab's scrollback and the persisted history files.
        The onscreen buffers must go too — the save on tab/window close would
        otherwise re-dump them and resurrect the files. Also clears stale
        history from a previous run when the panel was never opened here."""
        self._dock.clear_shells()
        if not self.fork and self.session_id:
            panelhistory.delete(self.session_id)

    def capture_panel_layout(self) -> dict | None:
        """Snapshot the whole dock — home mode/sizes plus the split tree of
        strips and their pages — for per-session persistence. None when the
        panel was never used in this tab, so a session's saved layout
        survives tabs that never touched it. Forks never persist
        (mirroring panel history). A dock built from a layout pruned for a
        missing family is a view: its record stands (`_layout_record`), until
        it can come back whole (`_sync_saved_records`). A dock that was
        restored and is empty now had its pages closed: that is saved, or
        they would be back at the next open."""
        if self.fork:
            return None
        if self._layout_record is not None:
            return self._layout_record
        layout = self._dock.capture_layout()
        if layout is None and self._layout_restored:
            return {"mode": self._dock.home_position}
        return layout

    def restore_panel_layout(self, layout: dict) -> None:
        """Re-apply a session's saved dock layout. The stored entry is
        untrusted: it is validated (a malformed tree falls back to the
        fresh default) and pruned to the page kinds this build can restore.
        Mode and sizes land in this tab's own memory — restoring a session
        must not disturb the app-wide defaults for new panels — and a saved
        tree rebuilds its strips (spawning shells, hidden ones included,
        with their saved scrollback) without stealing focus from the agent
        terminal."""
        layout = panellayout.validate(layout)
        if not layout:
            return
        self._layout_restored = True
        # A Network terminal whose shell is gone comes back where this window
        # could open one, now or later. One on the service's own machine never
        # can, so there the page is dropped for good, once the service has said
        # which shells there are.
        drops = reachstatus.drops_gone_page(apilink.is_local(), self._shells_listed)
        keep = self._not_a_gone_network_page if drops else None
        known = panellayout.prune(layout, _PAGE_KINDS, keep)
        layout = self._restorable(known)
        # What a family's absence pruned is still the session's: it comes back
        # with the family, and a view of it is never written over it.
        self._layout_record = known if layout != known else None
        self._layout_seed = None
        mode = layout.get("mode")
        if mode in ("bottom", "right"):
            self._dock.set_home_position(mode)
        sizes = layout.get("sizes")
        if sizes:
            self._dock.seed_home_sizes(sizes)
        tree = layout.get("tree")
        if tree:
            # A shell the tree names that runs already is attached; what no
            # page takes is left for `_show_found_shells`.
            self._dock.restore_layout(tree, self._load_panel_history(), self._live_shells)
            if self._found_source and not self._live_shells:
                self._take_found_shells()
        if self._layout_record is not None:
            self._layout_seed = self._dock.capture_layout()

    def _layout_can_return(self) -> bool:
        """Whether the saved layout this tab shows a view of can come back
        whole: the hello lists every family it names, and the view is as it
        opened with no page in it. A dock the person changed keeps the record;
        so does a view that holds a page, which `restore_layout` would have
        to tear down first."""
        record = self._layout_record
        return (
            record is not None
            and self._restorable(record) == record
            and self._dock.is_fresh
            and self._dock.capture_layout() == self._layout_seed
        )

    def _editor_can_return(self) -> bool:
        """The same for the editor: `files` is back, and nothing is open in
        the pane but what its record names."""
        record = self._editor_record
        if record is None or not apilink.has(protocol.CAP_FILES):
            return False
        files = record.get("files")
        return set(self._editor.open_paths()) <= set(files if isinstance(files, list) else ())

    def _sync_saved_records(self) -> None:
        """A hello listed a family a record was waiting for: what it could not
        show comes back with no reopen (the D18 banner's restart leaves this
        tab attached). A beat later, as any unbidden dock surgery is."""
        if self._records_source is None and (self._layout_can_return() or self._editor_can_return()):
            self._records_source = GLib.timeout_add(
                _PR_PAGE_SETTLE_MS, weakly.callback(self._restore_saved_records)
            )

    def _restore_saved_records(self) -> bool:
        """Asked again, a beat on, and with the keyboard kept where it is:
        a rebuilt dock reparents the terminal."""
        self._records_source = None
        if self.get_root() is None:
            return GLib.SOURCE_REMOVE  # the tab went meanwhile
        with self._dock.focus_held():
            if self._layout_can_return():
                self.find_live_shells()  # nobody could ask while the family was missing
                self.restore_panel_layout(self._layout_record)
            if self._editor_can_return():
                self.restore_editor_state(self._editor_record)
        return GLib.SOURCE_REMOVE

    def _restorable(self, layout: dict) -> dict:
        """*layout* less the pages the service's families can't bring back now.
        A Network terminal that runs is shown on any of them; one whose shell
        is gone waits for a service that can start another (`reach-shell`)."""
        keep = None if apilink.has(protocol.CAP_REACH_SHELL) else self._not_a_gone_network_page
        return panellayout.prune(layout, self._restorable_kinds(), keep)

    def _not_a_gone_network_page(self, page: dict) -> bool:
        """False for a saved Network terminal none of the session's running
        shells (`find_live_shells`) answers to."""
        if page.get("kind") != "shell" or page.get("reach") is not True:
            return True
        return any(entry["ordinal"] == page["hist"] for entry in self._live_shells)

    @staticmethod
    def _restorable_kinds() -> set[str]:
        """The page kinds a saved layout may bring back now: this build's
        (`_PAGE_KINDS`), less those whose family this service does not list
        (D5: a saved tree's shell page would otherwise spawn, and be refused,
        on every open)."""
        kinds = {"composer"}
        for kind, cap in (
            ("shell", protocol.CAP_SHELLS),
            ("pr", protocol.CAP_PRS),
            ("attachments", protocol.CAP_TOOLS),
            ("git", protocol.CAP_GIT),
        ):
            if apilink.has(cap):
                kinds.add(kind)
        return kinds

    def swap_panel(self) -> str:
        """Move the shells to the other home edge (bottom↔right) and return
        the new position — the whole panel at once, where Ctrl+; moves a
        single tab (win.swap-panel). The strip relocates by reparenting —
        every shell keeps running — and shell pages parked in satellite
        strips gather back into the home strip on the way."""
        return self._dock.swap_home()

    def set_panel_size_lookup(self, lookup) -> None:
        """`lookup(scope, mode) -> px` supplies the app-wide last-set strip
        size for one scope ("home" | "page") on one axis, seeding splits
        this tab hasn't sized itself yet."""
        self._dock.set_size_lookup(lookup)

    # -- editor panel --------------------------------------------------------

    @property
    def editor_visible(self) -> bool:
        """Whether the editor panel is showing *inside this tab* — false while
        the pane is popped out into its own window (see editor_detached)."""
        return not self._editor_detached and self._editor.get_visible()

    @property
    def editor_detached(self) -> bool:
        return self._editor_detached

    def toggle_editor(self) -> None:
        """The footer icon's open/close half. The (a) branch — dock a
        popped-out editor back — is the window's (`_toggle_editor`), which
        checks for a live EditorWindow before falling through to this."""
        if self._editor_detached:
            return
        if self.editor_visible:
            self.hide_editor()
        else:
            self.show_editor()

    def show_editor(self) -> None:
        if self._editor_detached or self.editor_visible:
            return
        self._editor.set_visible(True)
        self._outer_sizer.apply()
        self._editor_toggle_btn.set_tooltip_text(_("Hide editor panel"))

    def hide_editor(self) -> None:
        if not self.editor_visible:
            return
        self._outer_sizer.remember()
        self._editor.set_visible(False)
        self._editor_toggle_btn.set_tooltip_text(_("Show editor panel"))

    def detach_editor(self):
        """Hand the live pane over for reparenting into an EditorWindow (the
        window builds that; see _pop_out_editor there). Returns the pane, or
        None when there's nothing to detach. The in-tab slot stays empty —
        and the footer icon means "bring it back" — until reattach_editor."""
        if self._editor_detached:
            return None
        self._outer_sizer.remember()  # dock-back reopens at this width
        self._editor_detached = True
        self._outer.set_end_child(None)
        self._editor.set_visible(True)  # it may have been hidden along with the panel
        self._editor.set_detached(True)
        self._editor_toggle_btn.set_tooltip_text(_("Bring editor back into this tab"))
        return self._editor

    def reattach_editor(self, show: bool = True) -> None:
        """Dock the pane back where it was: same outer-paned slot, same
        remembered width, open even if it was closed when detached (a pane
        the user asked back shouldn't dock back to nothing).

        `show=False` docks it back closed: the editor window was closed, not
        docked back, and dismissing a window must never make a panel appear
        in the one behind it. The pane still comes home — its buffers belong
        to the tab — the footer icon just reopens it in place."""
        if not self._editor_detached:
            return
        self._editor_detached = False
        self._editor.set_detached(False)
        self._outer.set_end_child(self._editor)
        self._editor.set_visible(False)  # show_editor's no-op guard needs "closed"
        if show:
            self.show_editor()
        else:
            self._editor_toggle_btn.set_tooltip_text(_("Show editor panel"))

    def editor_dirty_count(self) -> int:
        return self._editor.dirty_count()

    def editor_dirty_names(self) -> list[str]:
        return self._editor.dirty_names()

    def editor_save_all(self, on_done) -> None:
        """Save every dirty editor buffer; `on_done(all_succeeded)` when the
        async saves resolve (immediately, when nothing is dirty)."""
        self._editor.save_all(on_done)

    def editor_save(self) -> None:
        self._editor.save_current()

    def focus_editor(self) -> None:
        self._editor.focus_default()

    @property
    def editor_root(self) -> str:
        """The project directory this tab's editor is rooted at (also quick
        open's search root)."""
        return str(self._editor.root)

    def ask_can_open_in_editor(self, path: str | Path, then: Callable[[bool], None]) -> None:
        """Whether `open_in_editor(path)` would land: *path* resolves inside
        the editor's project root (the pane's own guard would refuse anything
        outside; this lets the window pick a better tab). The answer is the
        service's (`fs.stat`'s `inside` of the root, PR-2.4), asked off the
        main loop; `then(inside)` lands at `GLib.PRIORITY_DEFAULT`, False
        when the service could not say."""
        root = str(self._editor.root)
        remotefiles.off_main(
            lambda: remotefiles.stat_path(str(path), root).inside,
            # Kept until it lands, and not by the thread: a tool's reply waits
            # for it, whatever became of the tab.
            weakly.landing(lambda kind, value: then(kind == "ok" and bool(value))),
            name="editor-inside",
        )

    def ask_image_open(
        self,
        path: str | Path,
        then: Callable[[bool], None],
        dropped: Callable[[], None] | None = None,
    ) -> None:
        """`ask_can_open_in_editor` for a picture about to be shown in the
        lightbox, which shows one at a time: the newest ask wins, and an
        older ask's landing is dropped (`editorfiles.LatestAsk`), so two
        opens close together (the gallery's arrow twice, an agent's
        `show_image` beside a user's gesture) never leave the older picture
        on top with its own `navigate`. A Ctrl+click on an image does not
        come through here (its answer rides the click's own stat): clicks
        are ordered among themselves by `editorfiles.ClickOrder`, and one
        that presents takes a number here (`_present_image`). *dropped* hears a
        landing that was superseded (a tool reply must still land)."""
        asks = self._image_asks
        token = asks.take()

        def landed(inside: bool) -> None:
            if asks.current(token):
                then(inside)
            elif dropped is not None:
                dropped()

        self.ask_can_open_in_editor(path, landed)

    def open_in_editor(self, path: str | Path, cursor: list | None = None, read_only: bool = False) -> None:
        """Open *path* in this tab's editor, revealing the panel if it is
        closed, optionally placing the cursor (*cursor* is open_file's
        restore_cursor: [0-based line, char offset]); *read_only* is the
        view of a file outside the project (`EditorPane.open_file`). While
        the pane is popped out its window already shows it — presenting
        that window is the caller's job (it owns the windows)."""
        if not self._editor_detached and not self.editor_visible:
            self.show_editor()
        self._editor.open_file(path, restore_cursor=cursor, read_only=read_only)
        self._editor.focus_default()

    def set_editor_width_lookup(self, lookup) -> None:
        """`lookup() -> px` supplies the app-wide last-set editor width, used
        for tabs that haven't sized their own editor yet."""
        self._outer_sizer.set_lookup(lambda _key: lookup())

    def capture_editor_state(self) -> dict | None:
        """Snapshot the editor's open/width/files for per-session persistence,
        mirroring capture_panel_layout. None when the editor was never used in
        this tab, so a session's saved state survives tabs that never touched
        it; one that was restored, and has since been closed with its files,
        says so. Forks never persist. Files a service with no `files` could not
        open are still the session's: the record stands (`_editor_record`)."""
        if self.fork:
            return None
        if self._editor_record is not None:
            return self._editor_record
        unused = not self.editor_visible and not self._editor_detached and not self._editor.open_paths()
        if unused and not self._editor_restored:
            return None
        self._outer_sizer.remember()
        self._outer_sizer.flush()  # emits `size-changed` for a drag just made, saved with this
        # A popped-out editor counts as open: the window itself isn't
        # persisted, so the session restores with the panel showing in-tab.
        state: dict = {
            "open": self.editor_visible or self._editor_detached,
            "files": self._editor.open_paths(),
        }
        cursors = self._editor.cursor_positions()
        if cursors:
            state["cursors"] = cursors
        active = self._editor.active_path()
        if active:
            state["active"] = active
        read_only = self._editor.read_only_paths()
        if read_only:
            state["read_only"] = read_only
        width = self._outer_sizer.remembered("editor")
        if width:
            state["width"] = width
        return state

    def restore_editor_state(self, state: dict) -> None:
        """Re-apply a session's saved editor snapshot, mirroring
        restore_panel_layout. Width lands in this tab's own memory — restoring
        a session must not disturb the app-wide default for new tabs."""
        self._editor_restored = True
        self._editor_record = None if apilink.has(protocol.CAP_FILES) else state
        self._outer_sizer.set_remembered("editor", state.get("width"))
        files = state.get("files")
        if isinstance(files, list) and files:
            cursors = state.get("cursors")
            read_only = state.get("read_only")
            self._editor.restore(
                files,
                state.get("active"),
                cursors if isinstance(cursors, dict) else {},
                {p for p in read_only if isinstance(p, str)} if isinstance(read_only, list) else set(),
            )
        if state.get("open"):
            self.show_editor()

    def current_agent_cwd(self) -> str | None:
        """Best-effort cwd of what's running in the agent terminal
        (`Session.current_agent_cwd`)."""
        return self.session.current_agent_cwd()

    def current_permission_mode(self) -> str:
        """Best-effort permission mode of the agent in this tab right now
        (`Session.current_permission_mode`)."""
        return self.session.current_permission_mode()

    def current_model(self) -> str:
        """Best-effort model of the agent in this tab right now
        (`Session.current_model`)."""
        return self.session.current_model()

    def current_effort(self) -> str:
        """Best-effort effort level of the agent in this tab right now
        (`Session.current_effort`)."""
        return self.session.current_effort()

    def _agent_is_running(self) -> bool:
        """Whether the provider's CLI is alive in this terminal right now
        (`Session.agent_is_running`, as the service last read it)."""
        return self.session.agent_is_running()

    # -- helpers -----------------------------------------------------------

    def has_running_command(self) -> bool:
        """True when something other than the shell (e.g. claude) owns the
        terminal's foreground (`Session.has_running_command`)."""
        return self.session.has_running_command()

    def cli_exited(self) -> bool:
        """Whether the CLI has come and gone (the shell alone is left, or
        the pty exited); False while a fresh spawn's or an attach's CLI is
        still coming up (`ClientSession.cli_exited`): what the quit's rules
        read instead of `has_running_command` (`quitrules`)."""
        return self.session.cli_exited()

    def apply_settings(self, settings: dict) -> None:
        font = settings.get("font") or ""
        self.terminal.set_font(Pango.FontDescription.from_string(font) if font else None)
        try:
            self.terminal.set_scrollback_lines(int(settings.get("scrollback") or 10_000))
        except (TypeError, ValueError):
            pass
        themes.apply_terminal_theme(self.terminal, settings.get("terminal_theme"))
        self._terminal_fg = themes.terminal_foreground(settings.get("terminal_theme"))
        self._theme_name = settings.get("terminal_theme")
        self._view.set_term(self._term_for_service())
        # The floating composer button can be turned off in preferences; the
        # provider gate (no readable input box = no button) still applies.
        # The setting keeps the attach button's old key: same slot, same
        # pixels, and a rename would only orphan saved preferences.
        self._composer_overlay_setting = bool(settings.get("attach_overlay_button", True))
        self._sync_composer_overlay_btn()
        self._composer_enter_sends = bool(settings.get("composer_enter_sends", True))
        self._composer_on_typing = bool(settings.get("composer_on_typing"))
        self._composer_spell_click = bool(settings.get("composer_spell_click", True))
        self._composer_font = font
        for composer in (
            self._composer,
            self._new_chat.composer if self._new_chat is not None else None,
        ):
            if composer is not None:
                composer.set_enter_sends(self._composer_enter_sends)
                composer.set_spell_click(self._composer_spell_click)
                composer.set_font(self._composer_font)
        self._easy_copy_paste = bool(settings.get("easy_copy_paste"))
        self._keys = keymap.KeyMatcher.from_settings(settings)
        self._auto_open_prs = bool(settings.get("open_pr_panel_on_attach"))
        self._attachments_autodock = bool(settings.get("dock_attachments_when_room", True))
        # Read on the click rather than baked into the menus and the PR page's
        # button (see _pr_action_host), so a switch flipped in Preferences
        # takes effect on chips and pages that were built before it.
        self._confirm_merges = bool(settings.get("confirm_merges", True))
        # Likewise read at each resolution: the page re-resolves its parent
        # on every 2 s footer tick (poll_tick, and reloads a branch diff
        # whose base moved), so
        # a changed name reaches an open page without a push.
        self._git_parent_setting = str(settings.get("git_parent_branch") or "").strip()
        self._apply_terminal_max_width(settings)
        self._set_footer_apps(settings.get("footer_apps") or [])
        self._dock.apply_settings(settings)
        self._editor.apply_settings(settings)

    def _apply_terminal_max_width(self, settings: dict) -> None:
        try:
            max_width = int(settings.get("terminal_max_width") or 0)
        except (TypeError, ValueError):
            max_width = 0
        self._terminal_max_width = max(0, max_width)
        self._apply_width_clamp()

    def _apply_width_clamp(self) -> None:
        width = self._terminal_max_width
        char = max(1, self.terminal.get_char_width())
        panel = self.session.side_panel
        if panel and not self.session.exited and self._side_panel_basis != (width, char):
            self._side_panel_basis = (width, char)
            self._side_panel_extra = panelsizing.side_panel_extra(
                width // char, panel["columns"], panel["of"]
            )
        extra = self._side_panel_extra * char if width else 0
        self._dock.set_terminal_extra(extra)
        width = width + extra if width else _UNLIMITED_CLAMP_WIDTH
        self._width_clamp.set_maximum_size(width)
        self._width_clamp.set_tightening_threshold(width)

    def _sync_side_panel(self) -> None:
        """The CLI opened or closed a panel beside its conversation (the plan,
        the diff): let the terminal past its maximum width while one is up.
        Only the gutter pays, so with no room to spare nothing moves.

        Settled once as the panel opens, and again only for another maximum or
        a zoom: it takes a share of the terminal, so following its width would
        be a string of resizes."""
        panel = None if self.session.exited else self.session.side_panel
        if panel:
            self._drop_side_panel_timer()
            if self._side_panel_basis == (0, 0):
                self._apply_width_clamp()
        elif self._side_panel_basis != (0, 0) and not self._side_panel_gone:
            self._side_panel_gone = GLib.timeout_add(
                _SIDE_PANEL_GONE_MS, weakly.callback(self._side_panel_left)
            )

    def _drop_side_panel_timer(self) -> None:
        if self._side_panel_gone:
            GLib.source_remove(self._side_panel_gone)
            self._side_panel_gone = 0

    def _side_panel_left(self) -> bool:
        self._side_panel_gone = 0
        self._side_panel_extra = 0
        self._side_panel_basis = (0, 0)
        self._apply_width_clamp()
        return GLib.SOURCE_REMOVE

    def _set_footer_apps(self, app_ids: list) -> None:
        """(Re)build the footer's app-launcher buttons; uninstalled desktop
        IDs are skipped."""
        while (child := self._footer_apps_box.get_first_child()) is not None:
            self._footer_apps_box.remove(child)
        if not apilink.is_local():
            return  # the launchers are local extras (§3.12): none when not local
        for _app_id, info in footerapps.resolve_apps(list(app_ids)):
            btn = Gtk.Button(child=apppicker.app_icon_image(info, 16))
            btn.add_css_class("flat")
            btn.set_tooltip_text(_("Open in {name}").format(name=info.get_display_name()))
            weakly.connect(btn, "clicked", self._on_footer_app_clicked, info)
            self._footer_apps_box.append(btn)

    def _on_footer_app_clicked(self, _btn, info) -> None:
        if not apilink.is_local():
            return
        footerapps.launch_app(info, self.current_agent_cwd())

    def _on_open_file_manager(self, _btn) -> None:
        """Open the agent's *current* working directory (worktree-aware, like
        the cwd label beside the button) in the desktop's file manager, via the
        same window action the sidebar's Open in File Manager uses."""
        cwd = self.current_agent_cwd()
        if cwd:
            self.activate_action("win.open-folder", GLib.Variant("s", cwd))

    def _on_open_external_terminal(self, gesture: Gtk.GestureClick, *_args) -> None:
        """Right-click on the panel toggle: open the agent's *current* working
        directory (worktree-aware, like the panel itself) in the desktop's own
        terminal.

        Routed through the window's action, so the folder opens the same way it
        does from the sidebar's Open in Terminal — the desktop's pick, resolved
        at click time in case it has changed since the tab opened.
        """
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        cwd = self.current_agent_cwd()
        if cwd:
            self.activate_action("win.open-folder-terminal", GLib.Variant("s", cwd))

    def feed_message(self, text: str) -> None:
        line = f"\r\n\x1b[1;33m[session manager]\x1b[0m {text}\r\n"
        if self._view.pty is not None:
            # Rule 2 (§3.1): the line goes into the pty's output stream on
            # the service (`paint`), so the model and every client show it.
            try:
                self._client.request({"t": "paint", "pty": self._view.pty, "text": line})
                return
            except (RequestRefused, ValueError):
                pass
        # No pty yet (a note painted before the spawn, or after the exit):
        # the widget's own screen is the only place it can go.
        self.terminal.feed(line.encode())

    def grab_terminal_focus(self) -> None:
        """Put the keyboard in the agent terminal — unless a panel page is
        maximized, in which case that page is what the tab is showing and
        the terminal is under an opaque overlay. Every road back to this
        tab runs through here (a tab switch, a dialog closing, the dock
        losing a strip that held focus), so the redirect belongs here
        rather than at each of them; the dock's focus trap catches the rest
        (see paneldock._on_root_focus_changed)."""
        maximized = self._dock.maximized_page
        if maximized is not None:
            maximized.grab_page_focus()
            return
        if self._new_chat is not None:
            # The screen is what the tab is showing; its composer is where
            # the keyboard belongs, the console being hidden behind it.
            self._new_chat.focus()
            return
        self.terminal.grab_focus()

    def _on_key_pressed(self, ctrl, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
        event = ctrl.get_current_event()
        if event is None:
            return False
        keys = self._keys

        if vtekeys.handle_zoom_key(self.terminal, keys, event):
            return True

        # Shift+Enter → newline. Terminals send the same byte for Enter and
        # Shift+Enter, so we emit Meta+Enter (ESC + CR), which Claude Code
        # interprets as "insert a line break" rather than "submit".
        if keys.matches("terminal.newline", event):
            self.terminal.feed_child(b"\x1b\r")
            return True

        # Easy copy & paste (Black Box-style): Ctrl+C copies when text is
        # selected — otherwise it falls through as SIGINT — and Ctrl+V pastes.
        if self._easy_copy_paste:
            if keys.matches("terminal.copy", event) and self.terminal.get_has_selection():
                self.terminal.copy_clipboard_format(Vte.Format.TEXT)
                return True
            if keys.matches("terminal.paste", event):
                self.terminal.paste_clipboard()
                return True

        # Terminal-style copy / paste / find, always on.
        if keys.matches("terminal.copy-always", event):
            self.terminal.copy_clipboard_format(Vte.Format.TEXT)
            return True
        if keys.matches("terminal.paste-always", event):
            self.terminal.paste_clipboard()
            return True
        if keys.matches("terminal.find", event):
            self.toggle_search()
            return True

        # Last, once every chord above has passed: a plain character typed
        # at an empty agent prompt can open the composer instead of landing
        # in the CLI's box (on by default, opt-out — see _typing_opens_composer).
        if self._typing_opens_composer(keyval, state):
            return True
        return False
