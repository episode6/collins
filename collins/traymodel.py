# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What the status icon shows, worked out without a toolkit.

The item itself is D-Bus plumbing (statusicon.py); everything it *decides* is
here, so it can be unit-tested in CI, which has no GTK typelibs at all (see
tests/conftest.py). Given the sessions of the moment — the tabs open across
every window, and the sessions the service runs with no tab in any of them —
this returns the four things the StatusNotifierItem exports:

- **`Status`**: `Passive` with no session (a host may hide the item),
  `Active` with any, `NeedsAttention` once something is unread.
- **The badge text** composited onto the icon: `""`, `"1"`…`"9"`, `"9+"` —
  and beside it the **artwork** the badge lands on (`artwork_for`): the
  glass pours the sidebar's barber pole while anything is working, holds the
  drink while something is unread, and stands empty otherwise — nothing
  running, nothing waiting, nothing to look at (statusicon.panel_icon_name).
- **The tooltip**, the same state in words.
- **The menu layout** as plain data — labels, markers, actions and the
  separators that survive — which the DBusMenu export walks.

**The badge counts unread notifications**: every unlooked-at finished run is
one (the notification center's synthetic row, which tracks the sidebar's
green pulse one-for-one), plus every message and bell nobody has gone to.
The number arrives here ready-made (`unread`) from notifycenter.py — the one
place it is decided, so the tray, the dock and the header's bell can never
disagree — and this module only draws it. Never unread + working: a number
that climbs because an agent *started* tells the user something they cannot
act on and that will resolve itself. The badge means "n things are waiting for
you", so a badge reading `0` while three agents work is correct, and the
tooltip carries both numbers for the curious.

That holds both ways round: a session already flagged unread that goes back
to work drops out of the count for as long as the run lasts, because it is no
longer waiting for anyone — exactly what its row says, where the barber pole
takes the guide line off the green pulse (see the `.unread` CSS in app.py).
The flag itself is untouched, so the badge comes back the moment the turn
ends, alongside the pulse. The rule is session_marker's, applied by the app
where it feeds the center (see App._sync_green), so a menu row and the badge
read the same answer.

A tab is not what puts a session in the menu: one the service runs with no
tab has a row like any other (`tabless_sessions`), flagged by the service (a
`notify_user` message or a finished run) and working when the service says so,
and a click on it opens it (see App.focus_session_id). One that has no id yet
is a "New session" row under its pty's name, as in the sidebar. What is left
out is a session that has ended and has no tab (its unread notifications are in
the badge's number, which is the center's), and an archived one, running or
not, tab or no tab. No flag outlives the
*sidebar's* row: archiving clears it (see the store's `_put_away`), so the
badge can never count a session the user has put out of sight and has no way
left to clear. Tabs whose session id hasn't resolved yet have no id to jump
to, so they arrive as a bare count (`placeholders`) instead: they hold the
item `Active`, but get no row.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from .i18n import _

# org.kde.StatusNotifierItem.Status values.
STATUS_PASSIVE = "Passive"
STATUS_ACTIVE = "Active"
STATUS_ATTENTION = "NeedsAttention"

# What a menu row does when clicked. Session rows carry the session id as
# their target; the rest take none. "show" is the item's own present-the-
# window behavior (what Activate does), not an app action.
ACTION_SHOW = "show"
ACTION_FOCUS = "focus-session"
ACTION_NEW_WINDOW = "new-window"
ACTION_QUIT = "quit"

# What a session row has to say about itself, if anything.
MARKER_WORKING = "working"
MARKER_UNREAD = "unread"

# What is in the glass. The names are the suffixes of the panel artwork's
# variants (statusicon.PANEL_ICON_SUFFIX + one of these); the full glass is
# the plain panel drawing, so it has no suffix.
ARTWORK_EMPTY = "-empty"
ARTWORK_FULL = ""
ARTWORK_WORKING = "-working"

# A jump list, not a second sidebar: the most recently active handful, and
# the window for anything else.
SESSION_ROW_CAP = 8
# Past this the badge would need a second digit at 22px. "9+" is enough.
BADGE_MAX = 9
# Session titles run to a whole first message; a shell menu sized to one is
# unusable.
LABEL_MAX = 60

APP_NAME = "Collins"


@dataclass(frozen=True)
class TraySession:
    """One session, open in a tab or running with none, as much of it as the
    icon cares about."""

    session_id: str
    project: str = ""
    title: str = ""
    busy: bool = False
    unread: bool = False
    last_active: float = 0.0


@dataclass(frozen=True)
class MenuEntry:
    """One row of the DBusMenu layout. `id` is its item id (1-based; 0 is the
    root the export owns). A separator carries nothing else."""

    id: int = 0
    label: str = ""
    action: str = ""
    target: str = ""
    marker: str = ""
    separator: bool = False
    enabled: bool = True  # False for a line that only says something


@dataclass(frozen=True)
class TrayView:
    """Everything the item exports, for one moment of app state."""

    status: str = STATUS_PASSIVE
    badge: str = ""
    artwork: str = ARTWORK_EMPTY
    tooltip: str = ""
    menu: list[MenuEntry] = field(default_factory=list)
    sessions: int = 0
    working: int = 0
    unread: int = 0


def badge_text(unread: int) -> str:
    """The number drawn on the icon. Empty means "draw no badge"."""
    if unread <= 0:
        return ""
    if unread > BADGE_MAX:
        return f"{BADGE_MAX}+"
    return str(unread)


def artwork_for(working: int, unread: int) -> str:
    """Which glass to draw, from the working count and the badge's number.

    Working wins: the barber pole is the one state the user can do nothing
    about, and it goes up on the first session to start and comes down on the
    last to stop, whatever the badge says meanwhile (a flagged session that
    goes back to work is under a pole in the sidebar too). Unread pours the
    drink — there is something in the glass for the user. With neither, the
    glass is empty: nothing working and nothing waiting, so a glance at the
    panel says "nothing to do here" without a badge to read. Idle sessions
    do not fill it — the tooltip and the menu count those.
    """
    if working > 0:
        return ARTWORK_WORKING
    return ARTWORK_FULL if unread > 0 else ARTWORK_EMPTY


def status_for(sessions: int, unread: int, hidden_windows: bool = False) -> str:
    """The Status value for a session count and an unread count.

    Unread wins outright, including over a session count of zero — an
    ordinary state now that the count is the notification center's (a message
    or a bell from a session whose tab has since closed still counts), and
    the right answer regardless: a host that has hidden a Passive item defers
    every property change until the item goes Active again, so a badge
    landing on a Passive item would be invisible until something else moved.

    Hidden windows hold the item Active on their own. With everything on
    screen a session count is enough — a hidden window's tabs keep feeding
    the count, so hiding never drops the item to Passive by itself — but the
    icon is a hidden window's only reliable way back, and a host may take a
    Passive item out of the panel. As long as anything is hidden, the item
    stays findable.
    """
    if unread > 0:
        return STATUS_ATTENTION
    return STATUS_ACTIVE if sessions > 0 or hidden_windows else STATUS_PASSIVE


def _count_phrase(n: int, one: str, many: str) -> str:
    """One tooltip clause. Both forms are separate msgids rather than an
    ngettext pair: the translations are a flat msgid→msgstr dict, so a plural
    entry would go untranslated in every language (see po/generate.py)."""
    return _(one) if n == 1 else _(many).format(n=n)


def tooltip_for(sessions: int, working: int, unread: int, name: str = APP_NAME) -> str:
    """The item's tooltip: the app's name, then whatever is worth saying.

    Working and unread clauses appear only when they are non-zero, so an idle
    app reads "Collins — 2 sessions" rather than trailing two zeroes.
    """
    if sessions <= 0:
        return f"{name} — {_('no sessions running')}"
    clauses = [_count_phrase(sessions, "1 session", "{n} sessions")]
    if working > 0:
        clauses.append(_count_phrase(working, "1 working", "{n} working"))
    if unread > 0:
        clauses.append(_count_phrase(unread, "1 unread", "{n} unread"))
    return f"{name} — {', '.join(clauses)}"


def session_label(session: TraySession) -> str:
    """A session row's text: "project — title", truncated to fit a menu."""
    parts = [part for part in (session.project.strip(), session.title.strip()) if part]
    label = " — ".join(parts) or session.session_id
    if len(label) > LABEL_MAX:
        label = label[: LABEL_MAX - 1].rstrip() + "…"
    return label


def session_marker(session: TraySession) -> str:
    """Working outranks unread on a row that is somehow both: the run the flag
    was raised for has been overtaken by another that is still going.

    The badge is counted through this same answer — the app asks it before
    it tells the notification center a session is green (see App._sync_green)
    — so what a menu row says and what the icon counts can never disagree.
    """
    if session.busy:
        return MARKER_WORKING
    return MARKER_UNREAD if session.unread else ""


def session_rows(sessions: list[TraySession]) -> list[TraySession]:
    """The sessions that get a row: most recently active first, capped.

    Ties break on the session id so the order is stable — several tabs opened
    in the same second must not shuffle between two rebuilds of the menu.
    """
    ordered = sorted(sessions, key=lambda s: (-s.last_active, s.session_id))
    return ordered[:SESSION_ROW_CAP]


def session_entry(item) -> TraySession:
    """A row of the store's (`models.SessionItem`) as the icon reads it."""
    return TraySession(
        session_id=item.session_id,
        project=item.session.project_name,
        title=item.display_name,
        busy=item.busy,
        unread=item.unread,
        last_active=item.session.mtime,
    )


def tabless_sessions(
    items: Iterable,
    unresolved: Mapping[int, str],
    *,
    shown: Callable[[str], bool],
    pty_shown: Callable[[int], bool],
    archived: Callable[[str], bool],
    project_of: Callable[[str], str],
) -> list[TraySession]:
    """The sessions the service runs that no window has a tab for.

    *items* are the store's rows, of which the running ones count, unless a
    window shows them (*shown*, by session id) or they are *archived*.
    *unresolved* is the agent ptys whose session has no id yet, each with its
    directory: a session just started, a thread whose prompt was never sent, an
    unsandboxed fork for as long as it lives. Each that no window shows
    (*pty_shown*) is a "New session" of its directory's project (*project_of*),
    under the ``pty:<id>`` a click on the sidebar's own such row goes by. The
    service says nothing of its work or its age, so it carries no marker and
    sorts last.
    """
    rows = [
        session_entry(item)
        for item in items
        if item.running and not archived(item.session_id) and not shown(item.session_id)
    ]
    rows += [
        TraySession(session_id=f"pty:{pty}", project=project_of(cwd), title=_("New session"))
        for pty, cwd in sorted(unresolved.items())
        if not pty_shown(pty)
    ]
    return rows


def _numbered(entries: list[MenuEntry]) -> list[MenuEntry]:
    """Drop the separators with nothing above them, then hand out item ids.
    Separators are written unconditionally around the session rows and
    collapse here, so an empty jump list leaves one divider, not two."""
    kept: list[MenuEntry] = []
    for entry in entries:
        if entry.separator and (not kept or kept[-1].separator):
            continue
        kept.append(entry)
    return [
        MenuEntry(
            id=index,
            label=entry.label,
            action=entry.action,
            target=entry.target,
            marker=entry.marker,
            separator=entry.separator,
            enabled=entry.enabled,
        )
        for index, entry in enumerate(kept, start=1)
    ]


def menu_entries(
    sessions: list[TraySession], hidden_windows: bool = False, lent: int = 0
) -> list[MenuEntry]:
    """The whole menu, top to bottom.

    Kept flat on purpose: a submenu in a tray menu is a usability tax, and
    shell menus cap their height the way the app's own popovers do.

    The first row says when there are hidden windows to show. A user who hid
    the window comes to this menu to get it back, and "(Hidden)" is the
    confirmation that Collins went to the panel rather than away; with
    everything on screen the row is a plain raise and keeps its plain name.

    `lent` is how many sessions have access to this computer (client reach):
    one line under the first says so while there are any, and does nothing. It
    is what still says it with every window closed to the panel.
    """
    entries = [
        MenuEntry(
            label=_("Show Collins (Hidden)") if hidden_windows else _("Show Collins"),
            action=ACTION_SHOW,
        ),
    ]
    if lent > 0:
        entries.append(
            MenuEntry(
                label=_count_phrase(lent, "Client access: 1 session", "Client access: {n} sessions"),
                enabled=False,
            )
        )
    entries.append(MenuEntry(separator=True))
    for session in session_rows(sessions):
        entries.append(
            MenuEntry(
                label=session_label(session),
                action=ACTION_FOCUS,
                target=session.session_id,
                marker=session_marker(session),
            )
        )
    entries.extend(
        [
            MenuEntry(separator=True),
            MenuEntry(label=_("New window"), action=ACTION_NEW_WINDOW),
            MenuEntry(label=_("Quit"), action=ACTION_QUIT),
        ]
    )
    return _numbered(entries)


def tray_view(
    sessions: list[TraySession],
    placeholders: int = 0,
    unread: int = 0,
    name: str = APP_NAME,
    hidden_windows: bool = False,
    lent: int = 0,
) -> TrayView:
    """Everything the item exports, from the sessions (the open tabs and
    those running with none, each once) and the notification center's count.

    `placeholders` is how many open tabs have no session id yet: they count
    towards the totals but cannot be jumped to, so they get no row.

    `unread` is the badge's number, taken as given: the notification center's
    unread_count() (see notifycenter and the module docstring). It is not
    recomputed from the sessions' flags here — a session's `unread` decides
    its menu marker only — because the count includes rows no session list
    can see: a message or a bell from a session whose tab has since closed,
    or a finished run on a tab still waiting for its id. A negative number is
    read as none.

    `hidden_windows` is whether any main window is hidden right now — windows
    that closed to the panel with their sessions running. Their tabs arrive
    in `sessions` like anyone else's (the aggregate walks every window,
    on screen or not), so the counts already stay honest; the flag is for the
    two things a count can't say: the first menu row names the hidden state,
    and the item stays Active while the icon is the only way back (see
    status_for).

    `lent` is how many sessions have access to this computer, for the menu's
    line about it; the item stays Active for one that is in no list (an
    archived session that still runs).
    """
    placeholders = max(placeholders, 0)
    unread = max(unread, 0)
    open_count = len(sessions) + placeholders
    working = sum(1 for session in sessions if session.busy)
    return TrayView(
        status=status_for(max(open_count, lent), unread, hidden_windows),
        badge=badge_text(unread),
        artwork=artwork_for(working, unread),
        tooltip=tooltip_for(open_count, working, unread, name=name),
        menu=menu_entries(sessions, hidden_windows, lent),
        sessions=open_count,
        working=working,
        unread=unread,
    )


def tokened_action(action, token: str, deliver):
    """Wrap a menu action with the activation token that came with its click.

    `deliver` gets the token just before the action runs and "" as soon as it
    has run — returned from or raised out of alike — so the token can never
    outlive the one action it was minted for. With no token, or nobody to
    deliver it to, the action comes back unwrapped.
    """
    if not token or deliver is None:
        return action

    def run() -> None:
        deliver(token)
        try:
            action()
        finally:
            deliver("")

    return run
