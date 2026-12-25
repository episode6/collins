# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Which sessions this device goes on lending its network to (client reach).

A person who ticks **Network** for a session says so once: the session has it
again after a reconnect, a quit and a resume, until they take it back.
`ReachClient` keeps nothing past the connection, so the record is on this
device's disk (`AppState.reach_net`, in `ui-state.json`), and `NetMemory`, one
per app, is all that reads it and all that writes it:

- **filed** when the network is on for a pty and its session's id is known,
  which can be a while after the tick (the new-chat screen's, or a session a
  lent one started, whose record nobody ticked): `follow`;
- **removed** by the person's own act, in the same call (`forget_pty`): a link
  that goes, or a quit, right after an untick must not find the entry there.
  And when the session is archived, trashed or deleted (`forget_session`), so
  that an Undo and a resume bring nothing back. Another client's trash or
  delete is heard by the session's record going from `reach_sessions`
  (`record_changed`) and by the session going from the list
  (`forget_removed`), whichever that client causes;
- **read** when a tab attaches (`stored`), and after every connect for the
  sessions no tab shows (`follow`).

**An entry counts only over the connection it was made on.** Which block of
`ui-state.json` is read goes by the id a service gives itself, and a lending
again asks nobody: so an entry says which connection it was filed on (`via`:
target, remote app id, discovery command), and over any other, or with none, it
is not read. Nor is it removed by reading it: what one machine says of its
sessions is no word on what was left on for another's. Filing one here writes
over it, and the person's own act and the service's news of a session remove
whatever entry there is.

**Two more facts bound what an entry is good for**, since a session can be
archived, restored and started again, or trashed, while this device is not
connected to hear of it. An entry names the pty the network was on for, and with no tab here
a session is lent it again on that pty alone: an archive ends the pty, and its
number is never used again. (A tab opened on the session reads the entry
whatever it names, and the filing that follows writes the new one.) And an entry
counts only while the service has the session down as one that launches able to
route (`AppState.reach_session`), a record that goes with a trashed session's
others: one without is removed as it is read.

It never says a word of commands, which are off after every connect.

**It is shut between two connections.** The numbers of the ptys and the table
that says whose they are belong to one connection, and so does the block of
`ui-state.json` that is read. `close` at the loss of the link or a switch,
`open` once the next subscription has filled the mirrors: in between nothing is
offered and nothing filed, so that one service's pty is never lent what was
said of another's.

GTK-free: `tests/test_reachnet.py`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from .state import AppState


class NetMemory:
    """*client* is the app's `ReachClient`, *state* and *store* its mirrors,
    *via* what names the connection they are over: its target, remote app id
    and discovery command. Main loop only."""

    def __init__(self, client, state: AppState, store, via: Callable[[], list[str]]) -> None:
        self._client = client
        self._state = state
        self._store = store
        self._via = via
        self._open = False
        # Each (pty, session) that was filed or forgotten once. A pty that is
        # still ending after its session's archive must not file it again.
        self._settled: set[tuple[int, str]] = set()
        # The ptys whose tab here ended them, or saw them end.
        self._over: set[int] = set()

    # -- the connection -----------------------------------------------------------

    def open(self) -> None:
        """The mirrors hold this connection's snapshot. What was put away
        while this device was not looking is remembered no more, and the rest
        is offered again."""
        self._open = True
        for session in list(self._state.reach_net):
            if not self.stored(session):
                continue
            # A session of an archived project is not in the mirror while the
            # archive is hidden, and only the session says which project it is.
            if self._state.archived_projects and session not in self._running():
                self._store.get_session(session)
            if self._store.is_put_away(session):
                self._state.set_reach_net(session, False)
        self.follow()

    def close(self) -> None:
        """The connection is over, or about to be."""
        self._open = False
        self._settled.clear()
        self._over.clear()

    # -- the person ---------------------------------------------------------------

    def ticked(self, pty: int) -> None:
        """The person turned the network on for *pty*, which is lent it by
        now."""
        self._settled = {pair for pair in self._settled if pair[0] != pty}
        self.follow()

    def forget_pty(self, pty: int, session: str | None = None) -> None:
        """The person took the network back from *pty*, *session*'s as far as
        the caller knows."""
        self._forget({session, self._running_in(pty)})

    def forget_session(self, session: str) -> None:
        """*session* was archived, or its transcript is gone."""
        self._forget(self._store.own_chain(session))

    def record_changed(self, key: str, entry: str | None) -> None:
        """An entry of the shared state moved. The service lets go of how a
        session launches with its other records, when a client forgets it.
        Only that entry's own change says so: a session just filed has no
        record for a moment. The whole key is the next `open`'s to read."""
        if not self._open or key != "reach_sessions" or entry not in self._state.reach_net:
            return
        if self._state.reach_session(entry) is not True:
            self._state.set_reach_net(entry, False)

    def forget_removed(self, session: str) -> None:
        """The service has no *session* any more. This id alone: a trashed
        original says nothing of the one that continued it. Not while one of
        its ptys is lent the network here: it runs, and is only off the list
        until the next scan. (One that was trashed had its pty ended first.)"""
        if not self._open:
            return
        for pty, row in self._store.agent_ptys().items():
            if row.get("session") == session and self._client.state(pty)["net"]:
                return
        self._state.set_reach_net(session, False)

    # -- what is so ---------------------------------------------------------------

    def stored(self, session: str | None) -> bool:
        """Whether the person left the network on for *session*, over this
        connection. Never asked of one that has just been filed: the service's
        record of how it launches can come later."""
        if not self._open or not session or not self._made_here(session):
            return False
        if self._state.reach_session(session) is not True:
            self._state.set_reach_net(session, False)
            return False
        return self._state.reach_net[session].get("net") is True

    def session_of(self, pty: int, session: str | None) -> str | None:
        """The session *pty* runs: *session*, what a tab knows, or the table's
        word where the tab does not know yet."""
        return session or self._running_in(pty)

    def over(self, pty: int) -> None:
        """*pty* ended, or is being ended: its row in the table goes a moment
        later, and it is offered nothing meanwhile."""
        self._over.add(pty)

    def follow(self) -> None:
        """Bring the record and the offers in line: a session that is lent the
        network is filed, on its pty, and one that is filed, still runs on that
        pty, and has had nothing said of it on this connection is lent it. Run
        as the pty table, the list and what is lent move; it does nothing when
        nothing is owed."""
        if not self._open:
            return
        for pty in self._client.lent():
            session = self._running_in(pty)
            if not session or (pty, session) in self._settled:
                continue
            if self._client.state(pty)["net"]:
                self._settled.add((pty, session))
                if not self._store.is_put_away(session):
                    self._state.set_reach_net(session, True, pty, self._via())
        for pty, row in self._store.agent_ptys().items():
            session = row.get("session")
            if pty in self._over or self._client.has(pty):
                continue
            if self._state.reach_net.get(session or "", {}).get("pty") != pty or not self.stored(session):
                continue
            if self._store.is_put_away(session):
                self._state.set_reach_net(session, False)
            else:
                self._client.set_session(pty, session, net=True)

    # -- its own ------------------------------------------------------------------

    def _made_here(self, session: str) -> bool:
        """Whether *session* has an entry, and one that was filed over the
        connection there is now."""
        entry = self._state.reach_net.get(session)
        return entry is not None and entry.get("via") == self._via()

    def _running(self) -> set[str]:
        return {row.get("session") or "" for row in self._store.agent_ptys().values()}

    def _running_in(self, pty: int) -> str | None:
        return self._store.agent_ptys().get(pty, {}).get("session")

    def _forget(self, sessions: Iterable[str | None]) -> None:
        """Remove what is kept of *sessions* and of every id one of them was
        continued from: one conversation, and the later id is the one a pty
        names."""
        gone = {session for session in sessions if session}
        gone |= {old for old in self._state.session_forwards if gone & set(self._state.forward_chain(old))}
        for pty, row in self._store.agent_ptys().items():
            if row.get("session") in gone:
                self._settled.add((pty, row["session"]))
        for session in gone:
            self._state.set_reach_net(session, False)
