# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The tabs this device had open on a service (split-service spec §3.21,
PR-1.12c): `open_tabs` in the per-service block of ui-state.json, in tab
order, session ids and ``pty:<id>`` for an unresolved one, kept per
service, cleaned on the way in (rule 5), written through `AppState` and
its mirror alike."""

import json
import os
import stat
from pathlib import Path

from collins import uistate

SID_A = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
SID_B = "1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
SERVICE = "a" * 32
OTHER = "b" * 32


def test_open_tabs_round_trip_in_tab_order(app_state):
    state = app_state.AppState()
    assert state.get_open_tabs() == []
    state.set_open_tabs([SID_B, "pty:7", SID_A])
    assert app_state.AppState().get_open_tabs() == [SID_B, "pty:7", SID_A]
    ui = json.loads(app_state._ui_state_file().read_text(encoding="utf-8"))
    assert ui["services"][state.service_id]["open_tabs"] == [SID_B, "pty:7", SID_A]
    # Nothing of it reaches the service's file.
    assert not app_state._STATE_FILE.exists() or "open_tabs" not in app_state._STATE_FILE.read_text()


def test_the_active_tab_is_written_with_the_list(app_state):
    """A relaunch after a crash opens the tab that was selected, not the
    first of the list."""
    state = app_state.AppState()
    state.set_open_tabs([SID_A, SID_B], active=SID_B)
    again = app_state.AppState()
    assert (again.get_open_tabs(), again.get_setting("last_active_session")) == ([SID_A, SID_B], SID_B)
    state.set_open_tabs([SID_A, SID_B], active=SID_A)  # the same list, another tab
    assert app_state.AppState().get_setting("last_active_session") == SID_A
    state.set_open_tabs([SID_B])  # says nothing of the active one
    assert app_state.AppState().get_setting("last_active_session") == SID_A
    state.set_open_tabs([SID_B], active="")
    assert app_state.AppState().get_setting("last_active_session") == ""


def test_open_tabs_are_kept_per_service(tmp_path):
    path = tmp_path / "ui-state.json"
    ui = uistate.UiState(path, {})
    ui.service(SERVICE)["open_tabs"] = [SID_A]
    ui.service(OTHER)["open_tabs"] = ["pty:3"]
    ui.save()
    again = uistate.UiState(path, {})
    assert again.service(SERVICE)["open_tabs"] == [SID_A]
    assert again.service(OTHER)["open_tabs"] == ["pty:3"]


def test_open_tabs_from_the_file_are_cleaned(tmp_path):
    path = tmp_path / "ui-state.json"
    path.write_text(json.dumps({"services": {SERVICE: {"open_tabs": [
        SID_A, 7, "", "pty:", "pty:x", "pty:0", "pty:12", SID_A, "a\nb", "x" * 200, SID_B,
    ]}}}), encoding="utf-8")
    ui = uistate.UiState(path, {})
    assert ui.service(SERVICE)["open_tabs"] == [SID_A, "pty:12", SID_B]


def test_a_block_with_no_list_reads_empty(tmp_path):
    path = tmp_path / "ui-state.json"
    path.write_text(json.dumps({"services": {SERVICE: {"open_tabs": "nope"}}}), encoding="utf-8")
    assert uistate.UiState(path, {}).service(SERVICE)["open_tabs"] == []


def test_the_list_is_bounded():
    entries = [f"pty:{n}" for n in range(1, uistate.OPEN_TABS_MAX + 50)]
    assert len(uistate.clean_open_tabs(entries)) == uistate.OPEN_TABS_MAX


def test_a_pty_entry_names_its_pty():
    assert uistate.open_tab_pty("pty:42") == 42
    assert uistate.open_tab_pty(SID_A) is None
    assert uistate.open_tab_pty("pty:") is None


def test_an_unchanged_list_is_not_rewritten(app_state):
    state = app_state.AppState()
    state.set_open_tabs([SID_A])
    path = app_state._ui_state_file()
    before = path.stat().st_mtime_ns
    path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")  # a known mtime
    stamp = path.stat().st_mtime_ns
    state.set_open_tabs([SID_A])
    assert path.stat().st_mtime_ns == stamp
    assert stamp >= before


def test_the_mirror_reads_and_writes_this_devices_block(app_state, tmp_path):
    from collins.remotestate import RemoteState

    class _Link:
        def on(self, *_args):
            pass

    ui_path = tmp_path / "client-ui.json"
    ui_path.write_text(json.dumps({"services": {SERVICE: {"open_tabs": [SID_A, "pty:3"]}}}),
                       encoding="utf-8")
    ui = uistate.UiState(ui_path, app_state.device_defaults())
    state = RemoteState(_Link(), ui=ui)
    # No service named yet (the snapshot names it): nothing to read or write.
    assert state.get_open_tabs() == []
    state.set_open_tabs([SID_B])
    assert json.loads(ui_path.read_text(encoding="utf-8"))["services"][SERVICE]["open_tabs"] == [
        SID_A, "pty:3"
    ]
    state.service_id = SERVICE
    assert state.get_open_tabs() == [SID_A, "pty:3"]
    state.set_open_tabs([SID_B])
    saved = json.loads(ui_path.read_text(encoding="utf-8"))
    assert saved["services"][SERVICE]["open_tabs"] == [SID_B]


def test_a_pty_entry_outside_the_protocols_range_never_reaches_an_attach():
    huge = "pty:" + "9" * 100
    assert uistate.open_tab_pty(huge) is None
    assert uistate.open_tab_pty("pty:4294967296") is None  # 2**32
    assert uistate.open_tab_pty("pty:4294967295") == 2**32 - 1
    assert uistate.open_tab_pty("pty:\u0661") is None  # a non-ASCII digit
    assert uistate.clean_open_tabs([huge, "pty:4294967296", "pty:3"]) == ["pty:3"]


# -- expanded_groups: the sidebar's fold state, this device's (PR-3.3, D36) --


def test_expanded_groups_are_cleaned_on_the_way_in():
    dirty = ["proj:a", "proj:a", "", 7, "ctl\x01", "x" * 513, "fav:", None]
    assert uistate.clean_expanded_groups(dirty) == ["fav:", "proj:a"]
    assert uistate.clean_expanded_groups("nope") == []
    many = [f"proj:{i}" for i in range(uistate.EXPANDED_GROUPS_MAX + 10)]
    assert len(uistate.clean_expanded_groups(many)) == uistate.EXPANDED_GROUPS_MAX


def test_a_block_holds_expanded_groups_only_once_it_was_seeded_or_written(tmp_path):
    path = tmp_path / "ui-state.json"
    path.write_text(json.dumps({"services": {
        SERVICE: {"expanded_groups": ["proj:b", "proj:a"]},
        OTHER: {"expanded_groups": "nope"},
    }}), encoding="utf-8")
    ui = uistate.UiState(path, {})
    assert ui.service(SERVICE)["expanded_groups"] == ["proj:a", "proj:b"]
    # "Never chosen" is the key's absence, not an empty list.
    assert "expanded_groups" not in ui.service(OTHER)
    assert "expanded_groups" not in ui.service("c" * 32)


def test_expanded_groups_are_this_devices_not_the_services(app_state):
    state = app_state.AppState()
    state.set_group_expanded("proj:alpha", True)
    ui = json.loads(app_state._ui_state_file().read_text(encoding="utf-8"))
    assert ui["services"][state.service_id]["expanded_groups"] == ["proj:alpha"]
    # The service's file keeps the value it had: it is no longer written.
    assert state.expanded_groups == set()


def test_the_services_value_is_read_once(app_state):
    state = app_state.AppState()
    state.expanded_groups = {"proj:old", "fav:"}
    assert state.is_group_expanded("proj:old")  # never chosen here: the service's value stands in
    assert state.seed_expanded_groups() is True
    assert state.seed_expanded_groups() is False
    state.expanded_groups = {"proj:changed-on-the-service"}  # never read again
    assert state.is_group_expanded("fav:")
    assert not state.is_group_expanded("proj:changed-on-the-service")
    state.set_group_expanded("fav:", False)
    assert not state.is_group_expanded("fav:")
    assert state.is_group_expanded("proj:old")


def test_a_first_write_seeds_from_the_services_value(app_state):
    state = app_state.AppState()
    state.expanded_groups = {"proj:old"}
    state.set_group_expanded("proj:new", True)
    block = state.ui.service(state.service_id)
    assert block["expanded_groups"] == ["proj:new", "proj:old"]


def test_expanded_groups_are_kept_per_service(app_state):
    state = app_state.AppState()
    state.set_group_expanded("proj:alpha", True)
    first = state.service_id
    state.service_id = OTHER
    assert not state.is_group_expanded("proj:alpha")
    state.set_group_expanded("proj:beta", True)
    state.service_id = first
    assert state.is_group_expanded("proj:alpha") and not state.is_group_expanded("proj:beta")


def test_the_mirror_seeds_from_the_snapshot_once_the_service_is_named(app_state, tmp_path):
    from collins.remotestate import RemoteState

    class _Link:
        def __init__(self):
            self.handlers = {}
            self.sent = []

        def on(self, name, fn):
            self.handlers[name] = fn

        def send(self, *args, **kwargs):
            self.sent.append(args)

    link = _Link()
    ui_path = tmp_path / "client-ui.json"
    ui = uistate.UiState(ui_path, app_state.device_defaults())
    state = RemoteState(link, ui=ui)
    event = link.handlers["state.set"]
    # The old value first, the id after: the seed waits for both.
    event({"key": "expanded_groups", "value": ["proj:a"]})
    assert not ui.has_service(SERVICE)
    event({"key": "service_id", "value": SERVICE})
    saved = json.loads(ui_path.read_text(encoding="utf-8"))
    assert saved["services"][SERVICE]["expanded_groups"] == ["proj:a"]
    assert state.is_group_expanded("proj:a")
    # What the service says afterwards is not read again.
    event({"key": "expanded_groups", "value": ["proj:z"]})
    assert state.is_group_expanded("proj:a") and not state.is_group_expanded("proj:z")
    # A write is this device's: nothing goes to the service.
    state.set_group_expanded("proj:b", True)
    assert link.sent == []
    saved = json.loads(ui_path.read_text(encoding="utf-8"))
    assert saved["services"][SERVICE]["expanded_groups"] == ["proj:a", "proj:b"]


def test_the_service_refuses_a_write_of_the_old_key():
    from collins.state import SHARED_KEYS

    assert SHARED_KEYS["expanded_groups"].writable is False


# -- a durable write --------------------------------------------------------------------


def _watched(monkeypatch):
    """What a write asks of the disk, in order: each sync by what its
    descriptor is, and the rename."""
    steps = []
    sync, replace = os.fsync, Path.replace

    def fsync(fd):
        steps.append("sync directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "sync file")
        return sync(fd)

    def renamed(self, target):
        steps.append("rename")
        return replace(self, target)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(Path, "replace", renamed)
    return steps


def test_a_durable_write_is_synced_before_the_rename_and_its_directory_after(tmp_path, monkeypatch):
    steps = _watched(monkeypatch)
    path = tmp_path / "new" / "state.json"
    uistate.write_json_atomic(path, {"a": 1}, durable=True)
    assert steps == ["sync file", "rename", "sync directory"]
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1}
    steps.clear()
    uistate.write_json_atomic(path, {"a": 2})
    assert steps == ["rename"]


def test_what_is_synced_is_the_whole_text(tmp_path, monkeypatch):
    """A sync of a buffer Python still holds would keep an empty file."""
    seen = []
    monkeypatch.setattr(os, "fsync", lambda fd: seen.append(os.fstat(fd).st_size))
    path = tmp_path / "state.json"
    uistate.write_json_atomic(path, {"a": "x" * 50}, durable=True)
    assert seen[0] == path.stat().st_size


def test_a_directory_that_cannot_be_synced_costs_nothing_but_a_line(tmp_path, monkeypatch, caplog):
    sync = os.fsync

    def fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("not here")
        return sync(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    path = tmp_path / "state.json"
    uistate.write_json_atomic(path, {"a": 1}, durable=True)
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1}
    assert "could not be synced" in caplog.text
