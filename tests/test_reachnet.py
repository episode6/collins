# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`collins/reachnet.py`: which sessions this device goes on lending its
network to, what files one, what forgets it, and what is offered again."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from collins import reachnet
from collins.reachnet import NetMemory


class Client:
    """`ReachClient`, as far as the memory reads it."""

    def __init__(self) -> None:
        self.records: dict[int, dict] = {}
        self.calls: list[tuple] = []

    def lent(self):
        return {
            pty: "exec" if r["exec"] else "net" for pty, r in self.records.items() if r["exec"] or r["net"]
        }

    def state(self, pty):
        return self.records.get(pty, {"net": False, "exec": False, "routes": []})

    def has(self, pty):
        return pty in self.records

    def set_session(self, pty, session, *, net=None, exec_=None):
        self.calls.append((pty, session, net, exec_))
        record = self.records.setdefault(pty, {"net": False, "exec": False, "routes": []})
        if net is not None:
            record["net"] = net
        if exec_ is not None:
            record["exec"] = exec_


class State:
    def __init__(self) -> None:
        self.reach_net: dict[str, dict] = {}
        self.session_forwards: dict[str, str] = {}
        self.archived_projects: set[str] = set()

    def set_reach_net(self, session, net):
        if net:
            self.reach_net[session] = {"net": True}
        else:
            self.reach_net.pop(session, None)

    def forward_chain(self, session):
        chain = [session]
        while (later := self.session_forwards.get(chain[-1])) and later not in chain:
            chain.append(later)
        return chain


class Store:
    def __init__(self, state: State) -> None:
        self.state = state
        self.table: dict[int, dict] = {}
        self.put_away: set[str] = set()
        self.projects: dict[str, str] = {}  # what a lookup would say
        self.known: dict[str, str] = {}
        self.listed: set[str] = set()

    def agent_ptys(self):
        return {pty: dict(row) for pty, row in self.table.items()}

    def get_session(self, session):
        if session in self.projects:
            self.known[session] = self.projects[session]

    def is_put_away(self, session):
        return session in self.put_away or self.known.get(session) in self.state.archived_projects

    def own_chain(self, session):
        chain = [session]
        for later in self.state.forward_chain(session)[1:]:
            if later in self.listed:
                break
            chain.append(later)
        return chain


@pytest.fixture
def world():
    client, state = Client(), State()
    store = Store(state)
    return client, state, store, NetMemory(client, state, store)


KEPT = {"net": True}


def test_a_tick_is_filed_and_an_untick_forgets(world) -> None:
    client, state, store, memory = world
    store.table = {1: {"session": "a"}}
    memory.open()
    client.set_session(1, "a", net=True)
    memory.ticked(1)
    assert state.reach_net == {"a": KEPT}
    memory.forget_pty(1, "a")
    # Before the client is told: whatever happens next finds no entry.
    assert state.reach_net == {}
    memory.follow()  # the word of an earlier change lands in between
    assert state.reach_net == {}
    client.set_session(1, "a", net=False)
    memory.follow()
    assert state.reach_net == {}
    client.set_session(1, "a", net=True)
    memory.ticked(1)
    assert state.reach_net == {"a": KEPT}


def test_a_session_is_filed_once_its_id_is_known(world) -> None:
    """The new-chat screen's tick, and a session a lent one started."""
    client, state, store, memory = world
    memory.open()
    client.set_session(1, None, net=True)
    memory.follow()
    store.table = {1: {"session": None}}
    memory.follow()
    assert state.reach_net == {}
    store.table = {1: {"session": "a"}}
    memory.follow()
    assert state.reach_net == {"a": KEPT}


def test_commands_alone_are_never_filed(world) -> None:
    client, state, store, memory = world
    store.table = {1: {"session": "a"}}
    memory.open()
    client.set_session(1, "a", exec_=True)
    memory.follow()
    assert state.reach_net == {}
    client.set_session(1, "a", net=True)
    memory.follow()
    assert state.reach_net == {"a": KEPT}  # and nothing else in the entry


def test_what_was_left_on_is_lent_again_after_a_connect(world) -> None:
    client, state, store, memory = world
    state.reach_net = {"a": KEPT, "b": KEPT}
    store.table = {1: {"session": "a"}, 2: {"session": "c"}, 3: {"session": None}}
    memory.open()
    assert client.calls == [(1, "a", True, None)]  # the network, and no word of commands
    memory.follow()
    assert len(client.calls) == 1
    store.table[3] = {"session": "b"}  # its id lands later
    memory.follow()
    assert client.calls[1:] == [(3, "b", True, None)]


def test_a_pty_something_was_said_of_is_left_as_it_is(world) -> None:
    client, state, store, memory = world
    state.reach_net = {"a": KEPT}
    store.table = {1: {"session": "a"}}
    client.records[1] = {"net": False, "exec": True, "routes": []}
    memory.open()
    assert client.calls == []


def test_nothing_crosses_from_one_connection_to_the_next(world) -> None:
    """Between two connections the table is the last one's and the numbers
    are anyone's: nothing is offered, filed or read."""
    client, state, store, memory = world
    state.reach_net = {"a": KEPT}
    store.table = {1: {"session": "a"}}
    memory.follow()
    assert client.calls == [] and not memory.stored("a")
    memory.open()
    assert memory.stored("a") and len(client.calls) == 1
    client.records.clear()  # the link went
    memory.close()
    client.records[1] = {"net": True, "exec": False, "routes": []}
    store.table = {1: {"session": "stranger"}}
    memory.follow()
    assert len(client.calls) == 1 and state.reach_net == {"a": KEPT} and not memory.stored("a")


def test_an_archive_forgets_the_session_and_its_chain(world) -> None:
    client, state, store, memory = world
    state.session_forwards = {"old": "a", "a": "next"}
    state.reach_net = {name: KEPT for name in ("old", "a", "next", "other")}
    store.table = {1: {"session": "next"}}
    memory.open()
    memory.forget_session("a")
    assert state.reach_net == {"other": KEPT}
    # Its pty is still ending, and lent until it has: an Undo in the meantime
    # finds nothing filed again.
    assert client.state(1)["net"] is True
    memory.follow()
    assert state.reach_net == {"other": KEPT}


def test_a_later_row_of_its_own_keeps_what_it_has(world) -> None:
    client, state, store, memory = world
    state.session_forwards = {"a": "next"}
    store.listed = {"next"}
    state.reach_net = {"a": KEPT, "next": KEPT}
    memory.open()
    memory.forget_session("a")
    assert state.reach_net == {"next": KEPT}


def test_a_stop_forgets_the_id_the_table_names_and_the_earlier_ones(world) -> None:
    client, state, store, memory = world
    state.session_forwards = {"a": "next"}
    state.reach_net = {"a": KEPT, "next": KEPT, "other": KEPT}
    store.table = {1: {"session": "next"}}
    memory.open()
    memory.forget_pty(1)
    assert state.reach_net == {"other": KEPT}


def test_what_was_put_away_while_this_device_was_gone_is_lent_nothing(world) -> None:
    client, state, store, memory = world
    state.reach_net = {name: KEPT for name in ("archived", "running", "resting", "kept")}
    state.archived_projects = {"alpha"}
    store.put_away = {"archived"}
    store.known = {"running": "alpha"}
    store.projects = {"resting": "alpha", "kept": "beta"}  # known to the service alone
    store.table = {1: {"session": "archived"}, 2: {"session": "running"}, 3: {"session": "kept"}}
    memory.open()
    assert state.reach_net == {"kept": KEPT}
    assert client.calls == [(3, "kept", True, None)]


def test_a_put_away_session_is_not_filed_nor_lent_again(world) -> None:
    client, state, store, memory = world
    store.table = {1: {"session": "a"}, 2: {"session": "b"}}
    memory.open()
    store.put_away = {"a", "b"}
    client.set_session(1, "a", net=True)
    memory.ticked(1)
    state.reach_net = {"b": KEPT}
    memory.follow()
    assert state.reach_net == {} and [call[0] for call in client.calls] == [1]


def test_a_pty_that_ends_is_offered_nothing_more(world) -> None:
    client, state, store, memory = world
    state.reach_net = {"a": KEPT}
    store.table = {1: {"session": "a"}}
    memory.open()
    memory.over(1)
    client.records.clear()  # its tab forgot it; its row is in the table yet
    memory.follow()
    assert len(client.calls) == 1
    store.table = {2: {"session": "a"}}  # resumed
    memory.follow()
    assert client.calls[1:] == [(2, "a", True, None)]
    assert state.reach_net == {"a": KEPT}


def test_the_session_of_a_pty_is_the_tabs_word_then_the_tables(world) -> None:
    _client, _state, store, memory = world
    store.table = {1: {"session": "a"}}
    assert memory.session_of(1, "mine") == "mine"
    assert memory.session_of(1, None) == "a"
    assert memory.session_of(2, None) is None


def test_nothing_else_reads_or_writes_the_record() -> None:
    package = Path(reachnet.__file__).parent
    named = set()
    for path in sorted(package.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr in ("reach_net", "set_reach_net"):
                named.add(path.stem)
    assert named == {"state", "reachnet"}


def test_every_way_a_session_is_put_away_or_a_link_goes_is_told_to_it() -> None:
    package = Path(reachnet.__file__).parent
    told = []
    for module in ("app", "reachchip", "terminal", "window"):
        for function in ast.walk(ast.parse((package / f"{module}.py").read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef):
                continue
            for call in ast.walk(function):
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
                    on = ast.unparse(call.func.value)
                    if on in ("self.reach_memory", "memory"):
                        told.append((module, function.name, call.func.attr))
    assert sorted(told) == [
        ("app", "_on_connected", "open"),
        ("app", "_on_connection_lost", "close"),
        ("app", "_on_lent_pty_exited", "over"),
        ("app", "_on_running_changed", "follow"),
        ("app", "_on_session_archived", "forget_session"),
        ("app", "_on_store_refreshed", "follow"),
        ("app", "_start_service_client", "open"),
        ("app", "_switch_now", "close"),
        ("app", "_sync_lent", "follow"),
        ("app", "take_back_access", "forget_pty"),
        ("reachchip", "_on_net_toggled", "forget_pty"),
        ("reachchip", "_on_net_toggled", "ticked"),
        ("terminal", "_reach_forget", "over"),
        ("terminal", "_reach_start", "session_of"),
        ("terminal", "_reach_start", "stored"),
        ("window", "_forget_on_device", "forget_session"),
    ]
