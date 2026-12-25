# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What the window says before and after it puts sessions away, with no widget
in it.

Archiving or trashing a session stops it, and the service is what makes that
so. The counts here are for the asking only: they are read off the rows this
window has, and a session that starts running after they were taken is ended by
the service all the same.

A session that runs on as a background agent (`/bg`) is the CLI's, not the
service's, and no archive ends it: it is stopped only once a person has said so
in a dialog of its own, whatever the settings say. `Agent` is what that dialog
goes by, and the sentences are the second half of this module.
"""

from __future__ import annotations

import os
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
    running here is a background agent's of the CLI's: those are counted and
    asked about by themselves (`agents_sentence`)."""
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


# -- background agents ----------------------------------------------------------------


class Agent(NamedTuple):
    """What the service's ``agent.check`` found out about a session that runs
    on as a background agent of the CLI's."""

    worktree: str = ""  # the git worktree it works in
    dirty: bool = False  # which has uncommitted changes, or could not be read
    shared: bool = False  # and in which another session works
    finished: bool = False  # or, of those, only an agent that is over and still listed
    can_stop: bool = True
    why: str = ""  # it cannot be stopped, in words
    unsure: bool = False  # it was asked to stop, and whether it did is not known
    entering: bool = False  # a session on its way into a worktree may get this one: ask again soon


def agent_of(ok: bool, result: Mapping, text: str = "") -> Agent | None:
    """An `Agent` off the check's outcome: *result* when it is *ok*, else
    *text*, why there is none. None when no agent runs the session (any more).
    What is not clearly said is an agent that cannot be stopped."""
    if not ok:
        return Agent(can_stop=False, why=text)
    can_stop = result.get("can_stop") is True
    if can_stop and not result.get("job"):
        return None
    worktree = result.get("worktree")
    why = result.get("error")
    return Agent(
        worktree=worktree if isinstance(worktree, str) else "",
        dirty=result.get("dirty") is not False,
        shared=result.get("shared") is not False,
        finished=result.get("finished") is True,
        can_stop=can_stop,
        why=translate(why) if isinstance(why, str) else "",
    )


def not_stopped(agent: Agent, refused: bool, args: Mapping, text: str) -> Agent:
    """*agent* once its stop has ended otherwise than well, by the outcome's
    *args* and its *text*. A refusal that names the worktree (``path``) is the
    service's look right before the stop: another session works there. Every
    other one (a session that has gone, no connection) is *text* and no more."""
    return agent._replace(
        shared=refused and bool(args.get("path")),
        finished=args.get("finished") is True,
        unsure=args.get("unsure") is True,
        entering=refused and args.get("entering") is True,
        can_stop=False,
        why=text,
    )


def agent_sentence(name: str, agent: Agent) -> str:
    """What a person is asked before the agent of the session *name* is
    stopped."""
    said = [
        _(
            "“{name}” runs as a Claude background agent (/bg). Collins does not fully "
            "support /bg agents: the CLI stops it, and may delete its worktree."
        ).format(name=name)
    ]
    if agent.worktree and agent.dirty:
        said.append(
            _(
                "{path} has uncommitted changes. They are lost if the CLI deletes the worktree."
            ).format(path=agent.worktree)
        )
    elif agent.worktree:
        said.append(_("{path} may be deleted. Its branch stays.").format(path=agent.worktree))
    return "\n\n".join(said)


def agents_sentence(agents: Iterable[Agent]) -> str:
    """The same of several, in a dialog over many sessions; "" for none."""
    stopping = list(agents)
    if not stopping:
        return ""
    said = _(
        "Background agents (/bg) among them: {n}. Collins does not fully support /bg "
        "agents: the CLI stops each, and may delete its worktree."
    ).format(n=len(stopping))
    dirty = sum(1 for agent in stopping if agent.worktree and agent.dirty)
    if dirty:
        said += "\n\n" + _("Worktrees with uncommitted changes: {d}.").format(d=dirty)
    return said


def agent_stands(agent: Agent) -> str:
    """Why an agent is not stopped, as one line; "" when it can be. Another
    session in its worktree comes before everything else."""
    if agent.shared and agent.worktree and agent.finished:
        return _(
            "Not stopped: a finished background agent is still listed in {path}. Remove it in the "
            "CLI's agent view, or archive the session and leave the agent running."
        ).format(path=agent.worktree)
    if agent.shared and agent.worktree:
        return _("Not stopped: another session is working in {path}.").format(path=agent.worktree)
    if agent.can_stop and not agent.shared:
        return ""
    return agent.why or _("Collins cannot stop this background agent.")


def not_stopped_heading(agents: Iterable[Agent]) -> str:
    """The heading over why these agents were not stopped, which is not said
    of one that may have been."""
    if any(agent.unsure for agent in agents):
        return _("Background agent may still be running")
    return _("Background agent not stopped")


def cannot_stop_sentence(agent: Agent, archiving: bool) -> str:
    """What a gesture on one session says when its agent cannot be stopped,
    or was not: *archiving* one can go on without that, and nothing else can.
    Of one that may have stopped it does not say that it is left running."""
    if agent.unsure:
        look = (
            _("Look for it in the CLI's agent view, or archive the session anyway.")
            if archiving
            else _("Look for it in the CLI's agent view.")
        )
        return "\n\n".join(filter(None, [agent.why, look]))
    said = (
        _(
            "Collins cannot stop this background agent. Stop it with the CLI first, or "
            "archive the session and leave the agent running."
        )
        if archiving
        else _("Collins cannot stop this background agent. Stop it with the CLI first.")
    )
    return "\n\n".join(filter(None, [said, agent.why]))


def project_stays(why: str, stopped: Sequence[str]) -> str:
    """What a project's archive says when an agent stood in its way: *why*, a
    line for each that did, and the sessions whose agents were *stopped* before
    it, which nothing brings back."""
    said = [why, _("The project was not archived.")]
    if stopped:
        count = _("Background agents that were stopped: {n}.").format(n=len(stopped))
        said.insert(0, f"{count}\n{names_list(stopped)}")
    return "\n\n".join(said)


def removed_title(worktrees: Sequence[str]) -> str:
    """The toast once the CLI took these worktrees with their agents."""
    if len(worktrees) == 1:
        return _("The CLI removed worktree {name}; its branch stays").format(
            name=os.path.basename(worktrees[0].rstrip("/"))
        )
    return _("The CLI removed {n} worktrees; their branches stay").format(n=len(worktrees))


def reasons(names: Mapping[str, str], why: Mapping[str, str]) -> str:
    """*why*, by session id, a line each with the session's name."""
    return "\n".join(f"{names.get(sid, sid[:8])}: {said}" for sid, said in why.items())
