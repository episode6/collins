# Modified from the original agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
# fork. Last modified: 2026-12-27. Full change history: git log for this file.

"""Application entry point."""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import (
    APP_ID,
    DEBUG_APP_ID,
    apilink,
    buildinfo,
    connection,
    connections,
    desktopentry,
    dialogs,
    ghwelcome,
    is_debug_app_id,
    jobclient,
    keybindings,
    keymap,
    notifycenter,
    notifypanel,
    notifysound,
    prmenu,
    prstatus,
    ptyclient,
    quitrules,
    reachroutes,
    reachstatus,
    remotecli,
    remotediffs,
    remotefiles,
    remotegit,
    remoteicons,
    remoteprs,
    sandboxstatus,
    sshforward,
    statusicon,
    tooltipmute,
    traymodel,
    uistate,
    updatecheck,
    welcome,
)
from .api import protocol
from .api.client import ProtocolMismatch, SocketLink, default_locale
from .api.protocol import RequestRefused
from .caffeine import (
    any_working,
    duration_seconds,
    follow_poll,
    follows_activity,
    grace_seconds,
    link_counts,
)
from .connection import ConnectionManager, StartCancelled
from .copylabel import open_uri
from .i18n import _
from .prefs import apply_color_scheme
from .prowed import OwedPrPages
from .prstore import record_urls
from .reachclient import ReachClient
from .reachnet import NetMemory
from .remotenotify import RemoteNotifications
from .remoteprs import RemotePrStore
from .remotestate import RemoteState
from .remotestore import RemoteStore
from .state import _ui_state_file, device_defaults
from .toolclient import ToolClient
from .window import HIDE_NOTICE_ID, MainWindow, session_window

log = logging.getLogger(__name__)

# Bundled icons (e.g. tab-close-symbolic); found by name when installed.
# collins/icons is a symlink to data/icons, so this is the checkout's own
# artwork when running from source and the wheel's copy of it otherwise —
# `pip install collins` unpacks nothing but the package, so anything the app
# needs at runtime has to live in here (see pyproject.toml's package-data).
_PACKAGE_ICONS = Path(__file__).resolve().parent / "icons"

# What the desktop notification about archived sessions that run on is sent and
# withdrawn under: it has no session's key.
ARCHIVED_RUNNING_KEY = "collins-archived-running"

# Icon-theme search-path roots, most specific first; the first that exists wins.
#
# Collins' action icons are app-private artwork sitting on generic names —
# alert-symbolic, archive-symbolic, ft-file-symbolic, tab-close-symbolic — so
# they live in a Collins-owned root rather than in the shared hicolor theme.
# Two packages cannot both own /usr/share/icons/hicolor/.../tab-close-symbolic.svg,
# which is exactly how installing beside agent-session-manager used to fail; and
# a name we put in the shared theme outranks the system's own for every other
# app on the machine, not just ours. The app icon is the exception and stays in
# hicolor/scalable/apps: it is namespaced by app id, and the shell has to find
# it without asking us.
_ICON_ROOTS = (
    _PACKAGE_ICONS,                                # the checkout, or the wheel
    Path.home() / ".local/share/collins/icons",    # data/install.sh
    Path("/usr/share/collins/icons"),              # the .deb
)


def _icon_root() -> Path | None:
    """The icon search-path root to prepend, or None if none is installed."""
    return next((p for p in _ICON_ROOTS if p.is_dir()), None)


_CSS = b"""
/* a group header (sidebar.py's GroupHeaderRow): the gap that separates one
   group from the last row of the one above is the row's margin, not extra
   padding at the top of its box -- padding would sit inside the row's hover
   highlight and carry the icon, title and + button below its centre line */
row.group-header-row { margin-top: 6px; }
.group-header { padding: 4px 10px; }

/* the image lightbox (lightbox.py): the widget itself is the shade, floated
   over the whole window in MainWindow.lightbox_overlay */
.lightbox-shade {
  background-color: alpha(black, 0.6);
}
/* a light image would blend into a light app behind the shade; the classic
   lightbox drop shadow keeps its edge readable. On the slot, not the
   picture: the slot's scrolled view would clip a child's shadow. */
.lightbox-shade .lightbox-slot {
  box-shadow: 0 4px 24px alpha(black, 0.45);
}
/* big captioned actions; flat buttons would disappear against the shade, so
   a faint plate that brightens on hover keeps them reading as clickable.
   The shade is dark in both themes, so the plate and its text are too. */
.lightbox-shade button.lightbox-action {
  padding: 12px;
  border-radius: 12px;
  color: white;
  background-color: alpha(white, 0.12);
}
.lightbox-shade button.lightbox-action:hover {
  background-color: alpha(white, 0.22);
}
/* the -/+ zoom bar floating over the image's bottom edge: a dark pill so
   the round buttons stay readable over any image content. While floating
   it fades out when the pointer leaves the image (lightbox.py toggles
   .faded); sitting below a small image it stays fully shown. */
.lightbox-shade .lightbox-zoombar {
  background-color: alpha(black, 0.35);
  border-radius: 999px;
  padding: 6px;
  transition: opacity 400ms ease;
}
.lightbox-shade .lightbox-zoombar.faded {
  opacity: 0;
}
/* the round -/+ zoom buttons in that bar */
.lightbox-shade button.lightbox-zoom {
  color: white;
  background-color: alpha(white, 0.12);
  border-radius: 999px;
  min-width: 34px;
  min-height: 34px;
}
.lightbox-shade button.lightbox-zoom:hover {
  background-color: alpha(white, 0.22);
}
.lightbox-shade button.lightbox-zoom:disabled {
  color: alpha(white, 0.4);
}
/* the agent-supplied caption under the image (show_image's caption arg);
   the shade behind it is dark in both themes, so the text is light */
.lightbox-shade .lightbox-caption {
  color: alpha(white, 0.9);
}

/* insertion line while dragging a project header to a new position */
row.drop-above { box-shadow: inset 0 2px 0 0 @accent_bg_color; }
row.drop-below { box-shadow: inset 0 -2px 0 0 @accent_bg_color; }

/* make the active tab clearly stand out from inactive ones -- the accent
   underline and a bold label, over whatever fill the system theme gives a
   selected tab. The fill used to be painted here too, matched to the
   terminal's background so the tab read as part of the session below it,
   but a tab is a piece of app chrome sitting in a header bar: dressed in a
   terminal palette it looked like a hole cut in that bar rather than the
   session's own tab. libadwaita marks the active AdwTabBar row with the GTK
   state `:selected`, not `:checked` (`:checked` is for checkbox/toggle-style
   widgets and silently matches nothing here). */
tabbar tab:selected {
  box-shadow: inset 0 -3px 0 #D97757;
}
tabbar tab:selected label { font-weight: bold; }
tabbar tab:not(:selected) label { opacity: 0.6; }

/* attach-file button floating over the terminal's bottom-left corner. Only
   its shape lives here: its colors come from themes._apply_dynamic_theme_css,
   which inverts the current terminal theme (semi-transparent fg-colored pill,
   bg-colored icon) so it contrasts with any palette. background-image: none
   strips Adwaita's own button fill so that background-color is the whole
   story. */
.attach-overlay {
  border-radius: 9999px;
  background-image: none;
  border: none;
  box-shadow: none;
  min-width: 22px;
  min-height: 22px;
  padding: 3px;
}

/* the composer panel sliding up over the terminal's bottom edge: a card of
   the app's own surface, floating on the session rather than replacing it.
   The window background just short of solid, so the prompt underneath shows
   faintly through and the panel reads as raised over a session that is still
   there -- but not so far that the draft has to compete with the text behind
   it. Fenced off from the terminal by the hairline the rest of the app draws
   seams with. */
.composer-panel {
  padding: 8px;
  border-radius: 12px 12px 0 0;
  background-color: alpha(@window_bg_color, 0.9);
  border-top: 1px solid alpha(currentColor, 0.15);
}
/* The text box is the one part of the panel you read and write, so the
   terminal creeping through it costs more than it does behind the chrome: its
   own near-solid view fill, painted over the panel's, lifts it back to 96%
   against the terminal. It goes on the `text` node alone -- that node covers
   the box's whole visible area, margins included, and painting `textview` too
   would stack a second coat over most of it. The node left without a fill
   still has to say `transparent`, or Adwaita's own view fill lands there. */
.composer-panel textview {
  background-color: transparent;
}
.composer-panel textview text {
  background-color: alpha(@view_bg_color, 0.96);
}

/* a panel tab floated over the whole session tab by the tab row's overlay
   button (paneldock._MaxPane). Opaque on purpose: it hangs in an overlay
   over the terminal and the editor column, and anything showing through
   would read as a rendering fault rather than a maximized tab. Its thin
   bar -- the restore button and the page's title -- is divided from the
   page below by the same hairline the rest of the app draws seams with. */
.panel-maximized {
  background-color: @window_bg_color;
}
.panel-maximized .panel-maximized-bar {
  padding: 3px 6px;
  border-bottom: 1px solid alpha(currentColor, 0.15);
}

/* docked in a panel page, the composer is a pane, not a floating card: solid,
   and fenced by the strip's own edge rather than a border of its own, which
   would read as a stray line mid-pane. A pane covers no terminal, so a
   see-through one would only look like a rendering fault. */
.composer-panel.docked {
  border-radius: 0;
  background-color: @window_bg_color;
  border-top: none;
}
/* The text box goes solid with it, rather than leaning on the pane behind
   it to hide the last 4%. That fill and the pane's are two independent
   theme colors now, so what shows through is a tint of the window color
   rather than more of the same -- imperceptible in stock Adwaita, where the
   two are a shade apart, but only by coincidence of the palette. */
.composer-panel.docked textview text {
  background-color: @view_bg_color;
}

/* the new-chat screen (newchatview.py): the first prompt's composer, sitting
   in the middle of an otherwise empty tab. It covers no terminal and isn't a
   pane either, so it is a card -- solid, rounded on every corner, and edged
   all the way round with the hairline the rest of the app draws seams with,
   which is what lifts it off the window background it shares. */
.composer-panel.new-chat-composer {
  border-radius: 12px;
  background-color: @view_bg_color;
  border: 1px solid alpha(currentColor, 0.15);
}
.composer-panel.new-chat-composer textview text {
  background-color: @view_bg_color;
}
.new-chat {
  background-color: @window_bg_color;
}

/* the attachments handle on the terminal's right edge: the same pill as
   .attach-overlay above (whose colors it also borrows), stood on end -- tall
   and narrow, so it reads as an edge to pull rather than a second button. */
.attachments-handle {
  min-width: 18px;
  min-height: 46px;
  padding: 3px 1px;
}

/* the attachments panel sliding in over the terminal's right edge: the
   composer's counterpart on the other edge, and an app surface for the same
   reason, floating at the same near-solid alpha behind the same hairline
   fence. Rows are flat buttons -- a preview with its caption under it --
   outlined only enough to tell one picture from the next, and lifting out of
   the surface only under the pointer. */
.attachments-panel {
  border-radius: 12px 0 0 12px;
  background-color: alpha(@window_bg_color, 0.9);
  border-left: 1px solid alpha(currentColor, 0.15);
}
.attachments-panel .attachments-header {
  padding: 6px 6px 6px 12px;
}
.attachments-panel .attachments-list {
  padding: 6px 10px 10px 10px;
}
.attachments-panel .attachments-empty {
  padding: 24px;
}
.attachments-panel .attachment-row {
  padding: 6px;
  border-radius: 8px;
}
.attachments-panel .attachment-row:hover {
  background-color: alpha(currentColor, 0.1);
}
/* the preview / file-face slot draws as a chip: a hairline of the panel's
   own foreground around rounded corners (the widget clips its child to
   them, so a picture's corners follow). .filled only -- while an image row
   waits its turn to decode the slot is empty, and a border around nothing
   is a stray line over the caption. */
.attachments-panel .attachment-thumb {
  border-radius: 6px;
}
.attachments-panel .attachment-thumb.filled {
  border: 1px solid alpha(currentColor, 0.25);
}
.attachments-panel .attachment-standin {
  padding: 12px 8px;
}
/* a non-picture file's row face: file-type icon beside the bare name,
   padded like the stand-in so the two one-line chips rhyme */
.attachments-panel .attachment-file {
  padding: 8px;
}
.attachments-panel .attachment-caption {
  font-size: 0.9em;
  opacity: 0.8;
}

/* docked in a panel page, the panel is a pane, not a floating card (see
   .composer-panel.docked above): solid, and fenced by the strip's own edge */
.attachments-panel.docked {
  border-radius: 0;
  background-color: @window_bg_color;
  border-left: none;
}

/* dropped-image previews above the composer's text box: square crops with
   a remove button that only shows itself while the pointer is on the thumb
   (hover state reaches the overlay from any child under the pointer) or
   while the button itself holds keyboard focus -- it stays in the tab
   order, so a keyboard user can still reach and see it */
.composer-thumbs picture {
  border-radius: 6px;
}
.composer-thumb .composer-thumb-remove {
  opacity: 0;
  margin: 2px;
  min-width: 20px;
  min-height: 20px;
  padding: 2px;
  transition: opacity 150ms ease;
}
.composer-thumb:hover .composer-thumb-remove,
.composer-thumb:focus-within .composer-thumb-remove {
  opacity: 1;
}

.count-badge {
  background-color: alpha(currentColor, 0.1);
  border-radius: 10px;
  padding: 1px 8px;
  font-size: 0.8em;
}

/* the header bell's unread count (notifypanel.NotificationBell): an accent
   pill over the button's top-right corner, haloed in the header's own
   background so it reads as sitting on the bell rather than touching it. The
   number is the tray's (traymodel.badge_text), so 9+ is the cap here too. */
.notification-badge {
  background-color: @accent_bg_color;
  color: white;
  font-size: 10.5px;
  font-weight: 600;
  min-height: 16px;
  min-width: 8px;
  padding: 0 4px;
  border-radius: 8px;
  box-shadow: 0 0 0 2px @headerbar_bg_color;
  margin-top: 1px;
}

/* the notification history (notifypanel.NotificationSheet): the sheet that
   slides in from the right. A row's unread state borrows the sidebar's own
   language -- the 2px green guide line breathing the same unread-pulse as
   the session row it summarises (see row.session-child.unread above), over
   a faint accent wash -- so the sheet reads as a list of the sidebar's
   pulses, which is what it is. The kind marks are the guide line's colours:
   the sidebar's finished green for a run, a yellow for a bell. */
.notification-sheet .toolbar { padding: 6px 6px 6px 6px; }
.notification-section { padding: 10px 12px 2px 12px; }
.notification-section:first-child { padding-top: 4px; }
.notification-row {
  padding: 7px 10px 7px 10px;
  border-left: 2px solid transparent;
  margin-right: 6px;
}
.notification-row.unread {
  border-left-color: #2ec27e;
  background-color: alpha(@accent_bg_color, 0.06);
  animation: unread-pulse 3s ease-in-out infinite;
}
.notification-row.unread .notification-title { font-weight: 600; }
.notification-kind-bell { color: #e5a50a; }
.notification-kind-finished { color: #2ec27e; }
.notification-kind-update { color: @accent_color; }
.notification-footer { padding: 4px 4px 4px 12px; }

/* the in-app notification card (notifyoverlay.NotificationCard): Adwaita's
   .card (its background and border; .activatable adds the hover wash), with
   the canvas's 12px radius, the shadow that lifts it off a terminal, and a
   32px tile for the project icon. The kind marks above are shared. */
.notification-card {
  padding: 10px 10px 10px 12px;
  border-radius: 12px;
  box-shadow: 0 2px 6px alpha(black, 0.12), 0 8px 24px alpha(black, 0.10);
}
.notification-card-tile {
  min-width: 32px;
  min-height: 32px;
  border-radius: 8px;
  background-color: alpha(currentColor, 0.05);
}
.notification-card-title { font-weight: 600; }
.notification-card-body { opacity: 0.85; }
.notification-card-close { min-width: 24px; min-height: 24px; padding: 0; }
/* the card pinned light or dark whatever the app is (the Card theme row in
   Preferences; notifycenter.card_scheme_class puts the class on the body).
   Adwaita paints .card from these custom properties and everything inside
   the card colors itself from the fg it inherits (the tile's wash, the flat
   close button, the dim labels), so re-pinning the three here is the whole
   swap. The values are Adwaita's own light and dark card colors, except the
   dark background: Adwaita's is white at 8% over the dark window, which over
   a light window would be no card at all, so it is that blend flattened. */
.notification-card.notification-card-light {
  --card-bg-color: #ffffff;
  --card-fg-color: rgb(0 0 6 / 80%);
  --card-shade-color: rgb(0 0 6 / 7%);
}
.notification-card.notification-card-dark {
  --card-bg-color: #333337;
  --card-fg-color: #ffffff;
  --card-shade-color: rgb(0 0 6 / 36%);
}

/* a session with something going on -- a tab open, or running with none -- is
   drawn as an outlined card with a left guide line and a full-strength title
   (every other row's dims). At rest that line is the card's own grey; color
   is for news: working, unseen, interrupted (the rules below). Every idle row
   keeps this same box with its borders turned transparent -- all but the
   guide line of an interrupted or unseen one (see the :not(.running) rules
   below) -- so the border box is identical in every status and a row never
   shifts or resizes as its status changes; the selected tab's row is the one
   exception, and it changes only horizontally (see .active-tab below).
   The left indent is a widget margin set in sidebar.py, not a CSS margin
   here: it tracks the configurable project-icon size, so the card always
   starts just past the icon of the project header above it. */
row.session-child {
  margin-right: 16px;
  border: 1px solid alpha(currentColor, 0.15);
  border-left: 2px solid alpha(currentColor, 0.15);
  border-radius: 0 8px 8px 0;
  /* Ours rather than Adwaita's stock 8px, and half of it. What follows it is
     the row's leading mark, which reserves 4px of badge overhang on its left
     (see prmenu._mark, where that scales with the badge -- 4px at the sizes
     the row asks for) and is held off the title by its own padding and the
     content box's spacing. Stock 8px here, plus a 4px margin the content box
     used to carry, put the icon twice as far from the guide line as from the
     title it leads -- a lopsided slot in which it read as belonging to
     neither. With the margin gone (see SessionRow) this is only half of the
     gap on that side; the mark button's own 4px of left padding is the rest,
     and it is the half to move (see menubutton.pr-mark below), because the
     barber pole below is positioned by counting back over the border and this
     padding, so those two values move together. */
  padding-left: 4px;
  /* smaller text than a stock sidebar row, and shorter: 34px of content plus
     the 1px borders puts the row at 36px, with the project headers keeping the
     coarser rhythm above it */
  min-height: 34px;
  font-size: 0.9em;
  /* the .active-tab handoff (below) animates instead of snapping: the fill
     fades while the card slides out to the panel edge -- or back in, on the
     row giving the highlight up, which is why the transition sits here on the
     base rule rather than on .active-tab. The two radius longhands are spelled
     out because they are what actually changes; the same clock also runs the
     content box's counter-margin (see the > box rule below), keeping the row's
     content pinned while only the card edge moves. Hover shares the
     background-color transition, softening on and off, and the three
     card-outline border sides fade with it (visible only on outlined rows,
     hover being what brightens them). The guide line -- border-left-color --
     is deliberately not in this list: it is the status channel, and every
     signal it carries is designed around instant or self-animated changes
     (the unread pulse, the busy pole's stripes showing through a border that
     must go transparent the moment they start), so a transition there would
     smear one signal into the next. GTK drops CSS transitions when the
     desktop's animations are off, so reduced motion gets the old instant
     switch for free. */
  transition: background-color 200ms ease, margin-right 200ms ease,
    border-top-right-radius 200ms ease, border-bottom-right-radius 200ms ease,
    border-top-color 200ms ease, border-right-color 200ms ease,
    border-bottom-color 200ms ease;
}
/* neither the archive/close button nor the selection-mode check may hold the
   row open at its stock size: entering selection mode must not resize rows */
row.session-child button {
  min-height: 20px;
  min-width: 20px;
  padding: 0 4px;
}
row.session-child checkbutton {
  min-height: 20px;
  min-width: 20px;
  padding: 0;
  margin-right: 4px;  /* keep the shrunken check off the title */
}
/* the pull request mark ahead of the title (see SessionRow): a menu button
   standing in a line of text, so it takes only the width of the two icons in
   it rather than the tap target the row's other buttons keep. Its padding is
   even -- 4px a side -- and what that buys is not: with the row's own 4px the
   mark's 20px slot stands 8px off the guide line, and with the content box's
   2px of spacing it stops 6px short of the title's text box. Six and eight is
   what measures even on screen, because the two sides are not read against
   the same thing. The left is read against the guide line, which is ink; the
   right against the title's first glyph, which sits a pixel or two inside its
   own box on its left side bearing. The 6px this padding used to hold on the
   right squared the two sides on paper and left the mark visibly nearer the
   line than the title -- 8px of white against 10. Every distance in this
   comment and the next is measured from the guide line, the row's padding
   included, and against ink rather than boxes where they disagree.
   The 4px of badge overhang inside that slot is not the gap it looks like: on
   a mark that carries a badge the badge is exactly what hangs into it, so
   counting it as gap left the colored mark reading as crowded against the
   line however even the two sides measured. This padding is the gap the
   overhang cannot be, and it is the one value to move to change how far the
   mark stands off the line: image.agent-mark below -- which is what the offer
   row (see NewThreadRow) and the PlaceholderRow in sidebar.py carry too --
   all align to this column and have to move with it.
   A base with no badge over it -- a merged PR's mark, and the agent mark
   below -- is centered inside the slot rather than filling it (see
   prmenu._mark), so it inherits the slot's own 8-and-6 and reads about 2px
   nearer the line than the badged marks in the same column. That is the trade
   this value can't get out of: one padding cannot center both a mark whose
   badge fills the overhang and a base that leaves it empty, and the badged
   marks are the ones carrying color, so they are the ones to land square.
   The selector is the menubutton node, not the button one: pr-mark is set on
   the GtkMenuButton, whose CSS node is "menubutton" wrapping the "button" node
   that carries the padding. Written as button.pr-mark it matches nothing, and
   the mark silently keeps the generic row-button metrics above. */
row.session-child menubutton.pr-mark > button {
  min-height: 20px;
  min-width: 0;
  padding: 0 4px;
}
/* what stands in that slot when the session has no pull requests: the agent's
   own mark (see SessionRow). Its margins center it on the same 20px slot the
   mark occupies -- 16px of icon plus 4px of badge overhang, 8px off the guide
   line -- rather than standing it where the mark's base icon starts within
   that slot: a badged mark fills the slot corner to corner and reads as
   centered on it, so an icon aligned to the base alone sits visibly high and
   to the right of the marks above and below it (prmenu._mark centers its own
   unbadged bases for the same reason). Left and right margins together still
   come to the mark's 4 + 4 plus the 4px of overhang this icon has no badge to
   hang into, so a session that opens its first PR trades one for the other
   without the title moving under it. */
row.session-child image.agent-mark {
  margin: 0 6px;
}
row.session-child checkbutton > check {
  min-height: 14px;
  min-width: 14px;
  margin: 0;
}
row.session-child:hover {
  background-color: alpha(currentColor, 0.1);
  border-color: alpha(currentColor, 0.3);
}
/* running sessions are the ones the panel is really about, and they say so
   through their titles: theirs read at full strength while every other row's
   dims back. No fill carries this: the resting card looks the
   same in every status, so the only filled rows in the list are the selected
   tab's (orange, below) and whichever one the pointer is on, and neither has
   to compete with a wash of gray for attention.

   Running is running, tab or no tab: a window shows one session and the rest
   run on in the service (or as /bg agents), so a row with no tab here is
   drawn exactly as one with. */
row.session-child:not(.running) .session-title {
  opacity: 0.55;
}
/* ...and the dim fades on and off rather than snapping, on the same clock as
   the card transitions above: opening a tab brightens the title as the card
   outline draws in, closing one dims it as the outline dissolves. The
   transition sits on the bare class so it runs in both directions. */
.session-title {
  transition: opacity 200ms ease;
}
/* a finished run nobody has looked at yet (see SessionItem.unread): the guide
   line breathes green -- the run is done and its result is waiting -- until
   the user returns to the tab. It held that green still until the pull
   request marks arrived beside the titles, where the checks-passed glyph is
   green too: a still line an inch away from a still glyph of the same hue
   reads as more of the same chrome, so the flag now says "look here" by
   moving. Nothing else in a row moves slowly, which is the whole signal.

   Two rules, and the split is load-bearing. The color alone sits on the plain
   .unread selector, where the .interrupted rule below still outranks it on
   source order, exactly as it did when it was still. The
   animation cannot ride along: an animated property beats every normal
   declaration in the cascade, so keyframes on that selector would repaint the
   line green right over the red that rule sets. The pulse is therefore
   fenced off from both of the statuses that outrank it -- .busy (whose barber
   pole would also lose its own animation to this one, the selector being more
   specific) and the red below.

   The pulse is slow where the busy pole is fast, so the two never read as the
   same signal: blue stripes climbing means an agent is working, one green
   line breathing means it stopped and left something for you. GTK stops CSS
   animation when the desktop's animations are off, which leaves the still
   #2ec27e of the first rule -- the old solid green, the reduced-motion
   fallback for free, and the reason the color does not live in the
   keyframes. */
@keyframes unread-pulse {
  0%   { border-left-color: #26a269; }
  50%  { border-left-color: #8ff0a4; }
  100% { border-left-color: #26a269; }
}
row.session-child.unread { border-left-color: #2ec27e; }
row.session-child.unread:not(.busy):not(.interrupted) {
  animation: unread-pulse 3s ease-in-out infinite;
}

/* the user stopped Claude mid-task and nothing has happened since (see
   SessionItem.state): the guide line turns red. Deliberately last of the
   equal-specificity line colors (it and .unread), so the interruption,
   the most actionable "needs you" signal, takes the line when the stopped
   run is also running or unseen -- state is scanned for every session, so
   a /bg row whose transcript ends in an interruption is a reachable
   combination, not a hypothetical. The .busy pole rule still beats it (one
   more class on its selector) for the same reason it beats unread: a
   resumed session should move, not sit on a stale interruption.
   It is also the only one of these colors an idle row keeps: the rule below
   takes the card and the line off a row with nothing going on, and carves
   this one out. */
row.session-child.interrupted { border-left-color: #e01b24; }

/* nothing going on: no tab open, and not running without one either. Those rows
   are most of a long list -- every session ever started is still in it -- and
   drawn as cards they stack up into a wall of outlines that the few rows
   actually doing something have to compete with. So the card is only drawn
   around a session with something to say, and the rest keep the box with its
   borders turned transparent: their titles still line up with the cards' and
   no row changes size as a session starts, stops or is handed to the
   background.

   Two rules, because the guide line is not part of the card here. The box
   goes in the first: three sides, named one at a time rather than through the
   border-color shorthand, which would take the left with them. The line goes
   in the second, and only for a row with nothing to say on it -- an
   interrupted session keeps its red whether or not a tab is open, since being
   stopped mid-task outlives the tab it was stopped in and is the one thing an
   otherwise idle row still needs to flag. The green reaches one too, when a
   session finished and then exited with no tab open to look at it (carved out
   as well, or it would show only while the pulse animates), and .busy only
   paints alongside .running, so the barber pole below stays out of
   this too.

   The first rule is only as specific as :hover and the line colors above, so
   it has to stay below them: moved up, :hover would draw the card back in.
   The red itself is still set once, up at .interrupted, and simply left
   standing here.

   The stand-in row under an empty project (see NewThreadRow) falls in here
   for free: it stands for no session, so it carries no status class, and an
   outlined card there would count as a row in a list that has none.

   Hover still fills -- the row is clickable and says so -- but does not draw
   the card back in around it, which would read as the row changing rather
   than as the pointer arriving. */
row.session-child:not(.running) {
  border-top-color: transparent;
  border-right-color: transparent;
  border-bottom-color: transparent;
}
row.session-child:not(.running):not(.interrupted):not(.unread) {
  border-left-color: transparent;
}

/* An agent producing output right now (see activity.py) turns its row's guide
   line into a barber pole: stripes climbing while work is happening, still the
   moment it stops. The verdict is the service's, so a session with no tab here
   poles like any other; only a /bg agent with no tab has no source to listen
   to, and keeps the still grey line of the base rule.

   The pole is painted, never laid out: the row keeps its 2px border-left (made
   transparent so the stripes show through it) and the gradient is a background
   layer exactly as wide as that border and sitting right on it, so a row's
   guide line reads as the same line whether it is still or moving, and nothing
   shifts as the pole starts or stops.

   Landing it there takes two properties, because GTK does not place a
   background where the CSS spec says. It ignores background-origin: the layer
   starts inside the border *and* the padding, 6px in for this row (2px border
   + 4px padding, pinned above), so background-position counts that whole
   distance back. And its default clip stops at the padding edge, which would
   throw the shifted layer away entirely, so the clip is widened to the border
   box. Both are load-bearing; drop either and the pole either sits 6px inside
   the card or vanishes.

   The tile is 2x12px and repeats down the line; the stripe period is 8.485px
   (12 / sqrt 2), the one value at which a 135deg gradient meets itself across
   a 12px vertical seam. Any other period leaves a visible cut where the tiles
   stack. One animation cycle travels exactly one tile, so the loop is
   seamless too. GTK stops all CSS animation when the desktop's animations are
   off, which leaves still stripes; the rule places them itself, since the
   offset in the keyframes goes with the animation. */
@keyframes barber-pole {
  from { background-position: -6px 12px; }
  to   { background-position: -6px 0; }
}
row.session-child.running.busy {
  border-left-color: transparent;
  background-clip: border-box;
  background-repeat: repeat-y;
  background-size: 2px 12px;
  background-position: -6px 0;
  animation: barber-pole 900ms linear infinite;
  background-image: repeating-linear-gradient(135deg,
    #1c71d8 0px, #1c71d8 4.243px, #99c1f1 4.243px, #99c1f1 8.485px);
}

/* The same pole, standing in the sidebar header beside the server switcher:
   the panel's answer when the row carrying one is scrolled out of the list or
   folded shut inside a collapsed project (see SessionPanel's header, and
   set_sessions_working for which sessions count). Same two blues, same 135deg,
   same 8.485px period, same 900ms cycle -- one signal in two places, and the
   shared numbers are what make the header read as the row's pole rather than
   as some second blue thing that also moves.

   What differs is the shape: 4px wide with softened ends, standing 18px tall
   so it sits level with the symbolic icons across the bar. The row's own 2px
   is right against a card edge but reads as a stray hairline out here among
   buttons, and square ends read as a crop rather than as an object.

   No border and no padding here, so unlike the row above this needs neither
   the background-position fudge nor the widened clip -- the layer starts at
   the widget box, which is where the stripes belong. Its own keyframes
   because of that: the row's travel the same 12px per cycle, but from an
   x-offset that counts back over a border this widget doesn't have.

   The paint is all in the .working half, so an idle header holds the slot
   (the title never re-centres as turns come and go) while drawing nothing and
   animating nothing. */
@keyframes barber-pole-header {
  from { background-position: 0 12px; }
  to   { background-position: 0 0; }
}
.working-pole {
  min-width: 4px;
  min-height: 18px;
  border-radius: 2px;
}
.working-pole.working {
  background-repeat: repeat-y;
  background-size: 4px 12px;
  animation: barber-pole-header 900ms linear infinite;
  background-image: repeating-linear-gradient(135deg,
    #1c71d8 0px, #1c71d8 4.243px, #99c1f1 4.243px, #99c1f1 8.485px);
}
/* the session shown in the currently selected tab: the fill says which one it
   is, and the card runs out to the panel's right edge (square-cornered, with
   no right border) so the row reads as joined to the terminal it is showing
   rather than as one more card in the list. The guide line keeps saying what
   the session's status is. Only horizontal geometry changes, so the row keeps
   its height and nothing in the list shifts as the selected tab moves. */
row.session-child.active-tab {
  background-color: alpha(#D97757, 0.16);
  margin-right: 0;
  border-right: none;
  border-radius: 0;
}
row.session-child.active-tab:hover {
  background-color: alpha(#D97757, 0.22);
}
/* ...but only the card runs out to the edge: its content stays where the
   content of every other row is. The 17px the card gave up on the right
   (16px margin + 1px border) comes back as a margin on the content box, so
   the timestamp, the hover buttons and a long folder path all line up with
   the rows above and below instead of sliding out to the panel edge too. */
row.session-child.active-tab > box,
row.session-child.active-tab > revealer > box {
  margin-right: 17px;
}
/* ...and the counter-margin rides the same 200ms clock as the card's own
   margin (see row.session-child above), so the two sum to a near-constant
   right inset at every frame of the handoff and the content never visibly
   drifts. (Only near-constant: the 1px border-right is discrete, border-style
   not being animatable -- a one-pixel step nobody can see.) */
row.session-child > box,
row.session-child > revealer > box {
  transition: margin-right 200ms ease;
}
/* The revealer is an arriving row's (see sidebar.py's _arrive_by_slide: a
   "New Thread" placeholder, or a session row Undo restored), which is why
   the two rules above have to reach through it: an arrived row can be the
   selected tab like any other row, and its content has the same right inset
   to keep. */

/* A row arriving in the list (see _arrive_by_slide in sidebar.py): the row
   hands its height to the revealer inside it for the length of the slide,
   so the slot grows from nothing as the content slides down out from behind
   the row above, and the rows below move down ahead of it rather than after
   it. The body inside keeps the height the row gives up for the length of
   the slide, so the slot the revealer opens is the height the row will
   stand at: 26px here plus the 4px the body is margined by top and bottom
   (see PlaceholderRow) is the row's own 34 floor, and a session row's body
   is shorter than that too. Both halves are scoped to .arriving and come off
   together -- the floor simply moves back from the body to the row, at the
   same height, so nothing jumps. Leaving the body's min-height on afterwards
   is what an arrived row must not have: stretched to the floor it fills the
   row instead of being centered in it (valign CENTER measuring its content),
   which sat every restored row's title ~3px high. */
row.session-child.arriving {
  min-height: 0;
}
row.session-child.arriving > revealer > box {
  min-height: 26px;
}

/* A row on its way to the archive (see SessionRow.begin_archiving): the
   session has stopped, and the row slides out of the panel to the left as
   it fades, the archive landing once that has played. The translation
   doesn't measure the panel; it only has to outrun the fade, and past 440px
   the row is gone at any plausible panel width. ease-in, not ease: leaving
   accelerates. */
row.session-child.archiving {
  transform: translateX(-440px);
  opacity: 0;
  transition: transform 250ms ease-in, opacity 250ms ease-in;
}
/* ...then, the slide done (sidebar.py adds this class and hides the row's
   content box), the emptied slot closes up. With the content gone the row's
   height is nothing but min-height and its two horizontal borders, and all
   of it animates to zero -- so by the time the archive really lands and the
   rebuild drops the row, there is no longer anything on screen to notice
   disappearing. Cancelling the close instead brings the row back whole:
   classes off, content shown, and with them gone these transitions don't
   run, so the return is an instant snap rather than a reverse slide. */
row.session-child.archiving.archiving-gone {
  min-height: 0;
  border-top-width: 0;
  border-bottom-width: 0;
  transition: min-height 200ms ease, border-top-width 200ms ease,
    border-bottom-width 200ms ease;
}

/* The session list's scrollbar rides the panel's right edge. Stock Adwaita
   insets its trough from that edge (4px as the thin overlay indicator, 8px
   once the pointer nears it and it expands), which leaves the bar floating in
   the gutter beside the row cards, reading as one more column of the list.
   Dropping the margin puts it against the border, where it reads as chrome
   belonging to the panel. The trough keeps its own width in both states, so
   only its position moves, and being an overlay scrollbar it takes no width
   from the list either way: no row reflows. */
.sidebar-scroll > scrollbar.vertical > range > trough {
  margin-right: 0;
}

/* ...and its slider is solid, not translucent, in the same color the panel
   border next to it appears in. That border is Adwaita's paned separator:
   currentColor at --border-opacity composited over the window background, so
   the same mix (against the background rather than transparent) is that
   exact rendered color, opaque. Plain currentColor would be the full-strength
   foreground (white in dark mode); stock Adwaita instead mixes it 20-60% into
   transparent (resting/hover/drag), which lets the row cards bleed through
   the bar. This provider sits at APPLICATION priority, so the one rule
   outranks every state variant in the theme; the fade-in/out of the overlay
   indicator is widget opacity animated by GTK itself, not a style, so idle
   hiding still works. */
.sidebar-scroll > scrollbar.vertical > range > trough > slider {
  background-color: color-mix(in srgb, currentColor var(--border-opacity), var(--window-bg-color));
}

/* a chat turn's card */
.chat-card {
  background-color: @window_bg_color;
  border: 1px solid alpha(#D97757, 0.6);
  border-radius: 12px;
  padding: 12px;
  box-shadow: 0 2px 12px alpha(black, 0.35);
}
.chat-card-header {
  color: #D97757;
  font-weight: bold;
  font-size: 0.85em;
}

/* visual bell: a terminal's BEL tints the header bar, plus the ringing
   session's tab header and sidebar row, all fading out over the animation.
   An inset shadow rather than background-color, so the flash composites over
   each widget's normal background instead of replacing it. The spread must
   exceed the widget's width: GSK fills an inset spread from the center out,
   not from the edges in, so a smaller spread tints a band in the middle of
   the widget instead of all of it. */
@keyframes bell-flash {
  from { box-shadow: inset 0 0 0 9999px alpha(#D97757, 0.4); }
  to   { box-shadow: inset 0 0 0 9999px alpha(#D97757, 0); }
}
headerbar.bell-flash,
tabbar tab.bell-flash,
row.session-child.bell-flash {
  animation: bell-flash 400ms ease-out;
}
/* The same bell over the ringing session's terminal (TerminalTab.flash_bell):
   a veil laid over the terminal and its gutters, painted only while it wears
   .bell-flash. A background rather than the inset shadow above, since the
   veil has no background of its own to composite over, and a fainter tint:
   it covers the text the user is reading. */
.bell-veil { background-color: transparent; }
@keyframes bell-veil {
  from { background-color: alpha(#D97757, 0.3); }
  to   { background-color: alpha(#D97757, 0); }
}
.bell-veil.bell-flash {
  animation: bell-veil 400ms ease-out;
}
/* The attachments handle takes the same .bell-flash class (flash.py is the
   app's one "look here", see TerminalTab._note_attachment_news) but not this
   animation, for two reasons. An inset shadow spread across a 9999px-radius
   capsule bands -- a hard-edged bright rectangle between two dimmer caps,
   invisible on the near-square widgets above and plain to see on a 20px
   pill. And this one fades back to nothing, while the handle's flash has to
   *land* somewhere: it fires as the pill lights up for an unseen image, so
   draining out would flash orange, fade to grey, then snap back to orange.
   It animates background-color into the lit color instead -- and since both
   ends of that are terminal colors, the rule lives with the rest of the
   handle's paint in themes._apply_dynamic_theme_css. */

/* a busy row's barber pole also claims the animation property, with one more
   class on its selector, which would silently drop the flash exactly when a
   bell is most likely (the agent is mid-turn): the row that is busy while its
   bell rings must carry both animations in one declaration. */
row.session-child.running.busy.bell-flash {
  animation: barber-pole 900ms linear infinite, bell-flash 400ms ease-out;
}

/* slim per-tab footer row: working directory + terminal-panel buttons */
.tab-footer {
  padding: 1px 8px;
  border-top: 1px solid alpha(currentColor, 0.15);
}
/* The footer buttons read as a row of icons, not as buttons: tight enough
   that the icons sit close together, and with no hover background (the
   tooltip and the pointer are feedback enough at this size). */
.tab-footer button {
  padding: 0 2px;
  min-height: 22px;
  min-width: 20px;
}
.tab-footer button:hover {
  background: none;
  box-shadow: none;
}

/* ...except inside the footer's PR list, which is a menu and reads as one. A
   popover belongs to the widget tree of the button it hangs off, so the two
   rules above apply to its rows too: without these they sit 22px tall with
   2px of side padding, flush against the popover's edge, and stay flat as the
   pointer crosses them. The contents padding gives the list room on every
   side (its longest line was reaching the frame), and each row gets menu-item
   geometry plus a hover fill, so the pointer says what a click would open. */
popover.pr-menu > contents {
  padding: 6px;
}
popover.pr-menu button.pr-menu-row {
  padding: 4px 8px;
  min-height: 28px;
  border-radius: 6px;
}
popover.pr-menu button.pr-menu-row:hover {
  background-color: alpha(currentColor, 0.1);
}
/* ...and inside the popovers of the Client access and Sandboxed chips, whose
   buttons look as the theme has them: libadwaita's padding and height for one
   with a label, and its fills, which the two footer rules above take away. One
   with an icon alone keeps the footer's size, or the rows it is in would grow. */
popover.chip-popover button.text-button {
  padding: 5px 17px;
  min-height: 24px;
}
popover.chip-popover button:hover {
  background-color: alpha(currentColor, 0.15);
}
popover.chip-popover button:active {
  background-color: alpha(currentColor, 0.3);
}
popover.chip-popover button.flat:hover {
  background-color: alpha(currentColor, 0.07);
}
popover.chip-popover button.flat:active {
  background-color: alpha(currentColor, 0.16);
}
popover.chip-popover button.flat:checked:hover {
  background-color: alpha(currentColor, 0.35);
}
popover.chip-popover button.suggested-action:hover {
  background-color: @accent_bg_color;
  background-image: image(alpha(currentColor, 0.1));
}
popover.chip-popover button.suggested-action:active {
  background-color: @accent_bg_color;
  background-image: image(rgba(0, 0, 6, 0.2));
}
/* The actions submenu's header when there is no list to lead back to (a
   footer chip's own menu): a plain caption naming the PR, padded like the
   rows under it so the column of titles still lines up. */
popover.pr-menu .pr-menu-title {
  padding: 4px 8px;
  min-height: 28px;
}

/* The "Open in <app>" rows of a project's context menu, which carry an icon
   and so can't be menu items (GtkModelButton hides an icon that shares its
   row with a label). Buttons instead, given the geometry of the model buttons
   they sit between: the same height and the same side padding, so an icon row
   lines up with the plain items above and below it. */
popover.menu button.open-with-row {
  padding: 0 10px;
  min-height: 26px;
  border-radius: 6px;
  font-weight: inherit;
}
popover.menu button.open-with-row:hover {
  background-color: alpha(currentColor, 0.1);
}

/* sidebar usage panel: subscription limit bars under the session list */
.usage-panel {
  padding: 8px 12px 10px 12px;
  border-top: 1px solid alpha(currentColor, 0.15);
}
/* The refresh button is a secondary affordance next to the "Claude usage"
   heading: shrunk to roughly the heading's own height so it stops padding
   out the header row and dominating the panel. */
.usage-panel button.usage-refresh {
  padding: 0 2px;
  min-height: 20px;
  min-width: 20px;
}
.usage-panel button.usage-refresh image {
  -gtk-icon-size: 13px;
}
/* The heading itself is the collapse/expand toggle: strip the button chrome
   so it still reads as the plain caption heading it replaced, with just the
   caret giving the affordance away. */
.usage-panel button.usage-toggle {
  padding: 0 2px;
  min-height: 20px;
}
.usage-panel button.usage-toggle image {
  -gtk-icon-size: 13px;
}
.usage-panel progressbar.usage-bar trough,
.usage-panel progressbar.usage-bar progress {
  min-height: 6px;
  border-radius: 3px;
}
.usage-panel progressbar.usage-bar progress { background-color: #D97757; }
.usage-panel progressbar.usage-bar.usage-sev-warning progress { background-color: #e5a50a; }
.usage-panel progressbar.usage-bar.usage-sev-critical progress { background-color: #e01b24; }

/* chat-session tab: streaming bubbles + tool chips */
.chat-bubble {
  padding: 8px 12px;
  border-radius: 14px;
}
.chat-user {
  background-color: #D97757;
  color: white;
}
.chat-assistant {
  background-color: alpha(currentColor, 0.08);
}
.chat-tool {
  font-size: 0.85em;
  opacity: 0.6;
  padding: 2px 4px;
}
/* a chip that knows its file: clickable, reads as a link */
.chat-tool-link {
  opacity: 0.8;
  text-decoration-line: underline;
}

/* file-tree rows for dotfiles and gitignored entries: still there, still
   openable, but visibly not part of the project's real content. On the row's
   content box, so the icon's file-type color dims with the label instead of
   staying at full strength next to faded text. */
.filetree-dim {
  opacity: 0.55;
}

/* git page: the diff view under a one-row header (branch, breadcrumb) */
.git-header {
  padding: 4px 10px;
}
.git-breadcrumb {
  opacity: 0.7;
}
/* the commit card over the diff (commitcard.py): a .pr-card with the
   diff column's side margins, scrolling on its own past its cap */
.git-commit-card {
  margin: 6px 10px 4px 10px;
}
/* the in-progress bar over the diff (gitoperation.py): a half-finished
   rebase / merge / cherry-pick / revert with its Continue and Abort */
.git-operation-bar {
  margin: 6px 10px 4px 10px;
}
.git-commit-card-scroller > scrollbar {
  margin-right: 2px;
}
/* the git page's native sidebar: the commits list over the files list, the
   action row under them. Rows are navigation-sidebar rows; the loaded
   commit and the file the view is on carry a tint of the accent, a
   branch header whose group holds the loaded row is bold. */
.git-sidebar row {
  padding: 2px 6px;
  min-height: 22px;
}
.git-sidebar .git-section {
  padding: 6px 8px 2px 8px;
}
/* The CONFLICTS heading of a half-finished operation's unmerged paths. */
.git-sidebar .git-section-conflicts label {
  color: @warning_color;
  opacity: 1;
}
.git-commit-abbrev,
.git-file-code,
.git-file-counts,
.git-row-mark,
.git-unpushed {
  font-family: monospace;
}
.git-file-counts {
  font-size: 90%;
}
/* the files filter: a margin keeps the entry off the paned handle above
   it and the list below, so the divider stays visible and grabbable */
.git-files-filter {
  margin: 6px 6px 4px 6px;
}
.git-row-loaded,
.git-file-selected {
  background-color: alpha(@accent_bg_color, 0.18);
}
.git-group-loaded .git-group-header {
  font-weight: bold;
}
.git-group-caret {
  padding: 0px;
  min-width: 16px;
  min-height: 16px;
}
.git-actions {
  padding: 4px 4px;
}
.git-actions flowboxchild {
  padding: 0px;
}
.git-actions button {
  padding: 2px 8px;
  min-height: 24px;
}
/* the native diff view (diffview.py): one .git-file card per file (a
   bordered card, so a file boundary reads apart from a hunk boundary), its
   header row, then .git-gap rows and .git-hunk sections. A hunk wears a
   rail down its left edge; the focused one's rail is the accent. The
   hunk header is the @@ line and the staging buttons. The pinned
   header floats over the top of the scroll, so it paints its own ground. */
.git-file {
  padding: 4px 6px 6px 6px;
  border-radius: 8px;
  border: 1px solid alpha(currentColor, 0.2);
  background-color: alpha(currentColor, 0.04);
}
.git-file-header {
  min-height: 28px;
}
.git-file-path {
  font-weight: bold;
}
.git-file-badge {
  padding: 0px 6px;
  border-radius: 99px;
  background-color: alpha(currentColor, 0.1);
}
.git-file-body {
  margin-top: 2px;
}
.git-hunk {
  border-left: 3px solid alpha(currentColor, 0.15);
  border-radius: 4px;
  margin: 2px 0px;
}
.git-hunk-focused {
  border-left-color: @accent_bg_color;
}
.git-hunk-header {
  padding: 2px 8px;
  min-height: 24px;
  background-color: alpha(currentColor, 0.06);
}
.git-hunk-ranges,
.git-hunk-context {
  font-family: monospace;
  font-size: 90%;
}
.git-hunk-ranges {
  opacity: 0.8;
}
/* the headers' staging buttons: always there (keyboard and touch find
   them), lifted to full opacity while the pointer is over their file or
   hunk, or the keyboard is in it (Sublime's hover reveal as a lift). */
.git-hunk-actions button,
.git-file-actions button {
  padding: 0px 8px;
  min-height: 22px;
  opacity: 0.55;
  transition: opacity 120ms ease-out;
}
.git-hunk:hover .git-hunk-actions button,
.git-hunk-focused .git-hunk-actions button,
.git-file:hover > .git-file-header .git-file-actions button,
.git-pinned-header:hover .git-file-actions button,
.git-hunk-actions button:hover,
.git-file-actions button:hover,
.git-hunk-actions button:focus,
.git-file-actions button:focus {
  opacity: 1;
}
.git-hunk-text,
.git-gap-text {
  padding: 2px 0px;
}
/* an expanded gap's context sits outside the hunk's rail: the rail's width
   as a margin, so its code starts where the hunks' does. */
.git-gap-context {
  margin-left: 3px;
}
/* the note cards under a hunk: a soft card per note, the agent's with
   the accent rail, the editor a framed text box. */
.git-hunk-notes {
  padding: 4px 8px 6px 8px;
}
.git-note {
  padding: 6px 8px;
  border-radius: 6px;
  border-left: 3px solid alpha(currentColor, 0.25);
  background-color: alpha(currentColor, 0.05);
}
.git-note-agent {
  border-left-color: @accent_bg_color;
}
.git-note-header button.caption {
  padding: 0px 6px;
  min-height: 20px;
}
.git-note-editor-frame {
  border: 1px solid alpha(currentColor, 0.2);
  border-radius: 6px;
}
.git-note-editor {
  background-color: @view_bg_color;
  color: @view_fg_color;
}
.git-gap {
  padding: 0px 8px;
  min-height: 22px;
}
/* the gap's one button, a flat icon on the left. */
.git-gap-button {
  padding: 0px 6px;
  min-height: 20px;
  min-width: 20px;
}
.git-pinned-header {
  padding: 4px 12px;
  min-height: 28px;
  background-color: @window_bg_color;
  border-bottom: 1px solid alpha(currentColor, 0.15);
}

/* native PR view panel page: header, conversation cards, label pills */
.pr-view-header {
  padding: 6px 10px;
}
.pr-view-title {
  font-weight: bold;
}
/* the view switcher and, at its end, the state's own actions: the header's
   own side padding, and enough under the row to keep it off the content */
.pr-view-switcher {
  padding: 0px 10px 6px 10px;
}
/* the stack rail down the PR page's left edge (prstackrail): one node per
   PR of the stack, the page's own highlighted, a line between each */
.pr-stack-rail {
  border-right: 1px solid alpha(currentColor, 0.1);
  padding: 8px 0px;
}
.pr-stack-node {
  border-radius: 9px;
  padding: 2px;
}
.pr-stack-node.pr-stack-current {
  background-color: alpha(@accent_bg_color, 0.22);
  box-shadow: inset 0 0 0 1.5px @accent_bg_color;
}
.pr-stack-node.pr-stack-current .pr-stack-number {
  font-weight: bold;
}
.pr-stack-link {
  background-color: alpha(currentColor, 0.2);
}
.pr-card {
  padding: 8px 10px;
  border-radius: 10px;
  background-color: alpha(currentColor, 0.06);
}
.pr-label-pill {
  padding: 0px 8px;
  border-radius: 99px;
  background-color: alpha(currentColor, 0.12);
}
/* the window's service and this window run different Collins versions
   (MainWindow.sync_version_banner): orange, so it reads apart from the
   accent-tinted reconnect banner below it */
banner.version-mismatch > revealer > widget {
  background-color: #c64600;
  color: #ffffff;
}
banner.version-mismatch > revealer > widget button {
  color: #ffffff;
  background-color: alpha(#ffffff, 0.18);
}
/* the couldn't-load banner: content stays visible underneath, so this only
   has to read as a note, not an error page */
.pr-view-banner {
  margin: 10px 10px 0px 10px;
  padding: 6px 10px;
  border-radius: 8px;
  background-color: alpha(currentColor, 0.08);
}
.pr-check-row {
  padding: 2px 6px;
  min-height: 26px;
}
/* an image a PR body embeds, rendered in place (bodyimages.py). The
   hairline frame is on the slot rather than the picture: it hugs the
   picture either way, and while the download runs (or after it failed) the
   same frame reads as the place the picture is going. */
.pr-body-image {
  border: 1px solid alpha(currentColor, 0.15);
  border-radius: 6px;
}
.pr-body-image-standin {
  padding: 6px 10px;
}
/* the Files view's per-file sections: a quieter card than .pr-card, since a
   built diff buffer brings its own scheme-colored background on top */
.pr-file-section {
  padding: 6px 8px;
  border-radius: 8px;
  background-color: alpha(currentColor, 0.04);
}
.pr-file-path {
  font-weight: bold;
}
/* a changed image, drawn instead of its patch (prfileimages.py). The frame
   is a body image's; the checkerboard under it is what an icon needs to be
   seen at all: most of what a PR changes here is a transparent PNG or SVG,
   and a white glyph on nothing is invisible on a dark panel (a black one on
   a light panel). Fixed greys rather than theme colors, for the same
   reason - the point is a ground that neither theme can swallow. */
.pr-file-image {
  border: 1px solid alpha(currentColor, 0.15);
  border-radius: 6px;
  padding: 4px;
  background-color: #f0f0f0;
  background-image:
    linear-gradient(45deg, #cfcfcf 25%, transparent 25%, transparent 75%, #cfcfcf 75%),
    linear-gradient(45deg, #cfcfcf 25%, transparent 25%, transparent 75%, #cfcfcf 75%);
  background-size: 16px 16px;
  background-position: 0 0, 8px 8px;
}
.pr-file-image-standin {
  padding: 6px 10px;
}
/* markdown blocks in a PR body (mdwidgets.py): a quote is its children
   behind a left bar, an alert the same with a title row; list glyphs sit
   in their own column ahead of the item's content; a table is a grid of
   cell labels in a hairline frame, the header row underlined, each cell
   padded rather than spaced so the lines run unbroken. */
.pr-md-quote {
  border-left: 3px solid alpha(currentColor, 0.25);
  padding-left: 10px;
}
/* an alert (> [!NOTE] and kin): the bar and the icon-and-title row take
   the kind's color. A note is the accent; the other four kinds follow the
   light/dark palette in _SCHEME_CSS. */
.pr-md-alert-note { border-left-color: @accent_color; }
.pr-md-alert-note > .pr-md-alert-head { color: @accent_color; }
.pr-md-alert-head { margin-bottom: 2px; }
/* a <details> expander: its body indented under the summary */
.pr-md-details-body {
  margin-left: 18px;
  margin-top: 4px;
}
.pr-md-glyph {
  min-width: 14px;
}
.pr-md-table {
  border: 1px solid alpha(currentColor, 0.15);
  border-radius: 6px;
}
.pr-md-th, .pr-md-td {
  padding: 4px 10px;
}
.pr-md-th {
  font-weight: bold;
  border-bottom: 1px solid alpha(currentColor, 0.25);
}
/* a code block: a GtkSource view in a sideways-only scroller, framed like
   a table so the scheme's background reads as a block of its own. */
.pr-md-code-scroller {
  border: 1px solid alpha(currentColor, 0.15);
  border-radius: 6px;
}
/* the "Copied to clipboard" pill a right-click on a code block shows for
   a beat, over the block's top right corner (an .osd label) */
.pr-md-copied {
  padding: 2px 8px;
  margin: 6px;
  border-radius: 6px;
}
"""


# Colors that must follow the light/dark scheme, keyed by "is dark". GTK CSS has
# no working prefers-color-scheme query, so these are re-applied from a second
# provider whenever the effective scheme flips (see _apply_scheme_css).
#
# The footer's PR marks use GitHub's own pairs of shades, so a merged PR or a
# red build reads here exactly as it does on the PR page, in either theme.
_SCHEME_CSS = """
.pr-merged { color: %(merged_purple)s; }
/* GitHub's open-PR green is its checks-passed green, so the open base icon
   shares the shade; a draft (and a PR nothing is known about) takes GitHub's
   muted grey; a closed PR and the conflict badge both share the failed red —
   on GitHub a closed PR is that same danger red, and either of the other two
   blocks the merge; the unresolved-comments badge borrows the pending yellow —
   attention-colored, but nothing is broken, someone just has the last word. */
.pr-open { color: %(passed_green)s; }
.pr-draft { color: %(draft_grey)s; }
.pr-closed { color: %(failed_red)s; }
.pr-conflict { color: %(failed_red)s; }
.pr-unresolved { color: %(pending_yellow)s; }
.pr-checks-passed { color: %(passed_green)s; }
.pr-checks-failed { color: %(failed_red)s; }
.pr-checks-pending { color: %(pending_yellow)s; }
/* A PR body's alerts (mdwidgets._quote) borrow the same shades: a tip is
   the passed green, a warning the pending yellow, a caution the failed
   red, an important the merged purple; the note is the accent, in the
   static stylesheet. The bar and the icon-and-title row share the color. */
.pr-md-alert-tip { border-left-color: %(passed_green)s; }
.pr-md-alert-tip > .pr-md-alert-head { color: %(passed_green)s; }
.pr-md-alert-warning { border-left-color: %(pending_yellow)s; }
.pr-md-alert-warning > .pr-md-alert-head { color: %(pending_yellow)s; }
.pr-md-alert-caution { border-left-color: %(failed_red)s; }
.pr-md-alert-caution > .pr-md-alert-head { color: %(failed_red)s; }
.pr-md-alert-important { border-left-color: %(merged_purple)s; }
.pr-md-alert-important > .pr-md-alert-head { color: %(merged_purple)s; }

/* The PR panel's merge buttons — the immediate merge and auto-merge both — in
   GitHub's own primary green rather than the accent: the button that lands a
   branch is green on the PR page itself, and the bar only ever shows one
   recommended action at a time, so nothing else in the header is competing for
   the eye. The hover and pressed shades are GitHub's pairs too; disabled is the
   merge running (see prview's _ActionBar), where the button holds its color
   while the spinner takes its word.

   The second selector is the dialog those buttons ask through: a merge is
   confirmed before it goes ahead, and the question is answered in the color it
   was asked in rather than handing the merge back to the accent halfway
   (practions.MERGE_CONFIRM_CSS, which dialogs.confirm_dialog puts on the
   dialog). It reaches the confirming button through the appearance class Adw
   gave it — AlertDialog exposes no API for its buttons — so it lands on that
   one and never on Cancel, which carries no class at all. */
.pr-merge-action,
.pr-merge-confirm button.suggested-action {
  background-color: %(merge_green)s;
  color: #ffffff;
}
.pr-merge-action:hover,
.pr-merge-confirm button.suggested-action:hover {
  background-color: %(merge_green_hover)s;
}
.pr-merge-action:active,
.pr-merge-confirm button.suggested-action:active {
  background-color: %(merge_green_active)s;
}
.pr-merge-action:disabled,
.pr-merge-confirm button.suggested-action:disabled {
  background-color: alpha(%(merge_green)s, 0.5);
  color: alpha(#ffffff, 0.6);
}

/* the file tree's file-type icon palette (see filetypes.py for the mapping).
   Hues from VS Code's Seti icon theme, which is built for dark backgrounds;
   the light shades are the same hues pulled down far enough to read on
   white, most borrowed from GitHub's light palette for the overlaps. */
.ft-blue { color: %(ft_blue)s; }
.ft-yellow { color: %(ft_yellow)s; }
.ft-orange { color: %(ft_orange)s; }
.ft-green { color: %(ft_green)s; }
.ft-red { color: %(ft_red)s; }
.ft-purple { color: %(ft_purple)s; }
.ft-pink { color: %(ft_pink)s; }
.ft-grey { color: %(ft_grey)s; }
"""
# The mark shades themselves live in prmenu.MARK_COLORS (the rasterized tab
# mark reads them without CSS); the merge buttons' greens are only ever CSS.
_MARK_COLORS = {
    False: {  # light
        **prmenu.MARK_COLORS[False],
        "merge_green": "#1f883d",
        "merge_green_hover": "#1a7f37",
        "merge_green_active": "#187733",
    },
    True: {  # dark
        **prmenu.MARK_COLORS[True],
        "merge_green": "#238636",
        "merge_green_hover": "#2ea043",
        "merge_green_active": "#1f7a33",
    },
}
# The file-type icon palette, same keying. The dark shades are Seti's own
# (VS Code's default file-icon theme); each light shade is the same hue,
# darkened to hold contrast on a white sidebar.
_FILETYPE_COLORS = {
    False: {  # light
        "ft_blue": "#1a7aa8",
        "ft_yellow": "#9e6a03",
        "ft_orange": "#bc4c00",
        "ft_green": "#2da44e",
        "ft_red": "#cf222e",
        "ft_purple": "#8250df",
        "ft_pink": "#bf3989",
        "ft_grey": "#59636e",
    },
    True: {  # dark
        "ft_blue": "#519aba",
        "ft_yellow": "#cbcb41",
        "ft_orange": "#e37933",
        "ft_green": "#8dc149",
        "ft_red": "#cc3e44",
        "ft_purple": "#a074c4",
        "ft_pink": "#f55385",
        "ft_grey": "#9198a1",
    },
}


def apply_gtk_settings() -> None:
    """The GTK-wide switches this app runs with, on the default display.

    Selectable labels don't select themselves on focus. GtkLabel's default
    is to select every character it holds whenever the keyboard reaches it
    by any route but a click — Tab, a tab switch handing a page its last
    focus back, GTK re-placing a focus whose widget was just unparented —
    which is how the PR page's description kept turning up highlighted with
    nobody having selected anything (see prview's `_park_focus` for the
    rebuild half of that). Nothing here wants the old behaviour: the labels
    that are selectable (the PR page's title and bodies, a chat bubble, the
    session view's detail body) are selectable so a mouse can copy out of
    them, and a click still selects exactly what was dragged over.
    """
    Gtk.Settings.get_default().set_property("gtk-label-select-on-focus", False)


class App(Adw.Application):
    def __init__(self) -> None:
        # COLLINS_APP_ID lets a demo instance run alongside the real one (for screenshots).
        super().__init__(application_id=os.environ.get("COLLINS_APP_ID") or APP_ID)
        # The session of a click that came with no service to ask, gone to on
        # the next connect (`focus_session_id`).
        self._focus_owed = ""
        # A pip/pipx install runs no post-install script, so there is nothing
        # to put Collins in the app grid the way data/install.sh and the
        # packages do. Registering the flag here (rather than reading sys.argv)
        # is what gets it into `collins --help` alongside GApplication's own.
        self.add_main_option(
            "install-desktop",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            _("Install the desktop entry, app icon and metainfo for the current user"),
            None,
        )
        # `--connect NAME` (split-service spec §3.24, PR-3.1): the connection
        # to open, by its name in the connect dialog's list; "local" is the
        # service on this machine. A running instance switches to it.
        self.add_main_option(
            "connect",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.STRING,
            _("Connect to a saved connection by name (\"local\" for this computer)"),
            "NAME",
        )
        self._connect_request: str | None = None

    def do_handle_local_options(self, options: GLib.VariantDict) -> int:
        """Handle --install-desktop here in the local process, and exit.

        Returning a non-negative value is how a GApplication says "done, exit
        with this code" before anything registers or activates — no display is
        touched, so this works over ssh and on a machine with no session.

        `--connect NAME` is kept for `_start_service` when this process
        becomes the primary instance, and handed to the running one as its
        `connect` action otherwise (the GApplication idiom: register here,
        and `get_is_remote` says which this process is).
        """
        if options.contains("install-desktop"):
            return desktopentry.install_cli()
        name = options.lookup_value("connect", GLib.VariantType("s"))
        if name is not None:
            self._connect_request = name.get_string()
            try:
                self.register(None)
            except GLib.Error as exc:
                log.warning("could not register the application: %s", exc)
                return -1
            if self.get_is_remote():
                self.activate_action("connect", GLib.Variant.new_string(self._connect_request))
                return 0
        return -1

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        # The debug build runs out of a source checkout; note which commit —
        # and whether the tree was dirty — now, so the About dialog reports
        # the launch-time state.
        if is_debug_app_id(self.get_application_id()):
            buildinfo.capture()
        display = Gdk.Display.get_default()
        provider = Gtk.CssProvider()
        provider.load_from_data(_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        if (icon_root := _icon_root()) is not None:
            # Ahead of the system theme, not behind it (which is all
            # add_search_path can do): a machine that ran data/install.sh
            # months ago has copies of these icons under ~/.local/share and
            # /usr/share, and those directories are searched first, so the
            # running copy would render whatever artwork was current back
            # then.
            # Silently, and often not as a missing icon: an old stroked
            # symbolic still resolves, and GTK's recolor — fill:!important on
            # every rect/circle/path, stroke untouched — turns it into a
            # silhouette or into nothing at all. The icons that ship with the
            # code being run — this checkout's, or this wheel's — win.
            theme = Gtk.IconTheme.get_for_display(display)
            theme.set_search_path([str(icon_root), *theme.get_search_path()])

        # No tooltips from the UI behind an open menu (see tooltipmute).
        tooltipmute.install()
        apply_gtk_settings()

        # Scheme-dependent colors ride in their own provider so a light/dark
        # flip only reloads these few rules, never the stylesheet above.
        self._scheme_provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(
            display, self._scheme_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        style = Adw.StyleManager.get_default()
        style.connect("notify::dark", lambda *_: self._apply_scheme_css())
        self._apply_scheme_css()

        # Caffeine Mode: non-None while we hold a sleep/idle inhibitor.
        # The live toggle is deliberately not persisted — a restart must
        # never silently keep the machine awake unless the user explicitly
        # opted in via the caffeine_on_launch setting.
        self._caffeine_cookie: int | None = None
        # The flags that cookie was taken under, so a settings change can tell
        # whether the inhibitor it's holding is still the right one.
        self._caffeine_flags_held: Gtk.ApplicationInhibitFlags | None = None
        # The optional shut-off timer: when it's running, a monotonic deadline
        # (µs) and the once-a-second source that both drives every window's
        # countdown and turns Caffeine Mode off on reaching it.
        self._caffeine_deadline: int | None = None
        self._caffeine_tick: int | None = None
        # The duration key Caffeine Mode was turned on under, set only for the
        # one option whose deadline isn't a fixed span: Until idle (see
        # _follow_activity). For that mode this is the on-flag itself — it
        # outlives the inhibitor across a doze, when the cookie is dropped but
        # the mode keeps watching — and only turning the mode off clears it.
        self._caffeine_mode: str | None = None

        # The service is its own process (the split-service spec, §3.20,
        # PR-1.12b): `collins-service`, found or started by the connection
        # manager, owns state.json and the session store. main() builds a
        # throwaway AppState with migrate=True so that i18n reads
        # `language` (a device key) off the merged view before any GTK
        # object exists; the service's own AppState commits the split when
        # it finds an unsplit file.
        #
        # `collins --connect NAME` reaching this instance (§3.24) is taken
        # from here on: the first connect to a remote runs the main context
        # under its connecting dialog, so a second launch's request can come
        # before startup is over, and is then kept for after it
        # (`_on_connect_action`).
        self._startup_connect: str | None = None
        self._starting = True
        connect_action = Gio.SimpleAction.new("connect", GLib.VariantType("s"))
        connect_action.connect("activate", self._on_connect_action)
        self.add_action(connect_action)
        self._start_service()
        # The client's side of it: the link's two channels, the mirrors of
        # the store and the state on it (remotestore, remotestate), filled
        # by the subscribe snapshot. Everything in the UI reads and writes
        # through these two: `app.state` and `app.store` keep their names.
        self._start_service_client()
        apply_color_scheme(self.state.get_setting("color_scheme"))

        self._start_session_tools()

        focus = Gio.SimpleAction.new("focus-session", GLib.VariantType("s"))
        focus.connect("activate", self._on_focus_session)
        self.add_action(focus)

        new_window = Gio.SimpleAction.new("new-window", None)
        new_window.connect("activate", lambda *_: self._new_window())
        self.add_action(new_window)

        self._starting = False
        if self._startup_connect is not None:
            # Asked while the first connect ran: switched once the window is up.
            request = GLib.Variant.new_string(self._startup_connect)
            self._startup_connect = None
            GLib.idle_add(
                lambda: (self._on_connect_action(None, request), GLib.SOURCE_REMOVE)[1],
                priority=GLib.PRIORITY_DEFAULT,
            )

        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.quit_all_windows())
        self.add_action(quit_action)
        # The accelerators for both, and every window's, come from the
        # keybindings catalogue with the user's overrides applied.
        self.apply_keybindings()

        # The status icon's "give me my app back", as an action, so anything
        # that isn't the icon — the first-hide notification, today — can offer
        # the same full restore rather than presenting a single window.
        show_windows = Gio.SimpleAction.new("show-windows", None)
        show_windows.connect("activate", lambda *_: self._present_main_window())
        self.add_action(show_windows)

        # The update notification's click, away from Collins: the desktop
        # notification carries the release page's URL, and the action opens
        # it and reads the row (see _on_open_update).
        open_update = Gio.SimpleAction.new("open-update", GLib.VariantType("s"))
        open_update.connect("activate", self._on_open_update)
        self.add_action(open_update)

        # The same for the notification about archived sessions that run on.
        stop_archived = Gio.SimpleAction.new("stop-archived-running", None)
        stop_archived.connect("activate", self._on_stop_archived_running)
        self.add_action(stop_archived)

        # Every notification Collins has raised, and the badges' number (see
        # notifycenter). One per app, shared by every window, loaded from and
        # written back to state.json through the listener below — connected
        # first, so the list is on disk before anything paints it. Windows
        # (their bells, once they have them) subscribe through
        # notification_center.connect themselves; the App holds no list of
        # them.
        # The service's history, mirrored (remotenotify): filled by the
        # subscribe snapshot in _start_service_client, kept by its events.
        # The keys with an unread row standing, as of the last change — the
        # desktop notifications still speaking for something (see
        # _on_notifications_changed). Taken before the listener connects, so
        # the first change has a baseline to differ from.
        self._unread_sessions = self.notification_center.unread_sessions()
        self._unread_web = self.notification_center.unread_of_kind(notifycenter.KIND_WEB)
        # Whether an update's desktop notification is up, for the withdraw
        # when its row is read (the update has no session key to be
        # withdrawn under; see _on_notifications_changed).
        self._update_desktop_sent = False
        # The same for the one about archived sessions that run on.
        self._archived_desktop_sent = False
        self.notification_center.connect(self._on_notifications_changed)

        self._status_icon: statusicon.StatusIcon | None = None
        self._status_icon_source: int | None = None
        # The tray host's activation token for the action it is about to
        # dispatch; spent by the next _present. See StatusIcon._dispatch.
        self._activation_token = ""
        self.connect("window-added", lambda *_: self.refresh_status_icon())
        self.connect("window-removed", lambda *_: self.refresh_status_icon())
        self.store.connect("refreshed", self._on_store_refreshed)
        # The badge's own edges: set_unread and set_busy announce every actual
        # flip, so the count no longer leans on each caller remembering to
        # notify — both feed the center's synthetic row (_sync_green). The
        # placeholder half arrives through MainWindow._sync_placeholder_green
        # instead — those flags live in a sidebar, not the store.
        self.store.connect("unread-changed", self._on_unread_changed)
        self.store.connect("busy-changed", self._on_busy_changed)
        self.store.connect("archived", self._on_session_archived)
        # A session running with no tab is in the icon's menu and counts: the
        # tabs' own edges (MainWindow._notify_tray) say nothing of it. Heard
        # too for one with no id yet, which has no row in the store.
        self.store.connect("running-changed", self._on_running_changed)
        # An update row for a version this launch is running (or newer)
        # is news no longer: the user installed it. Dropped before anything
        # paints the history — and after the status icon's fields above,
        # which the center's listener reaches through refresh_status_icon.
        updatecheck.retire(self.notification_center)
        # Whether a tray host is on the bus, followed live from launch so the
        # close confirmation can pick its default response without a
        # synchronous bus round trip on the close path (see _confirm_quit).
        # Watched here rather than read off the StatusIcon: the icon only
        # exists when its setting is on and the app id is a real one.
        self._tray_host_present = False
        self._tray_host_watch = statusicon.watch_availability(
            self._on_tray_host_changed
        )
        self.apply_status_icon_setting()

    def _on_unread_changed(self, _store, session_id: str, unread: bool) -> None:
        """A row's unread flag moved: repaint the badge, and when the flag
        goes *off*, take down the desktop notification that raised it.

        The two are one request seen twice. `notify_user` posts a banner under
        the session's own id and flags its rows in the same breath (see
        MainWindow.notify_session), so the flag coming off says the request
        has been answered — the user is at the tab, or the tab is gone
        (_sync_status), or the session has been put away (the store's
        _put_away). None of those leave the banner anything to say.

        Leaving it standing is not free, which is why this is not the
        desktop's business to tidy: a desktop that counts an app's standing
        notifications badges the launcher icon with the total (Ubuntu Dock
        does), so a banner nobody dismissed by hand reads as a number Collins
        is claiming — one that answers to nothing in the app, survives the
        session it spoke for, and can only climb.

        Withdrawing a notification that was never posted, or that the desktop
        has already dismissed, is a no-op — so this needs no memory of which
        sessions have banners up.

        The badge repaints through the center: the synthetic row this edge
        sets or removes announces itself, and the icon hangs off that (see
        _on_notifications_changed).
        """
        self._sync_green(session_id)
        if session_id and not unread:
            self.withdraw_notification(session_id)

    def _on_busy_changed(self, _store, session_id: str, _busy: bool) -> None:
        """A row's busy flag moved: the flag it may be carrying underneath
        counts only while the pole is off (see _sync_green)."""
        self._sync_green(session_id)

    def _sync_green(self, session_id: str) -> None:
        """Tell the center whether a session's row is green right now — the
        sidebar's pulse, which is the synthetic "finished" row's whole reason
        to exist (see notifycenter.NotificationCenter.set_green).

        Green is unread *and not working*, exactly traymodel.session_marker's
        answer, asked through it so the badge and the menu's per-row marks
        can never disagree: a flagged session that goes back to work is
        showing the barber pole, not the pulse, and is no longer waiting for
        anyone; its flag stays put and the row comes back the moment the turn
        ends. Both edges land here (unread-changed and busy-changed), and
        set_green is a no-op when nothing moves, so re-asserting on either is
        free.

        A row coming *back* that way is announced by nobody: the window
        announces a raised green only while it is raising it for a finish it
        counted (MainWindow._owing_announcement, checked in its
        _announce_finished). The CLI's idle repaints blip the pole for a
        couple of seconds every so often, and a blip's end re-raising a
        standing flag is not a second finish — the row re-enters the center
        so the badge and the history keep their meaning, and that is all.

        A session the store has no item for is not green: the flag lives on
        the item, so there is nothing left to be on.

        Rows, not tabs. The badge used to be counted off MainWindow's
        tray_sessions — one per open tab with a store item — and this counts
        one per flagged row instead, which is the sidebar's pulses exactly
        and the old number almost always. They differ where a row stands in
        for a tab it doesn't own (store.rows_representing): a tab attached
        to a /bg fork the store never discovered is keyed by the fork's id,
        which has no item, so the tab list skipped it while the row it forked
        from pulsed on with nobody counting; here the pulse is the count. The
        same goes for a legacy fork chain drawn with "Show archived sessions"
        on, where a finish pulses both the moved row and its fork's and the
        badge reads two for one tab — two pulses, two rows.
        """
        item = self.store.get_item(session_id) if session_id else None
        if item is None:
            self.notification_center.set_green(session_id, False)
            return
        marker = traymodel.session_marker(
            traymodel.TraySession(session_id=session_id, busy=item.busy, unread=item.unread)
        )
        green = marker == traymodel.MARKER_UNREAD
        raised = self.notification_center.set_green(
            session_id,
            green,
            title=item.display_name,
            project=item.session.project_name,
        )
        if raised and green:
            self._announce_finished(session_id)

    def _announce_finished(self, session_id: str) -> None:
        """A synthetic row just came up: hand it to the window holding the
        session's tab, which sends it out the way a `notify_user` message
        goes — a card, the sound, a desktop notification — when the
        *Announce finished runs* setting says to (MainWindow.announce_finished).

        The row's own edge is the one place a finish is announced from, so
        the row and its announcement can't disagree about whether there was
        one: the announcement rides the row into being, and the flag that
        raised the row is what the card and the banner speak for. A session
        no window has a tab for (it runs detached) is announced by the main
        window; a click on it opens the session."""
        for window in self.get_windows():
            if isinstance(window, MainWindow) and window.announce_finished(session_id):
                return
        window = self._main_window()
        if window is not None:
            window.announce_finished_unshown(session_id)

    def _on_running_changed(self, _store, _session_id: str) -> None:
        # A lent pty may have just got the session id that says it was put away,
        # or the one the network was left on for.
        self.reach_memory.follow()
        self.withdraw_put_away()
        self.refresh_status_icon()

    def _on_store_refreshed(self, _store, _order_changed: bool) -> None:
        """The list was rescanned: a session whose item went away without its
        flag being cleared first (a transcript deleted from under a tab, say)
        must not leave its synthetic row standing — the flag it stood for is
        gone with the item, and a badge counting it would answer to nothing.
        A placeholder's key never has an item; its row stands as long as some
        window's sidebar still has the placeholder (see
        MainWindow._sync_placeholder_green, which takes it down otherwise)."""
        windows = [w for w in self.get_windows() if isinstance(w, MainWindow)]
        for key in self.notification_center.green_sessions():
            if self.store.get_item(key) is not None:
                continue
            if any(window.has_placeholder(key) for window in windows):
                continue
            self.notification_center.set_green(key, False)
        self.reach_memory.follow()
        self.withdraw_put_away()
        self.refresh_status_icon()

    def _on_notifications_changed(self) -> None:
        """The center moved: write the list back (the state skips the write
        when the persisted rows didn't change, which a synthetic row's coming
        or going never does), repaint the badge, which is idle-coalesced, and
        take down the desktop notification of every session that has no
        unread row left.

        The last is _on_unread_changed's rule seen from the history's side.
        A desktop notification speaks for the rows posted with it — a
        message's, a bell's, a finished run's synthetic one — and it is
        answered when nothing of that session is waiting any more: the user
        went to the tab (which reads the rows), or said so in the sheet
        (*Mark read*, *Mark all read*, *Remove*, *Clear*). A bell's
        notification has no flag beside it, so without this a bell read from
        the sheet would stand on the desktop until dismissed by hand — the
        standing-notification badge _on_unread_changed exists to prevent.
        A placeholder's key gets the same treatment, which nothing in the
        store's edges covers: its synthetic row leaving (the tab visited, or
        the handoff to the session's own row) is the moment. Withdrawing a
        notification that was never sent is a no-op, so the set needs no
        memory of which keys have one up.
        """
        unread = self.notification_center.unread_sessions()
        for key in self._unread_sessions - unread:
            self.withdraw_notification(key)
        self._unread_sessions = unread
        # A web row's is sent under the row's own id.
        unread_web = self.notification_center.unread_of_kind(notifycenter.KIND_WEB)
        for row_id in self._unread_web - unread_web:
            self.withdraw_notification(row_id)
        self._unread_web = unread_web
        # The update's notification has no session key: it comes down when
        # no unread update row is left — clicked, read, removed or cleared.
        if self._update_desktop_sent and not self.notification_center.has_unread_kind(
            notifycenter.KIND_UPDATE
        ):
            self._update_desktop_sent = False
            self.withdraw_notification(updatecheck.DESKTOP_KEY)
        if self._archived_desktop_sent and not self.notification_center.has_unread_kind(
            notifycenter.KIND_ARCHIVED_RUNNING
        ):
            self._archived_desktop_sent = False
            self.withdraw_notification(ARCHIVED_RUNNING_KEY)
        self.refresh_status_icon()

    def _on_session_archived(self, _store, session_id: str) -> None:
        """A session was put away: read every notification it has in the
        history, drop any card still up for it, and take down the desktop
        notification it left standing, if it left one.

        Archiving is "done with this": whatever the session was still asking
        of the user goes out of sight with it — the store's _put_away takes
        the sidebar flag off, and its message and bell rows are read here
        the same way visiting the tab reads them (MainWindow._clear_unread).
        Otherwise the bell and the badge keep counting a session with
        nowhere left to click. The desktop notification comes down with the
        rows through _on_notifications_changed when the session's last
        unread row goes; the explicit withdraw covers the case the rows
        can't: `notify_user` posts under a session id the store hasn't
        discovered yet, so there may be a banner with no row and no flag
        beside it. A banner whose click would land on a row that is no
        longer in the list is exactly the dead end the flag was."""
        if not session_id:
            return
        # Nor is it lent the network when an Undo brings it back.
        self.reach_memory.forget_session(session_id)
        self.notification_center.mark_session_read(session_id)
        for window in self.get_windows():
            if isinstance(window, MainWindow):
                window.notify_cards.dismiss_session(session_id)
        self.withdraw_notification(session_id)
        self.withdraw_put_away(session_id)

    def _on_tray_host_changed(self, present: bool) -> None:
        self._tray_host_present = present

    @property
    def tray_host_present(self) -> bool:
        """The cached answer to "can a status icon appear right now?".

        False until the watch's first callback lands (a main-loop turn after
        launch) — the safe direction: the close dialog then defaults to Exit
        Sessions rather than to hiding behind an icon that may not exist.
        """
        return self._tray_host_present

    # -- quitting ------------------------------------------------------------

    def apply_keybindings(self) -> None:
        """Put the "keybindings" setting into force everywhere: the
        application accelerator table, every window's shortcut controller,
        and the hint the tooltips quote. Called at launch and after the
        Keyboard Bindings dialog saves."""
        custom = self.state.get_setting(keybindings.SETTING)
        keybindings.set_current(custom)
        keymap.apply_app_accels(self, custom)
        for window in self.get_windows():
            if isinstance(window, MainWindow):  # editor windows have no win.* chords
                window.reinstall_shortcuts()

    def quit_all_windows(self, detach: bool = False) -> None:
        """app.quit: close every main window the way its own close button
        would. A tray menu without a Quit item is a trap, and this is the one
        place that offers it while no window is on screen.

        Deliberately not Gio.Application.quit(), which would tear the process
        down with running agents and unsaved buffers still in it: each window
        gets its usual close request, so the Save Changes? and active-sessions
        dialogs still appear, and cancelling one leaves that window open.

        Through request_quit rather than close(): with hiding on
        (quit_with_running_sessions = "hide") a plain close would hide the
        window instead of quitting — and a window already hidden gets its
        questions too, presented first (dialogs._present unhides it).

        *detach* is the status icon's Quit: no running-sessions question,
        whatever quit_with_running_sessions says — every session detaches and
        keeps running in the service, so there is nothing to kill. Unsaved
        editor buffers are still asked about.

        A pending activation token (the status icon's click) is spent on a
        window on screen first, or GNOME's busy pointer outlives the quit by
        fifteen seconds (_spend_quit_token). With every window hidden the
        front one is shown to take it, and the windows close once it has
        painted its first frame, a second at most (_after_first_frame).
        """
        token, self._activation_token = self._activation_token, ""
        windows = [w for w in self.get_windows() if isinstance(w, MainWindow)]
        if token and windows and not any(w.get_mapped() for w in windows):
            self._spend_quit_token(token, windows[0])
            self._after_first_frame(windows[0], lambda: self._close_for_quit(detach))
            return
        if token:
            front = next((w for w in windows if w.get_mapped()), None)
            if front is not None:
                self._spend_quit_token(token, front)
        self._close_for_quit(detach)

    def _close_for_quit(self, detach: bool) -> None:
        for window in list(self.get_windows()):
            if isinstance(window, MainWindow):
                window.request_quit(detach=detach)

    @staticmethod
    def _spend_quit_token(token: str, window: Gtk.Window) -> None:
        """End the tray host's startup sequence before the windows go.

        The status icon's Quit arrives with a token like every other menu
        click (see _take_activation_token), and GNOME's busy pointer stays up
        until a *mapped* surface is activated with it: mutter keeps a token
        sent for an unmapped surface pending until it maps, and drops it
        uncompleted if the window is destroyed first. A Quit that presented
        nothing therefore left the pointer spinning for the sequence's full
        fifteen seconds after the window had gone. Spending it on the front
        window still on screen, right before that window's close, completes
        the sequence; the activate reaches the compositor ahead of the unmap
        because both travel on the one Wayland connection in order. With
        every window hidden, quit_all_windows shows the front one first, a
        flash the user chose over the fifteen seconds of spinner.
        """
        window.set_startup_id(token)
        window.present()

    @staticmethod
    def _after_first_frame(window: Gtk.Window, then) -> None:
        """Run *then* once *window*, just presented (present() maps it at
        once), has painted a frame, so its first buffer is committed and the
        compositor has mapped it (the pending activation completes there),
        or after a second if no frame comes, so a quit can never hang on a
        window that does not show."""
        done = False

        def finish(*_args) -> bool:
            nonlocal done
            if not done:
                done = True
                then()
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(1000, finish, priority=GLib.PRIORITY_DEFAULT)
        clock = window.get_frame_clock()
        if clock is None:
            GLib.timeout_add(50, finish, priority=GLib.PRIORITY_DEFAULT)
            return
        handler = 0

        def painted(*_args) -> None:
            clock.disconnect(handler)
            # One more beat at default priority: the commit is flushed once
            # the paint returns to the loop.
            GLib.timeout_add(50, finish, priority=GLib.PRIORITY_DEFAULT)

        handler = clock.connect("after-paint", painted)
        clock.request_phase(Gdk.FrameClockPhase.PAINT)

    # -- the status icon -----------------------------------------------------

    def apply_status_icon_setting(self) -> None:
        """Bring the item into line with the setting, right now.

        Called at startup and again whenever Preferences closes a change, so
        the switch takes effect where the user flipped it rather than at the
        next launch.

        Throwaway instances never register. A screenshot or e2e run launches
        under a generated COLLINS_APP_ID and several may be up at once (see
        the capture-screenshots skill); each putting an item on the bus would
        litter the user's panel with duplicates mid-capture. The two real ids
        are named exactly rather than matched by prefix, which is what tells
        the debug build (com.episode6.Collins.Debug) apart from a capture run
        (com.episode6.Collins.E2E.<run>) — both start with the release id.
        """
        app_id = self.get_application_id() or ""
        wanted = bool(self.state.get_setting("status_icon")) and app_id in (APP_ID, DEBUG_APP_ID)
        if wanted == (self._status_icon is not None):
            return
        if not wanted:
            self._status_icon.stop()
            self._status_icon = None
            return
        debug = app_id == DEBUG_APP_ID
        icon = statusicon.StatusIcon(
            app_id=app_id,
            title=self._tray_name(),
            icon_name=DEBUG_APP_ID if debug else APP_ID,
            # The tray host is another process and cannot see our search path,
            # so it needs the root as a filesystem path to find the -panel
            # artwork. Installed builds have one now; they used to pass "" and
            # silently fall back to the plain app icon.
            icon_theme_path=str(root) if (root := _icon_root()) else "",
            view_provider=self.tray_view,
            on_show=self._present_main_window,
            on_focus=lambda sid: self.activate_action("focus-session", GLib.Variant("s", sid)),
            on_new_window=lambda: self.activate_action("new-window", None),
            on_quit=lambda: self.quit_all_windows(detach=True),
            on_activation_token=self._take_activation_token,
        )
        if icon.start():
            self._status_icon = icon

    def _tray_name(self) -> str:
        """What the item calls itself, in its title and at the head of its
        tooltip. The debug build says so: two Collinses in one panel are
        otherwise the same icon twice. Untranslated, like traymodel.APP_NAME —
        it is the product's name, not a word."""
        if (self.get_application_id() or "") == DEBUG_APP_ID:
            return f"{traymodel.APP_NAME} (Debug)"
        return traymodel.APP_NAME

    def tray_view(self) -> traymodel.TrayView:
        """What the item shows right now, gathered from every window.

        Each window answers for its tabs, and the main one for the sessions
        that run with no tab in any of them too, so one session is one row
        however many windows are open (MainWindow.tray_sessions). Tabs whose
        session id hasn't resolved arrive as a bare count — they have no id
        to jump to (see traymodel).

        The badge's number is the notification center's, not these rows': the
        count of unread notifications, which the synthetic rows keep equal to
        the count of green rows for a user nothing else has spoken to (see
        notifycenter).

        Hidden windows are windows: get_windows() keeps them, so their tabs
        stay in the aggregate and the counts can't lie while nothing is on
        screen — which is exactly when the icon is the only readout. Their
        being hidden rides along as its own fact, for the menu's first row
        and for holding the item Active (see traymodel.tray_view).
        """
        sessions: list[traymodel.TraySession] = []
        placeholders = 0
        hidden_windows = False
        for window in self.get_windows():
            if not isinstance(window, MainWindow):
                continue
            if not window.get_visible():
                hidden_windows = True
            sessions.extend(window.tray_sessions())
            placeholders += window.tray_placeholders()
        return traymodel.tray_view(
            sessions,
            placeholders,
            self.notification_center.unread_count(),
            name=self._tray_name(),
            hidden_windows=hidden_windows,
            lent=self.store.lent_sessions(),
        )

    def refresh_status_icon(self) -> None:
        """Repaint the item, once, after the current burst of changes.

        Coalesced on an idle: a window closing takes its tabs with it one at a
        time, and every one of those would otherwise be its own round of D-Bus
        property reads for a state nobody saw.
        """
        if self._status_icon is None or self._status_icon_source is not None:
            return
        self._status_icon_source = GLib.idle_add(self._do_refresh_status_icon)

    def _do_refresh_status_icon(self) -> bool:
        self._status_icon_source = None
        if self._status_icon is not None:
            self._status_icon.refresh()
        return GLib.SOURCE_REMOVE

    def _take_activation_token(self, token: str) -> None:
        """The tray host's "this click may raise a window" token, arriving
        just ahead of the action it was minted for and withdrawn ("") right
        after it. On GNOME the token is also a startup-notification sequence,
        and the shell shows its busy pointer until the sequence is completed
        by a surface being activated with that token — a present() without it
        leaves the pointer busy until the sequence times out, fifteen seconds
        after the click."""
        self._activation_token = token

    def _present(self, window: Gtk.Window) -> None:
        """present(), spending a pending activation token on the window that
        takes the focus. Gtk.Window.set_startup_id is the whole of it: GTK
        activates the surface with that token instead of asking the compositor
        for one of its own — a request GTK makes without an input serial, so
        the host's token is also the better claim on the raise itself."""
        token, self._activation_token = self._activation_token, ""
        if token:
            window.set_startup_id(token)
        window.present()

    def _present_main_window(self) -> None:
        """The icon's "give me my app back" — Activate, SecondaryActivate and
        the menu's Show Collins all land here, so one gesture is enough to
        recover from any state.

        Every hidden main window comes back, not just one: get_windows() is
        sorted most recently focused first, so presenting the tail back to
        front and the head last restores the stacking order the windows were
        used in, with the last-focused one on top and holding focus. Windows
        already on screen are left where they are — this shows what was
        hidden and raises the front, it doesn't reshuffle the desktop.
        """
        self._dismiss_hide_notice()
        windows = [w for w in self.get_windows() if isinstance(w, MainWindow)]
        if not windows:
            self.activate()
            return
        for window in reversed(windows[1:]):
            if not window.get_visible():
                window.present()
        self._present(windows[0])

    def _dismiss_hide_notice(self) -> None:
        """Take down the first-hide notice, if one is still standing.

        "Collins is still running, find it in the top bar" (see
        MainWindow._maybe_show_hide_notice) is answered by Collins being on
        screen, so every way back calls this: the icon's Activate and its Show
        Collins through _present_main_window, and a relaunch through
        do_activate — which is the way back the notice itself names on a
        desktop with no tray host.

        Nothing else ever withdrew it. Clicking the notice was its only
        dismissal, so a user who came back by any other route left it standing
        for good — a notification that has been wrong since the moment the
        window returned, and on a desktop that counts an app's standing
        notifications (Ubuntu Dock, on the launcher icon) a badge that never
        clears. Withdrawing one that was never sent is a no-op, so this needs
        no flag of its own.
        """
        self.withdraw_notification(HIDE_NOTICE_ID)

    # -- the session tools -----------------------------------------------------
    #
    # The service dispatches them (service.tools: who is calling, what it is
    # offered, the tools a session's own data serves) and serves the socket
    # every session's MCP shim relays through (ServiceCore.start_mcp). The
    # app is a client of the UI-bound ones: toolclient.ToolClient answers the
    # `tool` events with the tab their session lives in. The sessions are
    # the service's own (ServiceCore.sessions); a tab holds the
    # mirror of its one (clientsession.ClientSession).

    def _start_session_tools(self) -> None:
        """This client's half of the session tools (the dispatcher, the
        socket and the sandbox host are the service's); the sandbox probe's
        verdict comes back as a `sandbox` event."""
        self.tool_client = ToolClient(self, self._service_link)
        self._service_link.on("sandbox", self._on_sandbox_event)

    def _start_service(self) -> None:
        """Find or start the service and connect to it (spec §3.20,
        `connection.ConnectionManager`): the link's two channels, the
        hello, the local proof. Blocking, before any window exists; a
        service that cannot be reached is fatal here, as a state file that
        cannot be read would be."""
        link = SocketLink(
            "",  # the path is the manager's to find
            app_id=self.get_application_id(),
            device=ptyclient.device_name(),
            locale=default_locale(),
        )
        self._service_link = link
        self._connection = ConnectionManager(
            self.get_application_id(),
            link,
            find=self._find_service,
            schedule=lambda ms, fn: GLib.timeout_add(ms, fn),
            land=lambda fn: GLib.idle_add(
                lambda: (fn(), GLib.SOURCE_REMOVE)[1], priority=GLib.PRIORITY_DEFAULT
            ),
            on_state=self._on_connection_state,
            on_connected=self._on_connected,
            on_lost=self._on_connection_lost,
            on_notice=self._on_connection_notice,
            on_mismatch=self._on_protocol_mismatch,
            cancel=GLib.source_remove,
        )
        # The device's open tabs (§3.21): written on every tab change, held
        # still while the link is down (a tab that loses its pty then is no
        # tab the person closed) and after the last window's quit.
        self._open_tabs_frozen = False
        self._open_tabs_source: int | None = None
        # A restart that waits for the sessions to be idle, by the pid of
        # the service asked (restart_service).
        self._restart_idle_pid: int | None = None
        # The connections this device knows (§3.24): one UiState, shared
        # with the state mirror so ui-state.json has one writer here.
        self._ui = uistate.UiState(_ui_state_file(), device_defaults())
        self.connections = connections.Connections(self._ui)
        self.current_connection = connections.LOCAL
        self._switched = False  # a switch_connection awaiting its connect
        self.reach_client: ReachClient | None = None  # built with the mirrors (_start_service_client)
        self.reach_memory: NetMemory | None = None  # with it
        # The lent ptys that left the pty table and live: when each did (monotonic).
        self._lent_left: dict[int, float] = {}
        # A forward a crashed client of this device left behind (its pid
        # file names a client that no longer lives) is ended now; another
        # client's, still living, is left alone (§3.24, ruled 2026-10-29).
        try:
            ended = sshforward.sweep_orphans(app_id=self.get_application_id())
        except Exception:
            log.exception("sweeping orphaned forwards failed")
        else:
            if ended:
                log.info("ended %d orphaned ssh forward(s): %s", len(ended), ended)
        self._start_connection(self._initial_connection())

    def _initial_connection(self) -> connections.Connection:
        """`--connect NAME` when given, else the connection used last
        (`last_connection`), else the local service. An unknown name is
        said and the local service taken."""
        request = self._connect_request
        if request:
            connection = self.connections.find(request)
            if connection is not None:
                return connection
            log.warning("--connect: no connection named %r; connecting locally", request)
            return connections.LOCAL
        return self.connections.last or connections.LOCAL

    def _start_connection(self, connection: connections.Connection) -> None:
        """The first connect, blocking (no window exists yet). A local
        service that cannot be reached is fatal, as before; a remote one
        is reached under the connecting dialog (`_connecting_pump`) and,
        when it cannot be reached, asked about: try it again, connect to
        this computer instead, or quit."""
        if connection.is_local:
            self.current_connection = connections.LOCAL
            self.connections.set_last(None)
            try:
                self._connection.start_local()
            except ProtocolMismatch as mismatch:
                self._mismatch_at_startup(mismatch)
            return
        self.current_connection = connection
        self.connections.set_last(connection)
        while True:
            try:
                # A fresh transport each round; start_remote stops the failed
                # one. The reach (ssh, the forward, the hello) runs on a
                # worker while the connecting dialog spins here.
                self._connection.start_remote(
                    self._transport_for(connection), pump=self._connecting_pump(connection)
                )
            except StartCancelled:
                log.info("quitting: the connection to %s was given up", connection.name)
                self._drop_startup_host()
                self._connection.stop()  # the forward, if one bound, goes with the client
                sys.exit(0)
            except ProtocolMismatch as mismatch:
                self._drop_startup_host()
                self._mismatch_at_startup(mismatch)
                return
            except Exception as exc:  # ConnectionLost, ForwardError
                log.warning("could not connect to %s: %s", connection.name, exc)
                answer = self._ask_before_any_window(*quitrules.unreachable_words(
                    remote_name=connection.name,
                    detail=self._connection.last_error or str(exc),
                ), keep_host=True)
            else:
                self._drop_startup_host()
                return
            if answer == quitrules.UNREACHABLE_RETRY:
                log.info("retrying the connection to %s", connection.name)
                continue
            self._drop_startup_host()
            if answer != quitrules.UNREACHABLE_LOCAL:
                log.info("quitting: the remote connection failed")
                self._connection.stop()  # the forward, if one bound, goes with the client
                sys.exit(0)
            self._start_connection(connections.LOCAL)
            return

    # The connecting dialog waits this long before it shows: a remote that
    # answers at once opens its window with no flash of a dialog first.
    CONNECTING_DIALOG_DELAY_MS = 300

    def _connecting_pump(self, connection: connections.Connection):
        """`ConnectionManager.start_remote`'s pump for the first connect to
        *connection*: a loop of its own runs until the reach is done, and
        past `CONNECTING_DIALOG_DELAY_MS` a dialog over the bare startup
        window says who is being reached, with a spinner and *Quit*
        (`StartCancelled`). No window of the app exists yet."""

        def pump(done) -> None:
            loop = GLib.MainLoop()
            quit_asked = {"value": False}
            alerts: list = []
            sources = {"show": None, "watch": None}
            self._mismatch_asking = True  # a second launch's activate waits: see do_activate

            def give_up(*_args) -> bool:
                quit_asked["value"] = True
                loop.quit()
                return True  # close-request: the host goes with the startup, not here

            def show() -> bool:
                sources["show"] = None
                if done.is_set():
                    return GLib.SOURCE_REMOVE
                host = self._startup_host(give_up)
                heading, body, quit_label = quitrules.connecting_words(
                    remote_name=connection.name, target=connection.target
                )
                alert = Adw.AlertDialog(heading=heading, body=body)
                alert.add_response(quitrules.CONNECTING_QUIT, quit_label)
                alert.set_close_response(quitrules.CONNECTING_QUIT)
                alert.set_extra_child(Gtk.Spinner(
                    spinning=True, width_request=32, height_request=32, halign=Gtk.Align.CENTER
                ))
                handler = alert.connect("response", give_up)
                alerts.append((alert, handler))
                host.present()
                alert.present(host)
                return GLib.SOURCE_REMOVE

            def watch() -> bool:
                if done.is_set():
                    sources["watch"] = None
                    loop.quit()
                    return GLib.SOURCE_REMOVE
                return GLib.SOURCE_CONTINUE

            # A retry's round shows at once: its window is already up, and
            # must not sit there with no dialog and a spent close handler.
            again = getattr(self, "_startup_window", None) is not None
            sources["show"] = GLib.timeout_add(0 if again else self.CONNECTING_DIALOG_DELAY_MS, show)
            sources["watch"] = GLib.timeout_add(50, watch)
            try:
                loop.run()
            finally:
                self._mismatch_asking = False
                for source in sources.values():
                    if source is not None:
                        GLib.source_remove(source)
                for alert, handler in alerts:
                    alert.disconnect(handler)  # its closing below is no Quit
                    alert.force_close()
            if quit_asked["value"]:
                raise StartCancelled(connection.name)

        return pump

    def _startup_host(self, on_close) -> Adw.Window:
        """The bare window the dialogs before any window sit on, one for the
        whole first connect (the connecting dialog, then the question when
        it failed, then the dialog of a retry) so they do not flicker
        between windows. Closing it answers *on_close*, the dialog of the
        moment's own way out."""
        host = getattr(self, "_startup_window", None)
        if host is None:
            host = Adw.Window(title=traymodel.APP_NAME, default_width=560, default_height=360)
            host.set_content(Adw.StatusPage(icon_name=APP_ID, title=traymodel.APP_NAME))
            self._startup_window = host
        old = getattr(self, "_startup_close_handler", None)
        if old is not None:
            host.disconnect(old)
        self._startup_close_handler = host.connect("close-request", on_close)
        return host

    def _drop_startup_host(self) -> None:
        host = getattr(self, "_startup_window", None)
        self._startup_window = None
        self._startup_close_handler = None
        if host is not None:
            host.destroy()

    def _transport_for(self, connection: connections.Connection) -> sshforward.RemoteTransport:
        """The ssh forward for *connection*, its exit landing on the main
        loop as the manager's `lost`."""
        return sshforward.RemoteTransport(
            connection,
            app_id=self.get_application_id(),  # the socket's path is this app id's alone
            on_lost=lambda text: self._connection.lost(text),
            land=lambda fn: GLib.idle_add(
                lambda: (fn(), GLib.SOURCE_REMOVE)[1], priority=GLib.PRIORITY_DEFAULT
            ),
        )

    def switch_connection(self, connection: connections.Connection) -> None:
        """Change services while running (D2: one at a time; the connect
        dialog's *Connect*, the `connect` action): the open tabs are
        recorded for the service they belong to, every tab detaches with no
        question (its session runs on where it is), the connection manager
        closes the link and connects to the new service, and
        `_on_connected` resets the mirrors and reopens that service's
        tabs. The banner says "Reconnecting to <name>" meanwhile."""
        if connection.id == self.current_connection.id or self._connection is None:
            return
        log.info("switching to connection %r (%s)", connection.name, connection.kind)
        # The transport first: its runtime directory can be refused (a
        # squatted stand-in under the temp dir), and that must not cost the
        # tabs (nit 7 of PR 623's review).
        try:
            transport = None if connection.is_local else self._transport_for(connection)
        except OSError as exc:
            log.warning("could not prepare the forward for %s: %s", connection.name, exc)
            self._show_refused_write(_("Could not connect to {name}: {detail}").format(
                name=connection.name, detail=str(exc)[: sshforward.DETAIL_MAX]))
            return
        # Unsaved editor buffers first, as the quit asks (Save / Don't Save /
        # Cancel per window, in turn): the files are the old machine's and
        # the old link is still up for the saves; Cancel aborts the switch
        # (the verification of PR 623, N2).
        windows = [w for w in self.get_windows() if isinstance(w, MainWindow)]

        def ask(index: int) -> None:
            if index >= len(windows):
                self._switch_now(connection, transport)
                return
            window = windows[index]
            tabs = [
                window.tab_view.get_nth_page(i).get_child()
                for i in range(window.tab_view.get_n_pages())
            ]
            tabs = [tab for tab in tabs if hasattr(tab, "editor_dirty_count")]

            def cancelled() -> None:
                if transport is not None:
                    transport.stop()
                log.info("the switch to %s was cancelled at the editor's ask", connection.name)

            if self._connection.state == "connected":  # connection.CONNECTED; the name is shadowed here
                window._ask_save_editors(tabs, lambda: ask(index + 1), cancelled)
            else:
                # The old link is down (a mismatch's *Connect to This
                # Computer*, a switch away from "Reconnecting to …"): a
                # save cannot reach the files, so the ask is Discard or
                # Cancel, and says why (the second verification of PR 623,
                # V3).
                self._ask_discard_editors(window, tabs, lambda: ask(index + 1), cancelled)

        ask(0)

    def _ask_discard_editors(self, window, tabs, on_proceed, on_cancel) -> None:
        names = [name for tab in tabs if tab.editor_dirty_count() for name in tab.editor_dirty_names()]
        if not names:
            on_proceed()
            return
        if len(names) == 1:
            body = _(
                "“{name}” contains unsaved changes, and the service they belong to is not "
                "connected: they cannot be saved from here."
            ).format(name=names[0])
        else:
            body = _(
                "{n} files contain unsaved changes, and the service they belong to is not "
                "connected: they cannot be saved from here."
            ).format(n=len(names))
        dialogs.answer_dialog(
            window,
            _("Discard unsaved changes?"),
            body,
            [("discard", _("Discard Changes"), "destructive")],
            lambda response: on_proceed() if response == "discard" else on_cancel(),
            default_response="cancel",
        )

    def _switch_now(self, connection: connections.Connection, transport) -> None:
        """The switch itself, once every window's editors are settled."""
        if connection.id == self.current_connection.id or self._connection is None:
            if transport is not None:
                transport.stop()
            return
        self._flush_open_tabs()
        self._open_tabs_frozen = True
        # The commands running here for the old service's sessions end, and
        # nothing it was offered is offered to the next.
        if self.reach_client is not None:
            self.reach_client.link_lost()
        if self.reach_memory is not None:
            self.reach_memory.close()
        for window in self.get_windows():
            if isinstance(window, MainWindow):
                window.detach_all_tabs()
        jobclient.reset(self._service_link)
        self._set_restart_pending(None)
        self.current_connection = connection
        self.connections.set_last(connection)
        for window in self.get_windows():
            if isinstance(window, MainWindow):
                window.sidebar.sync_server_title()  # the header's switcher names it
        self._switched = True  # the next connect is another machine's: see _on_connected
        self._focus_owed = ""  # an id of the old service's
        reason = (
            _("Switching to this computer") if connection.is_local
            else _("Switching to {name}").format(name=connection.name)
        )
        prstatus.forget_statuses()  # the old service's; the next one replays its own
        remoteprs.forget_details()
        self._connection.switch(transport, reason)

    def connection_label(self) -> str:
        """The connection's name as the banner says it; "" for the local service."""
        connection = getattr(self, "current_connection", None)
        if connection is None or connection.is_local:
            return ""
        return connection.name

    def _on_connect_action(self, _action, param: GLib.Variant) -> None:
        """`app.connect NAME` (a second `collins --connect NAME` reaching the
        running instance): switch, or say the name is unknown. One that
        comes while startup is still connecting is kept for after it."""
        name = param.get_string()
        if getattr(self, "_starting", False):
            log.info("--connect %r came during startup: kept for after it", name)
            self._startup_connect = name
            return
        connection = self.connections.find(name)
        self._present_main_window()  # a hidden window would show nothing of the switch
        if connection is None:
            self._show_refused_write(_("No connection is named {name}").format(name=name))
            return
        self.switch_connection(connection)

    def _find_service(self, app_id: str):
        from .api import server as api_server

        path = api_server.socket_path(app_id)
        self._service_link.path = path
        return path, api_server.probe_socket(path)

    def _start_service_client(self) -> None:
        """The two mirrors on the link (see remotestate, remotestore) and
        the first subscription. `subscribe` is the one call whose snapshot
        is drained inside the call (api.client), so both are filled before
        anything reads them."""
        link = self._service_link
        # Every other ask of the service (PRs, jobs, tools, token use)
        # goes over the same connection (apilink.current).
        apilink.set_current(link)
        # What this device lends a session (client reach): one for the app's
        # life, as the link is, emptied whenever the link goes down.
        self.reach_client = ReachClient(
            link,
            is_local=apilink.is_local,
            has_family=apilink.has,
            # Asked for at each offer of the network, on the client's own thread.
            routes=lambda: reachroutes.current_routes(self.state.get_setting("reach_routes")),
        )
        self.state = RemoteState(link, ui=self._ui, on_refused=self._show_refused_write)
        # The PR hub too is mirrored (remoteprs): the service keeps it, gh runs
        # there, and the same subscribe fills the copy.
        self.store = RemoteStore(link, self.state, pr_store=RemotePrStore(link))
        # Which sessions it lends its network to again after a reconnect.
        self.reach_memory = NetMemory(
            self.reach_client, self.state, self.store, via=lambda: self.current_connection.via
        )
        # What is lent outlives the tab, so it is followed here and not by a
        # tab: each change (on whatever thread) lands on the rows, the status
        # icon and the chips; a session a lent one started is lent the same;
        # and a pty that ends with no tab here takes its record with it.
        self.reach_client.on_change(
            lambda _pty: GLib.idle_add(self._sync_lent, priority=GLib.PRIORITY_DEFAULT)
        )
        link.on("reach", self.reach_client.child_started)
        link.on("pty-exited", self._on_lent_pty_exited)
        # The PR pages owed to sessions with no tab, until they are opened.
        self.owed_pr_pages = OwedPrPages()
        self.store.pr_store.connect("pr-attached", self._note_owed_pr_page)
        # The notification history's mirror listens on the same link, so
        # the one subscribe fills it too.
        self.notification_center = RemoteNotifications(link)
        self.notification_center.on_finished.append(self._on_run_finished)
        self._owed_posted: list[notifycenter.Notification] = []  # announced once there is a window
        self.notification_center.on_posted.append(self._on_row_posted)
        # And the copy of the marks on each session's diff (remotediffs).
        remotediffs.mirror_for(link)
        # Git goes over the link too (PR-2.1, §3.23): gitinfo reads the
        # per-cwd mirror and gitops' runners send builders by name, always
        # (PR-3.0 item 5: no local fallback; a service without the `git`
        # capability refuses each ask).
        self._install_git_transport()
        # And the editor's files (PR-2.3), decided on every hello like git's.
        self._install_file_transport()
        self._note_families()
        try:
            self.store.subscribe()
        except RequestRefused as refusal:
            # A server that refuses or never answers the first subscribe is
            # a failed connect, not a failed startup (spec D6): the mirrors
            # stay empty, the window opens under the Reconnecting banner and
            # the reconnect path subscribes again. The open tabs are held
            # first: this "loss" comes before any window, and a write now
            # would empty the list the reconnect reopens.
            log.warning("the first subscribe was refused: %s", refusal.msgid)
            self._open_tabs_frozen = True
            if self._connection is not None:
                self._connection.lost(_(connection.SUBSCRIPTION_REFUSED))
            return
        # The history is in: a row that arrives from here on is news.
        self.notification_center.resynced()
        self.reach_memory.open(whole=self._refresh_service_status())

    def _sync_lent(self) -> bool:
        """What this device lends some session moved, or the networks it would
        lend (client reach)."""
        self.reach_memory.follow()
        self.store.set_lent(self.reach_client.lent())
        for window in self.get_windows():
            if isinstance(window, MainWindow):
                window.sync_lent()
        self.withdraw_put_away()
        self.refresh_status_icon()
        return GLib.SOURCE_REMOVE

    def withdraw_put_away(self, archived: str = "") -> None:
        """Take back what this device lends a session that was put away and
        that no tab and no sidebar row shows any more (D33): what is lent
        needs a place here that says so and can stop it. And what it lends a
        pty whose CLI left it `REACH_LEFT_S` ago, which no row stands for,
        when no tab shows that. Run wherever such a place can go, or be found
        missing: *archived*, the session an archive has just named; a refresh
        of the list; a detached tab (`MainWindow._on_close_page`); something
        newly lent; a pty that joined the table, or got its session."""
        lent = self._lent_sessions()
        self._lent_left = {
            pty: left
            for pty, left in self._lent_left.items()
            if self.reach_client.has(pty) and not self.store.pty_running(pty)
        }
        if not lent:
            return
        windows = [window for window in self.get_windows() if isinstance(window, MainWindow)]
        gone = self.state.forward_chain(archived) if archived else []

        def shown(pty: int) -> bool:
            return any(window.shows_agent(pty, lent[pty]) for window in windows)

        self.take_back_access(
            reachstatus.put_away_ptys(
                lent,
                put_away=lambda session: session in gone or self.store.is_put_away(session),
                listed=lambda session: bool(self.store.rows_representing(session)),
                shown=shown,
            )
            + reachstatus.left_ptys(lent, self._lent_left, time.monotonic(), shown)
        )

    def _lent_sessions(self) -> dict[int, str | None]:
        """The agent ptys this device lends something, and whose they are."""
        lent = self.reach_client.lent() if self.reach_client is not None else {}
        table = self.store.agent_ptys() if lent else {}
        return {pty: table.get(pty, {}).get("session") for pty in lent}

    def take_back_access(self, ptys: list[int]) -> None:
        """Lend *ptys* nothing any more; a command one of them runs here ends,
        and none is lent the network again after a reconnect."""
        table = self.store.agent_ptys() if ptys else {}
        for pty in ptys:
            self.reach_memory.forget_pty(pty)
            self.reach_client.set_session(pty, table.get(pty, {}).get("session"), net=False, exec_=False)

    def _on_lent_pty_exited(self, event: dict) -> None:
        """An agent pty is over, shown in a tab here or not: so is what it
        was lent. A table row that leaves with no status may be only the CLI
        gone from a shell that lives on (`ServiceCore.cli_changed`), or an
        exit whose status nobody knows: the service is asked which. One that
        lives has no row, unless it was a startup file's program that left and
        the CLI comes up yet, so it is looked at again after `REACH_LEFT_S`
        (`withdraw_put_away`)."""
        pty = event["pty"]
        if event.get("status") is not None:
            self.reach_memory.over(pty)
            self.reach_client.forget(pty)
        elif self.reach_client.has(pty):
            left = time.monotonic()

            def lives(_info: dict) -> None:
                if self.reach_client.has(pty) and not self.store.pty_running(pty):
                    self._lent_left[pty] = left
                    GLib.timeout_add(round(reachstatus.REACH_LEFT_S * 1000), self._on_left_due)

            def refused(refusal: RequestRefused) -> None:
                if refusal.msgid.startswith(protocol.PTY_GONE_MSGID):
                    self.reach_memory.over(pty)
                    self.reach_client.forget(pty)

            self._service_link.send({"t": "pty.info", "pty": pty}, lives, refused)

    def _on_left_due(self) -> bool:
        self.withdraw_put_away()
        return GLib.SOURCE_REMOVE

    def _note_owed_pr_page(self, _hub, session_id: str, url: str) -> None:
        """A pull request joined a session: with a tab here the tab opens its
        page (`TerminalTab._on_hub_pr_attached`); running with none, the page
        is owed until the session is opened (`MainWindow.
        _open_owed_pr_pages`). With *Open new pull requests automatically*
        off nothing is owed, so turning it on later opens no backlog."""
        if not self.state.get_setting("open_pr_panel_on_attach"):
            return
        item = self.store.get_item(session_id)
        if item is not None and item.running and session_window(self, session_id) is None:
            self.owed_pr_pages.note(session_id, url)

    def _note_families(self) -> None:
        """What this hello's server is and serves, for the log (D2: nothing
        is gated on the name). Every surface asks `apilink.has` itself."""
        log.info(
            "connected to %s, which lists: %s",
            apilink.implementation() or "a server with no name",
            ", ".join(sorted(self._service_link.families)) or "no family",
        )
        if apilink.predates_families():
            log.warning("the service predates this window: it lists no family until it restarts")

    def _install_git_transport(self) -> None:
        """Route git through the service, on every hello (the first connect
        and each reconnect: the service may be another build). The transport
        stays installed with no `git` (ruling 17): it asks `apilink.has`
        before anything crosses the wire, and a client never reads a
        repository itself (PR-3.0 item 5)."""
        link = self._service_link
        if not apilink.has(protocol.CAP_GIT):
            log.info("the service has no git capability: its surfaces are hidden")
        remotegit.install(link)

    def _install_file_transport(self) -> None:
        """The editor's reads, writes and file watches go to the service
        (PR-2.3, §3.23), on every hello. With no `files` the transport stays
        installed and asks `apilink.has` before anything crosses the wire
        (ruling 17): the editor's banner says the service has no files."""
        link = self._service_link
        if not apilink.has(protocol.CAP_FILES):
            log.info("the service has no files capability: the editor cannot open files")
        remotefiles.install(link)

    def _refresh_service_status(self) -> bool:
        """The sandbox probe's verdict so far (the service's; a client never
        probes): what the sidebar, the new-chat screen and Preferences
        read (sandboxstatus). Asked at connect and again after a reconnect;
        the `sandbox what=probe` event keeps it between. And where the
        service's claude CLI is, which the welcome gate reads (remotecli), and
        whether it can launch a session able to route (reachstatus).

        Returns whether its table of ptys is whole: not when it could not read
        its keeper, whose ptys run on unlisted, nor when it did not answer."""
        try:
            status = self._service_link.call({"t": "service.status"})
            whole = not status.get("keeper_unread")
        except RequestRefused:
            status, whole = {}, False
        # A reason from a server that does not list `sandbox` is nobody's to
        # read (D5): absent is "unknown", which hides every sandbox surface.
        sandboxstatus.set_probe_reason(status.get("sandbox") if apilink.has(protocol.CAP_SANDBOX) else None)
        remotecli.set_found(status.get("cli"))
        # Whether a session can be launched there able to route to a client's
        # network, which is Preferences' to say (reachstatus).
        reachstatus.set_service_reach(status.get("reach") if apilink.has(protocol.CAP_REACH) else None)
        # The service's home, kept on the link (PR-3.0 item 3): what the
        # service's paths are abbreviated with, never this device's.
        home = status.get("home")
        self._service_link.service_home = home if isinstance(home, str) else None
        return whole

    # -- the connection's life (§3.20) ------------------------------------------

    def _on_connection_state(self, state: str) -> None:
        reconnecting = state not in ("connected", "mismatch") and getattr(self, "store", None) is not None
        # A remote connection's banner names it and carries the last reason
        # given (ssh's last line, a failed start's word: §3.24); the local
        # service's banner reads as before.
        name = self.connection_label()
        detail = self._connection.last_error if name and self._connection is not None else ""
        # A remote service that speaks another protocol: nothing is
        # connected and nothing retries, so the banner says so with a
        # *Connect to…* button (the verification of PR 623, N6).
        mismatch = name if state == "mismatch" and name else ""
        for window in self.get_windows():
            if isinstance(window, MainWindow):
                window.set_mismatch(mismatch)
                window.set_reconnecting(reconnecting, name=name, detail=detail)

    def _on_connection_notice(self, msgid: str) -> None:
        """The connection manager's one word to the user (the systemd unit
        failed and the service was spawned unmanaged): a toast on every
        window, translated here."""
        text = _(msgid)
        log.warning("%s", text)
        for window in self.get_windows():
            if isinstance(window, MainWindow):
                try:
                    window.show_toast(text)
                except Exception:
                    log.exception("the connection notice toast failed")

    def _on_connection_lost(self, reason: str) -> None:
        """The link is gone (the banner is `_on_connection_state`'s): a job
        in flight (a clone, an icon, the login repair) will never report
        again, so its watcher hears `failed` now (spec §3.20)."""
        log.warning("the service connection was lost: %s", reason)
        if self.reach_client is not None:
            # The link's own `on_down` ended the commands already; this
            # empties what a tab said between that and this landing.
            self.reach_client.link_lost()
        if self.reach_memory is not None:
            self.reach_memory.close()
        for window in self.get_windows():
            if isinstance(window, MainWindow):
                window.reach_link_lost()
        jobclient.reset(self._service_link)
        # The tabs whose ptys went with the service close as their reattach
        # fails; the record of what was open must not shrink with them.
        self._flush_open_tabs()
        self._open_tabs_frozen = True
        if self._restart_idle_pid is not None:
            # The restart that waited for the sessions to be idle is under
            # way: the reconnect waits for that service to be gone.
            self._connection.expect_restart(self._restart_idle_pid)
            self._set_restart_pending(None)

    def _on_connected(self, first: bool) -> None:
        """Connected: on the first time the mirrors are built next
        (`_start_service_client`); on a reconnect they are reset and
        refilled by a fresh subscribe (the sidebar redraws once), every
        tab re-attaches its pty, and the banner comes down."""
        if first:
            return
        self.state.reset()
        self.store.reset()
        if self.store.pr_store is not None:
            self.store.pr_store.reset()
        self.owed_pr_pages.clear()  # another service's sessions, or news from before the gap
        self.notification_center.reset()
        mirror = remotediffs.mirror_for(self._service_link)
        if mirror is not None:
            mirror.reset()
        self._install_git_transport()  # this service's capabilities, not the last one's
        remotegit.reset()
        self._install_file_transport()
        remotefiles.reset()  # the editors' watches, installed on the new service again
        self._note_families()
        # The surfaces already on screen follow this hello (a reconnect's
        # service may be another build, a switch another machine's).
        for window in self.get_windows():
            if isinstance(window, MainWindow):
                window.apply_families()
        try:
            self.store.subscribe()
        except RequestRefused as refusal:
            log.warning("resubscribe refused: %s", refusal.msgid)
            # No snapshot is coming: the mirror announces what it has (the
            # emptied rows) rather than holding its listeners for ever.
            self.notification_center.resynced()
            # Whatever its code (spec D6, ruling 32): left connected, a window
            # sits on empty mirrors with no banner and no retry. The lost road
            # holds the open tabs and schedules the next try.
            if self._connection is not None:
                self._connection.lost(_(connection.resubscribe_refused_words(refusal.error)))
            return
        # The snapshot was drained inside the call: the notification mirror
        # announces once, with the history whole, so no standing desktop
        # notification comes down for a row the service still holds unread.
        self.notification_center.resynced()
        # Before the tabs are back, which ask it what was left on; a session
        # with no tab is lent the network again by this alone.
        self.reach_memory.open(whole=self._refresh_service_status())
        if getattr(self, "_switched", False):
            # Another machine's service (§3.24): the usage panel's numbers
            # were the old login's; it asks the new service for its own.
            self._switched = False
            # And the project icons held by root path: the same path on
            # both machines must not show the old machine's icon.
            remoteicons.forget()
            for window in self.get_windows():
                if isinstance(window, MainWindow):
                    window.sidebar.usage_panel.forget()
        for window in self.get_windows():
            if isinstance(window, MainWindow):
                window.reattach_tabs()
        # What was open comes back (§3.21): a tab whose pty the service
        # still runs reattached above; one whose session ended with the
        # service (a restart, a crash) is resumed, as a relaunch does.
        open_windows = [
            w for w in self.get_windows() if isinstance(w, MainWindow) and not w.closed_for_good
        ]
        if not open_windows:
            # The last window quit and froze open_tabs; this reconnect
            # landed before the shutdown: nothing to reopen, nothing to
            # write over the quit's list.
            self._focus_owed = ""
            return
        self._open_tabs_frozen = False
        owed, self._launch_owed = getattr(self, "_launch_owed", None), None
        if owed is not None and not owed.closed_for_good:
            # What a refused first subscribe held back: the launch itself.
            self._launch_work(owed)
        else:
            window = self._main_window()
            entries = self.state.get_open_tabs()
            if window is not None and entries:
                window.reopen_open_tabs(
                    entries, active=self.state.get_setting("last_active_session") or None
                )
        self.persist_open_tabs()
        # A notification clicked while there was no service to ask.
        clicked, self._focus_owed = self._focus_owed, ""
        if clicked:
            self.focus_session_id(clicked)

    # -- the device's open tabs (§3.21) -------------------------------------------

    def keep_open_tabs(self, entries: list[str]) -> None:
        """A window that closed while others stay: its tabs are still open
        tabs of this device (their sessions run on, and come back at the
        next launch) until one of them is closed for good elsewhere."""
        self.store.keep_open_tabs(entries)

    def forget_kept_tab(self, session_id: str | None, pty: int | None) -> None:
        """A tab closed for good (not detached): no kept entry of a closed
        window stands for its session any more."""
        if self.store.forget_kept_tab(session_id, pty):
            self.persist_open_tabs()

    def open_tab_entries(self) -> list[str]:
        """Every open window's tabs, as `open_tabs` entries, window by
        window (the most recently focused first), then those a closed
        window left running (keep_open_tabs)."""
        entries: list[str] = []
        for window in self.get_windows():
            if isinstance(window, MainWindow) and not window.closed_for_good:
                for entry in window.open_tab_entries():
                    if entry not in entries:
                        entries.append(entry)
        for entry in self.store.kept_open_tabs:
            if entry not in entries:
                entries.append(entry)
        return entries

    def _active_tab_entry(self) -> str | None:
        """What `last_active_session` should say now: the selected tab of the
        window last used, so that a relaunch after a crash opens that one.
        None, which leaves the setting alone, with no window to read."""
        for window in self.get_windows():
            if isinstance(window, MainWindow) and not window.closed_for_good:
                return window.active_tab_entry()
        return None

    def persist_open_tabs(self, now: bool = False) -> None:
        """Write `open_tabs` for this service: debounced, or *now*."""
        if self._open_tabs_frozen or getattr(self, "state", None) is None:
            return
        if now:
            self._flush_open_tabs()
            return
        if self._open_tabs_source is None:
            self._open_tabs_source = GLib.timeout_add(
                250, self._flush_open_tabs, priority=GLib.PRIORITY_DEFAULT
            )

    def _flush_open_tabs(self) -> bool:
        if self._open_tabs_source is not None:
            GLib.source_remove(self._open_tabs_source)
            self._open_tabs_source = None
        if not self._open_tabs_frozen and getattr(self, "state", None) is not None:
            self.state.set_open_tabs(self.open_tab_entries(), active=self._active_tab_entry())
        return GLib.SOURCE_REMOVE

    def freeze_open_tabs(self) -> None:
        """The last window quit: nothing after this rewrites `open_tabs`."""
        self._flush_open_tabs()
        self._open_tabs_frozen = True

    # -- restarting the service (§3.21) ------------------------------------------------

    def restart_service(self, when: str, pid: int | None = None) -> None:
        """*Restart service*: ``now`` (every session ends with the service;
        the connection's lost path reconnects to the new one and the open
        tabs resume) or ``idle`` (the service waits for no session to be
        busy; "Restarting when idle" stands in the banner's place until
        then, with Cancel)."""
        if not apilink.serves_restart():
            return  # no way here on such a service: Restart Service is hidden (D5)
        link = self._service_link
        if when == "now":
            self._flush_open_tabs()
            self._open_tabs_frozen = True
            if not self._connection.is_remote:
                # The pid is the box's over a forward: nothing of this
                # machine's /proc says when it is gone (the remote's own
                # lock and the backoff carry the reconnect).
                self._connection.expect_restart(pid)
        try:
            link.call({"t": "service.restart", "when": when})
        except RequestRefused as refusal:
            self._open_tabs_frozen = False
            self._show_refused_write(_(refusal.msgid).format_map(refusal.details or {}))
            return
        if when == "idle":
            self._set_restart_pending(pid if isinstance(pid, int) else 0)

    def cancel_service_restart(self) -> None:
        """The banner's Cancel: the restart that waits for the sessions is
        called off."""
        if not apilink.serves_restart():
            return
        try:
            self._service_link.call({"t": "service.restart", "when": "cancel"})
        except RequestRefused as refusal:
            log.warning("cancelling the restart was refused: %s", refusal.msgid)
        self._set_restart_pending(None)

    def _set_restart_pending(self, pid: int | None) -> None:
        self._restart_idle_pid = pid
        for window in self.get_windows():
            if isinstance(window, MainWindow):
                window.set_restart_pending(pid is not None)

    # -- the protocol mismatch (§3.21) ---------------------------------------------------

    def _mismatch_text(self, mismatch) -> tuple[str, str, bool]:
        """The dialog's heading and body, and whether *Restart Service* is
        offered: only when the service is the older one. Stopping a newer
        service would end every session for a restart that starts the same
        newer service again; that one asks for an upgrade of Collins."""
        service = mismatch.service if mismatch.service is not None else "?"
        # Only a server that lists `internal` is one a restart starts again
        # (D5): this client stops whatever holds the socket, and another
        # program's server is not this client's to stop. A server that named
        # no caps is a pre-family Collins service (ruling 18), the one a
        # restart helps.
        can_restart = (
            isinstance(mismatch.service, int)
            and mismatch.service < mismatch.client
            and (mismatch.caps is None or protocol.CAP_INTERNAL in mismatch.caps)
        )
        heading = _("Collins and its service speak different protocols")
        if can_restart:
            body = _(
                "The Collins service speaks protocol {service} and this Collins speaks "
                "protocol {client}. Restarting the service starts the one this Collins "
                "came with; every session it runs ends, and resumes when it is reopened."
            ).format(service=service, client=mismatch.client)
        else:
            body = _(
                "The Collins service speaks protocol {service} and this Collins speaks "
                "protocol {client}. The service is newer: upgrade Collins to use it."
            ).format(service=service, client=mismatch.client)
        return heading, body, can_restart

    def _ask_before_any_window(
        self, heading: str, body: str, choices: list, keep_host: bool = False
    ) -> str:
        """An answer asked before any window exists: a dialog over a bare
        window (`_startup_host`), on a loop of its own. Escape and closing
        answer "quit". With *keep_host* the window stays for what the
        caller shows next (`_drop_startup_host` ends it)."""
        answer = {"value": "quit"}
        # While the loop runs, a second launch's activate finds no app yet
        # (do_activate): the mirrors are built once the startup goes on.
        self._mismatch_asking = True
        loop = GLib.MainLoop()
        host = self._startup_host(lambda *_a: (loop.quit(), True)[1])

        def answered(response: str) -> None:
            answer["value"] = "quit" if response == "cancel" else response
            loop.quit()

        host.present()
        dialogs.answer_dialog(
            host, heading, body, choices, answered, default_response=choices[-1][0]
        )
        loop.run()
        self._mismatch_asking = False
        if not keep_host:
            self._drop_startup_host()
        return answer["value"]

    def _mismatch_at_startup(self, mismatch) -> None:
        """The first connect found a service this Collins cannot talk to:
        ask (before any window exists), then restart the service and
        connect again, or quit. A second mismatch after the restart (the
        service that started is newer still) says so and quits; a service
        that does not come up at all is the startup's fatal path, as for any
        first connect that fails."""
        log.warning("the service refused this client's protocol: %s", mismatch)
        if self._connection.is_remote:
            # A service reached over ssh (§3.24, ruled 2026-10-29): never
            # *Restart Service* — the client cannot stop a process on
            # another machine, and the local service is not the one that
            # refused. *Connect to This Computer*, or Quit (Cancel); the
            # forward is stopped before either.
            heading, body, choices = quitrules.mismatch_words(
                remote_name=self.current_connection.name,
                service=mismatch.service, client=mismatch.client,
            )
            if self._ask_before_any_window(heading, body, choices) == quitrules.MISMATCH_LOCAL:
                self._start_connection(connections.LOCAL)  # start_local stops the transport
                return
            log.info("quitting: the remote service speaks another protocol")
            self._connection.stop()
            sys.exit(0)
        heading, body, can_restart = self._mismatch_text(mismatch)
        choices = [("quit", _("Quit"), "")]
        if can_restart:
            choices.append(("restart", _("Restart Service"), "destructive"))
        if self._ask_before_any_window(heading, body, choices) != "restart":
            log.info("quitting: the service speaks another protocol")
            sys.exit(0)
        self._stop_service_and_wait()
        try:
            self._connection.start_local()
        except ProtocolMismatch as again:
            log.warning("the restarted service refused this client's protocol: %s", again)
            service = again.service if again.service is not None else "?"
            self._ask_before_any_window(
                heading,
                _("The service that started still speaks protocol {service}; "
                  "upgrade Collins.").format(service=service),
                [("quit", _("Quit"), "suggested")],
            )
            sys.exit(0)

    def _stop_service_and_wait(self) -> None:
        """SIGTERM the service on our socket (it refused our hello, so it
        serves no service.restart) and wait for it to be gone."""
        from .api import server as api_server

        path = api_server.socket_path(self.get_application_id())
        pid = connection.stop_service(path)
        deadline = time.monotonic() + connection.RESTART_WAIT_S
        while pid is not None and connection.pid_is_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)

    def _on_protocol_mismatch(self, mismatch) -> None:
        """A reconnect found a service this Collins cannot talk to (an
        upgrade restarted it): the same question, over the window."""
        window = self._main_window()
        if self._connection.is_remote:
            # Over a forward (§3.24, ruled 2026-10-29): *Connect to This
            # Computer* switches; Cancel stays disconnected (the manager is
            # in `mismatch`, no retry) until Connect to… is used.
            heading, body, choices = quitrules.mismatch_words(
                remote_name=self.current_connection.name,
                service=mismatch.service, client=mismatch.client,
            )
            if window is None:
                return

            def answered_remote(response: str) -> None:
                if response == quitrules.MISMATCH_LOCAL:
                    self.switch_connection(connections.LOCAL)

            dialogs.answer_dialog(
                window, heading, body, choices, answered_remote, default_response=choices[-1][0]
            )
            return
        heading, body, can_restart = self._mismatch_text(mismatch)

        def answered(response: str) -> None:
            if response == "restart" and can_restart:
                from .api import server as api_server

                pid = connection.stop_service(api_server.socket_path(self.get_application_id()))
                self._connection.expect_restart(pid)
                self._connection.reconnect_now()
            else:
                self.quit()

        if window is None:
            answered("quit")
            return
        choices = [("quit", _("Quit"), "")]
        if can_restart:
            choices.append(("restart", _("Restart Service"), "destructive"))
        dialogs.answer_dialog(
            window,
            heading,
            body,
            choices,
            lambda response: answered("quit" if response == "cancel" else response),
            default_response=choices[-1][0],
        )

    def _on_run_finished(self, session_id: str) -> None:
        """The service counted a finish for *session_id* (D29): the window
        holding its tab re-reads the pull requests and owes the green its
        announcement — the flag the service sets next raises it. With no
        window holding one the main window owes it. Either way the details
        kept of its pull requests are out of date: the turn that ended is the
        likeliest thing to have moved them (`remoteprs.details_moved`)."""
        remoteprs.details_moved(record_urls(self.store.pr_store.records(session_id)))
        for window in self.get_windows():
            if isinstance(window, MainWindow) and window.run_finished(session_id):
                return
        window = self._main_window()
        if window is not None:
            window.run_finished_unshown(session_id)

    def _on_row_posted(self, row: notifycenter.Notification) -> None:
        """The service posted *row* (RemoteNotifications.on_posted): a message
        or a bell of a session with no tab or a word of the web interface's,
        which the main window announces (a session some window has a tab for is
        announced from its tab), or the word that archived sessions run on,
        which is no session's. What the launch's own snapshot brings comes
        before there is a window, and waits for it (`_announce_owed`)."""
        if row.kind == notifycenter.KIND_ARCHIVED_RUNNING:
            self.announce_archived_running(row)
            return
        if row.session_id and session_window(self, row.session_id) is not None:
            return
        window = self._main_window()
        if window is not None:
            window.announce_posted(row)
        elif row.kind == notifycenter.KIND_WEB:
            self._owed_posted.append(row)

    def _announce_owed(self) -> bool:
        owed, self._owed_posted = self._owed_posted, []
        for row in owed:
            # Another client may have read it meanwhile.
            if self.notification_center.get(row.id) is row and not row.read:
                self._on_row_posted(row)
        return GLib.SOURCE_REMOVE

    def _show_refused_write(self, text: str) -> None:
        """A write the service refused, already reverted in the mirror:
        say so on the window in front (spec §3.8)."""
        window = self.get_active_window()
        if not isinstance(window, MainWindow):
            window = next((w for w in self.get_windows() if isinstance(w, MainWindow)), None)
        if window is not None:
            window.show_toast(text)

    def _on_sandbox_event(self, event: dict) -> None:
        """The probe's verdict landed on the service (a `sandbox` event of
        ``what: "probe"``): every new-chat screen shows or hides its
        Sandboxed box accordingly."""
        if event.get("what") != "probe":
            return
        if not apilink.has(protocol.CAP_SANDBOX):
            return  # nobody's to read, as in _refresh_service_status (a pre-family service says it)
        sandboxstatus.set_probe_reason(event.get("reason"))
        for window in self.get_windows():
            if isinstance(window, MainWindow):
                window.refresh_sandbox_availability()

    def do_shutdown(self) -> None:
        state = getattr(self, "state", None)
        if state is not None:
            # A draft still waiting on the debounce reaches the service
            # before it goes (remotestate).
            state.flush_drafts()
        reach_client = getattr(self, "reach_client", None)
        if reach_client is not None:
            # The commands running here for a session end with the window,
            # waited for while there is still somebody to end them.
            try:
                reach_client.shutdown()
            except Exception:
                log.exception("ending the commands of client reach failed")
        connection = getattr(self, "_connection", None)
        if connection is not None:
            # What is left of the tabs' panel shells is let go, to run on
            # with their sessions. A quit that closed its windows left none:
            # each tab's own went as its page closed, or as its window did.
            for window in self.get_windows():
                if isinstance(window, MainWindow):
                    window.close_panel_ptys()
            # Quitting the client ends nothing on the service (§3.10):
            # the link closes, the agent ptys live on, and the next client
            # attaches.
            apilink.set_current(None)
            connection.stop()
            self._connection = None
        link = getattr(self, "_service_link", None)
        if link is not None:
            link.shutdown()
            self._service_link = None
        if self._status_icon is not None:
            self._status_icon.stop()
            self._status_icon = None
        statusicon.unwatch(self._tray_host_watch)
        self._tray_host_watch = 0
        Adw.Application.do_shutdown(self)

    def _apply_scheme_css(self) -> None:
        """Load the scheme's colors. Runs at startup and on every light/dark
        flip, whether that came from the setting or from the system."""
        dark = Adw.StyleManager.get_default().get_dark()
        colors = {**_MARK_COLORS[dark], **_FILETYPE_COLORS[dark]}
        self._scheme_provider.load_from_data((_SCHEME_CSS % colors).encode())

    @property
    def local(self) -> bool:
        """Whether this window runs on the service's machine: the link's
        `local` proof (D11), read through `apilink.is_local`, the one
        reader. What the local extras hang on (§3.12): external apps,
        "Reveal" in the file manager, Open in Ghostty, `file:` URIs on
        the clipboard, a dropped file's own path. Not local, they are
        hidden, never greyed out."""
        return apilink.is_local()

    @property
    def caffeine_enabled(self) -> bool:
        """Whether Caffeine Mode is on, as the user sees it: an inhibitor
        held, or an Until-idle mode dozing — still armed, just not holding
        the machine while nothing works."""
        return self._caffeine_cookie is not None or self._caffeine_mode is not None

    @property
    def caffeine_remaining(self) -> int | None:
        """Seconds left before Caffeine Mode turns itself off (or, following
        the sessions, dozes off), or None when no countdown is running."""
        if self._caffeine_deadline is None:
            return None
        left = self._caffeine_deadline - GLib.get_monotonic_time()
        return max(0, -(-left // 1_000_000))  # round up, so a 1h timer opens at 1:00:00

    @property
    def caffeine_follows_activity(self) -> bool:
        """Whether Caffeine Mode is running on the sessions rather than the
        clock — what the button's tooltip says instead of a countdown while
        something is still working."""
        return self.caffeine_enabled and follows_activity(self._caffeine_mode or "")

    @property
    def caffeine_dozing(self) -> bool:
        """Whether a sessions-following Caffeine Mode is armed but not
        holding: the grace ran out with everything idle, so the machine is
        free to blank and sleep until a session picks work back up. The
        tooltip's honesty flag — a dozing cup must not promise a lit screen."""
        return self._caffeine_mode is not None and self._caffeine_cookie is None

    def set_caffeine_enabled(self, enabled: bool, duration: str | None = None) -> None:
        """Toggle Caffeine Mode: inhibit suspend and screen blanking app-wide.

        `duration` is a key from caffeine.py: an hours option arms a shut-off
        timer that turns Caffeine Mode off again when it runs out, WHILE_ACTIVE
        ("Until idle" — the default, what a plain click on the button arms)
        follows the sessions instead — holding the machine awake while they
        work, dozing while they rest — and never turns off on its own. Any
        timer already running is cancelled either way, so re-picking a
        duration restarts the clock and none is ever left stale.
        """
        self._cancel_caffeine_timer()
        if enabled != self.caffeine_enabled:
            if enabled:
                self._take_caffeine_inhibit()
            else:
                self._release_caffeine_inhibit()
        # Nothing to count down to if the inhibit didn't take (or was refused).
        if self.caffeine_enabled:
            key = duration or ""
            if follows_activity(key):
                self._caffeine_mode = key
                self._follow_activity()  # arms the grace if nothing is working
                self._caffeine_tick = GLib.timeout_add_seconds(1, self._on_caffeine_tick)
            elif seconds := duration_seconds(key):
                self._caffeine_deadline = GLib.get_monotonic_time() + seconds * 1_000_000
                self._caffeine_tick = GLib.timeout_add_seconds(1, self._on_caffeine_tick)
        self._sync_caffeine_windows()

    def _caffeine_flags(self) -> Gtk.ApplicationInhibitFlags:
        """What Caffeine Mode holds off. SUSPEND always — the machine staying
        awake is the whole point — plus IDLE, which is what also keeps the
        screen lit, only while the user wants the screen kept on."""
        flags = Gtk.ApplicationInhibitFlags.SUSPEND
        if self.state.get_setting("caffeine_keep_screen_on"):
            flags |= Gtk.ApplicationInhibitFlags.IDLE
        return flags

    def _take_caffeine_inhibit(self) -> None:
        """Claim the inhibitor under the current setting, replacing any we
        already hold. The new one is taken before the old is dropped, so the
        machine is never briefly free to sleep in between.

        inhibit() returns 0 when the platform can't inhibit. Turning Caffeine
        Mode on, that has to read as "still off", or every window's toggle
        stays lit over a machine that will happily sleep. Swapping the flags
        under a running Caffeine Mode it must not: the inhibitor we already
        hold is still good, so keep it and leave the setting to land on the
        next attempt rather than letting the screen question turn the whole
        thing off.
        """
        flags = self._caffeine_flags()
        cookie = self.inhibit(self.get_active_window(), flags, _("Caffeine Mode is on")) or None
        if cookie is None:
            return  # refused: whatever we were holding (if anything) stands
        previous = self._caffeine_cookie
        self._caffeine_cookie = cookie
        self._caffeine_flags_held = flags
        if previous is not None:
            self.uninhibit(previous)

    def _release_caffeine_inhibit(self) -> None:
        """Let go of the inhibitor, if one is held. Says nothing about the
        mode: turning Caffeine Mode off comes through here, but so does an
        Until-idle mode starting a doze, which stays armed."""
        if self._caffeine_cookie is None:
            return
        self.uninhibit(self._caffeine_cookie)
        self._caffeine_cookie = None
        self._caffeine_flags_held = None

    def refresh_caffeine_inhibit(self) -> None:
        """Re-take the inhibitor when the keep-the-screen-on setting changed
        under a Caffeine Mode that is already running, so the new answer lands
        without the user toggling the cup off and on. The shut-off timer is
        left alone — only what's being inhibited changes, not for how long.

        Safe to call whenever the setting may have moved: every window is
        resynced either way, since the button's tooltip says what the setting
        promises even while Caffeine Mode is off. A dozing mode holds nothing
        to re-take — the new flags simply apply when work next claims the
        machine.
        """
        if self._caffeine_cookie is not None and self._caffeine_flags() != self._caffeine_flags_held:
            self._take_caffeine_inhibit()
        self._sync_caffeine_windows()

    def _cancel_caffeine_timer(self) -> None:
        if self._caffeine_tick is not None:
            GLib.source_remove(self._caffeine_tick)
        self._caffeine_tick = None
        self._caffeine_deadline = None
        self._caffeine_mode = None

    def _sessions_working(self) -> bool:
        """Whether any session is working right now, for keeping this machine
        awake: any row the service calls busy, tab or no tab, on this machine
        or a remote one (caffeine.any_working says which rows count: no
        archived one, and none only a /bg agent runs), or a tab in some window
        that has no row yet. A window shows one session, so counting only what
        it shows would let a click in the sidebar decide whether this machine
        sleeps. With the link down nothing counts (caffeine.link_counts): the
        grace starts, which a service that is only restarting is back well
        within."""
        connection = self._connection
        if not link_counts(connection.state if connection is not None else None):
            return False
        if any_working(self.store.items_unordered(), self.store.row_out_of_sight):
            return True
        for window in self.get_windows():
            working = getattr(window, "has_working_session", None)
            if working is not None and working():
                return True
        return False

    def _follow_activity(self) -> None:
        """Point the inhibitor at the sessions. `follow_poll` holds the rule;
        this is the poll around it, doing whatever it says: take the machine
        back (work resumed under a doze), let it go (the grace ran out — the
        mode stays armed), or leave the running countdown be.

        Polled from the tick rather than pushed by the store and the windows:
        the answer is a walk over the rows' flags, and reading it live means no
        missed signal — a window closing on a busy tab, a session torn down — can
        leave the machine awake with nothing left to work for, or dozing
        through a session that picked work back up.
        """
        # The grace is read fresh every poll, so a changed setting takes
        # effect the next time the sessions go quiet — no toggle needed. A
        # countdown already running keeps its old deadline (follow_poll never
        # rewrites one), which beats yanking it around under the user.
        grace_s = grace_seconds(self.state.get_setting("caffeine_idle_grace_minutes"))
        deadline, action = follow_poll(
            working=self._sessions_working(),
            holding=self._caffeine_cookie is not None,
            deadline=self._caffeine_deadline,
            now=GLib.get_monotonic_time(),
            grace=grace_s * 1_000_000,  # the poll's clock is µs
        )
        changed = deadline != self._caffeine_deadline
        self._caffeine_deadline = deadline
        if action == "take":
            # A refused take (the platform can't inhibit) leaves the cookie
            # unset, and the next poll simply asks again.
            self._take_caffeine_inhibit()
            changed = True
        elif action == "release":
            self._release_caffeine_inhibit()
            changed = True
        if changed:
            # The countdown appeared, went away, or gave way to a doze — and
            # a doze starting or ending reword the tooltip too; every header
            # needs to hear about it.
            self._sync_caffeine_windows()

    def _on_caffeine_tick(self) -> bool:
        """Once a second while a timer runs: redraw the countdowns, and turn
        Caffeine Mode off when the deadline passes. A sessions-following mode
        never turns off here — the poll swings it between holding and dozing
        until the user ends it, so its tick runs for the mode's whole life."""
        if follows_activity(self._caffeine_mode or ""):
            self._follow_activity()
            if self.caffeine_remaining is not None:
                self._sync_caffeine_windows()  # a grace is counting down
            return GLib.SOURCE_CONTINUE
        if self.caffeine_remaining:
            self._sync_caffeine_windows()
            return GLib.SOURCE_CONTINUE
        # Forget the source before turning off: this callback *is* the source,
        # and returning REMOVE below is what disposes of it.
        self._caffeine_tick = None
        self.set_caffeine_enabled(False)
        return GLib.SOURCE_REMOVE

    def _sync_caffeine_windows(self) -> None:
        for window in self.get_windows():
            sync = getattr(window, "sync_caffeine_toggle", None)
            if sync is not None:
                sync()

    def _new_window(self) -> MainWindow:
        window = MainWindow(application=self, state=self.state, store=self.store)
        if self._connection is not None and self._connection.state != "connected":
            # Not connected as it opens (a first subscribe that was refused,
            # a window opened mid-reconnect): the banner says so at once.
            self._on_connection_state(self._connection.state)
        window.sync_legacy_banner()
        self._present(window)
        return window

    def open_new_window(self) -> MainWindow:
        """Public entry for the row/project menus that launch a session into a
        fresh window; the empty window is the caller's to fill."""
        return self._new_window()

    def _main_window(self) -> MainWindow | None:
        """The active window, unless that's a popped-out editor window (or
        some other non-main window): those must never be handed a main
        window's job, so fall back to any main window that exists."""
        window = self.get_active_window()
        if isinstance(window, MainWindow):
            return window
        return next((w for w in self.get_windows() if isinstance(w, MainWindow)), None)

    def archive_session_now(self, session_id: str) -> None:
        """Archive a session for an action its own tab started and need not
        have outlived (`TerminalTab._pr_action_host`: a merge and archive whose
        tab was put away while `gh` ran), through the window that shows it, else
        the main one, whose archive asks and undoes as every other does. One
        that was archived by hand meanwhile, its tab gone with it, is left."""
        shown = session_window(self, session_id)
        window = shown or self._main_window()
        if window is not None and (shown is not None or not self.state.is_archived(session_id)):
            window.activate_action("win.archive-session-now", GLib.Variant("s", session_id))

    def _on_focus_session(self, _action, param: GLib.Variant) -> None:
        self.focus_session_id(param.get_string())

    def focus_session_id(self, session_id: str) -> bool:
        """Go to the session a notification, a desktop notification or a
        status icon row names: the one road for all of them. The tab it has
        is raised, in whichever window; with none the session is opened in
        the main window as a click on its sidebar row would (attached when
        it runs, resumed when it ended; `notifycenter.click_target` says
        which ids open what). True when a tab was raised or opened; the
        window is presented either way."""
        # The notification came from one specific tab, which may not be in the
        # window that happens to be active — go to the window that has it.
        window = session_window(self, session_id) if session_id else None
        if window is not None:
            # focus_session presents the window itself; go first so a tray
            # token is spent on this raise and not left for a later one.
            self._present(window)
            return window.focus_session(session_id)
        window = self._main_window()
        if window is None:
            return False
        self._present(window)
        connected = self._connection is None or self._connection.state == "connected"
        placeholder = (
            uistate.open_tab_pty(session_id) is not None or notifycenter.is_client_local(session_id)
        )
        session = self.store.get_session(session_id) if connected and not placeholder else None
        target = notifycenter.click_target(
            session_id,
            connected=connected,
            placeholder=placeholder,
            known=session is not None,
            archived=self.state.is_archived(session_id),
        )
        if target == notifycenter.GO_OWE:
            self._focus_owed = session_id  # `_on_connected` goes there
        elif target == notifycenter.GO_PLACEHOLDER:
            return window._open_placeholder(session_id)
        elif target == notifycenter.GO_OPEN:
            window.open_session(session)
            return session_window(self, session_id) is not None
        return False

    def do_activate(self) -> None:
        if getattr(self, "_mismatch_asking", False) or getattr(self, "state", None) is None:
            # A second launch landing while the startup's mismatch dialog
            # runs its own loop (or a startup that never connected): there
            # is no app to activate yet.
            return
        # A relaunch is a way back for a hidden window, and the way the notice
        # names where there is no tray host to point at.
        self._dismiss_hide_notice()
        window = self._main_window()
        if window is None:
            window = self._new_window()
            if self._connection is not None and self._connection.state != "connected":
                # A first subscribe that was refused (spec D6): nothing is
                # known yet, neither the open tabs nor the settings the launch
                # reads. It all waits for the reconnect (`_on_connected`).
                self._launch_owed = window
            else:
                self._launch_work(window)
        window.present()
        if self._owed_posted:
            # Once the window has had the time to be the active one: a card in
            # it, and not a desktop notification.
            GLib.timeout_add_seconds(1, self._announce_owed)

    def _launch_work(self, window: MainWindow) -> None:
        """What a launch's first window does once the mirrors are filled: at
        once on a launch that connected, on the reconnect otherwise."""
        # The tabs this device had open on this service come back, attached
        # where the service still runs them, else resumed (open_tabs, §3.21);
        # with none recorded, the session that was active, when the setting
        # asks for it. Extra windows (Ctrl+Shift+N) start empty.
        window.reopen_tabs()
        if self.state.get_setting("caffeine_on_launch"):
            self.set_caffeine_enabled(
                True, duration=self.state.get_setting("caffeine_launch_timer") or ""
            )
        # Once per install, and only on a launch: an extra window is not a
        # first impression, and neither is one opened from a notification.
        # The welcome comes first — what runs Claude on the user's behalf,
        # and the agent CLI's location when a launch can't find it, which
        # blocks until answered (there is no app without it). The rest
        # of the launch's welcome-work takes its turn after — immediately
        # on a launch that owes no welcome.
        # _after_welcome only builds the closure; nothing in it runs
        # until the dialog is answered (or at once, when none shows).
        welcome.maybe_show(window, self.state, self.store, then=self._after_welcome(window))

    def _after_welcome(self, window: MainWindow):
        """The welcome-work that waits on the welcome dialog: the GitHub
        notice, and the expired-login repair — with the CLI in place but the
        login expired, one throwaway headless run refreshes the token in the
        background, then the usage panel and model catalog are re-asked (see
        tokenrefresh). It waits because its switch is on the dialog: a repair
        that ran first would be a run the dialog discloses after the fact.
        The sequencing here covers only this launch check; the usage panel
        asks for the same repair from under the open dialog when its first
        fetch is refused, and tokenrefresh itself refuses both until the
        dialog is answered."""

        def then() -> None:
            ghwelcome.maybe_show(window, self.state)
            # The service's login repair (the ``login.repair`` job, on its
            # machine's ~/.claude): heard back when it refreshed. Skipped on
            # a service with no jobs (D5).
            if apilink.has(protocol.CAP_JOBS):
                jobclient.start("login.repair", {"mode": "start"}, self._on_login_repair)
            # The update check waits on the welcome too — not for a switch
            # on the dialog, but so a card never slides in over it — and
            # then asks again every hour, which updatecheck turns into one
            # query a day.
            self._check_for_updates()
            GLib.timeout_add_seconds(updatecheck.POLL_S, self._check_for_updates)
            # The archive sweep is the service's, on its own timer
            # (ServiceCore.start_housekeeping, PR-1.12d); the update check
            # stays here: it describes this client's package.

        return then

    def _on_login_repair(self, event: jobclient.JobEvent) -> None:
        # The job's event lands on the main loop; the model catalog is
        # already retried by the time a refresh is reported, so only the
        # usage panels are left to tell.
        if event.ok and event.result.get("refreshed") is True:
            self._refetch_usage_panels()

    def _refetch_usage_panels(self) -> bool:
        for window in self.get_windows():
            if isinstance(window, MainWindow):
                window.sidebar.usage_panel.refetch()
        return GLib.SOURCE_REMOVE

    # -- a newer Collins ---------------------------------------------------------

    def _check_for_updates(self) -> bool:
        """Ask updatecheck whether a query is due (the switch, the harness
        gates and the once-a-day file are all its to weigh); a release worth
        announcing comes back on the worker thread. True, so the hourly
        timer that calls this keeps going."""
        updatecheck.maybe_start(self._on_update_available)
        return GLib.SOURCE_CONTINUE

    def _on_update_available(self, release: updatecheck.Release) -> None:
        # Worker-thread callback (updatecheck.maybe_start): the widgets are
        # the main loop's.
        GLib.idle_add(self.announce_update, release)

    def announce_update(self, release: updatecheck.Release) -> bool:
        """A newer Collins is out: the row, the sound, and — by where the
        user is — the card or the desktop notification (see
        notifycenter.delivery for the update's cells). The row goes in
        first, so the card holds the row the center will find when it is
        clicked, and a click on either opens the release's page (see
        MainWindow._open_notification and _on_open_update). Where the
        user is: in Collins when any main window is active, away from it
        otherwise — the tab-level distinction of a session's notification
        has no meaning for a thing no session raised. The *In-app
        notifications* switch has its say the way it does for every card
        (notifycenter.without_cards). Public for the e2e check, which
        hands in a release rather than asking GitHub for one."""
        row = updatecheck.notification(self.notification_center, release)
        if self._announce_of_no_session(row, post=True):
            notification = Gio.Notification.new(row.title)
            notification.set_body(row.body)
            notification.set_icon(Gio.ThemedIcon.new(self.get_application_id() or APP_ID))
            notification.set_default_action_and_target("app.open-update", GLib.Variant("s", row.url))
            self._update_desktop_sent = True
            self.send_notification(updatecheck.DESKTOP_KEY, notification)
        return GLib.SOURCE_REMOVE

    def announce_archived_running(self, row: notifycenter.Notification) -> None:
        """Sessions archived by an earlier version run on (the service's row,
        once in its state file's life): announced as an update is, and a click
        asks whether to stop them (`win.stop-archived-running`)."""
        if self._announce_of_no_session(row):
            notification = Gio.Notification.new(row.title)
            notification.set_body(row.body)
            notification.set_icon(Gio.ThemedIcon.new(self.get_application_id() or APP_ID))
            notification.set_default_action("app.stop-archived-running")
            self._archived_desktop_sent = True
            self.send_notification(ARCHIVED_RUNNING_KEY, notification)

    def _announce_of_no_session(self, row: notifycenter.Notification, post: bool = False) -> bool:
        """Deliver *row*, which no session raised, where the user is: the card
        and the sound, the row itself with *post* (else it is in the history
        already). True when a desktop notification is wanted as well, which
        only the caller knows the click of."""
        windows = [w for w in self.get_windows() if isinstance(w, MainWindow)]
        active = next((w for w in windows if w.is_active()), None)
        focus = notifycenter.FOCUS_ELSEWHERE if active is not None else notifycenter.FOCUS_UNFOCUSED
        deliveries = notifycenter.delivery(row.kind, focus)
        if not self.state.get_setting("inapp_notifications"):
            deliveries = notifycenter.without_cards(deliveries)
        if post and notifycenter.DELIVER_ROW in deliveries:
            row = self.notification_center.post(row)
        if notifycenter.DELIVER_CARD in deliveries and active is not None:
            active.notify_cards.show(row)
        if notifycenter.DELIVER_SOUND in deliveries:
            notifysound.play(self.state.get_setting(notifypanel.SOUND_SETTING))
        return notifycenter.DELIVER_DESKTOP in deliveries

    def _on_stop_archived_running(self, *_args) -> None:
        """The desktop notification's click: the question, on a main window."""
        self._present_main_window()
        window = self._main_window()
        if window is not None:
            window.activate_action("win.stop-archived-running", None)
        for row in self.notification_center.rows():
            if row.kind == notifycenter.KIND_ARCHIVED_RUNNING:
                self.notification_center.mark_read(row.id)

    def _on_open_update(self, _action, param: GLib.Variant) -> None:
        """The desktop notification's click: open the release's page from
        a main window (the browser launch wants a parent), and read every
        update row — the user has gone where they all point."""
        url = param.get_string() or updatecheck.RELEASES_URL
        window = self._main_window()
        if window is not None:
            open_uri(window, url)
        for row in self.notification_center.rows():
            if row.kind == notifycenter.KIND_UPDATE:
                self.notification_center.mark_read(row.id)


def main() -> int:
    from . import i18n
    from .state import AppState

    # COLLINS_LOG=INFO (or DEBUG) surfaces diagnostic logs on the console,
    # e.g. bgstatus's watch-dir and refresh activity. Timestamped, so the
    # window's lines read beside the service's (start-debug logs both).
    logging.basicConfig(
        level=(os.environ.get("COLLINS_LOG") or "WARNING").upper(),
        format="%(asctime)s collins %(levelname)s %(name)s: %(message)s",
    )
    i18n.init(AppState(migrate=True).get_setting("language"))
    app = App()
    return app.run(sys.argv)
