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
        self.plain: set[str] = set()  # not down as launching able to route

    def reach_session(self, session):
        return None if session in self.plain else True

    def set_reach_net(self, session, net, pty=None, via=None):
        if net:
            self.reach_net[session] = on(pty, via)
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
    return client, state, store, NetMemory(client, state, store, lambda: list(HERE))


HERE = ["me@build", "", ""]


def on(pty, via=HERE) -> dict:
    """An entry, over this connection unless it says."""
    entry = {"net": True} if pty is None else {"net": True, "pty": pty}
    return entry if via is None else {**entry, "via": list(via)}


KEPT = on(None)


def test_a_tick_is_filed_and_an_untick_forgets(world) -> None:
    client, state, store, memory = world
    store.table = {1: {"session": "a"}}
    memory.open()
    client.set_session(1, "a", net=True)
    memory.ticked(1)
    assert state.reach_net == {"a": on(1)}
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
    assert state.reach_net == {"a": on(1)}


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
    state.plain = {"a"}  # the service's record of its launch is yet to land
    memory.follow()
    memory.follow()
    assert state.reach_net == {"a": on(1)}


def test_commands_alone_are_never_filed(world) -> None:
    client, state, store, memory = world
    store.table = {1: {"session": "a"}}
    memory.open()
    client.set_session(1, "a", exec_=True)
    memory.follow()
    assert state.reach_net == {}
    client.set_session(1, "a", net=True)
    memory.follow()
    assert state.reach_net == {"a": on(1)}  # and nothing else in the entry


def test_what_was_left_on_is_lent_again_after_a_connect(world) -> None:
    client, state, store, memory = world
    state.reach_net = {"a": on(1), "b": on(3)}
    store.table = {1: {"session": "a"}, 2: {"session": "c"}, 3: {"session": None}}
    memory.open()
    assert client.calls == [(1, "a", True, None)]  # the network, and no word of commands
    memory.follow()
    assert len(client.calls) == 1
    store.table[3] = {"session": "b"}  # its id lands later
    memory.follow()
    assert client.calls[1:] == [(3, "b", True, None)]


@pytest.mark.parametrize(
    "via",
    [None, [], ["", "", ""], ["me@other", "", ""], ["me@build", "app", ""], ["me@build", "", "x"], "x"],
)
@pytest.mark.parametrize("down", [True, False])
def test_an_entry_made_over_another_connection_is_not_read(world, via, down) -> None:
    """The block goes by the id a service gives itself: another machine can
    give the same one, with the same session on the same pty. It is lent
    nothing, and what it says of its sessions deletes nothing."""
    client, state, store, memory = world
    state.reach_net = {"a": on(1, via)}
    state.plain = set() if down else {"a"}
    store.table = {1: {"session": "a"}}
    memory.open()
    memory.follow()
    assert not memory.stored("a")
    assert client.calls == [] and state.reach_net == {"a": on(1, via)}
    store.put_away = {"a"}  # nor does a list that has it put away
    memory.close()
    memory.open()
    assert state.reach_net == {"a": on(1, via)}
    store.put_away = set()
    client.set_session(1, "a", net=True)  # ticked here, it is this one's
    memory.ticked(1)
    assert state.reach_net == {"a": on(1)}


def test_whatever_entry_there_is_goes_by_what_is_heard_of_its_session(world) -> None:
    """An untick, an archive, the service letting go of it: each errs toward
    off."""
    _client, state, _store, memory = world
    elsewhere = on(1, ["me@other", "", ""])
    state.reach_net = {name: dict(elsewhere) for name in ("a", "b", "c", "d", "e")}
    memory.open()
    memory.forget_pty(1, "a")
    memory.forget_session("b")
    memory.forget_removed("c")
    state.plain = {"d"}
    memory.record_changed("reach_sessions", "d")
    assert state.reach_net == {"e": elsewhere}


@pytest.mark.parametrize("entry", [on(1), on(None), on("2"), {**on(2), "net": False}])
def test_one_started_again_since_is_lent_nothing_by_itself(world, entry) -> None:
    """It ran on another pty when the network was on for it: it may have been
    archived and restored since, by a client this device never heard of."""
    client, state, store, memory = world
    state.reach_net = {"a": dict(entry)}
    store.table = {2: {"session": "a"}}
    memory.open()
    memory.follow()
    assert client.calls == [] and state.reach_net == {"a": entry}
    if entry["net"]:
        # Opened in a tab it is, and is filed on the pty it has now.
        assert memory.stored("a")
        client.set_session(2, "a", net=True, exec_=False)
        memory.follow()
        assert state.reach_net == {"a": on(2)}


def test_an_entry_counts_only_for_a_session_that_launches_able_to_route(world) -> None:
    """Whose record goes with a trashed session's others, on the service."""
    client, state, store, memory = world
    state.reach_net = {"gone": on(1), "kept": on(2), "later": on(3), "idle": on(4)}
    state.plain = {"gone", "idle"}  # the second runs nowhere
    store.table = {1: {"session": "gone"}, 2: {"session": "kept"}}
    memory.open()
    assert client.calls == [(2, "kept", True, None)]
    assert state.reach_net == {"kept": on(2), "later": on(3)}
    state.plain.add("later")
    assert not memory.stored("later") and "later" not in state.reach_net


def test_a_pty_something_was_said_of_is_left_as_it_is(world) -> None:
    client, state, store, memory = world
    state.reach_net = {"a": on(1)}
    store.table = {1: {"session": "a"}}
    client.records[1] = {"net": False, "exec": True, "routes": []}
    memory.open()
    assert client.calls == []


def test_nothing_crosses_from_one_connection_to_the_next(world) -> None:
    """Between two connections the table is the last one's and the numbers
    are anyone's: nothing is offered, filed or read."""
    client, state, store, memory = world
    state.reach_net = {"a": on(1)}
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
    assert len(client.calls) == 1 and state.reach_net == {"a": on(1)} and not memory.stored("a")


def test_what_was_noted_of_a_pty_ends_with_the_connection(world) -> None:
    """The next one may be another service's, with the same numbers."""
    client, state, store, memory = world
    store.table = {1: {"session": "a"}}
    memory.open()
    memory.over(1)
    memory.close()
    state.reach_net = {"b": on(1)}
    store.table = {1: {"session": "b"}}
    memory.open()
    assert client.calls == [(1, "b", True, None)]
    memory.forget_session("b")  # settled: its pty is taken to be ending
    memory.close()
    client.records.clear()
    memory.open()
    client.set_session(1, "b", net=True)  # a parent's access
    memory.follow()
    assert state.reach_net == {"b": on(1)}


def test_an_archive_forgets_the_session_and_its_chain(world) -> None:
    client, state, store, memory = world
    state.session_forwards = {"old": "a", "a": "next"}
    state.reach_net = {name: on(1) for name in ("old", "a", "next", "other")}
    store.table = {1: {"session": "next"}}
    memory.open()
    memory.forget_session("a")
    assert state.reach_net == {"other": on(1)}
    # Its pty is still ending, and lent until it has: an Undo in the meantime
    # finds nothing filed again.
    assert client.state(1)["net"] is True
    memory.follow()
    assert state.reach_net == {"other": on(1)}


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


def test_an_untick_forgets_the_id_the_tab_knows(world) -> None:
    """The table may have none yet for the pty."""
    client, state, store, memory = world
    memory.open()
    state.reach_net = {"a": on(1)}
    memory.forget_pty(1, "a")
    assert state.reach_net == {}


def test_a_session_another_client_forgets_is_forgotten_here(world) -> None:
    client, state, store, memory = world
    state.reach_net = {name: on(1) for name in ("a", "b", "c")}
    state.plain = {"a", "x"}
    memory.record_changed("reach_sessions", "a")  # shut: another connection's word
    memory.open()
    assert set(state.reach_net) == {"b", "c"}
    memory.record_changed("reach_sessions", "b")  # it launches able to route
    memory.record_changed("reach_sessions", "x")  # nothing is kept of it
    state.plain |= {"b", "c"}
    memory.record_changed("reach_sessions", None)
    memory.record_changed("names", "b")
    assert set(state.reach_net) == {"b", "c"}
    memory.record_changed("reach_sessions", "b")
    assert set(state.reach_net) == {"c"}
    state.reach_session = lambda _session: False  # launched plain since
    memory.record_changed("reach_sessions", "c")
    assert state.reach_net == {} and client.calls == []


def test_a_record_that_goes_while_shut_says_nothing(world) -> None:
    _client, state, _store, memory = world
    state.reach_net = {"a": on(1)}
    state.plain = {"a"}
    memory.record_changed("reach_sessions", "a")
    memory.forget_removed("a")
    assert state.reach_net == {"a": on(1)}


def test_a_removed_session_is_forgotten_by_its_id_alone(world) -> None:
    _client, state, _store, memory = world
    state.session_forwards = {"old": "a", "a": "next"}
    state.reach_net = {name: on(1) for name in ("old", "a", "next")}
    memory.open()
    memory.forget_removed("a")
    assert state.reach_net == {"old": on(1), "next": on(1)}


def test_a_session_that_is_lent_the_network_is_not_forgotten_as_removed(world) -> None:
    """Off the list and running: the next scan names it again."""
    client, state, store, memory = world
    store.table = {1: {"session": "a"}, 2: {"session": "b"}}
    memory.open()
    client.set_session(1, "a", net=True)
    memory.follow()
    memory.forget_removed("a")
    assert state.reach_net == {"a": on(1)}
    client.set_session(1, "a", net=False, exec_=True)  # commands are no reason
    memory.forget_removed("a")
    assert state.reach_net == {}
    # One that was trashed had its pty ended first; another's says nothing.
    client.set_session(2, "b", net=True)
    memory.follow()
    state.reach_net["a"] = on(1)
    client.records.pop(1)
    store.table.pop(1)
    memory.forget_removed("a")
    assert state.reach_net == {"b": on(2)}


def test_what_was_put_away_while_this_device_was_gone_is_lent_nothing(world) -> None:
    client, state, store, memory = world
    state.reach_net = {"archived": on(1), "running": on(2), "resting": on(9), "kept": on(3)}
    state.archived_projects = {"alpha"}
    store.put_away = {"archived"}
    store.known = {"running": "alpha"}
    store.projects = {"resting": "alpha", "kept": "beta"}  # known to the service alone
    store.table = {1: {"session": "archived"}, 2: {"session": "running"}, 3: {"session": "kept"}}
    memory.open()
    assert state.reach_net == {"kept": on(3)}
    assert client.calls == [(3, "kept", True, None)]


def test_a_put_away_session_is_not_filed_nor_lent_again(world) -> None:
    client, state, store, memory = world
    store.table = {1: {"session": "a"}, 2: {"session": "b"}}
    memory.open()
    store.put_away = {"a", "b"}
    client.set_session(1, "a", net=True)
    memory.ticked(1)
    assert state.reach_net == {}
    state.reach_net = {"b": on(2)}
    memory.follow()
    assert state.reach_net == {} and [call[0] for call in client.calls] == [1]


def test_a_pty_that_ends_is_offered_nothing_more(world) -> None:
    client, state, store, memory = world
    state.reach_net = {"a": on(1)}
    store.table = {1: {"session": "a"}}
    memory.open()
    memory.over(1)
    client.records.clear()  # its tab forgot it; its row is in the table yet
    memory.follow()
    assert len(client.calls) == 1 and state.reach_net == {"a": on(1)}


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
        ("app", "_start_service_client", "forget_removed"),
        ("app", "_start_service_client", "open"),
        ("app", "_start_service_client", "record_changed"),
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


@pytest.mark.parametrize(
    ("module", "name"), [("app", "take_back_access"), ("reachchip", "_on_net_toggled")]
)
def test_what_the_person_takes_back_is_forgotten_before_it_is_offered(module, name) -> None:
    """The offer is what can fail, or be the last thing this process does."""
    path = Path(reachnet.__file__).parent / f"{module}.py"
    function = next(
        node
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef) and node.name == name
    )
    at = {
        call.func.attr: call.lineno
        for call in ast.walk(function)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
    }
    assert at["forget_pty"] < at["set_session"]
