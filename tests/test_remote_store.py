# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The client's mirror of the service's store (collins.remotestore) over
the real service core and the loopback (collins.service.core,
collins.service.storefeed, collins.api.loopback): the snapshot fills the
rows, an `item` event moves one property and announces it, a mutation is a
request the service carries out, the archived sessions are paged in only
when asked for, and the service refuses a device setting written through
the API."""

import json
import os

import inproc as loopback
import pytest
from inproc import LoopbackLink

from collins import uistate
from collins.api.protocol import ERROR_GONE, RequestRefused
from collins.remotestate import RemoteState
from collins.remotestore import RemoteStore
from collins.service.core import ServiceCore
from collins.sessions import discover_sessions
from collins.store import SessionStore


@pytest.fixture
def world(app_state, projects_dir, tmp_path):
    """The service (its own AppState and a store holding the fixture's three
    sessions, one of them archived) and a client's two mirrors on it."""
    _root, ids = projects_dir
    service_state = app_state.AppState(migrate=True, device=False)
    service_state.set_name(ids["alpha1"], "Named alpha")
    service_state.set_archived(ids["beta1"], True)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    store._core = core  # the tests' way to the service's records
    store._last_sessions = discover_sessions()
    store._apply()
    server = loopback.LoopbackServer(core)
    link = LoopbackLink()
    client = server.connect(lambda *_frame: None, link.dispatch, device="laptop")
    link.bind(client)
    ui = uistate.UiState(tmp_path / "client-ui.json", app_state.device_defaults())
    state = RemoteState(link, ui=ui)
    remote = RemoteStore(link, state, pr_store=store.pr_store)
    remote.subscribe()
    yield store, remote, state, ids, link
    server.shutdown()


def _row_ids(model):
    return [model.get_item(i).session_id for i in range(model.get_n_items())]


def test_the_snapshot_fills_the_rows(world):
    store, remote, state, ids, _link = world
    assert _row_ids(remote.model) == _row_ids(store.model)
    assert [item.session_id for item in remote.row_items()] == _row_ids(remote.model)
    assert ids["beta1"] not in _row_ids(remote.model)
    item = remote.get_item(ids["alpha1"])
    assert item.display_name == "Named alpha"
    assert item.session.project_name == "alpha"
    assert item.group_key == ("proj", "alpha")
    assert remote.group_counts == store.group_counts
    assert remote.empty_groups == store.empty_groups
    assert remote.resolved_project_order == store.resolved_project_order
    # The state's mirror came with it.
    assert state.get_name(ids["alpha1"]) == "Named alpha"
    assert state.is_archived(ids["beta1"])
    assert state.service_id == store.state.service_id


def test_a_snapshot_with_no_row_still_applies(world):
    """A service store with nothing to list still sends its `rows`: the
    mirror says it applied, which is what the sidebar builds its headers
    (Chats, the emptied projects) from."""
    store, remote, _state, ids, _link = world
    assert remote.applied
    for session_id in ids.values():
        store.state.set_archived(session_id, True)
    store._apply()
    fresh = LoopbackLink()
    server = loopback.LoopbackServer(store._core)
    client = server.connect(lambda *_frame: None, fresh.dispatch, device="desktop")
    fresh.bind(client)
    mirror = RemoteStore(fresh, RemoteState(fresh), pr_store=store.pr_store)
    assert not mirror.applied
    mirror.subscribe()
    assert mirror.model.get_n_items() == 0
    assert mirror.applied
    assert mirror.empty_groups == store.empty_groups
    server.shutdown()


def test_the_snapshot_leaves_the_archive_out(world):
    _store, remote, _state, ids, _link = world
    assert ids["beta1"] not in remote.known_sessions
    summary = remote.summary()
    assert summary["total"] == 3 and summary["hidden"] == 1
    assert remote.has_archived()
    assert remote.session_count() == 3


def test_archived_sessions_are_paged_in_when_asked_for(world):
    _store, remote, _state, ids, _link = world
    assert [s.session_id for s in remote.archived_sessions()] == [ids["beta1"]]
    assert ids["beta1"] in remote.known_sessions
    assert len(remote.sessions) == 3
    assert remote.archived_breakdown() == [("beta", 1, 1)]


def test_showing_the_archive_pages_it_in(world):
    store, remote, _state, ids, _link = world
    remote.set_show_archived(True)
    assert store.show_archived
    assert ids["beta1"] in _row_ids(remote.model)
    assert remote.get_item(ids["beta1"]).session.project_name == "beta"


def test_an_item_with_no_path_is_a_row_with_no_transcript(world):
    """Spec D6: a server with no transcript to name still gets its row; the
    sidebar hides the row's transcript actions on `has_transcript`."""
    _store, remote, _state, _ids, link = world
    link.dispatch({"t": "item", "session": "no-path", "cwd": "/srv/a", "display_name": "A row", "mtime": 1.0})
    session = remote.known_sessions["no-path"]
    assert session.has_transcript is False
    assert session.resume_at == "/srv/a"
    groups = [{"kind": "proj", "name": "a", "label": "a", "count": 1}]
    link.dispatch({"t": "rows", "rows": ["no-path"], "groups": groups})
    assert _row_ids(remote.model) == ["no-path"]


def test_every_scanned_session_has_a_transcript(world):
    _store, remote, _state, _ids, _link = world
    assert remote.known_sessions and all(s.has_transcript for s in remote.known_sessions.values())


class _HeldEvents:
    """A link whose reply is in hand while the events it implies have yet to
    land, as over a socket: the reply comes on the sync channel, the events
    later on the primary."""

    def __init__(self, link, replies):
        self.link, self.replies = link, replies

    def call(self, message, timeout=None):
        return self.replies[message["t"]]

    def __getattr__(self, name):
        return getattr(self.link, name)


def test_a_lookup_holds_the_session_when_the_call_returns(world):
    """Spec D6, ruling 25: what a tab starts in, off the reply, with no drain."""
    _store, remote, _state, _ids, link = world
    record = {
        "session": "held",
        "path": "/p/held.jsonl",
        "cwd": "/srv/a",
        "resume_cwd": "/srv/b",
        "mtime": 1.0,
    }
    remote._link = _HeldEvents(link, {"store.lookup": {"found": True, "sessions": [record]}})
    session = remote.get_session("held")
    assert session is not None and session.cwd == "/srv/a" and session.resume_at == "/srv/b"
    assert str(session.jsonl_path) == "/p/held.jsonl" and session.provider == "claude"
    link.dispatch({"t": "item", **record})  # the event landing later merges the same fields
    assert remote.get_session("held").cwd == "/srv/a"


def test_paging_holds_the_archive_when_the_call_returns(world):
    _store, remote, _state, _ids, link = world
    records = [
        {"session": f"s{n}", "path": f"/p/s{n}.jsonl", "cwd": "/srv/a", "mtime": 1.0} for n in range(3)
    ]
    remote._paged = False
    remote._link = _HeldEvents(link, {"store.page-archived": {"items": 3, "sessions": records}})
    assert {"s0", "s1", "s2"} <= set(remote.sessions)


def test_a_record_that_does_not_fit_an_item_is_dropped(world):
    """Rule 5: the reply is foreign content, as an event is."""
    _store, remote, _state, _ids, link = world
    records = [{"session": 7}, "not a record", {"session": "fits", "cwd": "/srv/a", "mtime": 1.0}]
    remote._link = _HeldEvents(link, {"store.lookup": {"found": True, "sessions": records}})
    remote.get_session("fits")
    assert "fits" in remote.known_sessions and 7 not in remote.known_sessions


def test_a_server_that_names_no_records_is_a_miss_not_a_failure(world):
    _store, remote, _state, _ids, link = world
    remote._link = _HeldEvents(link, {"store.lookup": {"found": True}})
    assert remote.get_session("not-yet") is None


def test_a_lookup_fetches_one_out_of_sight_session(world):
    _store, remote, _state, ids, _link = world
    session = remote.get_session(ids["beta1"])
    assert session is not None and session.project_name == "beta"
    assert remote.get_session("no-such-session") is None


def test_an_item_event_moves_one_property_and_announces_it(world):
    store, remote, _state, ids, _link = world
    seen = []
    remote.connect("busy-changed", lambda _s, sid, flag: seen.append(("busy", sid, flag)))
    remote.connect("unread-changed", lambda _s, sid, flag: seen.append(("unread", sid, flag)))
    store.set_busy(ids["alpha2"], True)  # the service decides
    assert remote.get_item(ids["alpha2"]).busy
    assert seen == [("busy", ids["alpha2"], True)]
    # The tracker's verdict from the client goes through the service.
    remote.set_unread(ids["alpha2"], True)
    assert store.get_item(ids["alpha2"]).unread
    assert remote.get_item(ids["alpha2"]).unread
    assert seen[-1] == ("unread", ids["alpha2"], True)
    remote.set_status(ids["alpha2"], "open")
    assert remote.get_item(ids["alpha2"]).status == "open"


def test_a_command_nobody_sees_is_the_services_word(world):
    store, remote, _state, ids, link = world
    item, core = remote.get_item(ids["alpha2"]), store._core
    said = []
    item.connect("notify::unseen-command", lambda one, _pspec: said.append(one.unseen_command))
    assert item.unseen_command is False
    core.shells.unseen = frozenset({ids["alpha2"]})
    core.unseen_changed({ids["alpha2"]})
    assert item.unseen_command is True and said == [True]
    assert remote.get_item(ids["alpha1"]).unseen_command is False
    # An event about something else, or one of a service that has no such
    # field, says nothing of it.
    link.dispatch({"t": "item", "session": ids["alpha2"], "busy": True})
    assert item.busy and item.unseen_command is True
    core.shells.unseen = frozenset()
    core.unseen_changed({ids["alpha2"]})
    assert item.unseen_command is False and said == [True, False]


def test_a_rename_is_a_request_the_service_carries_out(world):
    store, remote, state, ids, _link = world
    refreshed = []
    remote.connect("refreshed", lambda _s, changed: refreshed.append(changed))
    remote.rename(ids["alpha2"], "Second")
    assert store.state.get_name(ids["alpha2"]) == "Second"
    assert remote.get_item(ids["alpha2"]).display_name == "Second"
    assert state.get_name(ids["alpha2"]) == "Second"
    assert refreshed == [False]


def test_archiving_puts_the_row_away(world):
    store, remote, state, ids, _link = world
    archived = []
    remote.connect("archived", lambda _s, sid: archived.append(sid))
    remote.set_unread(ids["alpha2"], True)
    remote.archive_many([ids["alpha2"]])
    assert store.state.is_archived(ids["alpha2"])
    assert state.is_archived(ids["alpha2"])
    assert archived == [ids["alpha2"]]
    assert remote.get_item(ids["alpha2"]) is None
    assert ids["alpha2"] in remote.known_sessions  # still held, now out of sight
    remote.restore_many([ids["alpha2"]])
    assert remote.get_item(ids["alpha2"]) is not None


def test_what_is_put_away_is_read_off_the_mirror_alone(world):
    """An archive of its own, known or not, and its project's for a session
    the mirror holds; the service is never asked."""
    _store, remote, state, ids, link = world
    asked = []
    real, link.call = link.call, lambda message: asked.append(message["t"])
    here = remote.known_sessions[ids["alpha1"]].project_name
    assert not remote.is_put_away(ids["alpha1"]) and not remote.is_put_away("not-known")
    assert ids["beta1"] not in remote.known_sessions and remote.is_put_away(ids["beta1"])
    state.archived_projects.add(here)
    assert remote.is_put_away(ids["alpha1"]) and remote.is_put_away(ids["alpha2"])
    assert not remote.is_put_away("not-known")
    link.call = real
    assert asked == []


def _pty(link, pty, session, cwd):
    event = {"t": "pty", "pty": pty, "kind": "agent", "table": True, "session": session, "cwd": cwd}
    link.dispatch(event)


def test_an_unknown_session_is_put_away_with_its_ptys_project(world):
    """The service names no session of an archived project while the archive is
    hidden: the pty table's cwd says which project one is of."""
    _store, remote, state, ids, link = world
    alpha = remote.known_sessions[ids["alpha1"]]
    state.archived_projects.add(alpha.project_name)
    _pty(link, 1, "in-it", alpha.cwd)
    _pty(link, 2, "in-a-worktree", f"{alpha.cwd}/.claude/worktrees/warm-fox")
    _pty(link, 3, "elsewhere", "/work/visible")
    assert remote.is_put_away("in-it") and remote.is_put_away("in-a-worktree")
    assert not remote.is_put_away("elsewhere") and not remote.is_put_away("with-no-pty")
    remote.show_archived = True  # it is only late now
    assert not remote.is_put_away("in-it") and not remote.is_put_away("in-a-worktree")
    # A session the mirror knows is of its own project, wherever its pty is.
    remote.show_archived = False
    state.archived_projects.clear()
    state.archived_projects.add("visible")
    _pty(link, 4, ids["alpha1"], "/work/visible")
    assert not remote.is_put_away(ids["alpha1"]) and remote.is_put_away("elsewhere")


def test_a_pty_is_a_rows_only_as_far_as_the_next_row(world):
    """What an archive of a session stops is its own: an id it was continued
    under that has a row speaks for itself, and for those after it."""
    _store, remote, state, ids, link = world
    first, second = ids["alpha1"], ids["alpha2"]
    state.session_forwards.update({first: "stub"})
    _pty(link, 4, "stub", "/work/alpha")
    assert remote.pty_for(first) == 4 and remote.pty_for("stub") == 4
    state.session_forwards.update({first: second, second: "stub"})
    assert remote.pty_for(first) is None  # the second's row is what stands for it
    assert remote.pty_to_open(first) == 4  # but a click on it starts no second CLI
    assert remote.pty_for(second) == 4
    _pty(link, 5, second, "/work/alpha")
    assert remote.pty_for(first) is None and remote.pty_for(second) == 4
    state.session_forwards.clear()
    assert remote.pty_for(first) is None and remote.pty_for(second) == 5


def test_the_ptys_a_projects_archive_ends(world):
    _store, remote, _state, ids, link = world
    alpha = remote.known_sessions[ids["alpha1"]].project_name
    _pty(link, 4, ids["alpha1"], "/somewhere/else")  # its session says whose it is
    _pty(link, 5, None, f"/work/{alpha}")
    _pty(link, 6, "not-listed-yet", f"/work/{alpha}")
    _pty(link, 7, None, "/work/other")
    assert remote.project_ptys(alpha) == [4, 5, 6]
    assert remote.project_ptys("nowhere") == []


def test_an_archive_puts_away_the_ids_its_conversation_went_on_under(world):
    _store, remote, state, ids, _link = world
    state.session_forwards.update({"first": ids["beta1"], ids["beta1"]: "later", "later": "latest"})
    assert remote.is_put_away("later") and remote.is_put_away("latest")
    assert not remote.is_put_away("first")  # it came before the archived one
    state.session_forwards[ids["alpha1"]] = "of-alpha"
    assert not remote.is_put_away("of-alpha")
    state.archived_projects.add(remote.known_sessions[ids["alpha1"]].project_name)
    assert remote.is_put_away("of-alpha")


def test_what_is_lent_is_counted_by_conversation(world):
    _store, remote, state, _ids, link = world
    assert remote.lent_sessions() == 0
    state.session_forwards["one"] = "one-later"
    for pty, session in ((1, "one"), (2, "one-later"), (3, "two"), (4, None), (5, None)):
        _pty(link, pty, session, "/work/alpha")
    remote.set_lent({1: "exec", 2: "exec", 3: "net", 4: "exec", 5: "exec", 6: "exec"})
    assert remote.lent_sessions() == 5  # `one` once, and 6, which left the table
    assert remote.lent_sessions([1, 2, 3]) == 2 and remote.lent_sessions([]) == 0


def test_a_favorite_moves_the_row(world):
    store, remote, _state, ids, _link = world
    remote.toggle_favorite(ids["alpha2"])
    assert store.state.is_favorite(ids["alpha2"])
    item = remote.get_item(ids["alpha2"])
    assert item.favorite and item.group_key == ("fav", "")
    assert _row_ids(remote.model)[0] == ids["alpha2"]


def test_trashing_removes_the_session(world, monkeypatch):
    import collins.store as store_mod

    # The temp dir's filesystem has no trash; unlinking stands in for it.
    monkeypatch.setattr(store_mod, "_trash_file", lambda path: path.unlink())
    store, remote, _state, ids, _link = world
    told = []
    remote.trash_many([ids["alpha1"], "missing-id"], told.append)
    assert told == [{"missing-id": "session not found"}]
    assert ids["alpha1"] not in remote.known_sessions
    assert ids["alpha1"] not in _row_ids(remote.model)
    assert ids["alpha1"] not in store.sessions


def test_a_trash_or_delete_the_link_loses_says_why(world, monkeypatch):
    _store, remote, _state, ids, link = world

    def lost(_message, _on_reply=None, on_refused=None):
        on_refused(RequestRefused(ERROR_GONE, "Not connected to the service", {}))

    monkeypatch.setattr(link, "send", lost)
    told = []
    remote.trash_many([ids["alpha1"], ids["alpha2"]], told.append)
    remote.trash(ids["alpha1"], told.append)
    remote.delete(ids["alpha1"], told.append)
    why = "Not connected to the service"
    assert told == [{ids["alpha1"]: why, ids["alpha2"]: why}, why, why]
    remote.trash_many([], told.append)
    assert told[-1] == {}


def test_a_delete_calls_back(world):
    store, remote, _state, ids, _link = world
    told = []
    remote.delete(ids["alpha1"], told.append)
    assert told == [""] and ids["alpha1"] not in store.sessions
    remote.delete("missing-id", told.append)
    assert told[1] == "session not found"


def test_project_order_is_optimistic_and_agrees(world):
    store, remote, state, _ids, _link = world
    remote.move_project("beta", "alpha")
    assert state.get_project_order() == store.state.get_project_order()
    assert remote.resolved_project_order == store.resolved_project_order


def test_a_setting_write_reaches_the_service_file(world, app_state):
    store, _remote, state, _ids, _link = world
    state.set_setting("archive_worktree", "always")
    assert store.state.get_setting("archive_worktree") == "always"
    saved = json.loads(app_state._STATE_FILE.read_text())
    assert saved["settings"]["archive_worktree"] == "always"
    # A device setting stays on the device.
    state.set_setting("font", "Mono 9")
    saved = json.loads(app_state._STATE_FILE.read_text())
    assert "font" not in saved["settings"]


def test_the_service_refuses_a_device_setting(world):
    _store, _remote, _state, _ids, link = world
    with pytest.raises(RequestRefused) as refused:
        link.call({"t": "state.set", "key": "settings", "entry": "font", "value": "x"})
    assert refused.value.error == "refused"
    with pytest.raises(RequestRefused) as refused:
        link.call({"t": "state.set", "key": "service_id", "value": "f" * 32})
    assert refused.value.error == "refused"
    with pytest.raises(RequestRefused) as refused:
        link.call({"t": "state.set", "key": "favorites", "value": {"not": "a list"}})
    assert refused.value.error == "refused"


def test_a_setting_of_the_wrong_type_is_refused_and_reverted(world, app_state):
    store, _remote, state, _ids, _link = world
    toasts = []
    state.on_refused = toasts.append
    before = store.state.get_setting("git_log_page")
    state.set_setting("git_log_page", "abc")
    assert store.state.get_setting("git_log_page") == before
    assert state.get_setting("git_log_page") == before  # reverted
    assert toasts == ["Not saved: git_log_page does not take that value"]
    saved = json.loads(app_state._STATE_FILE.read_text())
    assert saved["settings"].get("git_log_page") != "abc"
    # A bool is no int, an exact type is.
    state.set_setting("git_log_page", True)
    assert store.state.get_setting("git_log_page") == before
    state.set_setting("git_log_page", 250)
    assert store.state.get_setting("git_log_page") == 250


def test_a_setting_the_catalogue_does_not_name_is_refused(world, app_state):
    store, _remote, state, _ids, _link = world
    toasts = []
    state.on_refused = toasts.append
    state.set_setting("totally_unknown_key", {"nested": [1]})
    assert "totally_unknown_key" not in store.state.settings
    assert state.get_setting("totally_unknown_key") is None  # reverted
    assert toasts == ["Not saved: totally_unknown_key does not take that value"]
    saved = json.loads(app_state._STATE_FILE.read_text())
    assert "totally_unknown_key" not in saved["settings"]


def test_a_name_written_on_the_state_reaches_the_row(world):
    """Not through a store method (the PR-title and title paths write the
    state directly): the row shows it at once, and the service holds it."""
    store, remote, state, ids, _link = world
    state.set_name(ids["alpha2"], "Written on the state")
    assert remote.get_item(ids["alpha2"]).display_name == "Written on the state"
    assert store.state.get_name(ids["alpha2"]) == "Written on the state"
    state.set_generated_name(ids["alpha1"], "Generated")  # a manual name still wins
    assert remote.get_item(ids["alpha1"]).display_name == "Named alpha"
    state.toggle_favorite(ids["alpha2"])
    assert remote.get_item(ids["alpha2"]).favorite


def test_only_a_title_switch_flip_reprojects_the_rows(world, monkeypatch):
    _store, remote, state, ids, _link = world
    calls = []
    original = remote._reproject
    monkeypatch.setattr(remote, "_reproject", lambda sids: (calls.append(list(sids)), original(sids)))
    state.set_setting("archive_worktree", "always")  # unrelated: nothing moves
    state.set_setting("cli_title_sessions", True)  # already on: no flip
    assert calls == []
    state.set_setting("cli_title_sessions", False)  # a flip: every row
    assert len(calls) == 1 and set(calls[0]) == set(remote.row_ids())
    state.set_setting("pr_title_sessions", True)  # the other switch
    assert len(calls) == 2


def test_a_write_from_elsewhere_reaches_the_mirror(world):
    store, remote, state, ids, _link = world
    store.state.set_emoji(ids["alpha1"], "🦊")  # the service's own write
    assert state.get_emoji(ids["alpha1"]) == "🦊"


def test_state_get_answers_from_the_service(world):
    _store, _remote, _state, ids, link = world
    reply = link.call({"t": "state.get", "key": "names", "entry": ids["alpha1"]})
    assert reply["value"] == "Named alpha"


def test_state_get_refuses_a_key_it_does_not_hold_as_gone(world):
    """What the Conformance section promises of a Level 1 server."""
    _store, _remote, _state, _ids, link = world
    with pytest.raises(RequestRefused) as refused:
        link.call({"t": "state.get", "key": "no_such_key"})
    assert refused.value.error == ERROR_GONE


def test_a_core_without_state_refuses_the_store(tmp_path):
    core = ServiceCore(state_dir=tmp_path / "pty")
    server = loopback.LoopbackServer(core)
    client = server.connect(lambda *_a: None, lambda _e: None)
    with pytest.raises(RequestRefused) as refused:
        client.request({"t": "subscribe"})
    assert refused.value.error == "unknown"
    server.shutdown()


# -- running sessions (PR-1.12c, §3.21) -------------------------------------------------


def _pump(seconds, until):
    import time

    from gi.repository import GLib

    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        ctx.iteration(False)
        if until():
            return True
        time.sleep(0.005)
    return until()


def _sleeping_cli(tmp_path, monkeypatch) -> None:
    """A `claude` first on the PATH that sleeps (and answers `agents` with
    none): the service assembles the agent's command from its own lookup
    (PR-3.0 item 1), so the test stages the CLI rather than a command."""
    from collins import clisetup

    monkeypatch.setattr(clisetup, "_search_base", None)
    directory = tmp_path / "cli-bin"
    directory.mkdir(exist_ok=True)
    cli = directory / "claude"
    cli.write_text(
        '#!/bin/sh\nif [ "$1" = agents ]; then echo "[]"; exit 0; fi\n'
        'if [ "$1" = --help ]; then exit 0; fi\nexec sleep 300\n'
    )
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ.get('PATH', '')}")


def _spawn(link, cwd, store, **extra):
    """An agent pty whose CLI (the staged `claude`, `sleep 300` under
    /bin/sh: `_sleeping_cli`) runs, its row in the table once the /proc
    poll's read (made by hand here) says so."""
    message = {"t": "spawn", "kind": "agent", "cwd": str(cwd), "cols": 80, "rows": 24}
    pty = link.call({**message, **extra})["pty"]
    core = store._core
    record = core.sessions[pty]
    assert _pump(5, lambda: record.session.has_running_command())
    record.refresh_process_facts()
    return pty


def test_a_running_session_is_a_running_row_until_its_pty_exits(world, tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/sh")
    _sleeping_cli(tmp_path, monkeypatch)
    store, remote, _state, ids, link = world
    heard = []
    remote.connect("running-changed", lambda _s, sid: heard.append(sid))
    item = remote.get_item(ids["alpha1"])
    assert item.running is False and remote.pty_for(ids["alpha1"]) is None
    pty = _spawn(link, tmp_path, store, session=ids["alpha1"])
    # The pty table's row and the item field both say so.
    assert item.running is True and remote.is_running(ids["alpha1"])
    assert remote.pty_for(ids["alpha1"]) == pty and remote.pty_running(pty)
    assert ids["alpha1"] in heard
    assert remote.unresolved_ptys() == {}
    link.call({"t": "close", "pty": pty, "mode": "kill"})
    assert _pump(8, lambda: not remote.pty_running(pty))
    assert _pump(2, lambda: item.running is False)
    assert remote.pty_for(ids["alpha1"]) is None


def test_a_fresh_spawn_is_an_unresolved_running_pty(world, tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/sh")
    _sleeping_cli(tmp_path, monkeypatch)
    store, remote, _state, _ids, link = world
    pty = _spawn(link, tmp_path, store)
    assert remote.unresolved_ptys() == {pty: str(tmp_path)}
    link.call({"t": "close", "pty": pty, "mode": "kill"})
    assert _pump(8, lambda: remote.unresolved_ptys() == {})


def test_the_table_of_ptys_is_whole_when_a_subscription_returns(world, tmp_path, monkeypatch):
    """What this device remembers of a pty that is not in it is dropped then
    (`reachnet.NetMemory.open`)."""
    monkeypatch.setenv("SHELL", "/bin/sh")
    _sleeping_cli(tmp_path, monkeypatch)
    store, remote, _state, ids, link = world
    named, nameless = _spawn(link, tmp_path, store, session=ids["alpha1"]), _spawn(link, tmp_path, store)
    remote.reset()
    assert remote.agent_ptys() == {}
    remote.subscribe()
    assert {pty: row["session"] for pty, row in remote.agent_ptys().items()} == {
        named: ids["alpha1"],
        nameless: None,
    }
    for pty in (named, nameless):
        link.call({"t": "close", "pty": pty, "mode": "kill"})
    assert _pump(8, lambda: remote.agent_ptys() == {})


def test_what_is_lent_follows_the_pty_table_to_its_row(world):
    """`set_lent` speaks of ptys and a row of sessions: the mark comes when
    the pty is known to be the session's, whichever is told first, and goes
    with either."""
    _store, remote, state, ids, link = world
    item, other = remote.get_item(ids["alpha1"]), remote.get_item(ids["alpha2"])
    table = {"t": "pty", "pty": 41, "kind": "agent", "cwd": "/w", "table": True}
    remote.set_lent({41: "exec", 42: "net"})
    assert item.lent == other.lent == ""
    link.dispatch(table)  # a session with no id yet: its running row is `pty:41`
    assert remote.lent_word("pty:41") == "exec" and remote.lent_ptys("pty:41") == [41]
    assert remote.lent_word("pty:43") == "" and item.lent == ""
    link.dispatch({**table, "session": ids["alpha1"]})
    assert (item.lent, other.lent) == ("exec", "")
    assert remote.lent_ptys(ids["alpha1"]) == [41]
    link.dispatch({**table, "pty": 42, "session": ids["alpha2"]})
    assert other.lent == "net"
    remote.set_lent({41: "net"})
    assert (item.lent, other.lent) == ("net", "")
    remote.set_lent({41: "exec"})
    link.dispatch({"t": "pty-exited", "pty": 41, "status": 0, "table": True})
    assert item.lent == "" and remote.lent_ptys(ids["alpha1"]) == []
    link.dispatch({**table, "session": ids["alpha1"]})
    assert item.lent == "exec"
    remote.reset()  # the link went, and the table with it
    assert item.lent == ""


def test_what_a_continued_session_is_lent_shows_on_the_row_that_stands_for_it(world):
    _store, remote, state, ids, link = world
    new = ids["alpha2"]
    state.forward_chain = lambda sid: [sid, new] if sid == ids["alpha1"] else [sid]
    link.dispatch({"t": "pty", "pty": 41, "kind": "agent", "cwd": "/w", "table": True, "session": new})
    remote.set_lent({41: "exec"})
    assert remote.lent_ptys(ids["alpha1"]) == [41] and remote.get_item(ids["alpha1"]).lent == "exec"


def test_the_running_field_alone_marks_the_row(world):
    """An `item` event's `running`, with no row of the pty table to go by
    (the order the service's two words may land in)."""
    _store, remote, _state, ids, link = world
    item = remote.get_item(ids["alpha2"])
    link.dispatch({"t": "item", "session": ids["alpha2"], "running": True})
    assert item.running is True and remote.is_running(ids["alpha2"])
    link.dispatch({"t": "item", "session": ids["alpha2"], "running": False})
    assert item.running is False


def test_a_table_row_names_the_session_and_its_exit_clears_it(world):
    _store, remote, _state, ids, link = world
    item = remote.get_item(ids["alpha2"])
    link.dispatch({"t": "pty", "pty": 41, "kind": "agent", "cwd": "/w", "table": True})
    assert remote.unresolved_ptys() == {41: "/w"} and item.running is False
    # The resolve: the row names the session now.
    link.dispatch({"t": "pty", "pty": 41, "kind": "agent", "session": ids["alpha2"], "table": True})
    assert remote.unresolved_ptys() == {} and item.running is True
    assert remote.pty_for(ids["alpha2"]) == 41
    # A view's `pty` event (no table flag) moves nothing here.
    link.dispatch({"t": "pty", "pty": 42, "kind": "agent", "session": ids["alpha1"]})
    assert remote.pty_for(ids["alpha1"]) is None
    link.dispatch({"t": "pty-exited", "pty": 41, "status": 0, "table": True})
    assert item.running is False and remote.pty_for(ids["alpha2"]) is None
    # An `item` field from before the exit does not hold the row up: the
    # table's exit with no `item` event after it clears `running`.
    link.dispatch({"t": "item", "session": ids["alpha2"], "running": True})
    link.dispatch({"t": "pty", "pty": 44, "kind": "agent", "session": ids["alpha2"], "table": True})
    link.dispatch({"t": "pty-exited", "pty": 44, "status": None, "table": True})
    assert item.running is False and not remote.is_running(ids["alpha2"])
    # A fork's row names no session: an unresolved pty, its origin unmarked.
    link.dispatch({"t": "pty", "pty": 45, "kind": "agent", "cwd": "/w", "table": True})
    assert remote.unresolved_ptys() == {45: "/w"} and not remote.is_running(ids["alpha2"])
    link.dispatch({"t": "pty-exited", "pty": 45, "status": 0, "table": True})
    # A reset forgets the table: the next snapshot brings it whole.
    link.dispatch({"t": "pty", "pty": 43, "kind": "agent", "session": ids["alpha2"], "table": True})
    remote.reset()
    assert item.running is False and remote.agent_ptys() == {}


def test_a_kept_entry_goes_with_a_table_exit_and_a_reset(world):
    _store, remote, _state, ids, link = world
    link.dispatch({"t": "pty", "pty": 51, "kind": "agent", "session": ids["alpha2"], "table": True})
    link.dispatch({"t": "pty", "pty": 52, "kind": "agent", "cwd": "/w", "table": True})
    remote.keep_open_tabs([ids["alpha2"], "pty:52", ids["alpha1"]])
    assert remote.kept_open_tabs == [ids["alpha2"], "pty:52", ids["alpha1"]]
    # A view's exit (no table flag) moves nothing kept.
    link.dispatch({"t": "pty-exited", "pty": 51, "status": 0})
    assert ids["alpha2"] in remote.kept_open_tabs
    link.dispatch({"t": "pty", "pty": 51, "kind": "agent", "session": ids["alpha2"], "table": True})
    # The table's exits: by the session the row named, and by the pty.
    link.dispatch({"t": "pty-exited", "pty": 51, "status": None, "table": True})
    link.dispatch({"t": "pty-exited", "pty": 52, "status": 0, "table": True})
    assert remote.kept_open_tabs == [ids["alpha1"]]
    assert remote.forget_kept_tab(ids["alpha1"], None) is True
    assert remote.forget_kept_tab(ids["alpha1"], None) is False
    remote.keep_open_tabs(["pty:9"])
    remote.reset()
    assert remote.kept_open_tabs == []


def test_the_background_agents_facts_land_and_announce(world):
    """PR-1.12d: a row's `background`, `backgrounding` and `can_background`
    are the service's; each lands on the mirror's item as the service sets
    it, announced as `background-changed`, and the client sends none."""
    store, remote, _state, ids, _link = world
    seen = []
    remote.connect("background-changed", lambda _s, sid: seen.append(sid))
    store.set_backgrounding(ids["alpha2"], True)
    store.set_background(ids["alpha2"], "pending")
    store.set_can_background(ids["alpha1"], True)
    item = remote.get_item(ids["alpha2"])
    assert item.backgrounding is True and item.background == "pending"
    assert remote.get_item(ids["alpha1"]).can_background is True
    assert seen == [ids["alpha2"], ids["alpha2"], ids["alpha1"]]
    store.set_background(ids["alpha2"], "running")
    assert item.background == "running" and seen[-1] == ids["alpha2"]
    assert not hasattr(remote, "set_backgrounding") and not hasattr(remote, "set_can_background")


def test_a_forgotten_event_is_announced(world):
    _store, remote, _state, ids, link = world
    seen = []
    remote.connect("forgotten", lambda _s, sid: seen.append(sid))
    link.dispatch({"t": "forgotten", "session": ids["alpha1"]})
    assert seen == [ids["alpha1"]]


def test_a_removed_item_is_dropped_and_is_no_forgotten_one(world):
    """A transcript can be missing for one scan: nothing here closes on it."""
    _store, remote, _state, ids, link = world
    seen = []
    remote.connect("forgotten", lambda _s, sid: seen.append(sid))
    link.dispatch({"t": "item", "session": ids["alpha1"], "removed": True})
    assert ids["alpha1"] not in remote.known_sessions and seen == []


def test_a_rows_resume_directory_is_the_services_answer(world):
    """PR-3.0 item 3: the `item` carries `resume_cwd`, worked out by the
    service's scan; the mirror's session answers it (`resume_at`) with no
    transcript read here."""
    store, remote, _state, ids, _link = world
    service = store.get_session(ids["alpha1"])
    mirrored = remote.get_session(ids["alpha1"])
    assert service.resume_dir == "/home/user/alpha"  # the tail's cwd, gone here: the starting one
    assert mirrored.resume_dir == service.resume_dir and mirrored.resume_at == service.resume_at


def test_an_archived_session_with_no_row_says_what_it_does_when_asked_again(world, monkeypatch):
    """Whether it works, and whether a background agent runs it: what the
    dialog that stops or deletes it says, and no event tells of either."""
    store, remote, _state, ids, _link = world
    beta = ids["beta1"]
    remote.page_archived_again()
    assert remote.get_item(beta) is None and beta in remote.known_sessions
    assert not remote.is_busy(beta) and remote.background_of(beta) == ""

    class Activity:
        tracker = type("Tracker", (), {"busy": staticmethod(lambda: {beta})})

    class Background:
        background_ids = {beta}

        def row_background(self, session_id):
            return "running" if session_id in self.background_ids else ""

    with monkeypatch.context() as patched:  # over before the service shuts down
        patched.setattr(store._core, "activity", Activity())
        patched.setattr(store._core, "background", Background())
        remote.page_archived_again()
    assert remote.is_busy(beta) and remote.background_of(beta) == "running"
    # One with a row says it by its item, whatever was last sent.
    assert not remote.is_busy(ids["alpha1"]) and remote.background_of(ids["alpha1"]) == ""
