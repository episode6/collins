# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`collins/reachnet.py`: which sessions this device goes on lending its
network to, what files one, what forgets it, and what is offered again."""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import Mock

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
@pytest.mark.parametrize("runs", [True, False])
def test_an_entry_made_over_another_connection_is_not_read(world, via, runs) -> None:
    """The block goes by the id a service gives itself: another machine can
    give the same one, with the same session on the same pty. It is lent
    nothing, and what it says of its sessions deletes nothing."""
    client, state, store, memory = world
    state.reach_net = {"a": on(1, via)}
    store.table = {1: {"session": "a"}} if runs else {}
    memory.open()
    memory.follow()
    assert not memory.stored("a", 1)
    assert client.calls == [] and state.reach_net == {"a": on(1, via)}
    store.put_away = {"a"}  # nor does a list that has it put away
    memory.close()
    memory.open()
    memory.over(1)  # nor the end of a pty with that number
    memory.close()
    memory.open()
    assert state.reach_net == {"a": on(1, via)}
    store.put_away, store.table = set(), {1: {"session": "a"}}
    client.set_session(1, "a", net=True)  # ticked here, it is this one's
    memory.ticked(1)
    assert state.reach_net == {"a": on(1)}


def test_whatever_entry_there_is_goes_by_what_is_heard_of_its_session(world) -> None:
    """The person's own act, and an archive: each errs toward off."""
    _client, state, _store, memory = world
    elsewhere = on(1, ["me@other", "", ""])
    state.reach_net = {name: dict(elsewhere) for name in ("a", "b", "c")}
    memory.open()
    memory.forget_pty(1, "a")
    memory.forget_session("b")
    assert state.reach_net == {"c": elsewhere}


@pytest.mark.parametrize("entry", [on(1), on(None), on("2"), {**on(2), "net": False}])
def test_one_started_again_since_is_lent_nothing_by_itself_nor_in_a_tab(world, entry) -> None:
    """The network was left on for a run that is over: the person says so again
    for this one. Said so, it is filed on the pty it has now."""
    client, state, store, memory = world
    state.reach_net = {"a": dict(entry)}
    store.table = {1: {"session": "b"}, 2: {"session": "a"}}  # each pty there is runs something
    memory.open()
    memory.follow()
    assert client.calls == [] and not memory.stored("a", 2)
    client.set_session(2, "a", net=True, exec_=False)
    memory.ticked(2)
    assert state.reach_net == {"a": on(2)}


def test_a_tab_reads_the_entry_only_on_its_pty(world) -> None:
    client, state, store, memory = world
    state.reach_net = {"a": on(1), "b": on(None)}
    store.table = {1: {"session": "a"}, 2: {"session": "b"}}
    client.records = {1: {"net": False, "exec": True, "routes": []}}
    assert not memory.stored("a", 1)  # shut
    memory.open()
    assert memory.stored("a", 1)
    assert not memory.stored("a", 2)
    assert not memory.stored(None, 1) and not memory.stored("c", 1)
    state.reach_net["b"] = on(None)
    assert not memory.stored("b", 2)


def test_an_entry_whose_pty_is_gone_at_connect_is_dropped(world) -> None:
    """Its session ended while this device was away, however that came."""
    client, state, store, memory = world
    elsewhere = on(1, ["me@other", "", ""])
    state.reach_net = {"ended": on(1), "again": on(2), "there": elsewhere, "runs": on(4)}
    state.reach_net |= {"none": on(None), "text": on("4"), "list": on([4])}
    store.table = {3: {"session": "again"}, 4: {"session": "runs"}}
    memory.open()
    assert state.reach_net == {"there": elsewhere, "runs": on(4)}
    assert client.calls == [(4, "runs", True, None)]


def test_an_entry_stands_while_the_service_cannot_list_its_ptys(world) -> None:
    """Its keeper is there and unread, and the sessions it holds run on."""
    client, state, store, memory = world
    kept = {"back": on(1), "over": on(2)}
    state.reach_net = {**kept, "away": on(3)}
    store.put_away = {"away"}  # which the list says, whatever the table lacks
    memory.open(whole=False)
    assert state.reach_net == kept and client.calls == []
    assert memory.stored("back", 1) and not memory.stored("back", 4)
    memory.close()
    store.table = {1: {"session": "back"}}
    memory.open()
    assert state.reach_net == {"back": on(1)}
    assert client.calls == [(1, "back", True, None)]


def test_a_pty_that_ends_takes_its_entry(world) -> None:
    client, state, store, memory = world
    elsewhere = on(1, ["me@other", "", ""])
    store.table = {1: {"session": "a"}, 2: {"session": "b"}}
    memory.open()
    # One conversation that went on under another id has an entry for each.
    state.reach_net = {"old": on(1), "a": on(1), "b": on(2), "c": on(None), "d": elsewhere}
    memory.over(1)
    assert state.reach_net == {"b": on(2), "c": on(None), "d": elsewhere}
    memory.follow()  # its row is in the table yet
    assert [call[0] for call in client.calls] == [2]


def test_a_tab_closed_with_the_link_down_takes_its_entry(world) -> None:
    """Its session may run on, for the service never heard: off all the same."""
    client, state, store, memory = world
    state.reach_net = {"a": on(1)}
    store.table = {1: {"session": "a"}}
    memory.open()
    client.records.clear()
    memory.close()
    memory.over(1)
    assert state.reach_net == {}
    memory.open()
    assert len(client.calls) == 1


def test_a_restart_in_the_same_pty_keeps_it(world) -> None:
    """The agent leaves its shell, and with it the table, and comes back."""
    client, state, store, memory = world
    state.reach_net = {"a": on(1)}
    store.table = {1: {"session": "a"}}
    memory.open()
    store.table = {}
    memory.follow()
    assert state.reach_net == {"a": on(1)} and memory.stored("a", 1)
    store.table = {1: {"session": "a"}}
    memory.follow()
    assert state.reach_net == {"a": on(1)} and len(client.calls) == 1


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
    assert client.calls == [] and not memory.stored("a", 1)
    memory.open()
    assert memory.stored("a", 1) and len(client.calls) == 1
    client.records.clear()  # the link went
    memory.close()
    client.records[1] = {"net": True, "exec": False, "routes": []}
    store.table = {1: {"session": "stranger"}}
    memory.follow()
    assert len(client.calls) == 1 and state.reach_net == {"a": on(1)} and not memory.stored("a", 1)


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
    memory.open()
    state.reach_net = {"a": KEPT, "next": KEPT}
    memory.forget_session("a")
    assert state.reach_net == {"next": KEPT}


def test_a_stop_forgets_the_id_the_table_names_and_the_earlier_ones(world) -> None:
    client, state, store, memory = world
    state.session_forwards = {"a": "next"}
    store.table = {1: {"session": "next"}}
    memory.open()
    state.reach_net = {"a": KEPT, "next": KEPT, "other": KEPT}
    memory.forget_pty(1)
    assert state.reach_net == {"other": KEPT}


def test_a_pty_out_of_the_table_is_forgotten_by_its_number(world) -> None:
    """Taken back after its CLI left the shell, there is no session to go by.
    The CLI can be back in that shell, and the person's tick with it."""
    client, state, store, memory = world
    elsewhere = on(1, ["me@other", "", ""])
    store.table = {1: {"session": "a"}, 2: {"session": "b"}}
    memory.open()
    client.set_session(1, "a", net=True)
    memory.ticked(1)
    state.reach_net |= {"b": on(2), "c": elsewhere}
    store.table.pop(1)
    memory.forget_pty(1)
    assert state.reach_net == {"b": on(2), "c": elsewhere}
    client.set_session(1, None, net=False)
    store.table[1] = {"session": "a"}
    client.set_session(1, "a", net=True)
    memory.ticked(1)
    assert state.reach_net == {"a": on(1), "b": on(2), "c": elsewhere}
    # And it is not taken to have ended: it is lent the network after a loss.
    memory.forget_pty(1)
    client.records.clear()
    client.calls.clear()
    state.reach_net["a"] = on(1)
    memory.follow()
    assert (1, "a", True, None) in client.calls


def test_an_untick_forgets_the_id_the_tab_knows(world) -> None:
    """The table may have none yet for the pty."""
    client, state, store, memory = world
    memory.open()
    state.reach_net = {"a": on(1)}
    memory.forget_pty(1, "a")
    assert state.reach_net == {}


def test_what_was_put_away_while_this_device_was_gone_is_lent_nothing(world) -> None:
    client, state, store, memory = world
    state.reach_net = {"archived": on(1), "running": on(2), "nameless": on(4), "kept": on(3)}
    state.archived_projects = {"alpha"}
    store.put_away = {"archived"}
    store.known = {"running": "alpha"}
    store.projects = {"nameless": "alpha", "kept": "beta"}  # known to the service alone
    store.table = {1: {"session": "archived"}, 2: {"session": "running"}, 3: {"session": "kept"}}
    store.table[4] = {"session": None}  # its row has no id yet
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
    assert len(client.calls) == 1 and state.reach_net == {}
    state.reach_net = {"a": on(1)}  # nor for an entry that is there all the same
    memory.follow()
    assert len(client.calls) == 1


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
        ("app", "_on_lent_pty_exited", "over"),
        ("app", "_on_running_changed", "follow"),
        ("app", "_on_session_archived", "forget_session"),
        ("app", "_on_store_refreshed", "follow"),
        ("app", "_start_service_client", "open"),
        ("app", "_switch_now", "close"),
        ("app", "_sync_lent", "follow"),
        ("app", "refused", "over"),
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


def of_app(name: str) -> ast.FunctionDef:
    path = Path(reachnet.__file__).parent / "app.py"
    return next(
        node
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef) and node.name == name
    )


@pytest.mark.parametrize("name", ["_start_service_client", "_on_connected"])
def test_it_is_opened_on_a_table_a_subscription_has_filled(name) -> None:
    """Opened on an empty one it would forget every session: the first connect
    and the reconnect alike. And with this connection's word on the table."""
    at = {ast.unparse(call): call.lineno for call in ast.walk(of_app(name)) if isinstance(call, ast.Call)}
    opened = "self.reach_memory.open(whole=self._refresh_service_status())"
    assert at["self.store.subscribe()"] < at[opened]


@pytest.mark.parametrize(
    ("status", "whole"),
    [({}, True), ({"keeper_unread": False}, True), ({"keeper_unread": True}, False), (None, False)],
)
def test_the_table_is_whole_by_the_services_own_word(status, whole) -> None:
    """None: it did not answer, so nobody knows. `App` needs a display, so its
    method is run by itself."""

    class RequestRefused(Exception):
        pass

    names = ("sandboxstatus", "remotecli", "reachstatus", "apilink", "protocol")
    space = {name: Mock() for name in names} | {"RequestRefused": RequestRefused}
    exec(ast.unparse(of_app("_refresh_service_status")), space)
    app = Mock()
    app._service_link.call.side_effect = [RequestRefused() if status is None else status]
    assert space["_refresh_service_status"](app) is whole
