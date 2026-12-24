# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What the window says before and after it puts sessions away, with no widget
in it.

Archiving or trashing a session stops it, and the service is what makes that
so. The counts here are for the asking only: they are read off the rows this
window has, and a session that starts running after they were taken is ended by
the service all the same.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import NamedTuple

from . import apilink
from .i18n import _, translate

# How many sessions the dialog of `win.stop-archived-running` names.
NAMES_MAX = 10


class Row(NamedTuple):
    """A sidebar row, as a gesture on it would find it."""

    running: bool  # the service runs its session
    busy: bool  # which works right now


def running_counts(items: Iterable) -> tuple[int, int]:
    """How many of *items* (anything with `running` and `busy`) run on the
    service, and how many of those are working right now. A `busy` with nothing
    running here is a background agent's of the CLI's, which no archive ends."""
    running = [item for item in items if item.running]
    return len(running), sum(1 for item in running if item.busy)


def stop_sentence(running: int, busy: int) -> str:
    """What a gesture over several sessions will stop; "" when nothing."""
    if not running:
        return ""
    return _("Running sessions that will be stopped: {r}. Working right now: {b}.").format(
        r=running, b=busy
    )


def trash_sentence(sessions: int, running: int, busy: int) -> str:
    """The same line in a trash or delete dialog over *sessions* of them."""
    if sessions == 1 and running:
        return _("The session is running and will be stopped first.")
    return stop_sentence(running, busy)


def archived_title(sessions: int, stopped: int, name: str = "") -> str:
    """The toast once *sessions* were archived, *stopped* of them running until
    then. *name* is the one session's, escaped by a caller whose toast reads
    markup."""
    if sessions == 1:
        if name and stopped:
            return _("Stopped and archived “{name}”").format(name=name)
        if name:
            return _("Archived “{name}”").format(name=name)
        return _("Stopped and archived 1 session") if stopped else _("Archived 1 session")
    if stopped:
        return _("Archived {n} sessions, stopped {r}").format(n=sessions, r=stopped)
    return _("Archived {n} sessions").format(n=sessions)


def stopped_title(stopped: int, running: int = 0) -> str:
    """The toast once *stopped* archived sessions have ended by *Stop Them*,
    and how many of those it was to stop still run."""
    if running:
        return _("Archived sessions stopped: {n}. Still running: {r}").format(n=stopped, r=running)
    if stopped == 1:
        return _("Stopped 1 archived session")
    return _("Stopped {n} archived sessions").format(n=stopped)


def lost_answer(errors: Mapping[str, str]) -> tuple[str, str] | None:
    """What a dialog says (heading, body) in place of *errors*, why each
    transcript was not removed, when they are no such thing: the connection
    went after the request was sent, and the service may have done it. None
    when they are."""
    if translate(apilink.ANSWER_LOST_MSGID) not in errors.values():
        return None
    return (
        _("The service did not answer"),
        _(
            "The connection was lost, so it is not known whether anything was removed. "
            "Look again once the window has reconnected."
        ),
    )


def names_list(names: Sequence[str], limit: int = NAMES_MAX) -> str:
    """*names* one to a line, *limit* at most, and how many more there are."""
    lines = list(names[:limit])
    if len(names) > limit:
        lines.append(_("and {more} more").format(more=len(names) - limit))
    return "\n".join(lines)
