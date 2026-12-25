# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Which sessions this device goes on lending its network to (client reach).

A person who ticks **Network** for a session says so for as long as it keeps
running: it has the network again by itself after a lost link and after the
window was quit and started again, and once it has ended nobody has, until they
tick it for the next run. `ReachClient` keeps nothing past the connection, so
the record is on this device's disk (`AppState.reach_net`, in `ui-state.json`),
and `NetMemory`, one per app, is all that reads it and all that writes it.

**An entry is one run's: it names the agent pty the network was on for, and is
good for that pty alone**, in a tab as with none. A service never uses a
number twice, so a session that was stopped, archived or trashed and started
again since is lent nothing by it, whoever did that and whether or not this
device was there to hear. An agent that is restarted in its pty (*Restart to
enable*, the sandbox's *Restart to apply*) is the same run, and nothing is
filed or forgotten for it. An entry is

- **filed** when the network is on for a pty and its session's id is known,
  which can be a while after the tick (the new-chat screen's, or a session a
  lent one started, whose record nobody ticked): `follow`;
- **removed** by the person's own act, in the same call (`forget_pty`): a link
  that goes, or a quit, right after an untick must not find the entry there. It
  goes by the pty as well as by the session, since a pty whose CLI left it is
  out of the table, which then names no session for it. By
  the pty's end (`over`), and by a connect that finds the pty gone (`open`),
  unless the service could not say which ptys there are.
  And when the session is archived, trashed or deleted (`forget_session`), for
  an archive can leave a run going, and its Undo brings the session back;
- **read** when a tab attaches (`stored`), and after every connect for the
  sessions no tab shows (`follow`).

**An entry counts only over the connection it was made on.** Which block of
`ui-state.json` is read goes by the id a service gives itself, and a lending
again asks nobody: so an entry says which connection it was filed on (`via`:
target, remote app id, discovery command), and over any other, or with none, it
is not read. Nor is it removed by reading it, or by a pty's end: what one
machine says of its ptys is no word on what was left on for another's. Filing
one here writes over it, and the person's own act and an archive remove
whatever entry there is.

It never says a word of commands, which are off after every connect.

**It is shut between two connections.** The numbers of the ptys and the table
that says whose they are belong to one connection, and so does the block of
`ui-state.json` that is read. `close` at the loss of the link or a switch,
`open` once the next subscription has filled the mirrors, the whole table of
the agent ptys among them: in between nothing is offered and nothing filed, so
that one service's pty is never lent what was said of another's.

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

    def open(self, whole: bool = True) -> None:
        """The mirrors hold this connection's snapshot. What ended or was put
        away while this device was not looking is remembered no more, and the
        rest is offered again. *whole* is whether the table names every pty
        there is: a service that cannot read its keeper lists none of the
        keeper's, which run on, so what names a missing one stands then (and is
        lent nothing) until the next open."""
        self._open = True
        ptys = list(self._store.agent_ptys())
        for session, entry in list(self._state.reach_net.items()):
            if not self._made_here(entry):
                continue
            if whole and entry.get("pty") not in ptys:
                self._state.set_reach_net(session, False)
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
        the caller knows. By its number as well: one whose CLI left it is out of
        the table, with no session to go by, and the CLI can come back."""
        self._forget({session, self._running_in(pty)})
        self._forget_run(pty)

    def forget_session(self, session: str) -> None:
        """*session* was archived, or its transcript is gone."""
        self._forget(self._store.own_chain(session))

    # -- what is so ---------------------------------------------------------------

    def stored(self, session: str | None, pty: int) -> bool:
        """Whether the person left the network on for *session* as it runs on
        *pty*, over this connection."""
        entry = self._state.reach_net.get(session or "")
        if not self._open or entry is None or not self._made_here(entry):
            return False
        return entry.get("net") is True and entry.get("pty") == pty

    def session_of(self, pty: int, session: str | None) -> str | None:
        """The session *pty* runs: *session*, what a tab knows, or the table's
        word where the tab does not know yet."""
        return session or self._running_in(pty)

    def over(self, pty: int) -> None:
        """*pty* ended, or is being ended, and what was left on for that run
        with it. Its row in the table goes a moment later, and it is offered
        nothing meanwhile. While shut too: a tab closed with the link down
        cannot end its session, and what it had is off all the same."""
        self._over.add(pty)
        self._forget_run(pty)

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
            if not self.stored(session, pty):
                continue
            if self._store.is_put_away(session):
                self._state.set_reach_net(session, False)
            else:
                self._client.set_session(pty, session, net=True)

    # -- its own ------------------------------------------------------------------

    def _made_here(self, entry: dict) -> bool:
        """Whether *entry* was filed over the connection there is now."""
        return entry.get("via") == self._via()

    def _running(self) -> set[str]:
        return {row.get("session") or "" for row in self._store.agent_ptys().values()}

    def _running_in(self, pty: int) -> str | None:
        return self._store.agent_ptys().get(pty, {}).get("session")

    def _forget_run(self, pty: int) -> None:
        """Remove what was filed over this connection for *pty*."""
        for session, entry in list(self._state.reach_net.items()):
            if entry.get("pty") == pty and self._made_here(entry):
                self._state.set_reach_net(session, False)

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
