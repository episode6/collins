# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The panel shells of the service's sessions: whose each is, and what ends it.

A panel shell is a pty of kind ``shell`` beside an agent's: one a client
opened, or the one `run_in_terminal` opened for a session no client showed.
**It belongs to its session, and a client's page is a view of it**
(`~/specs/collins/panel-shells-survive-detach.md` §3.1). Its session is the id
its history is filed under (`Pty.history`) and, until it has one, the agent pty
it is a panel of (`Pty.owner`); `PanelShells.of_session` is the one reading of
that. What ends one:

- its own child's exit, or a client closing it (L1): the pty server's, nothing
  here;
- its session being **stopped** (L2): a client's `close` of the session's agent
  pty marks the `SessionRecord` (`stopped`), and `agent_exited` ends the shells
  once that pty has gone, so that whoever still shows them hears of the agent's
  exit first. The mark is the close's: a client that calls its close off
  (`close.end` on a pty still open) takes it back, and the service's own
  `force_close` sets none, being also how it ends the bare shell an agent
  left by itself;
- its session being **put away** (L3): `ServiceCore.end_sessions`, with an
  agent pty or without one.

Nothing else does (L4). A detach, a client that went, an agent that left by
itself and a service restarted under its keeper leave a session's shells
running, and the session's next resume takes them over (`take_over`). The one
exception is a shell **no session could ever find** (L5, `_findable`): filed
under no id, or under a new-chat screen's draft, which no session ever has,
and the panel of no live agent pty. Nobody can come back for that one, so it is
closed after `SHELL_ORPHAN_HOLD_S` with no client attached. Not one the keeper
held with no row in the pty table (`Pty.unrecorded`): what runs there may be an
agent, and nothing here ends one of those (L6).

**The service settles the ordinals** (§3.4). An ordinal tells the shells of one
session apart, in the name of its history file and for a client that looks for
the shell its page showed, so no two live shells of a session may have the
same (`ordinal_for` at a spawn, `file` when one is filed under another key).

A shell's history is written from its model as its child exits, before the
model is dropped (`exited`). A window that closes a tab asks for the same files
(`panel.history`) after the agent has gone, when the shells may have gone with
it: where each of the last ones was written is remembered (`last_text`), so
that a pty that has just ended is not read as one with nothing in it, and its
file cleared.

A sandboxed shell holds its box as an agent does (`_hold_box`): the box of a
session that never got an id is removed once nobody needs it, and a shell that
runs on in it does.

**A shell in its session's network** (client reach, `Pty.reach`) is a shell of
its session in all of the above, taken over by the session's next agent too:
whom it acts for follows the session. The namespace it was started in does not,
and is one session's for good, so a client can't file it under another session
or name another's agent for it, neither later (`stays`) nor as it asks for it
(`ServiceCore._req_spawn` reads no `history` of such a spawn).

**What happens in a shell while no client shows its session** is told twice.
`Pty.front` marks the shell `run_in_terminal` typed into last (`typed_unseen`),
so that the client that opens the session next brings it forward: the entry's
`front` in `panel.list`, gone with the first attach to that shell, and never
saved. `unseen` is the ids of the sessions with a command running in a shell
and no client on any of their ptys, each row's `unseen_command`. An attach and a
detach move it at once (`judge` runs at each); that a command began or ended
nobody reports, so it is looked at every `SHELL_BUSY_POLL_MS` for as long as
there is a shell filed under a session, with no syscall for a session somebody
shows.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Collection, Iterable

from gi.repository import GLib

from .. import newchat, panelhistory
from ..activity import PROCESS_POLL_MS
from . import hosting, ptyserver

log = logging.getLogger(__name__)

# How long a shell that no session could ever find runs on with no client
# attached: as long as an adopted shell waits for its window to come back.
SHELL_ORPHAN_HOLD_S = hosting.ADOPTED_HOLD_S
# The highest ordinal the next shell of a session is given while a lower one is
# free: the highest a `panel.history` request can name.
ORDINAL_MAX = 10_000
# How often the shells of the sessions nobody shows are looked at for a command
# (`PanelShells.unseen`): as often as the agents' processes are.
SHELL_BUSY_POLL_MS = PROCESS_POLL_MS
# How many ended shells' history files are remembered (`last_text`).
ENDED_MAX = 256


class PanelShells:
    """See the module docstring. *core* is the `ServiceCore`: its pty server,
    its session records and its sandbox host are read as they are needed."""

    def __init__(self, core) -> None:
        self.core = core
        self._holds: dict[int, int] = {}  # pty id -> the hold's timer (L5)
        self._boxes: dict[int, str] = {}  # pty id -> the box it holds
        # Where the last shells to end wrote their history: pty id -> (key,
        # ordinal), oldest first.
        self._ended: OrderedDict[int, tuple[str, int]] = OrderedDict()
        # The sessions with an unseen command, by the id their shells are filed
        # under, and the next look's timer.
        self.unseen: frozenset[str] = frozenset()
        self._unseen_poll = 0
        self._stopped = False

    # -- whose

    def of_session(
        self, session_ids: Collection[str], agents: Collection[int] = (), closing: bool = False
    ) -> list[ptyserver.Pty]:
        """The live shells filed under one of *session_ids*, and those that
        are panels of one of the agent ptys *agents*, by ordinal. One already
        being closed (its master is gone, its child not reaped yet) is in it
        only with *closing*."""
        found = [
            pty
            for pty in self.core.ptys.ptys.values()
            if pty.kind == "shell"
            and not pty._finished
            and (closing or pty.master >= 0)
            and ((pty.history and pty.history in session_ids) or pty.owner in agents)
        ]
        return sorted(found, key=lambda pty: (pty.ordinal, pty.id))

    def listed(self, session_id: str | None = None, agent: int | None = None) -> list[ptyserver.Pty]:
        """The live shells of one session, named by its id, by its agent's pty
        or by both: the same ones whichever, what the other is being looked up
        in the pty table."""
        table = self.core.agent_pty_sessions(include_finished=True)
        ids, agents = {session_id, table.get(agent)}, {agent}
        if session_id is not None:
            agents |= {pty_id for pty_id, sid in table.items() if sid == session_id}
        return self.of_session(ids - {None}, agents - {None})

    def _agent_lives(self, pty_id: int | None) -> bool:
        pty = self.core.ptys.ptys.get(pty_id) if pty_id is not None else None
        return pty is not None and pty.kind != "shell" and not pty._finished

    def _findable(self, pty: ptyserver.Pty) -> bool:
        """Whether some session could find the shell again: its id is what the
        shell is filed under, or its agent pty lives and may still get one. A
        new-chat screen's draft id is no session's."""
        if pty.history and not newchat.is_draft_id(pty.history):
            return True
        return self._agent_lives(pty.owner)

    # -- opened, filed, taken over

    def key_for(self, owner: int | None) -> str | None:
        """What a shell spawned with no key of its own is filed under: the id
        of the session on the agent pty *owner*, once it has one. `rekey` files
        the shells a session has as it gets its id, and this one came after;
        found by its agent's pty alone, it would be nobody's the day that
        agent left by itself (L4). None for a session with no id yet, and for
        a fork that wears its origin's: that id is another session's."""
        record = self.core.sessions.get(owner) if owner is not None else None
        if record is None or record.pty() is None or record.session.fork:
            return None
        return record.session.session_id or None

    def ordinal_for(
        self,
        asked: int | None,
        key: str | None,
        owner: int | None,
        besides: ptyserver.Pty | None = None,
    ) -> int:
        """The ordinal of a shell filed under *key* that is a panel of the
        agent pty *owner*: *asked*, 0 included, unless a live shell of that
        session has it. That one, and one for which none was *asked* (None),
        gets the next above them all. With neither key nor owner there is no
        session to be told apart in, and *asked* stands. One being closed is
        no live shell: a tab put away and opened again right after asks for
        the ordinals of the shells it has just closed, and gets them."""
        if not key and owner is None:
            return asked or 0
        taken = {pty.ordinal for pty in self.listed(key or None, owner) if pty is not besides}
        if asked is not None and asked not in taken:
            return asked
        following = max(taken, default=-1) + 1
        if following <= ORDINAL_MAX:
            return following
        return next(n for n in range(len(taken) + 1) if n not in taken)

    def stays(self, pty: ptyserver.Pty, handle: str | None, history: str | None) -> tuple[bool, bool]:
        """Which of a `panel.key`'s two parts may be applied to *pty*: whose it
        is (*handle*), and the key it is filed under (*history*). Both, for an
        ordinary shell. One in its session's network stays in that session: a
        *handle* names its owner or another agent pty that runs the session,
        and the only keys are the session's id and none (its page closed for
        good)."""
        if pty.reach is None:
            return True, True
        agent = self.core._owner_of(handle)
        named = agent is not None and (
            agent == pty.owner
            or bool(pty.history) and self.core.agent_pty_sessions().get(agent) == pty.history
        )
        filed = not history or history in (pty.history, self.key_for(pty.owner))
        return named, filed

    def opened(self, pty: ptyserver.Pty) -> None:
        """A shell was spawned: it holds its box, and until a client attaches
        it may be one nobody can find."""
        self._hold_box(pty)
        self.judge(pty)

    def file(self, pty: ptyserver.Pty, key: str | None) -> None:
        """File *pty*'s history under *key* from now on, or under none, and
        under another ordinal where a live shell there has its own."""
        ordinal = pty.ordinal
        if key and key != pty.history and any(
            other.ordinal == ordinal for other in self.listed(key, pty.owner) if other is not pty
        ):
            ordinal = self.ordinal_for(None, key, pty.owner, besides=pty)
        self.core.ptys.file_shell(pty, key or None, ordinal)
        if pty.front:
            self.typed_unseen(pty)  # one at most among the shells it joins

    def rekey(self, record: hosting.SessionRecord, session_id: str) -> None:
        """*record*'s session has its id: its shells are filed under it, each
        spawned with its handle or a panel of its pty (a shell the last
        service left has only that). One being closed keeps the key it has:
        its page may have just taken it away for good."""
        for pty in list(self.core.ptys.ptys.values()):
            if pty.kind != "shell" or pty.master < 0:
                continue
            if pty.handle == record.handle or (record.pty_id is not None and pty.owner == record.pty_id):
                self.file(pty, session_id)
                self.judge(pty)

    def take_over(self, record: hosting.SessionRecord, session_id: str) -> None:
        """*record*'s pty runs the session *session_id*, which may have shells
        from before it did (its last agent left, and they ran on): they are
        its panels from here on, and what runs in them acts for it. A fork
        takes nothing of its origin's, which may run beside it: not one
        launched under an id of its own, whose launch names the origin
        (`fork_of`), nor one that wears the origin's id (`fork`)."""
        if record.session.fork or record.session.fork_of == session_id:
            return
        for pty in self.of_session({session_id}):
            pty.handle = record.handle
            self.core.ptys.set_owner(pty, record.pty_id)
            self.judge(pty)

    # -- ended

    def agent_exited(self, pty: ptyserver.Pty, session_id: str | None, stopped: bool) -> None:
        """The agent pty *pty*, which ran *session_id*, is gone. Its shells go
        with it when the session was *stopped* (L2), but not one that is the
        panel of another live agent pty by now: a resume that did not wait for
        this exit opened that one. Otherwise they run on (L4), and one that
        only this pty could be found by gets its hold."""
        for shell in self.of_session({session_id} - {None}, {pty.id}):
            if not stopped:
                self.judge(shell)
            elif shell.owner == pty.id or not self._agent_lives(shell.owner):
                self.end(shell, "its session was stopped")
        self.sync_unseen()

    def without(self, shells: Collection[int], leaving: Collection[int]) -> list[ptyserver.Pty]:
        """Those of the ptys *shells* that no exit of the agent ptys *leaving*
        will end (`agent_exited`): put away with their sessions, they are to
        be ended by themselves."""
        table = self.core.agent_pty_sessions(include_finished=True)
        ids = {table.get(agent) for agent in leaving} - {None}
        found = []
        for pty in map(self.core.ptys.ptys.get, shells):
            if pty is None or pty.owner in leaving:
                continue
            if pty.history not in ids or self._agent_lives(pty.owner):
                found.append(pty)
        return found

    def end(self, pty: ptyserver.Pty, why: str) -> None:
        """Close *pty*: its history is written as its child exits."""
        log.info("pty %d: a panel shell of session %s ends: %s", pty.id, pty.history or "(none)", why)
        try:
            self.core.ptys.close(pty.id)
        except (KeyError, OSError):
            log.debug("pty %d: gone already", pty.id)

    def exited(self, pty: ptyserver.Pty) -> None:
        """The shell's child exited, its model still whole: its history is
        written (one filed under no key writes none), and its box let go."""
        self._let_go(pty.id)
        if pty.history:
            panelhistory.save(pty.history, pty.screen.capture_contents(), pty.ordinal)
            self._ended[pty.id] = (pty.history, pty.ordinal)
            while len(self._ended) > ENDED_MAX:
                self._ended.popitem(last=False)
        self._release_box(pty)
        self.sync_unseen()

    def last_text(self, pty_id: int) -> str:
        """A shell's text for its history file: its model's while it lives,
        what it wrote as it ended after that, "" for one that wrote nothing."""
        if pty_id in self.core.ptys.ptys:
            return self.core.ptys.capture(pty_id)
        written = self._ended.get(pty_id)
        return (panelhistory.load(*written) or "") if written is not None else ""

    # -- the hold (L5)

    def judge(self, pty: ptyserver.Pty) -> None:
        """Whether *pty* is left to nobody, asked again wherever that can have
        moved (a detach, an attach, another key or owner, its agent's exit, an
        adoption): the hold starts when it is and none runs, and is called off
        when it is not. An agent's pty is nobody's shell, and is judged for
        the second half alone: whether its session is shown (`sync_unseen`)."""
        if not self._left_to_nobody(pty):
            self._let_go(pty.id)
        elif pty.id not in self._holds:
            log.info(
                "pty %d: no session can find this shell and no client shows it: closed in %.0f s",
                pty.id, SHELL_ORPHAN_HOLD_S,
            )
            self._holds[pty.id] = GLib.timeout_add(int(SHELL_ORPHAN_HOLD_S * 1000), self._hold_over, pty)
        self.sync_unseen()

    def judge_all(self) -> None:
        """`judge` for every shell in the table (after an adoption)."""
        for pty in list(self.core.ptys.ptys.values()):
            if pty.kind == "shell":
                self.judge(pty)

    def _left_to_nobody(self, pty: ptyserver.Pty) -> bool:
        return (
            pty.kind == "shell"
            and not pty._finished
            and pty.master >= 0
            and not pty.unrecorded
            and not pty.attachments
            and not self._findable(pty)
        )

    def _hold_over(self, pty: ptyserver.Pty) -> bool:
        self._holds.pop(pty.id, None)
        if self._left_to_nobody(pty):
            # Filed under nothing first: the file of a draft may be a newer
            # shell's by now, the draft having been opened again.
            self.file(pty, None)
            self.end(pty, "no session could find it, and no client came for it")
        return GLib.SOURCE_REMOVE

    def _let_go(self, pty_id: int) -> None:
        source = self._holds.pop(pty_id, 0)
        if source:
            GLib.source_remove(source)

    # -- while no client shows the session

    def typed_unseen(self, pty: ptyserver.Pty) -> None:
        """`run_in_terminal` typed into *pty* with no tab on any client: it is
        the one shell of its session that the next client brings forward."""
        for other in self.listed(pty.history or None, pty.owner):
            other.front = False
        pty.front = True

    def _by_session(self) -> dict[str, list[ptyserver.Pty]]:
        """The live shells filed under a session's id, by that id: not one of
        a session with no id yet or of a new-chat screen, which have no row."""
        found: dict[str, list[ptyserver.Pty]] = {}
        for pty in self.core.ptys.ptys.values():
            if pty.kind != "shell" or pty._finished or pty.master < 0 or not pty.history:
                continue
            if not newchat.is_draft_id(pty.history):
                found.setdefault(pty.history, []).append(pty)
        return found

    def _unseen_now(self, shells: dict[str, list[ptyserver.Pty]]) -> frozenset[str]:
        """The sessions of *shells* with a program in a shell's foreground and
        no client attached to a shell of theirs, nor to an agent pty that runs
        them. Only the shells of a session nobody shows are looked at."""
        if not shells:
            return frozenset()
        table, ptys = self.core.agent_pty_sessions(include_finished=True), self.core.ptys.ptys
        # (An agent in the middle of its exit still has its attachments.)
        shown = {
            session_id
            for pty_id, session_id in table.items()
            if ptys[pty_id].attachments and not ptys[pty_id]._finished
        }
        return frozenset(
            session_id
            for session_id, group in shells.items()
            if session_id not in shown
            and not any(pty.attachments for pty in group)
            and any(pty.has_running_command() for pty in group)
        )

    def sync_unseen(self) -> None:
        """Work `unseen` out again and tell the core what moved; the next look
        is due in a moment while there is a shell to look at."""
        if self._stopped:
            return
        shells = self._by_session()
        if shells and not self._unseen_poll:
            self._unseen_poll = GLib.timeout_add(SHELL_BUSY_POLL_MS, self._poll_unseen)
        before, self.unseen = self.unseen, self._unseen_now(shells)
        if before != self.unseen:
            self.core.unseen_changed(before ^ self.unseen)

    def _poll_unseen(self) -> bool:
        self._unseen_poll = 0
        self.sync_unseen()  # which arms the next one, while there is a shell
        return GLib.SOURCE_REMOVE

    # -- the box of a sandboxed shell

    def _hold_box(self, pty: ptyserver.Pty) -> None:
        host = self.core.sandbox_host
        if host is None or not pty.box or pty.id in self._boxes:
            return
        host.hold(pty.box)
        self._boxes[pty.id] = pty.box

    def hold_boxes(self) -> None:
        """The sandbox host is up: the box of every sandboxed shell that was
        adopted before it is held again, ahead of the sweep of the unused."""
        for pty in list(self.core.ptys.ptys.values()):
            if pty.kind == "shell":
                self._hold_box(pty)

    def _release_box(self, pty: ptyserver.Pty) -> None:
        box, host = self._boxes.pop(pty.id, None), self.core.sandbox_host
        if box is None or host is None:
            return
        host.release(box)
        # The last one out, as an agent's exit is: nothing happens to a box a
        # session names. Not while a session is on its way back into it.
        if not host.held(box) and self.core.session_for_box(box) is None:
            host.forget_box(box)

    def stop(self) -> None:
        """The service stops: no hold ends a shell the keeper goes on with, and
        nobody is left to be told of one."""
        self._stopped = True
        if self._unseen_poll:
            GLib.source_remove(self._unseen_poll)
            self._unseen_poll = 0
        for pty_id in list(self._holds):
            self._let_go(pty_id)


def rows(ptys: Iterable[ptyserver.Pty]) -> list[dict]:
    """`panel.list`'s entries for *ptys*."""
    out = []
    for pty in ptys:
        entry = {
            "pty": pty.id,
            "ordinal": pty.ordinal,
            "sandboxed": bool(pty.box),
            "cols": pty.cols,
            "rows": pty.rows,
            "running_command": bool(pty.has_running_command()),
        }
        if pty.cwd:
            entry["cwd"] = pty.cwd
        if pty.reach_fact is not None:
            entry["reach"] = pty.reach_fact
        if pty.front:
            entry["front"] = True
        out.append(entry)
    return out
