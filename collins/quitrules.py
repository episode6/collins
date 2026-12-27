"""What quitting does with each tab, GTK-free (spec §3.10, §3.12, §3.21).

`window.py` asks these for every tab when the window goes: the nothing-busy
fast path of `_on_close_request`, the plain *Quit*'s `do_detach`, and
`open_tab_entries`, the record the next launch reopens. The facts come from
the tab's mirror (`clientsession.ClientSession`): whether it shows a pty,
whether the CLI has come and gone (`cli_exited`: False for a spawn or an
attach whose first facts have not landed, so a quit a second after a
launch loses nothing — PR 605's review, should-fix 5), whether it is an
unstarted New Thread (an empty first prompt never sent).

The rules, from §3.10 "closing a tab ends it; quitting ends nothing":

- *Stop Sessions and Quit* (`exit`) releases every pty: today's close-all.
- A shell left after its CLI exited is no session to leave running: it is
  released whatever the setting (the 2026-10-05 review of PR 605).
- An unstarted New Thread has nothing to keep: a plain Quit tears it down
  as the fast path always did, instead of leaving a CLI at an empty prompt
  in the service and a "New session" row for every thread opened and
  abandoned (should-fix 2). It is never recorded as an open tab.
- Everything else detaches and is recorded, in tab order.

**A switch asks too** (`switch_fate`, `MainWindow._make_room`): a window
shows one session, so selecting a tab puts the window's others away. The
session of a tab put away runs on in the service, whatever it is doing, and
its terminal panel's shells with it (*keeps_shells*,
`TerminalTab.keeps_panel_commands`: the service has to say that it keeps them,
and a command in a terminal of this device ends with the tab whatever it says). A
tab stays open beside the selected one only while it holds something the
switch would end: unsaved editor buffers, text a person has not sent that is
kept nowhere else (`TerminalTab.unsent_text`), or a command in the panel of a
tab whose shells go with it, one that would close or one on a service that
keeps none. What this computer lends its session is none: it outlives the
tab, and the sidebar row shows it (client reach). *unstarted* is no input
there: a thread whose first prompt was just sent reads as unstarted until
its transcript appears, and must not be ended by a click on another row.
*untouched* is (`TerminalTab.untouched`): a new session this tab started and
nobody sent anything to closes, instead of leaving a CLI at an empty box and
a "New session" row for each one opened and left. Anything less certain
detaches.
"""

from __future__ import annotations

from collections.abc import Iterable

from .i18n import _

RELEASE = "release"  # the pty ends with the tab (TerminalTab.release_pty)
DETACH = "detach"  # the pty runs on in the service (TerminalTab.detach_pty)
KEEP = "keep"  # the tab stays open beside the one switched to
CLOSE = "close"  # the tab closes, and what it showed ends with it


def tab_fate(*, behavior: str, has_pty: bool, cli_exited: bool, unstarted: bool) -> str | None:
    """What a quit that asks nothing more does with one tab: `RELEASE`,
    `DETACH`, or None for a tab with no pty to speak of (a new-chat screen,
    a tab already released). *behavior* is the `quit_with_running_sessions`
    setting; only `exit` ends a running session."""
    if not has_pty:
        return None
    if behavior == "exit" or cli_exited or unstarted:
        return RELEASE
    return DETACH


def switch_fate(
    *,
    terminal: bool,
    settling: bool,
    new_chat: bool,
    has_pty: bool,
    cli_exited: bool,
    editor_dirty: bool,
    panel_busy: bool,
    unsent: bool,
    untouched: bool,
    keeps_shells: bool,
) -> str:
    """What selecting another tab does with this one: `KEEP`, `DETACH` or
    `CLOSE`. *terminal*: a session's tab (a replay is none). *settling*: a
    close is being asked about or draining, a new chat's Send is held or its
    prompt is not typed yet; it finishes by itself. *editor_dirty* and
    *unsent* are what a detach would end; *panel_busy*, a command in its
    terminal panel, is one only where the shells do not outlive the tab: it is
    closed and not detached, or not *keeps_shells*. A tab whose facts have
    not landed yet has a pty and no `cli_exited`, and detaches. A new-chat
    screen closes; its draft is saved by the close, and so does an *untouched*
    thread, whose session ends as a quit would end it."""
    if settling:
        return KEEP
    if not terminal:
        return CLOSE
    closes = new_chat or not has_pty or cli_exited or untouched
    if editor_dirty or unsent or (panel_busy and (closes or not keeps_shells)):
        return KEEP
    return CLOSE if closes else DETACH


def has_text(values: Iterable[object]) -> bool:
    """Whether any of *values* is text with something in it: what a box holds
    counts as unsent only then, so an empty or whitespace one keeps no tab
    open."""
    return any(isinstance(value, str) and bool(value.strip()) for value in values)


def records_as_open(*, has_pty: bool, cli_exited: bool, unstarted: bool, settling: bool) -> bool:
    """Whether a tab is an `open_tabs` entry: it shows a pty whose CLI is up
    or still coming up, it is not an unstarted New Thread, and it is not
    mid-close (the person is ending it)."""
    if not has_pty or settling:
        return False
    return not cli_exited and not unstarted


# -- the quit dialog's words (`MainWindow._confirm_quit`, the `ask` setting) ----------


def quit_heading(agent_busy: int, panel_busy: bool) -> str:
    """The dialog's heading: how many *sessions* keep running — the agents
    owning their terminals, not a tab that is busy only in its terminal
    panel (should-fix 3). With no agent busy the heading names the panel's
    command, the one thing the quit then has to say."""
    if agent_busy == 0 and panel_busy:
        return _("A command is running in a terminal panel")
    if agent_busy == 1:
        return _("1 session keeps running in the Collins service")
    return _("{n} sessions keep running in the Collins service").format(n=agent_busy)


def quit_body(
    *, other_windows: bool, panel_busy: bool, keeps_shells: bool, tray_present: bool,
    first_notice: bool, lent: int = 0
) -> str:
    """The dialog's body. A command running in a terminal panel is named when
    there is one (`panel_busy`). *keeps_shells*: every such panel's shells run
    on with their sessions, and only *Stop Sessions and Quit* ends them.
    Without it *Quit* ends them too, with their tabs, and nothing else would
    say so before the command is killed. *other_windows*: this
    window closes, Collins does not; *tray_present*: a hidden window has a
    status icon to come back from; *first_notice*: the once-per-device
    sentence that the icon's going is no sign the agents did; *lent*: how many
    sessions have access to this computer (client reach), which ends with
    Collins and so not with a window that leaves others open."""
    if other_windows:
        parts = [_("This window closes and its agents keep working. Stop Sessions "
                   "and Quit asks each agent to exit first.")]
    else:
        parts = [_("Quit closes Collins and leaves every agent working; the session "
                   "you were looking at comes back the next time Collins opens. "
                   "Stop Sessions and Quit asks each agent to exit first.")]
    if panel_busy and keeps_shells:
        parts.append(_("A command running in a terminal panel keeps running with its session. "
                       "Stop Sessions ends it."))
    elif panel_busy:
        parts.append(_("The command running in a terminal panel ends either way: "
                       "panel shells go with their tabs. Only Keep Running keeps it."))
    if lent and not other_windows:
        parts.append(
            _("Quitting ends the access 1 session has to this computer.")
            if lent == 1
            else _("Quitting ends the access {n} sessions have to this computer.").format(n=lent)
        )
    parts.append(_("Keep Running hides the window and leaves every "
                   "session exactly as it is."))
    if not tray_present:
        parts.append(_("Without a status icon, a hidden window comes back by "
                       "launching Collins again."))
    if first_notice:
        parts.append(_("Collins's status icon leaves with the window; "
                       "the sessions keep running."))
    return " ".join(parts)


# -- the banner over a service that predates this window (server-side spec D18) -----


def legacy_banner_words(remote: bool, default_id: bool) -> str:
    """What the banner says, beside its *Restart service* button. The command
    is named where it would work: a remote's service and the default app id's
    run under that unit, and another app id's is a detached spawn no unit
    names (ruling 23)."""
    words = _("This service predates this window. Restart it to use every feature.")
    if remote or default_id:
        words += " " + _("Or run {command} where it runs.").format(
            command="systemctl --user restart collins-service.service"
        )
    return words


# -- the *Restart service* dialog's body (`MainWindow._ask_restart_service`, §3.21) ---


def restart_body(
    *, sessions: int, busy: int, background: int, keeper: bool = False, unkept: int = 0, mismatch: int = 0
) -> str:
    """The blast radius of a service restart. *sessions* are the agent ptys
    the service runs and *busy* how many of them are working. Without a
    keeper they end with the service (gracefully; each open tab resumes
    its own once it is back); with one (*keeper*, PR-3.6: the service's
    status names the keeper that holds the ptys) they run on through the
    restart, blocked on their output for the moment it takes, and each
    open tab shows its own again, except the *unkept* ones (started while
    the keeper was away), which end and resume. *mismatch* is how many
    sessions a keeper holds that this service cannot take over, an older
    one or one it could not read (the status's `keeper_mismatch` or
    `keeper_held`): stopping that keeper is the way on.
    *background* are the rows running as `/bg` agents: the CLI's
    background daemon is no child of the service's stop (the unit is
    `KillMode=process`, D52), so they are counted as surviving, never as
    ending."""
    if sessions and keeper:
        parts = [_("{n} sessions keep running through the restart, {busy} of them working: "
                   "the keeper holds their terminals. Each open tab shows its session "
                   "again once the service is back.").format(n=sessions, busy=busy)]
        if unkept:
            parts.append(_("{n} of them were started while the keeper was away: they end with "
                           "the service and resume.").format(n=unkept))
    elif sessions:
        parts = [_("{n} sessions end with it, {busy} of them working. Each open tab "
                   "resumes its session once the service is back.").format(n=sessions, busy=busy)]
    else:
        parts = [_("No session is running.")]
    if background == 1:
        parts.append(_("The background (/bg) agent keeps running: it is not the service's."))
    elif background:
        parts.append(_("The {n} background (/bg) agents keep running: they are not "
                       "the service's.").format(n=background))
    if mismatch:
        parts.append(_("{n} sessions are held by a keeper this service cannot take over (an older "
                       "one, or one it could not read): stop it (systemctl --user stop "
                       "collins-keeper.service) to go on with a keeper.").format(n=mismatch))
    parts.append(_("Collins and its status icon stay while the service restarts."))
    return " ".join(parts)


# -- the protocol mismatch over a forward (`App._mismatch_at_startup`, §3.24) ----------

MISMATCH_LOCAL = "local"  # *Connect to This Computer*
MISMATCH_QUIT = "quit"


def mismatch_words(*, remote_name: str, service: object, client: int) -> tuple[str, str, list]:
    """The dialog for a service reached over ssh that speaks another
    protocol (ruled 2026-10-29, the review of PR 623, Q1): never *Restart
    Service* — the client cannot stop a process on another machine, and
    the local service is not the one that refused. The heading, the body
    (naming the connection and the side to upgrade) and the choices as
    `dialogs.answer_dialog` takes them: *Connect to This Computer* only;
    the dialog's own Cancel is *Quit* at launch and "stay disconnected" on
    a reconnect."""
    shown = service if service is not None else "?"
    heading = _("Collins and {name} speak different protocols").format(name=remote_name)
    if isinstance(service, int) and service < client:
        body = _(
            "The service on {name} speaks protocol {service} and this Collins speaks "
            "protocol {client}: upgrade Collins on {name}."
        ).format(name=remote_name, service=shown, client=client)
    else:
        body = _(
            "The service on {name} speaks protocol {service} and this Collins speaks "
            "protocol {client}: upgrade Collins here."
        ).format(name=remote_name, service=shown, client=client)
    choices = [(MISMATCH_LOCAL, _("Connect to This Computer"), "suggested")]
    return heading, body, choices


# -- a remote being reached at launch (`App._start_connection`, §3.24) -------------------

CONNECTING_QUIT = "cancel"  # the connecting dialog's one button, and Escape: Quit


def connecting_words(*, remote_name: str, target: str) -> tuple[str, str, str]:
    """The dialog shown, spinner and all, while the first connect reaches
    a remote before any window exists (ssh's `--print-socket`, the forward,
    the hello): the heading, the body (the ssh target it dials) and its
    one button's label, which quits."""
    heading = _("Connecting to {name}").format(name=remote_name)
    body = _("Reaching the Collins service over ssh ({target})").format(target=target)
    return heading, body, _("Quit")


# -- a remote that cannot be reached at launch (`App._start_connection`, §3.24) ---------

UNREACHABLE_LOCAL = "local"  # *Connect to This Computer*
UNREACHABLE_RETRY = "retry"  # the same connection again, a fresh forward


def unreachable_words(*, remote_name: str, detail: str) -> tuple[str, str, list]:
    """The dialog for a remote the first connect could not reach: the
    heading, the body (the forward's or the socket's own word, then the
    question) and the choices as `dialogs.answer_dialog` takes them.
    *Retry* is last, so it is the default; the dialog's own Cancel quits."""
    heading = _("Could not connect to {name}").format(name=remote_name)
    body = _(
        "{detail}\n\nTry again, or connect to the Collins service on this computer instead?"
    ).format(detail=detail)
    choices = [
        (UNREACHABLE_LOCAL, _("Connect to This Computer"), ""),
        (UNREACHABLE_RETRY, _("Retry"), "suggested"),
    ]
    return heading, body, choices
