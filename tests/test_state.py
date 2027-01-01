# Modified from the original agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
# fork. Last modified: 2026-12-29. Full change history: git log for this file.

import json
import os
import time

import pytest

from collins.claudemodels import NO_MODEL
from collins.state import (
    clamp_window_size,
    editor_pops_out,
    merge_project_order,
    move_in_order,
    panel_size_key,
)


def _ui_block(app_state, state):
    """This device's per-service block as it is on disk: where the panel
    layouts and editor states live since the state split."""
    data = json.loads(app_state._ui_state_file().read_text(encoding="utf-8"))
    return data["services"][state.service_id]


def _write_ui_block(app_state, state, block):
    path = app_state._ui_state_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["services"][state.service_id] = block
    path.write_text(json.dumps(data), encoding="utf-8")


def test_roundtrip(app_state):
    state = app_state.AppState()
    state.set_name("sid-1", "My session")
    state.toggle_favorite("sid-1")
    state.set_archived("sid-2", True)
    state.set_setting("scrollback", 5000)

    fresh = app_state.AppState()
    assert fresh.get_name("sid-1") == "My session"
    assert fresh.is_favorite("sid-1")
    assert fresh.is_archived("sid-2")
    assert fresh.get_setting("scrollback") == 5000


def test_archived_carries_over_from_pre_rename_hidden_keys(app_state):
    # A state.json written before the archive rename used the "hidden"
    # spellings: they load into the archived sets, and the next save rewrites
    # them under the new keys.
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps({"hidden": ["sid-1"], "hidden_projects": ["alpha"]}),
        encoding="utf-8",
    )

    state = app_state.AppState()
    assert state.is_archived("sid-1")
    assert state.is_project_archived("alpha")

    state.save()
    data = json.loads(app_state._STATE_FILE.read_text(encoding="utf-8"))
    assert data["archived"] == ["sid-1"]
    assert data["archived_projects"] == ["alpha"]
    assert "hidden" not in data
    assert "hidden_projects" not in data


def test_virtual_projects_roundtrip(app_state):
    state = app_state.AppState()
    state.keep_virtual_projects({"alpha": "/home/user/alpha", "beta": ""})
    fresh = app_state.AppState()
    assert fresh.get_virtual_projects() == {"alpha": "/home/user/alpha", "beta": ""}
    assert fresh.is_virtual_project("beta")

    fresh.forget_virtual_project("beta")
    assert app_state.AppState().get_virtual_projects() == {"alpha": "/home/user/alpha"}


def test_generated_names_roundtrip(app_state):
    state = app_state.AppState()
    state.set_generated_name("sid", "Fix login bug")
    assert app_state.AppState().get_generated_name("sid") == "Fix login bug"
    state.set_generated_name("sid", "  ")
    assert app_state.AppState().get_generated_name("sid") is None


def test_set_generated_names_bulk(app_state):
    state = app_state.AppState()
    state.set_generated_names({"sid-1": "One", "sid-2": "Two", "sid-3": "  "})
    fresh = app_state.AppState()
    assert fresh.get_generated_name("sid-1") == "One"
    assert fresh.get_generated_name("sid-2") == "Two"
    assert fresh.get_generated_name("sid-3") is None


def test_set_cli_titles_roundtrip(app_state):
    state = app_state.AppState()
    state.set_cli_titles({"sid-1": "composer entry", "sid-2": "  ", "sid-3": "fix login"})
    fresh = app_state.AppState()
    assert fresh.get_cli_title("sid-1") == "composer entry"
    assert fresh.get_cli_title("sid-2") is None
    assert fresh.get_cli_title("sid-3") == "fix login"


def test_clearing_name_removes_entry(app_state):
    state = app_state.AppState()
    state.set_name("sid-1", "Name")
    state.set_name("sid-1", "   ")
    assert app_state.AppState().get_name("sid-1") is None


def test_toggle_favorite_returns_new_state(app_state):
    state = app_state.AppState()
    assert state.toggle_favorite("sid") is True
    assert state.toggle_favorite("sid") is False


def test_defaults_for_unknown_settings(app_state):
    state = app_state.AppState()
    assert state.get_setting("color_scheme") == "system"
    assert state.get_setting("font") == ""


def test_pr_title_sessions_setting(app_state):
    state = app_state.AppState()
    assert state.get_setting("pr_title_sessions") is False  # opt-in only
    state.set_setting("pr_title_sessions", True)
    assert app_state.AppState().get_setting("pr_title_sessions") is True


def test_caffeine_keep_screen_on_setting(app_state):
    state = app_state.AppState()
    # Off by default: an unattended agent needs the computer awake, not the
    # screen lit.
    assert state.get_setting("caffeine_keep_screen_on") is False
    state.set_setting("caffeine_keep_screen_on", True)
    assert app_state.AppState().get_setting("caffeine_keep_screen_on") is True


def test_caffeine_on_launch_setting(app_state):
    state = app_state.AppState()
    # On by default, paired with the Until-idle timer below: a launch holds
    # the machine only while a session works.
    assert state.get_setting("caffeine_on_launch") is True
    state.set_setting("caffeine_on_launch", False)
    assert app_state.AppState().get_setting("caffeine_on_launch") is False


def test_composer_new_sessions_setting_is_dropped_on_load(app_state):
    # The auto-open-composer setting went with the new-chat screen; a saved
    # copy is discarded on read rather than carried along forever.
    state = app_state.AppState()
    state.settings["composer_new_sessions"] = "dock"
    state.save()
    assert "composer_new_sessions" not in app_state.AppState().settings


def test_terminal_diff_viewer_settings_are_dropped_on_load(app_state):
    # git_theme and git_viewer went with the terminal diff viewer; a saved
    # copy is discarded on read (AppState round-trips unknown keys
    # otherwise, and every save would write them back).
    state = app_state.AppState()
    state.settings["git_theme"] = "nord"
    state.settings["git_viewer"] = "native"
    state.save()
    reloaded = app_state.AppState()
    assert "git_theme" not in reloaded.settings
    assert "git_viewer" not in reloaded.settings
    reloaded.save()
    assert "git_theme" not in app_state.AppState().settings


def test_caffeine_launch_timer_setting(app_state):
    from collins.caffeine import DURATION_KEYS, duration_seconds, follows_activity

    state = app_state.AppState()
    # Default follows the sessions ("Until idle"): on at launch means on while
    # there's work, not on until told otherwise.
    assert follows_activity(state.get_setting("caffeine_launch_timer"))
    assert duration_seconds(state.get_setting("caffeine_launch_timer")) is None
    state.set_setting("caffeine_launch_timer", "3h")
    saved = app_state.AppState().get_setting("caffeine_launch_timer")
    assert saved in DURATION_KEYS
    assert duration_seconds(saved) == 10800


def test_caffeine_launch_timer_can_follow_the_sessions(app_state):
    from collins.caffeine import WHILE_ACTIVE, follows_activity

    state = app_state.AppState()
    state.set_setting("caffeine_launch_timer", WHILE_ACTIVE)
    # It has to survive the round trip as the key itself: the app reads the
    # saved string back to decide between a clock and the sessions.
    assert follows_activity(app_state.AppState().get_setting("caffeine_launch_timer"))


def test_caffeine_idle_grace_setting(app_state):
    from collins.caffeine import ACTIVE_GRACE_S, grace_seconds

    state = app_state.AppState()
    # The default reproduces the grace as it was before it became a setting.
    assert grace_seconds(state.get_setting("caffeine_idle_grace_minutes")) == ACTIVE_GRACE_S
    state.set_setting("caffeine_idle_grace_minutes", 15)
    # The app reads the saved minutes back through the same sanitizer.
    assert grace_seconds(app_state.AppState().get_setting("caffeine_idle_grace_minutes")) == 900


def test_running_session_behavior_settings(app_state):
    state = app_state.AppState()
    # Archiving asks before it stops a working session; quitting leaves the
    # sessions running in the service (detach, D30: the default since PR-1.12c).
    assert state.get_setting("archive_running_session") == "ask"
    assert state.get_setting("quit_with_running_sessions") == "detach"
    state.set_setting("archive_running_session", "exit")
    state.set_setting("quit_with_running_sessions", "exit")
    fresh = app_state.AppState()
    assert fresh.get_setting("archive_running_session") == "exit"
    assert fresh.get_setting("quit_with_running_sessions") == "exit"


def test_interrupted_sessions_are_reopened_unless_told_otherwise(app_state):
    """A word that is none of the three, from a file somebody edited or a build
    that had others, is the default and never `continue`."""
    key = "resume_interrupted_sessions"
    service = app_state.AppState(migrate=True, device=False)
    assert service.get_setting(key) == "reopen"
    for word in ("off", "continue", "reopen"):
        service.set_setting(key, word)
        assert app_state.AppState().get_setting(key) == word
    path = app_state._STATE_FILE
    for stored in ("on", "", None, True):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["settings"][key] = stored
        path.write_text(json.dumps(data), encoding="utf-8")
        assert app_state.AppState(migrate=True, device=False).get_setting(key) == "reopen"


@pytest.mark.parametrize("stored", ["detach", "background", "", "never"])
def test_an_archive_answer_that_is_gone_reads_as_ask_and_is_written_so(app_state, stored):
    """Leaving the session running (`detach`), or handing it to the CLI
    (`background`), never agreed to a stop with no question."""
    app_state.AppState(migrate=True).save()
    path = app_state._STATE_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    data["settings"]["archive_running_session"] = stored
    path.write_text(json.dumps(data), encoding="utf-8")
    # Any reader sees `ask`; the service's own instance writes it back.
    assert app_state.AppState().get_setting("archive_running_session") == "ask"
    on_disk = json.loads(path.read_text(encoding="utf-8"))["settings"]["archive_running_session"]
    assert on_disk == stored
    service = app_state.AppState(migrate=True, device=False)
    assert service.get_setting("archive_running_session") == "ask"
    assert json.loads(path.read_text(encoding="utf-8"))["settings"]["archive_running_session"] == "ask"


def test_a_stored_never_ask_stays(app_state):
    app_state.AppState(migrate=True).set_setting("archive_running_session", "exit")
    service = app_state.AppState(migrate=True, device=False)
    assert service.get_setting("archive_running_session") == "exit"
    assert app_state.setting_allowed("archive_running_session", "exit")
    assert not app_state.setting_allowed("archive_running_session", "detach")
    assert app_state.setting_allowed("quit_with_running_sessions", "anything")


def test_the_look_for_archived_sessions_that_run_is_remembered(app_state):
    state = app_state.AppState(migrate=True, device=False)
    assert state.archived_running_notified == {"ptys": False, "agents": False}
    state.set_archived_running_notified("ptys")
    fresh = app_state.AppState(migrate=True, device=False)
    assert fresh.archived_running_notified == {"ptys": True, "agents": False}
    fresh.set_archived_running_notified("agents")
    fresh = app_state.AppState(migrate=True, device=False)
    assert fresh.archived_running_notified == {"ptys": True, "agents": True}
    assert "archived_running_notified" not in app_state.SHARED_KEYS


@pytest.mark.parametrize(
    ("stored", "read"),
    [
        (True, (True, True)),
        (False, (False, False)),
        (None, (False, False)),
        ({"ptys": True}, (True, False)),
        ({"ptys": 1, "agents": "yes", "more": True}, (False, False)),
    ],
)
def test_the_looks_are_read_whatever_was_stored(app_state, stored, read):
    assert app_state._clean_looks(stored) == dict(zip(("ptys", "agents"), read, strict=True))


def test_a_rows_own_chain_stops_at_the_first_id_with_a_row(app_state):
    state = app_state.AppState()
    state.forward_session("a", "b")
    state.forward_session("b", "c")
    state.forward_session("c", "d")
    assert state.own_chain("a", lambda _sid: False) == ["a", "b", "c", "d"]
    assert state.own_chain("a", {"a", "b"}.__contains__) == ["a"]
    assert state.own_chain("a", {"a", "c"}.__contains__) == ["a", "b"]
    assert state.own_chain("b", {"a", "b"}.__contains__) == ["b", "c", "d"]
    assert state.own_chain("x", lambda _sid: True) == ["x"]


def test_archive_worktree_setting(app_state):
    state = app_state.AppState()
    assert state.get_setting("archive_worktree") == "ask"
    state.set_setting("archive_worktree", "always")
    assert app_state.AppState().get_setting("archive_worktree") == "always"


def test_footer_apps_setting_roundtrip(app_state):
    state = app_state.AppState()
    assert state.get_setting("footer_apps") == []  # default: no extra buttons
    state.set_setting("footer_apps", ["org.gnome.Nautilus.desktop", "code.desktop"])
    fresh = app_state.AppState()
    assert fresh.get_setting("footer_apps") == ["org.gnome.Nautilus.desktop", "code.desktop"]
    # The default list object must not have been mutated by the roundtrip.
    assert app_state.DEFAULT_SETTINGS["footer_apps"] == []


def test_corrupt_state_file_recovers(app_state):
    state = app_state.AppState()
    state.set_name("sid", "x")  # creates the file
    app_state._STATE_FILE.write_text("{corrupt", encoding="utf-8")
    fresh = app_state.AppState()  # must not raise
    assert fresh.get_name("sid") is None


def test_migrates_old_config_dir(app_state):
    # state.json in the pre-rebrand dir is carried over to the new dir.
    old_dir = app_state._OLD_CONFIG_DIRS[0]
    old_dir.mkdir(parents=True, exist_ok=True)
    (old_dir / "state.json").write_text(
        json.dumps({"names": {"sid": "Carried over"}, "favorites": ["sid"]}),
        encoding="utf-8",
    )
    state = app_state.AppState()
    assert state.get_name("sid") == "Carried over"
    assert state.is_favorite("sid")
    assert app_state._STATE_FILE.exists()  # copied into the new location


def test_migration_leaves_old_config_untouched(app_state):
    # Copy-only migration: the old app must keep its state so both apps can
    # run side by side.
    old_dir = app_state._OLD_CONFIG_DIRS[0]
    old_dir.mkdir(parents=True, exist_ok=True)
    old_file = old_dir / "state.json"
    original = json.dumps({"names": {"sid": "Carried over"}})
    old_file.write_text(original, encoding="utf-8")
    state = app_state.AppState()
    state.set_name("sid", "Renamed in Collins")  # persists via save()
    assert old_file.read_text(encoding="utf-8") == original  # never modified
    assert app_state.AppState().get_name("sid") == "Renamed in Collins"


def test_migrates_oldest_config_dir(app_state):
    # A state.json two renames back still migrates, and the newer dir wins.
    oldest_dir = app_state._OLD_CONFIG_DIRS[1]
    oldest_dir.mkdir(parents=True, exist_ok=True)
    (oldest_dir / "state.json").write_text(
        json.dumps({"names": {"sid": "From oldest"}}), encoding="utf-8"
    )
    state = app_state.AppState()
    assert state.get_name("sid") == "From oldest"


def test_panel_size_settings_roundtrip(app_state):
    state = app_state.AppState()
    assert state.get_setting("panel_size_bottom") == 0  # unset → fraction default
    assert state.get_setting("panel_size_right") == 0
    state.set_setting("panel_size_bottom", 420)
    state.set_setting("panel_size_right", 512)
    fresh = app_state.AppState()
    assert fresh.get_setting("panel_size_bottom") == 420
    assert fresh.get_setting("panel_size_right") == 512


def test_page_panel_size_settings_roundtrip(app_state):
    state = app_state.AppState()
    assert state.get_setting("page_panel_size_bottom") == 0
    assert state.get_setting("page_panel_size_right") == 0
    state.set_setting("page_panel_size_right", 640)
    fresh = app_state.AppState()
    assert fresh.get_setting("page_panel_size_right") == 640
    # Sizing the docked-page strip leaves the shells' panel alone.
    assert fresh.get_setting("panel_size_right") == 0


def test_panel_size_key_scopes(app_state):
    # The shells' panel keeps the original key names, so a size saved
    # before docked pages had their own still lands.
    assert panel_size_key("home", "bottom") == "panel_size_bottom"
    assert panel_size_key("home", "right") == "panel_size_right"
    assert panel_size_key("page", "bottom") == "page_panel_size_bottom"
    assert panel_size_key("page", "right") == "page_panel_size_right"
    # Every key it can name has a default, so an unset one reads as 0.
    for scope in ("home", "page"):
        for mode in ("bottom", "right"):
            assert panel_size_key(scope, mode) in app_state.DEFAULT_SETTINGS


_LAYOUT = {
    "mode": "right",
    "sizes": {"right": 300, "bottom": 240},
    "tree": {
        "split": "h",
        "size": 300,
        "managed": "b",
        "a": {"terminal": True},
        "b": {
            "strip": {
                "open": True,
                "home": True,
                "selected": 0,
                "pages": [{"kind": "shell", "hist": 0}],
            }
        },
    },
}


def test_panel_layout_roundtrip(app_state):
    state = app_state.AppState()
    state.set_panel_layout("sid", _LAYOUT)
    fresh = app_state.AppState()
    assert fresh.get_panel_layout("sid") == _LAYOUT
    assert fresh.get_panel_layout("other") is None


def test_panel_layout_none_removes_entry(app_state):
    state = app_state.AppState()
    state.set_panel_layout("sid", {"mode": "bottom"})
    state.set_panel_layout("sid", None)
    assert app_state.AppState().get_panel_layout("sid") is None


def test_panel_layout_unchanged_is_not_rewritten(app_state):
    state = app_state.AppState()
    state.set_panel_layout("sid", _LAYOUT)
    app_state._ui_state_file().unlink()  # a redundant save would recreate the file
    state.set_panel_layout("sid", json.loads(json.dumps(_LAYOUT)))  # identical layout
    state.set_panel_layout("absent", None)  # removing a missing entry
    assert not app_state._ui_state_file().exists()


def test_panel_layout_ignores_corrupt_entries(app_state):
    state = app_state.AppState()
    state.set_panel_layout("good", {"mode": "bottom"})
    block = _ui_block(app_state, state)
    block["panel_layout"]["bad"] = "not-a-dict"
    _write_ui_block(app_state, state, block)
    fresh = app_state.AppState()
    assert fresh.get_panel_layout("good") == {"mode": "bottom"}
    assert fresh.get_panel_layout("bad") is None


def test_panel_states_migrate_to_layouts(app_state):
    # A pre-tree state.json: the open panel becomes the two-node tree for
    # its mode with one shell page per history file on disk, and the old
    # key is dropped on the next save.
    import collins.panelhistory as panelhistory

    panelhistory.save_all("open-sid", {0: "one", 2: "three"})
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps(
            {
                "panel_states": {
                    "open-sid": {"open": True, "mode": "bottom", "sizes": {"bottom": 300}},
                    "closed-sid": {"open": False, "mode": "right", "sizes": {"right": 512}},
                    "bad-sid": "not-a-dict",
                }
            }
        ),
        encoding="utf-8",
    )
    state = app_state.AppState()
    migrated = state.get_panel_layout("open-sid")
    assert migrated["mode"] == "bottom"
    assert migrated["tree"]["split"] == "v"
    assert migrated["tree"]["b"]["strip"]["pages"] == [
        {"kind": "shell", "hist": 0},
        {"kind": "shell", "hist": 2},
    ]
    # A closed panel keeps only its mode/size memory: nothing spawns until
    # Ctrl+J, exactly the old behavior.
    assert state.get_panel_layout("closed-sid") == {"mode": "right", "sizes": {"right": 512}}
    assert state.get_panel_layout("bad-sid") is None
    state.save()
    data = json.loads(app_state._STATE_FILE.read_text(encoding="utf-8"))
    assert "panel_states" not in data
    assert "panel_layout" not in data  # the device's, since the split
    assert set(_ui_block(app_state, state)["panel_layout"]) == {"open-sid", "closed-sid"}


def test_panel_layout_wins_over_stale_panel_states(app_state):
    # Both keys present (a downgrade wrote the old shape after an upgrade
    # wrote the new): the tree entry is the newer record and keeps ruling.
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps(
            {
                "panel_layout": {"sid": {"mode": "right"}},
                "panel_states": {"sid": {"open": True, "mode": "bottom"}},
            }
        ),
        encoding="utf-8",
    )
    assert app_state.AppState().get_panel_layout("sid") == {"mode": "right"}


def test_editor_state_roundtrip(app_state):
    state = app_state.AppState()
    snap = {
        "open": True,
        "width": 320,
        "files": ["/proj/a.py", "/proj/b.py"],
        "active": "/proj/b.py",
        "cursors": {"/proj/a.py": [4, 2]},
    }
    state.set_editor_state("sid", snap)
    fresh = app_state.AppState()
    assert fresh.get_editor_state("sid") == snap
    assert fresh.get_editor_state("other") is None


def test_editor_state_none_removes_entry(app_state):
    state = app_state.AppState()
    state.set_editor_state("sid", {"open": False, "files": []})
    state.set_editor_state("sid", None)
    assert app_state.AppState().get_editor_state("sid") is None


def test_editor_state_unchanged_is_not_rewritten(app_state):
    state = app_state.AppState()
    snap = {"open": True, "files": ["/proj/a.py"]}
    state.set_editor_state("sid", snap)
    app_state._ui_state_file().unlink()  # a redundant save would recreate the file
    state.set_editor_state("sid", dict(snap))  # identical snapshot
    state.set_editor_state("absent", None)  # removing a missing entry
    assert not app_state._ui_state_file().exists()


def test_editor_state_ignores_corrupt_entries(app_state):
    state = app_state.AppState()
    state.set_editor_state("good", {"open": True, "files": []})
    block = _ui_block(app_state, state)
    block["editor_states"]["bad"] = "not-a-dict"
    _write_ui_block(app_state, state, block)
    fresh = app_state.AppState()
    assert fresh.get_editor_state("good") == {"open": True, "files": []}
    assert fresh.get_editor_state("bad") is None


def _pr(number):
    return {"number": number, "url": f"https://github.com/episode6/collins/pull/{number}"}


def test_session_prs_roundtrip(app_state):
    state = app_state.AppState()
    state.set_session_prs("sid", [_pr(40), _pr(55)])
    fresh = app_state.AppState()
    assert fresh.get_session_prs("sid") == [_pr(40), _pr(55)]  # oldest first, never sorted
    assert fresh.get_session_prs("other") == []


def test_session_prs_empty_removes_entry(app_state):
    state = app_state.AppState()
    state.set_session_prs("sid", [_pr(55)])
    state.set_session_prs("sid", [])
    assert app_state.AppState().get_session_prs("sid") == []


def test_session_prs_unchanged_are_not_rewritten(app_state):
    """Every tab re-derives its list on each transcript poll; a redundant write
    per poll would be a state.json rewrite per second, per tab."""
    state = app_state.AppState()
    prs = [_pr(55)]
    state.set_session_prs("sid", prs)
    app_state._STATE_FILE.unlink()  # a redundant save would recreate the file
    state.set_session_prs("sid", [dict(_pr(55))])  # identical list
    state.set_session_prs("absent", [])  # clearing a session that has none
    state.set_session_prs("", [_pr(61)])  # a tab whose session isn't resolved yet
    assert not app_state._STATE_FILE.exists()


def test_session_prs_ignore_corrupt_entries(app_state):
    state = app_state.AppState()
    state.set_session_prs("good", [_pr(55)])
    data = json.loads(app_state._STATE_FILE.read_text(encoding="utf-8"))
    data["session_prs"]["bad"] = "not-a-list"
    app_state._STATE_FILE.write_text(json.dumps(data), encoding="utf-8")
    fresh = app_state.AppState()
    assert fresh.get_session_prs("good") == [_pr(55)]
    assert fresh.get_session_prs("bad") == []


def _shot(name, last=1.0):
    return {"key": f"/tmp/{name}.png", "kind": "image", "source": "lightbox",
            "at": last, "last": last}


def test_session_attachments_roundtrip(app_state):
    state = app_state.AppState()
    state.set_session_attachments("sid", [_shot("b", 9), _shot("a", 1)])
    fresh = app_state.AppState()
    assert fresh.get_session_attachments("sid") == [_shot("b", 9), _shot("a", 1)]
    assert fresh.get_session_attachments("other") == []


def test_session_attachments_empty_removes_entry(app_state):
    state = app_state.AppState()
    state.set_session_attachments("sid", [_shot("a")])
    state.set_session_attachments("sid", [])
    assert app_state.AppState().get_session_attachments("sid") == []


def test_session_attachments_unchanged_are_not_rewritten(app_state):
    """A tab hands its whole list back on every sighting; only what reads
    differently is worth a write."""
    state = app_state.AppState()
    state.set_session_attachments("sid", [_shot("a")])
    app_state._STATE_FILE.unlink()  # a redundant save would recreate the file
    state.set_session_attachments("sid", [_shot("a")])  # identical list
    state.set_session_attachments("absent", [])  # clearing a session that has none
    state.set_session_attachments("", [_shot("b")])  # a tab with no session id yet
    assert not app_state._STATE_FILE.exists()


def test_session_attachments_ignore_corrupt_entries(app_state):
    state = app_state.AppState()
    state.set_session_attachments("good", [_shot("a")])
    data = json.loads(app_state._STATE_FILE.read_text(encoding="utf-8"))
    data["session_attachments"]["bad"] = "not-a-list"
    app_state._STATE_FILE.write_text(json.dumps(data), encoding="utf-8")
    fresh = app_state.AppState()
    assert fresh.get_session_attachments("good") == [_shot("a")]
    assert fresh.get_session_attachments("bad") == []


def test_forwarding_a_session_carries_its_attachments(app_state):
    """A fork is the same conversation: the images it was already shown are
    its own, and its transcript starts after them."""
    state = app_state.AppState()
    state.set_session_attachments("old", [_shot("a")])
    state.forward_session("old", "new")
    assert app_state.AppState().get_session_attachments("new") == [_shot("a")]


def test_forwarding_does_not_clobber_the_forks_own_attachments(app_state):
    state = app_state.AppState()
    state.set_session_attachments("old", [_shot("a")])
    state.set_session_attachments("new", [_shot("b")])
    state.forward_session("old", "new")
    assert app_state.AppState().get_session_attachments("new") == [_shot("b")]


def test_session_draft_roundtrip(app_state):
    state = app_state.AppState()
    state.set_session_draft("sid", "half a prompt\nand a second line")
    fresh = app_state.AppState()
    assert fresh.get_session_draft("sid") == "half a prompt\nand a second line"
    assert fresh.get_session_draft("other") == ""


def test_session_draft_empty_removes_entry(app_state):
    """A draft that went back into a composer, or was sent, must not wait
    on disk for the next launch."""
    state = app_state.AppState()
    state.set_session_draft("sid", "a draft")
    state.set_session_draft("sid", "")
    assert app_state.AppState().get_session_draft("sid") == ""
    data = json.loads(app_state._STATE_FILE.read_text(encoding="utf-8"))
    assert data["session_drafts"] == {}


def test_session_draft_unchanged_is_not_rewritten(app_state):
    state = app_state.AppState()
    state.set_session_draft("sid", "a draft")
    app_state._STATE_FILE.unlink()  # a redundant save would recreate the file
    state.set_session_draft("sid", "a draft")  # the same draft again
    state.set_session_draft("absent", "")  # clearing a session that has none
    state.set_session_draft("", "orphan")  # a tab with no session id yet
    assert not app_state._STATE_FILE.exists()


def test_session_draft_ignores_corrupt_entries(app_state):
    state = app_state.AppState()
    state.set_session_draft("good", "a draft")
    data = json.loads(app_state._STATE_FILE.read_text(encoding="utf-8"))
    data["session_drafts"]["bad"] = ["not", "a", "string"]
    data["session_drafts"]["blank"] = ""
    app_state._STATE_FILE.write_text(json.dumps(data), encoding="utf-8")
    fresh = app_state.AppState()
    assert fresh.get_session_draft("good") == "a draft"
    assert fresh.get_session_draft("bad") == ""
    assert "blank" not in fresh.session_drafts


def test_forwarding_a_session_carries_its_draft(app_state):
    """The draft was written to the conversation, not to the id: a fork
    reaches the same one."""
    state = app_state.AppState()
    state.set_session_draft("old", "a draft")
    state.forward_session("old", "new")
    assert app_state.AppState().get_session_draft("new") == "a draft"


def test_forwarding_does_not_clobber_the_forks_own_draft(app_state):
    state = app_state.AppState()
    state.set_session_draft("old", "a draft")
    state.set_session_draft("new", "the fork's own")
    state.forward_session("old", "new")
    assert app_state.AppState().get_session_draft("new") == "the fork's own"


def test_forwarding_a_session_carries_its_prs(app_state):
    """A /bg fork continues the same conversation: the PRs it opened are its
    own, and the fork's transcript never repeats their pr-links."""
    state = app_state.AppState()
    state.set_session_prs("old", [_pr(55)])
    state.forward_session("old", "new")
    assert app_state.AppState().get_session_prs("new") == [_pr(55)]


def test_forwarding_does_not_clobber_the_forks_own_prs(app_state):
    state = app_state.AppState()
    state.set_session_prs("old", [_pr(55)])
    state.set_session_prs("new", [_pr(61)])
    state.forward_session("old", "new")
    assert app_state.AppState().get_session_prs("new") == [_pr(61)]


def test_last_active_session_roundtrip(app_state):
    state = app_state.AppState()
    assert state.get_setting("last_active_session") == ""  # default: nothing to reopen
    state.set_setting("last_active_session", "sid-42")
    assert app_state.AppState().get_setting("last_active_session") == "sid-42"


def test_restore_last_session_defaults_on(app_state):
    state = app_state.AppState()
    assert state.get_setting("restore_last_session") is True
    state.set_setting("restore_last_session", False)
    assert app_state.AppState().get_setting("restore_last_session") is False  # launch opens nothing


def test_archive_on_claude_ai_defaults_on(app_state):
    state = app_state.AppState()
    assert state.get_setting("archive_on_claude_ai") is True  # opt-out, not opt-in
    state.set_setting("archive_on_claude_ai", False)
    assert app_state.AppState().get_setting("archive_on_claude_ai") is False


def test_window_geometry_roundtrip(app_state):
    state = app_state.AppState()
    state.update_settings({"window_width": 1600, "window_height": 900, "window_maximized": True})
    fresh = app_state.AppState()
    assert fresh.get_setting("window_width") == 1600
    assert fresh.get_setting("window_height") == 900
    assert fresh.get_setting("window_maximized") is True


def test_window_geometry_defaults(app_state):
    state = app_state.AppState()
    assert state.get_setting("window_width") == 1280
    assert state.get_setting("window_height") == 800
    assert state.get_setting("window_maximized") is False


def test_editor_window_geometry_roundtrip(app_state):
    state = app_state.AppState()
    state.update_settings(
        {"editor_window_width": 1400, "editor_window_height": 900, "editor_window_maximized": True}
    )
    fresh = app_state.AppState()
    assert fresh.get_setting("editor_window_width") == 1400
    assert fresh.get_setting("editor_window_height") == 900
    assert fresh.get_setting("editor_window_maximized") is True


def test_editor_window_geometry_defaults(app_state):
    state = app_state.AppState()
    assert state.get_setting("editor_window_width") == 1000
    assert state.get_setting("editor_window_height") == 700
    assert state.get_setting("editor_window_maximized") is False


def test_editor_pop_out_threshold_default(app_state):
    state = app_state.AppState()
    assert state.get_setting("editor_pop_out_screen_width") == 1600


def test_editor_narrow_width_default(app_state):
    state = app_state.AppState()
    assert state.get_setting("editor_narrow_width") == 500


def test_editor_pops_out_at_or_below_threshold():
    assert editor_pops_out(1280, 1536)
    assert editor_pops_out(1536, 1536)


def test_editor_pops_out_not_above_threshold():
    assert not editor_pops_out(1920, 1536)


def test_editor_pops_out_zero_threshold_always_docks():
    assert not editor_pops_out(1280, 0)


def test_editor_pops_out_unknown_monitor_docks():
    assert not editor_pops_out(0, 1536)


def test_clamp_window_size_fits_unchanged():
    assert clamp_window_size(1280, 800, [(1920, 1080)]) == (1280, 800)


def test_clamp_window_size_shrinks_to_largest_monitor():
    assert clamp_window_size(3000, 2000, [(1280, 720), (1920, 1080)]) == (1920, 1080)


def test_clamp_window_size_clamps_each_dimension_independently():
    assert clamp_window_size(2500, 900, [(1920, 1080)]) == (1920, 900)


def test_clamp_window_size_without_monitors_leaves_size_alone():
    assert clamp_window_size(3000, 2000, []) == (3000, 2000)


def test_clamp_window_size_enforces_minimum():
    assert clamp_window_size(10, 10, [(1920, 1080)]) == (640, 480)


def test_project_order_roundtrip(app_state):
    state = app_state.AppState()
    state.set_project_order(["zeta", "alpha", "mid"])
    fresh = app_state.AppState()
    assert fresh.get_project_order() == ["zeta", "alpha", "mid"]  # order preserved, not sorted


def test_expanded_groups_roundtrip(app_state):
    state = app_state.AppState()
    state.set_group_expanded("proj:alpha", True)
    state.set_groups_expanded(["proj:beta", "fav:"], True)
    state.set_group_expanded("proj:alpha", False)
    fresh = app_state.AppState()
    assert not fresh.is_group_expanded("proj:alpha")
    assert fresh.is_group_expanded("proj:beta")
    assert fresh.is_group_expanded("fav:")


def test_merge_project_order_keeps_saved_order_and_prepends_new_alphabetically():
    assert merge_project_order(["zeta", "alpha"], ["alpha", "Beta", "gamma", "zeta"]) == [
        "Beta",
        "gamma",
        "zeta",
        "alpha",
    ]


def test_merge_project_order_drops_stale_names():
    assert merge_project_order(["gone", "kept"], ["kept"]) == ["kept"]


def test_merge_project_order_empty_saved_is_alphabetical():
    assert merge_project_order([], ["b", "A", "c"]) == ["A", "b", "c"]


def test_move_in_order_before_and_to_end():
    assert move_in_order(["a", "b", "c"], "c", "a") == ["c", "a", "b"]
    assert move_in_order(["a", "b", "c"], "a", None) == ["b", "c", "a"]
    assert move_in_order(["a", "b"], "new", "b") == ["a", "new", "b"]
    assert move_in_order(["a", "b"], "a", "gone") == ["b", "a"]  # unknown anchor → end


def test_forward_session_carries_metadata_without_archiving_original(app_state):
    state = app_state.AppState()
    state.set_name("old", "My task")
    state.set_emoji("old", "🚀")
    state.toggle_favorite("old")
    state.set_panel_layout("old", {"mode": "bottom", "sizes": {"bottom": 300}})
    state.set_editor_state("old", {"open": True, "files": ["/proj/a.py"]})
    state.forward_session("old", "new")

    fresh = app_state.AppState()
    assert fresh.resolve_forward("old") == "new"
    assert fresh.get_name("new") == "My task"
    assert fresh.get_emoji("new") == "🚀"
    assert fresh.is_favorite("new")
    assert fresh.get_panel_layout("new") == {"mode": "bottom", "sizes": {"bottom": 300}}
    assert fresh.get_editor_state("new") == {"open": True, "files": ["/proj/a.py"]}
    # The stale original is NOT flagged archived here: the store derives its
    # row's fate from the forward (visible-but-disabled until the fork is
    # discovered, replaced afterwards).
    assert not fresh.is_archived("old")
    assert not fresh.is_archived("new")


def test_process_baseline_roundtrip(app_state):
    state = app_state.AppState()
    state.set_process_baseline("sid", {"python3 -m collins.mcp_shim", "a-server --stdio"})

    fresh = app_state.AppState()
    assert fresh.get_process_baseline("sid") == {"python3 -m collins.mcp_shim", "a-server --stdio"}
    assert fresh.get_process_baseline("unknown") == set()
    assert fresh.get_process_baseline("") == set()


def test_process_baseline_unchanged_set_never_touches_the_disk(app_state, monkeypatch):
    # The setter runs from a 2-second poll; re-recording the same set (in any
    # iteration order) must not rewrite state.json every tick.
    state = app_state.AppState()
    state.set_process_baseline("sid", ["b", "a"])
    saves = []
    monkeypatch.setattr(state, "save", lambda: saves.append(1))
    state.set_process_baseline("sid", {"a", "b"})
    state.set_process_baseline("", ["ignored entirely"])
    assert saves == []
    state.set_process_baseline("sid", {"a", "b", "c"})
    assert saves == [1]


def test_forward_session_carries_the_process_baseline(app_state):
    # A fork is the same CLI plumbing under a new id; losing the baseline
    # there would resurrect the busy pole the moment the fork re-attaches.
    state = app_state.AppState()
    state.set_process_baseline("old", ["plumbing --stdio"])
    state.forward_session("old", "new")

    fresh = app_state.AppState()
    assert fresh.get_process_baseline("new") == {"plumbing --stdio"}


def test_forward_session_never_clobbers_target_metadata(app_state):
    state = app_state.AppState()
    state.set_name("old", "Old name")
    state.set_name("new", "New name")
    state.forward_session("old", "new")
    assert state.get_name("new") == "New name"


def test_forward_session_ignores_degenerate_ids(app_state):
    state = app_state.AppState()
    state.forward_session("x", "x")
    state.forward_session("", "y")
    state.forward_session("x", "")
    assert state.session_forwards == {}


def test_forward_session_appends_instead_of_dropping_a_live_fork(app_state):
    state = app_state.AppState()
    state.forward_session("old", "first")
    # Backgrounding "old" again (its row still stands for the conversation)
    # must not overwrite the first forward: that agent may still be running,
    # and the forward is the only record of which row belongs to it.
    state.forward_session("old", "second")

    assert state.session_forwards == {"old": "first", "first": "second"}
    assert state.resolve_forward("old") == "second"
    assert state.resolve_forward("first") == "second"

    # Re-recording the id already at the end of the chain is a no-op, so a
    # replayed confirmation can't build a cycle out of it.
    state.forward_session("old", "second")
    assert state.session_forwards == {"old": "first", "first": "second"}


def test_pending_detaches_survive_a_restart(app_state):
    state = app_state.AppState()
    state.set_pending_detach("old", provider="claude", cwd="/proj", uuid="u-1")

    # The app can close between feeding /bg and the CLI listing the agent; the
    # evidence for the pairing has to outlive the process that gathered it.
    fresh = app_state.AppState()
    assert fresh.get_pending_detaches() == {
        "old": {"provider": "claude", "cwd": "/proj", "uuid": "u-1"}
    }

    fresh.clear_pending_detach("old")
    assert app_state.AppState().get_pending_detaches() == {}


def test_resolve_forward_follows_chains_and_survives_cycles(app_state):
    state = app_state.AppState()
    assert state.resolve_forward("solo") == "solo"
    state.forward_session("a", "b")
    state.forward_session("b", "c")
    assert state.resolve_forward("a") == "c"
    # A cycle (corrupt state) must terminate, not hang.
    state.session_forwards["c"] = "a"
    assert state.resolve_forward("a") in {"a", "b", "c"}


def test_migrates_legacy_names_file(app_state):
    app_state._LEGACY_NAMES_FILE.parent.mkdir(parents=True, exist_ok=True)
    app_state._LEGACY_NAMES_FILE.write_text(json.dumps({"old-sid": "Old name"}), encoding="utf-8")
    state = app_state.AppState()
    assert state.get_name("old-sid") == "Old name"


def test_forward_chain_covers_every_id_including_the_middle(app_state):
    state = app_state.AppState()
    state.forward_session("a", "b")
    state.forward_session("b", "c")

    # The middle is what a second /bg runs its handoff under: resolving to the
    # tail alone loses the session exactly while it's being handed over.
    assert state.forward_chain("a") == ["a", "b", "c"]
    assert state.forward_chain("b") == ["b", "c"]
    assert state.forward_chain("c") == ["c"]
    assert state.resolve_forward("a") == "c"


def test_forward_chain_of_an_unforwarded_session_is_just_itself(app_state):
    assert app_state.AppState().forward_chain("lonely") == ["lonely"]


def test_forward_chain_survives_a_cycle(app_state):
    state = app_state.AppState()
    state.session_forwards = {"a": "b", "b": "a"}  # corrupt state on disk

    assert state.forward_chain("a") == ["a", "b"]
    assert state.resolve_forward("a") == "b"


def test_project_worktree_override_roundtrip(app_state):
    state = app_state.AppState()
    assert state.project_worktree_override("alpha") is None
    assert state.worktree_for_project("alpha") is False  # app default: off

    state.set_setting("worktree_new_sessions", True)
    assert state.worktree_for_project("alpha") is True

    state.set_project_worktree("alpha", False)
    state.set_project_worktree("beta", True)
    fresh = app_state.AppState()
    assert fresh.project_worktree_override("alpha") is False
    assert fresh.project_worktree_override("beta") is True
    assert fresh.project_worktree_override("gamma") is None
    assert fresh.worktree_for_project("alpha") is False
    assert fresh.worktree_for_project("beta") is True


def test_project_worktree_pin_survives_app_default_flip(app_state):
    state = app_state.AppState()
    # Pinning a project to the value the app setting already has still records
    # the override: a project pinned "off" stays off when the app default is
    # later flipped on.
    state.set_project_worktree("alpha", False)
    state.set_setting("worktree_new_sessions", True)
    assert state.worktree_for_project("alpha") is False


def test_new_chat_drafts_roundtrip_oldest_first(app_state):
    state = app_state.AppState()
    later = {"cwd": "/p", "provider": "claude", "text": "second", "created": 20.0}
    earlier = {"cwd": "/p", "provider": "claude", "text": "first", "created": 10.0, "worktree": True}
    state.set_new_chat_draft("draft-b", later)
    state.set_new_chat_draft("draft-a", earlier)

    fresh = app_state.AppState()
    assert list(fresh.get_new_chat_drafts()) == ["draft-a", "draft-b"]
    assert fresh.get_new_chat_draft("draft-a") == earlier
    assert fresh.get_new_chat_draft("draft-zzz") is None

    fresh.remove_new_chat_draft("draft-a")
    fresh.remove_new_chat_draft("draft-never")  # nothing to forget, no error
    assert list(app_state.AppState().get_new_chat_drafts()) == ["draft-b"]


def test_new_chat_drafts_refuse_bad_ids_and_records(app_state):
    state = app_state.AppState()
    state.set_new_chat_draft("placeholder-1", {"cwd": "/p"})  # not a draft id
    assert state.get_new_chat_drafts() == {}

    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps(
            {
                "new_chat_drafts": {
                    "draft-ok": {"cwd": "/p", "text": "hi", "created": 1},
                    "draft-bad": {"text": "no cwd"},
                    "not-a-draft": {"cwd": "/q"},
                }
            }
        ),
        encoding="utf-8",
    )
    fresh = app_state.AppState()
    assert list(fresh.get_new_chat_drafts()) == ["draft-ok"]
    assert fresh.get_new_chat_draft("draft-ok") == {
        "cwd": "/p",
        "provider": "claude",
        "text": "hi",
        "created": 1.0,
    }


def test_new_chat_draft_unchanged_write_is_skipped(app_state):
    state = app_state.AppState()
    record = {"cwd": "/p", "provider": "claude", "text": "hi", "created": 1.0}
    state.set_new_chat_draft("draft-a", record)
    app_state._STATE_FILE.unlink()  # a rewrite would recreate it
    state.set_new_chat_draft("draft-a", dict(record))
    assert not app_state._STATE_FILE.exists()
    state.remove_new_chat_draft("draft-a")
    assert app_state._STATE_FILE.exists()


# -- the model pickers' None -----------------------------------------------------


def test_model_setting_defaults(app_state):
    # Titles default to the automatic model; icons to None, so Generate Icon
    # waits for a pick instead of running on open.
    state = app_state.AppState()
    assert state.get_setting("title_model") == ""
    assert state.get_setting("icon_model") == NO_MODEL
    assert "auto_title_sessions" not in app_state.DEFAULT_SETTINGS


def test_auto_renew_login_defaults_on(app_state):
    # The login repair ran with no switch before it had one; the switch
    # arriving must not turn it off under anyone.
    assert app_state.AppState().get_setting("auto_renew_login") is True
    assert app_state.DEFAULT_SETTINGS["auto_renew_login"] is True


def test_old_state_without_the_model_keys_loads_the_new_defaults(app_state):
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps({"settings": {"scrollback": 5000}}), encoding="utf-8"
    )
    state = app_state.AppState()
    assert state.get_setting("scrollback") == 5000
    assert state.get_setting("title_model") == ""
    assert state.get_setting("icon_model") == NO_MODEL


def test_every_default_is_persisted(app_state):
    # Every default is written out on save, not only the keys that were set:
    # an install that saved under the old default carries an explicit
    # icon_model of "" forward, keeping its auto-start. (A service key is
    # written here: scrollback is the device's and would write the other
    # file — tests/test_state_split.py covers that side.)
    app_state.AppState().set_setting("welcome_seen", True)
    data = json.loads(app_state._STATE_FILE.read_text(encoding="utf-8"))
    assert data["settings"]["icon_model"] == NO_MODEL
    assert data["settings"]["title_model"] == ""

    data["settings"]["icon_model"] = ""
    app_state._STATE_FILE.write_text(json.dumps(data), encoding="utf-8")
    assert app_state.AppState().get_setting("icon_model") == ""


def test_auto_title_off_migrates_to_a_none_title_model(app_state):
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps({"settings": {"auto_title_sessions": False, "title_model": "claude-haiku-4-5"}}),
        encoding="utf-8",
    )
    state = app_state.AppState()
    assert state.get_setting("title_model") == NO_MODEL
    assert "auto_title_sessions" not in state.settings

    state.save()
    data = json.loads(app_state._STATE_FILE.read_text(encoding="utf-8"))
    assert data["settings"]["title_model"] == NO_MODEL
    assert "auto_title_sessions" not in data["settings"]


def test_auto_title_on_just_drops_the_key(app_state):
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps({"settings": {"auto_title_sessions": True, "title_model": "claude-haiku-4-5"}}),
        encoding="utf-8",
    )
    state = app_state.AppState()
    assert state.get_setting("title_model") == "claude-haiku-4-5"
    assert "auto_title_sessions" not in state.settings

    state.save()
    data = json.loads(app_state._STATE_FILE.read_text(encoding="utf-8"))
    assert "auto_title_sessions" not in data["settings"]


def test_welcome_seen_defaults_off_and_an_old_state_file_loads_as_unseen(app_state):
    # A fresh install owes the welcome dialog; so does one whose state.json
    # predates the key — the disclosure is new to it too, by design.
    assert app_state.AppState().get_setting("welcome_seen") is False
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps({"settings": {"gh_welcome_dismissed": True, "scrollback": 5000}}),
        encoding="utf-8",
    )
    state = app_state.AppState()
    assert state.get_setting("welcome_seen") is False
    state.set_setting("welcome_seen", True)
    assert app_state.AppState().get_setting("welcome_seen") is True


# -- notification history -----------------------------------------------------


def _note(nid, when, kind="message", **fields):
    record = {
        "id": nid,
        "session_id": "sid",
        "title": "Fix it",
        "project": "alpha",
        "kind": kind,
        "body": "Look",
        "when": when,
        "read": False,
        "count": 1,
    }
    record.update(fields)
    return record


def test_notifications_roundtrip(app_state):
    now = time.time()
    state = app_state.AppState()
    assert state.get_notifications() == []
    rows = [_note("b", now - 1, kind="bell", count=3), _note("a", now - 2, read=True)]
    state.set_notifications(rows)
    fresh = app_state.AppState()
    # Order preserved, not sorted; each record read back with its msgid
    # (PR-1.11: a record written without one has its body as its msgid).
    expected = [{**row, "msgid": row["body"]} for row in rows]
    assert fresh.get_notifications() == expected
    # The getter hands out a copy: mutating it changes nothing.
    fresh.get_notifications().clear()
    assert fresh.get_notifications() == expected


def test_notifications_unchanged_are_not_rewritten(app_state):
    state = app_state.AppState()
    rows = [_note("a", time.time())]
    state.set_notifications(rows)
    app_state._STATE_FILE.write_text("{}", encoding="utf-8")  # a rewrite would replace this
    state.set_notifications(list(rows))
    assert app_state._STATE_FILE.read_text(encoding="utf-8") == "{}"
    state.set_notifications([])
    assert app_state.AppState().get_notifications() == []


def test_notifications_ignore_corrupt_entries(app_state):
    now = time.time()
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps(
            {
                "notifications": [
                    "junk",
                    {"id": "no-kind", "when": now},
                    {"id": "green:sid", "kind": "finished", "when": now},  # never persisted
                    _note("ok", now),
                ]
            }
        ),
        encoding="utf-8",
    )
    state = app_state.AppState()
    assert [row["id"] for row in state.get_notifications()] == ["ok"]
    # A list that isn't one at all reads as empty.
    app_state._STATE_FILE.write_text(json.dumps({"notifications": {"a": 1}}), encoding="utf-8")
    assert app_state.AppState().get_notifications() == []


def test_notifications_are_pruned_and_capped_on_load(app_state):
    from collins.notifycenter import KEEP_SECONDS, ROW_CAP

    now = time.time()
    rows = [_note(str(i), now - i) for i in range(ROW_CAP + 20)]
    rows.append(_note("stale", now - KEEP_SECONDS - 60))
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(json.dumps({"notifications": rows}), encoding="utf-8")
    loaded = app_state.AppState().get_notifications()
    assert len(loaded) == ROW_CAP
    assert loaded[0]["id"] == "0"  # newest first
    assert all(row["id"] != "stale" for row in loaded)


def test_notification_settings_have_their_defaults(app_state):
    # The four rows of the Notifications group (see prefslayout): cards and
    # bell routing on, the desktop's sound, and finished runs quiet.
    assert app_state.DEFAULT_SETTINGS["inapp_notifications"] is True
    assert app_state.DEFAULT_SETTINGS["notification_sound"] == "default"
    assert app_state.DEFAULT_SETTINGS["bell_notifications"] is True
    assert app_state.DEFAULT_SETTINGS["announce_finished_runs"] is False
    assert app_state.DEFAULT_SETTINGS["notification_color_scheme"] == "app"


def test_git_settings_have_their_defaults(app_state):
    # The rows of the Git group (see prefslayout): the diff view's layout
    # and three knobs, untracked files shown, twenty commits a page, and
    # the parent branch worked out by the page.
    assert app_state.DEFAULT_SETTINGS["git_layout"] == "auto"
    assert app_state.DEFAULT_SETTINGS["git_untracked"] is True
    assert app_state.DEFAULT_SETTINGS["git_log_page"] == 20
    assert app_state.DEFAULT_SETTINGS["git_parent_branch"] == ""
    assert "git_theme" not in app_state.DEFAULT_SETTINGS
    assert "git_viewer" not in app_state.DEFAULT_SETTINGS
    assert app_state.DEFAULT_SETTINGS["git_line_numbers"] is True
    assert app_state.DEFAULT_SETTINGS["git_wrap_lines"] is False
    assert app_state.DEFAULT_SETTINGS["git_word_diff"] is True
    assert app_state.DEFAULT_SETTINGS["git_hide_whitespace"] is False


def test_git_settings_round_trip(app_state):
    state = app_state.AppState()
    state.set_setting("git_layout", "split")
    state.set_setting("git_untracked", False)
    state.set_setting("git_parent_branch", "develop")
    reloaded = app_state.AppState()
    assert reloaded.get_setting("git_layout") == "split"
    assert reloaded.get_setting("git_untracked") is False
    assert reloaded.get_setting("git_parent_branch") == "develop"
    assert reloaded.get_setting("git_log_page") == 20


def test_notification_settings_round_trip(app_state):
    state = app_state.AppState()
    state.set_setting("notification_sound", "/home/me/chime.ogg")
    state.set_setting("announce_finished_runs", True)
    reloaded = app_state.AppState()
    assert reloaded.get_setting("notification_sound") == "/home/me/chime.ogg"
    assert reloaded.get_setting("announce_finished_runs") is True


def test_project_sandbox_override_roundtrip(app_state):
    state = app_state.AppState()
    assert state.project_sandbox_override("alpha") is None
    assert state.sandbox_for_project("alpha") is False  # app default: off

    state.set_setting("sandbox_new_sessions", True)
    assert state.sandbox_for_project("alpha") is True

    state.set_project_sandbox("alpha", False)
    state.set_project_sandbox("beta", True)
    fresh = app_state.AppState()
    assert fresh.project_sandbox_override("alpha") is False
    assert fresh.project_sandbox_override("beta") is True
    assert fresh.project_sandbox_override("gamma") is None
    assert fresh.sandbox_for_project("alpha") is False
    assert fresh.sandbox_for_project("beta") is True


def test_sandboxed_sessions_are_sticky_and_follow_forwards(app_state):
    state = app_state.AppState()
    assert not state.is_sandboxed("a")
    assert not state.is_sandboxed("")
    state.set_sandboxed("a", True)
    state.set_sandboxed("", True)  # no id: nothing recorded
    fresh = app_state.AppState()
    assert fresh.is_sandboxed("a")
    assert fresh.sandboxed_sessions == {"a": ""}
    # A /bg fork continues the conversation under a new id: still sandboxed.
    fresh.forward_session("a", "b")
    assert fresh.is_sandboxed("b")
    assert fresh.is_sandboxed("a")
    fresh.set_sandboxed("a", False)
    fresh.set_sandboxed("a", False)  # already off: no write, no error
    again = app_state.AppState()
    assert again.sandboxed_sessions == {"b": ""}
    assert again.is_sandboxed("b")
    assert again.is_sandboxed("a")  # still answers through its forward


BOX_A = "0123456789abcdef0123456789abcdef"
BOX_B = "fedcba9876543210fedcba9876543210"


def test_the_session_to_box_map_round_trips(app_state):
    state = app_state.AppState()
    assert state.sandbox_box("a") == ""
    assert state.sandbox_boxes() == set()
    state.set_sandboxed("a", True, box=BOX_A)
    state.set_sandboxed("b", True)  # sandboxed, no box yet
    state.set_sandboxed("c", True, box=BOX_B)
    saved = json.loads(app_state._STATE_FILE.read_text())["sandboxed_sessions"]
    assert saved == {"a": BOX_A, "b": "", "c": BOX_B}
    assert list(saved) == ["a", "b", "c"]  # an object, keys sorted
    fresh = app_state.AppState()
    assert fresh.sandboxed_sessions == {"a": BOX_A, "b": "", "c": BOX_B}
    assert fresh.sandbox_box("a") == BOX_A
    assert fresh.sandbox_box("b") == ""
    assert fresh.sandbox_box("nobody") == ""
    assert fresh.sandbox_box("") == ""
    assert fresh.sandbox_boxes() == {BOX_A, BOX_B}
    assert all(fresh.is_sandboxed(s) for s in "abc")


def test_set_sandboxed_keeps_a_box_unless_told(app_state, monkeypatch):
    state = app_state.AppState()
    state.set_sandboxed("a", True, box=BOX_A)
    writes = []
    real_save = state.save
    monkeypatch.setattr(state, "save", lambda: (writes.append(1), real_save()))
    # The plain flag keeps the box the session has, and writes nothing.
    state.set_sandboxed("a", True)
    state.set_sandboxed("a", True, box=None)
    state.set_sandboxed("a", True, box=BOX_A)
    assert state.sandbox_box("a") == BOX_A
    assert writes == []
    # A string replaces it; "" clears it and the flag stays.
    state.set_sandboxed("a", True, box=BOX_B)
    assert state.sandbox_box("a") == BOX_B
    state.set_sandboxed("a", True, box="")
    assert state.sandbox_box("a") == ""
    assert state.is_sandboxed("a")
    assert state.sandbox_boxes() == set()
    assert len(writes) == 2
    # Anything that is not a box id is no box: never a path into the root.
    for junk in ("../../etc", BOX_A.upper(), BOX_A[:31], "/abs", "x"):
        state.set_sandboxed("a", True, box=junk)
        assert state.sandbox_box("a") == "", junk
    state.set_sandboxed("a", False, box=BOX_A)
    assert not state.is_sandboxed("a")
    assert "a" not in state.sandboxed_sessions
    assert app_state.AppState().sandboxed_sessions == {}


def test_a_forward_carries_the_box_and_the_box_follows_a_forward(app_state):
    state = app_state.AppState()
    state.set_sandboxed("a", True, box=BOX_A)
    state.forward_session("a", "b")
    # The same conversation, the same box.
    assert state.sandboxed_sessions == {"a": BOX_A, "b": BOX_A}
    assert state.sandbox_box("b") == BOX_A
    assert state.sandbox_boxes() == {BOX_A}
    # Never over an entry the new id already has.
    state.set_sandboxed("c", True, box=BOX_B)
    state.forward_session("a", "c")
    assert state.sandbox_box("c") == BOX_B
    # An id with no entry of its own answers with its forward's end, the
    # way is_sandboxed does.
    other = app_state.AppState()
    other.sandboxed_sessions = {"new": BOX_B}
    other.session_forwards = {"old": "mid", "mid": "new"}
    assert other.is_sandboxed("old")
    assert other.sandbox_box("old") == BOX_B
    assert other.sandbox_box("mid") == BOX_B
    # Its own box wins over its forward's.
    other.sandboxed_sessions["old"] = BOX_A
    assert other.sandbox_box("old") == BOX_A


def test_state_file_names_the_file_it_saves_to(app_state):
    assert app_state.AppState().state_file() == str(app_state._STATE_FILE)


def test_sandbox_grants_roundtrip_by_box_id(app_state):
    state = app_state.AppState()
    assert state.get_sandbox_grants(BOX_A) == []
    assert state.sandbox_grant_boxes() == set()
    state.set_sandbox_grants(BOX_A, ["/home/u/other", "relative", "", "/home/u/more"])
    state.set_sandbox_grants(BOX_B, ["/home/u/lib"])
    # A grant is a box's: a path, nothing, or anything else is no key.
    for bad in ("", "/ws", BOX_A.upper(), BOX_A[:31], "../" + BOX_A[3:], None):
        state.set_sandbox_grants(bad, ["/x"])
    fresh = app_state.AppState()
    assert fresh.get_sandbox_grants(BOX_A) == ["/home/u/other", "/home/u/more"]
    assert fresh.sandbox_grants == {
        BOX_A: ["/home/u/other", "/home/u/more"],
        BOX_B: ["/home/u/lib"],
    }
    assert fresh.sandbox_grant_boxes() == {BOX_A, BOX_B}
    assert fresh.get_sandbox_grants("/ws") == []
    # The list handed out is a copy.
    fresh.get_sandbox_grants(BOX_A).append("/nope")
    assert fresh.get_sandbox_grants(BOX_A) == ["/home/u/other", "/home/u/more"]
    fresh.set_sandbox_grants(BOX_A, [])
    fresh.set_sandbox_grants(BOX_A, [])  # gone already: no write, no error
    assert app_state.AppState().sandbox_grants == {BOX_B: ["/home/u/lib"]}


def test_sandbox_tools_roundtrip_by_box_id(app_state, monkeypatch):
    state = app_state.AppState()
    assert state.get_sandbox_tools(BOX_A) == {}
    assert state.sandbox_tool_boxes() == set()
    state.set_sandbox_tools(
        BOX_A, {"run_in_terminal": True, "show_diff": False, "no_such_tool": True, "attach_pr": "no"}
    )
    state.set_sandbox_tools(BOX_B, {"start_session": True})
    for bad in ("", "/ws", BOX_A.upper(), BOX_A[:31], None):
        state.set_sandbox_tools(bad, {"run_in_terminal": True})
    saved = json.loads(app_state._STATE_FILE.read_text())["sandbox_tools"]
    assert saved == {
        BOX_A: {"run_in_terminal": True, "show_diff": False},
        BOX_B: {"start_session": True},
    }
    fresh = app_state.AppState()
    assert fresh.get_sandbox_tools(BOX_A) == {"run_in_terminal": True, "show_diff": False}
    assert fresh.sandbox_tool_boxes() == {BOX_A, BOX_B}
    # A copy; one write, none when nothing changes.
    fresh.get_sandbox_tools(BOX_A)["read_terminal"] = True
    assert fresh.get_sandbox_tools(BOX_A) == {"run_in_terminal": True, "show_diff": False}
    writes = []
    real_save = fresh.save
    monkeypatch.setattr(fresh, "save", lambda: (writes.append(1), real_save()))
    fresh.set_sandbox_tools(BOX_A, {"show_diff": False, "run_in_terminal": True})
    fresh.set_sandbox_tools(BOX_A.replace("a", "c"), {})
    assert writes == []
    fresh.set_sandbox_tools(BOX_A, {})
    assert len(writes) == 1
    assert app_state.AppState().sandbox_tools == {BOX_B: {"start_session": True}}
    # The defaults for sandboxed sessions are settings, and saved as such.
    assert app_state.AppState().get_setting("sandbox_tool_show_diff") is True
    assert app_state.AppState().get_setting("sandbox_tool_run_in_terminal") is False


def test_sandbox_tools_survive_junk_on_disk(app_state):
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps(
            {
                "sandbox_tools": {
                    BOX_A: {"run_in_terminal": True, "nope": True, "show_diff": 1},
                    BOX_B: {},
                    "/home/u/repo": {"run_in_terminal": True},
                    BOX_A.upper(): {"run_in_terminal": True},
                    BOX_A[:31]: ["run_in_terminal"],
                }
            }
        )
    )
    assert app_state.AppState().sandbox_tools == {BOX_A: {"run_in_terminal": True}}
    for junk in (["x"], "nope", 7, None, True):
        app_state._STATE_FILE.write_text(json.dumps({"sandbox_tools": junk}))
        assert app_state.AppState().sandbox_tools == {}


def test_a_grants_entry_not_keyed_by_a_box_is_dropped_on_load(app_state):
    """What a build of the stack wrote while grants were keyed by a path
    is nobody's default: not a session's, and not a project's."""
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps(
            {
                "sandbox_grants": {
                    "/home/u/work/repo": ["/home/u/work/lib"],  # a path
                    BOX_A[:31]: ["/home/u/short"],
                    BOX_A.upper(): ["/home/u/upper"],
                    BOX_A: ["/home/u/kept", "relative", 7],
                    BOX_B: [],
                    "x": "nope",
                }
            }
        )
    )
    state = app_state.AppState()
    assert state.sandbox_grants == {BOX_A: ["/home/u/kept"]}
    assert state.sandbox_grant_boxes() == {BOX_A}
    assert state.sandbox_project_grants == {}
    assert state.get_sandbox_project_grants("/home/u/work/repo") == []
    for junk in (["/a"], "nope", 7, None):
        app_state._STATE_FILE.write_text(json.dumps({"sandbox_grants": junk}))
        assert app_state.AppState().sandbox_grants == {}


def test_a_projects_default_grants_roundtrip_in_order(app_state):
    state = app_state.AppState()
    assert state.get_sandbox_project_grants("/home/u/work/repo") == []
    state.set_sandbox_project_grants("/home/u/work/repo", ["/home/u/z", "/home/u/a", "relative", ""])
    state.set_sandbox_project_grants("/home/u/work/other", ["/home/u/lib"])
    for bad in ("", "relative", None, 7):
        state.set_sandbox_project_grants(bad, ["/x"])
    saved = json.loads(app_state._STATE_FILE.read_text())["sandbox_project_grants"]
    assert saved == {
        "/home/u/work/repo": ["/home/u/z", "/home/u/a"],  # as made, never sorted
        "/home/u/work/other": ["/home/u/lib"],
    }
    fresh = app_state.AppState()
    assert fresh.get_sandbox_project_grants("/home/u/work/repo") == ["/home/u/z", "/home/u/a"]
    # No session's grants came of it, and none go.
    assert fresh.sandbox_grants == {}
    fresh.set_sandbox_project_grants("/home/u/work/repo", [])
    assert app_state.AppState().sandbox_project_grants == {"/home/u/work/other": ["/home/u/lib"]}


def test_set_sandbox_project_grants_writes_once(app_state, monkeypatch):
    state = app_state.AppState()
    state.set_sandbox_project_grants("/p", ["/a"])
    writes = []
    real_save = state.save
    monkeypatch.setattr(state, "save", lambda: (writes.append(1), real_save()))
    state.set_sandbox_project_grants("/p", ["/a"])  # nothing changes
    state.set_sandbox_project_grants("/q", [])  # nothing to drop
    assert writes == []
    state.set_sandbox_project_grants("/p", ["/a", "/b"])
    assert len(writes) == 1


def test_project_default_grants_survive_junk_on_disk(app_state):
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps(
            {
                "sandbox_project_grants": {
                    "/home/u/repo": ["/ok", "", "relative", 7, "/also"],
                    "relative/key": ["/x"],
                    BOX_A: ["/x"],  # not an absolute path
                    "/not-a-list": "nope",
                    "/empty": [],
                }
            }
        )
    )
    state = app_state.AppState()
    assert state.sandbox_project_grants == {"/home/u/repo": ["/ok", "/also"]}
    for junk in (["/a"], "nope", 7, None):
        app_state._STATE_FILE.write_text(json.dumps({"sandbox_project_grants": junk}))
        assert app_state.AppState().sandbox_project_grants == {}


def test_sandbox_state_survives_junk_on_disk(app_state):
    app_state._CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text(
        json.dumps(
            {
                "project_sandbox": {"alpha": "yes", "beta": True},
                "sandboxed_sessions": ["a", 3, "", None],
                "sandbox_grants": {BOX_A: ["/ok", "bad", 7], BOX_B: [], "x": "nope"},
            }
        )
    )
    state = app_state.AppState()
    assert state.project_sandbox == {"beta": True}
    # A list is what a build from before the boxes wrote: ids with no box.
    assert state.sandboxed_sessions == {"a": ""}
    assert state.sandbox_box("a") == ""
    assert state.is_sandboxed("a")
    assert state.sandbox_grants == {BOX_A: ["/ok"]}
    # An object: string keys, a box id or nothing.
    app_state._STATE_FILE.write_text(
        json.dumps(
            {
                "sandboxed_sessions": {
                    "a": BOX_A,
                    "b": "",
                    "c": "../../../etc",
                    "d": BOX_A.upper(),
                    "e": 7,
                    "f": None,
                    "g": ["x"],
                    "": BOX_B,
                }
            }
        )
    )
    state = app_state.AppState()
    assert state.sandboxed_sessions == {
        "a": BOX_A, "b": "", "c": "", "d": "", "e": "", "f": "", "g": "",
    }
    assert state.sandbox_boxes() == {BOX_A}
    # Neither shape: no sessions at all.
    for junk in ("nope", 7, None, True):
        app_state._STATE_FILE.write_text(json.dumps({"sandboxed_sessions": junk}))
        assert app_state.AppState().sandboxed_sessions == {}


def test_the_pty_table_is_written_and_read_back_per_app_id(app_state):
    """PR-3.6's ruling (the review of PR 629, M4): the table is keyed by
    app id, since state.json is shared by every app id and each has a
    keeper of its own; one app id's writes never touch another's rows."""
    app, other = "com.example.A", "com.example.B"
    state = app_state.AppState()
    state.set_pty(app, 3, {"kind": "shell", "cwd": "/tmp", "cols": 80, "rows": 24, "pid": 100})
    state.set_pty(app, 7, {"kind": "agent", "cwd": "/tmp", "cols": 120, "rows": 40, "session": "s1"})
    state.set_pty(other, 3, {"kind": "agent", "cwd": "/elsewhere", "cols": 80, "rows": 24})
    again = app_state.AppState()
    assert again.get_ptys(app) == {
        3: {"kind": "shell", "cwd": "/tmp", "cols": 80, "rows": 24, "pid": 100},
        7: {"kind": "agent", "cwd": "/tmp", "cols": 120, "rows": 40, "session": "s1"},
    }
    assert again.get_ptys(other) == {3: {"kind": "agent", "cwd": "/elsewhere", "cols": 80, "rows": 24}}
    assert again.get_ptys("com.example.Nobody") == {}
    again.remove_pty(app, 3)
    again.remove_pty(app, 99)  # nothing to do, nothing written
    assert app_state.AppState().get_ptys(app) == {7: again.get_ptys(app)[7]}
    assert app_state.AppState().get_ptys(other) == again.get_ptys(other)
    again.remove_pty(other, 3)
    assert app_state.AppState().ptys == {app: {"7": again.get_ptys(app)[7]}}  # an empty app id goes


def test_the_next_pty_id_is_persisted_per_app_id(app_state):
    app = "com.example.A"
    state = app_state.AppState()
    assert state.get_pty_next_id(app) == 1
    state.set_pty_next_id(app, 42)
    assert app_state.AppState().get_pty_next_id(app) == 42
    assert app_state.AppState().get_pty_next_id("com.example.B") == 1
    state.set_pty_next_id(app, 0)  # out of range: ignored
    assert app_state.AppState().get_pty_next_id(app) == 42


def test_the_flat_pty_table_of_a_keeperless_service_is_dropped(app_state):
    """The shape before PR-3.6 (pty id -> row, a scalar next id) names ptys
    no keeper held, so nothing of it survives a load."""
    import json

    app_state.AppState().save()
    path = app_state._STATE_FILE
    data = json.loads(path.read_text())
    data["ptys"] = {"3": {"kind": "shell", "cwd": "/tmp"}, "7": {"kind": "agent", "cwd": "/tmp"}}
    data["pty_next_id"] = 8
    path.write_text(json.dumps(data))
    state = app_state.AppState()
    assert state.ptys == {} and state.pty_next_id == {}
    assert app_state._clean_ptys({"com.example.A": {"1": {"kind": "shell"}, "x": {}}, "9": {"1": {}}}) == {
        "com.example.A": {"1": {"kind": "shell"}}
    }
    assert app_state._clean_next_id({"com.example.A": 5, "com.example.B": 0, "": 3}) == {"com.example.A": 5}


# -- client reach: which sessions launch able to route --------------------------------


def test_a_sessions_reach_choice_is_recorded_read_and_forgotten(app_state):
    state = app_state.AppState()
    assert state.reach_session("s1") is None  # nothing recorded: plainly
    assert state.reach_session("") is None
    state.set_reach_session("s1", True)
    state.set_reach_session("s2", False)
    state.set_reach_session("", True)  # no id: nothing
    fresh = app_state.AppState()
    assert fresh.reach_sessions == {"s1": True, "s2": False}
    assert fresh.reach_session("s1") is True and fresh.reach_session("s2") is False
    fresh.set_reach_session("s1", None)
    fresh.set_reach_session("never", None)
    assert app_state.AppState().reach_sessions == {"s2": False}


def test_a_reach_choice_that_did_not_change_writes_nothing(app_state, monkeypatch):
    state = app_state.AppState()
    state.set_reach_session("s1", True)
    saves = []
    monkeypatch.setattr(state, "save", lambda: saves.append(1))
    state.set_reach_session("s1", True)
    state.set_reach_session("gone", None)
    assert saves == []
    state.set_reach_session("s1", False)
    assert saves == [1]


def test_forwarding_a_session_carries_its_reach_choice(app_state):
    state = app_state.AppState()
    state.set_reach_session("old", True)
    state.set_reach_session("kept", False)
    state.set_reach_session("theirs", False)
    state.forward_session("old", "new")
    state.forward_session("kept", "theirs")  # the fork's own stands
    fresh = app_state.AppState()
    assert fresh.reach_session("new") is True
    assert fresh.reach_sessions["theirs"] is False
    # An id with nothing of its own answers as the end of its chain does.
    fresh.set_reach_session("old", None)
    assert fresh.reach_session("old") is True


def test_a_reach_record_that_is_not_a_boolean_is_dropped_on_load(app_state):
    import json

    app_state.AppState().save()
    path = app_state._STATE_FILE
    data = json.loads(path.read_text())
    data["reach_sessions"] = {"good": True, "off": False, "text": "yes", "number": 1, "none": None}
    path.write_text(json.dumps(data))
    assert app_state.AppState().reach_sessions == {"good": True, "off": False}
    data["reach_sessions"] = ["good"]
    path.write_text(json.dumps(data))
    assert app_state.AppState().reach_sessions == {}


def test_the_reach_settings_ship_off_for_the_network_and_on_for_commands(app_state):
    state = app_state.AppState()
    assert state.get_setting("reach_new_sessions") is False
    assert state.get_setting("reach_exec") is True
    assert {"reach_new_sessions", "reach_exec"} <= set(app_state.SERVICE_SETTINGS)
    assert not app_state.SHARED_KEYS["reach_sessions"].writable


# -- a session's own variables --------------------------------------------------------


def test_a_sessions_variables_are_kept_as_typed_and_forgotten(app_state):
    state = app_state.AppState()
    assert state.session_env("s1") == [] and state.session_env("") == []
    kept, dropped = state.set_session_env("s1", ["A=1", "", "# why", "HOME=/x"])
    assert (kept, dropped) == (["A=1", "# why"], ["HOME=/x"])
    state.set_session_env("s2", ["B=2"])
    state.set_session_env("", ["A=1"])  # no id: nothing
    fresh = app_state.AppState()
    assert fresh.session_envs == {"s1": ["A=1", "# why"], "s2": ["B=2"]}
    fresh.session_env("s1").append("C=3")  # a copy
    assert fresh.session_env("s1") == ["A=1", "# why"]
    fresh.set_session_env("s1", [])
    fresh.set_session_env("s2", ["HOME=/x"])  # nothing left of it
    assert app_state.AppState().session_envs == {}


def test_variables_that_did_not_change_write_nothing(app_state, monkeypatch):
    state = app_state.AppState()
    state.set_session_env("s1", ["A=1"])
    saves = []
    monkeypatch.setattr(state, "save", lambda: saves.append(1))
    state.set_session_env("s1", ["A=1", "nope"])
    state.set_session_env("gone", [])
    assert saves == []


def test_forwarding_a_session_carries_its_variables(app_state):
    state = app_state.AppState()
    state.set_session_env("old", ["A=1"])
    state.set_session_env("theirs", ["A=2"])
    state.forward_session("old", "new")
    assert app_state.AppState().session_env("new") == ["A=1"]
    state.forward_session("old", "theirs")  # the fork's own stand
    assert state.session_env("theirs") == ["A=2"]


def test_a_stored_line_too_long_for_the_wire_is_dropped_at_load(app_state):
    """Else `env.get` has a reply it cannot send."""
    import json

    from collins.api import protocol

    state = app_state.AppState()
    state.save()
    path = app_state._STATE_FILE
    data = json.loads(path.read_text())
    longest = "# " + "x" * (protocol.ENV_LINE_MAX - 2)
    data["session_envs"] = {"s1": [longest + "x", longest, " " * protocol.ENV_LINE_MAX + "A=1", "B=2"]}
    path.write_text(json.dumps(data))
    assert app_state.AppState().session_env("s1") == [longest, "B=2"]


def test_what_is_no_variable_is_dropped_on_load(app_state):
    import json

    state = app_state.AppState()
    assert state.get_setting("session_env") == state.get_setting("reach_session_env") == []
    assert {"session_env", "reach_session_env"} <= set(app_state.SERVICE_SETTINGS)
    assert not app_state.SHARED_KEYS["session_envs"].writable
    state.save()
    path = app_state._STATE_FILE
    data = json.loads(path.read_text())
    data["session_envs"] = {"good": ["A=1", "HOME=/x", 3], "none": ["nope"], "text": "A=1", "": ["A=1"]}
    data["settings"]["session_env"] = ["A=1", "COLLINS_X=1", None, "B=2"]
    data["settings"]["reach_session_env"] = "A=1"
    path.write_text(json.dumps(data))
    fresh = app_state.AppState()
    assert fresh.session_envs == {"good": ["A=1"]}
    assert fresh.get_setting("session_env") == ["A=1", "B=2"]
    assert fresh.get_setting("reach_session_env") == []
    data["session_envs"] = ["A=1"]
    path.write_text(json.dumps(data))
    assert app_state.AppState().session_envs == {}


def test_a_setting_of_variables_takes_only_a_list_that_all_parses(app_state):
    allowed = app_state.setting_allowed
    assert allowed("session_env", []) and allowed("reach_session_env", ["A=1", "# note", "P={port}"])
    for bad in (["HOME=/x"], ["A=1", "A=2"], ["A=1", ""], "A=1", [None], None):
        assert not allowed("session_env", bad), bad


@pytest.mark.parametrize("before", [None, 0o664])
def test_the_state_file_is_the_users_alone(app_state, before):
    """A session's variables may hold a secret. Both files, whatever the
    umask, and over one an older version left wider, its temporary too."""
    ui_file = app_state._STATE_FILE.with_name("ui-state.json")
    files = (app_state._STATE_FILE, ui_file)
    for path in files if before else ():
        path.parent.mkdir(parents=True, exist_ok=True)
        for old in (path, path.with_name(path.name + ".tmp")):
            old.write_text("{}")
            old.chmod(before)
    umask = os.umask(0o002)
    try:
        state = app_state.AppState()
        state.set_session_env("s1", ["TOKEN=1"])
        state.set_setting("window_width", 1234)
    finally:
        os.umask(umask)
    assert "TOKEN=1" in files[0].read_text() and "1234" in ui_file.read_text()
    assert [path.stat().st_mode & 0o777 for path in files] == [0o600, 0o600]
    assert not files[0].with_name("state.json.tmp").exists()


def test_the_state_file_is_made_the_users_alone(app_state, monkeypatch):
    """Not made wide and narrowed after: it is never anybody else's to open."""
    monkeypatch.setattr(os, "fchmod", lambda _fd, _mode: None)
    umask = os.umask(0)
    try:
        app_state.AppState().set_session_env("s1", ["TOKEN=1"])
    finally:
        os.umask(umask)
    assert app_state._STATE_FILE.stat().st_mode & 0o777 == 0o600


# -- what an interruption is found by (crashresume) -------------------------------------


def _plan(session="0f1e2d3c-4b5a-4978-8796-a5b4c3d2e1f0", **more):
    entries = [{"session": session, "state": "pending", "size": 7}]
    when = {"found": 100.5, "down": 0, "last_up": 50.25}
    return {"kind": "crash", **when, "entries": entries, "told": False, "told_messages": False, **more}


def _durables(app_state, monkeypatch) -> list[bool]:
    """Whether each write of state.json from here on is a durable one."""
    said = []
    real = app_state.uistate.write_json_atomic

    def write(path, payload, durable=False):
        if path == app_state._STATE_FILE:
            said.append(durable)
        real(path, payload, durable)

    monkeypatch.setattr(app_state.uistate, "write_json_atomic", write)
    return said


def test_the_last_run_is_kept_per_app_id_and_moved_field_by_field(app_state, monkeypatch):
    app, other = "com.example.A", "com.example.B"
    state = app_state.AppState()
    assert state.get_service_run(app) is None
    said = _durables(app_state, monkeypatch)
    state.set_service_run(other, boot="b1", started=5, stopped=6, keeper=None)
    state.set_service_run(app, boot="b1", started=10.5, stopped=0, keeper=[42, 1000])
    state.set_service_run(app, stopped=20.5)
    assert said == [True] * 3
    state.set_service_run(app, stopped=20.5)  # nothing moved, nothing written
    assert len(said) == 3
    again = app_state.AppState()
    mine = {"boot": "b1", "started": 10.5, "stopped": 20.5, "keeper": [42, 1000], "ended": []}
    assert again.get_service_run(app) == mine
    others = {"boot": "b1", "started": 5, "stopped": 6, "keeper": None, "ended": []}
    assert again.get_service_run(other) == others
    again.get_service_run(app)["keeper"].append(1)  # a copy
    assert again.get_service_run(app)["keeper"] == [42, 1000]
    one = "0f1e2d3c-4b5a-4978-8796-a5b4c3d2e1f0"
    again.set_service_run(app, ended=[one])
    last = app_state.AppState()
    assert last.get_service_run(app) == {**mine, "ended": [one]} and last.get_service_run(other) == others


def test_the_plan_is_kept_per_app_id_until_it_is_removed(app_state, monkeypatch):
    app, other = "com.example.A", "com.example.B"
    state = app_state.AppState()
    assert state.get_interruption(app) is None
    said = _durables(app_state, monkeypatch)
    state.set_interruption(app, _plan())
    state.set_interruption(other, _plan(kind="reboot"))
    again = app_state.AppState()
    assert again.get_interruption(app) == _plan() and again.get_interruption(other) == _plan(kind="reboot")
    again.get_interruption(app)["entries"][0]["state"] = "resumed"  # a copy
    assert again.get_interruption(app) == _plan()
    again.set_interruption(app, None)
    again.set_interruption(app, None)
    assert said == [True] * 3
    assert app_state.AppState().interruptions == {other: _plan(kind="reboot")}


def test_the_stamps_of_what_was_resumed_round_trip(app_state, monkeypatch):
    one = "0f1e2d3c-4b5a-4978-8796-a5b4c3d2e1f0"
    state = app_state.AppState()
    said = _durables(app_state, monkeypatch)
    state.set_auto_resumed({one: 100.5, "not an id": 3})
    state.set_auto_resumed({one: 100.5})
    assert said == [True]
    assert app_state.AppState().get_auto_resumed() == {one: 100.5}


def test_what_the_file_holds_of_an_interruption_is_cleaned(app_state):
    import json

    app_state.AppState().save()
    path = app_state._STATE_FILE
    data = json.loads(path.read_text())
    run = {"boot": "b1", "started": 1, "stopped": 0, "keeper": None}
    data["service_runs"] = {"com.example.A": run, "com.example.B": {**run, "keeper": "x"}, "": run}
    data["interruptions"] = {"com.example.A": _plan(), "com.example.B": _plan(kind="?")}
    data["auto_resumed"] = ["x"]
    path.write_text(json.dumps(data))
    state = app_state.AppState()
    assert state.service_runs == {"com.example.A": {**run, "ended": []}}
    assert state.interruptions == {"com.example.A": _plan()}
    assert state.auto_resumed == {}


def test_no_client_writes_what_an_interruption_is_found_by():
    from collins.state import SHARED_KEYS

    for name in ("service_runs", "interruptions", "auto_resumed"):
        assert SHARED_KEYS[name].writable is False


def test_a_ptys_row_is_durable_when_it_says_which_session_runs(app_state, monkeypatch):
    """A row that comes or goes, and its `session`, `minted` and `cli`: what a
    crash must not lose. Nothing else of it is worth a sync."""
    app = "com.example.A"
    state = app_state.AppState()
    said = _durables(app_state, monkeypatch)
    row = {"kind": "agent", "cwd": "/tmp", "cols": 80, "rows": 24}

    def written(**fields) -> list[bool]:
        said.clear()
        row.update(fields)
        state.set_pty(app, 3, {k: v for k, v in row.items() if v is not None})
        return list(said)

    assert written() == [True]  # added
    assert written() == []
    assert written(cols=100) == [False]
    assert written(minted="m1") == [True]
    assert written(minted=None, session="s1") == [True]
    assert written(cli=True) == [True]
    assert written(pid=77, options={"model": "opus"}, box="b", attached=True) == [False]
    assert written(history="h", ordinal=2, owner=9, cwd="/home") == [False]
    assert written(cli=None) == [True]
    said.clear()
    state.remove_pty(app, 3)
    state.remove_pty(app, 3)
    state.set_pty_next_id(app, 9)
    state.set_resume_on_start(["s1"])
    assert said == [True, False, False]


def test_the_rows_a_start_drops_go_in_one_ordinary_write(app_state, monkeypatch):
    app, other = "com.example.A", "com.example.B"
    state = app_state.AppState()
    row = {"kind": "agent", "cwd": "/tmp", "cols": 80, "rows": 24}
    for number in (1, 2, 3):
        state.set_pty(app, number, row)
    state.set_pty(other, 1, row)
    said = _durables(app_state, monkeypatch)
    state.remove_ptys(app, [1, 3, 9])
    assert said == [False] and app_state.AppState().get_ptys(app) == {2: row}
    state.remove_ptys(app, [1, 3])
    state.remove_ptys(app, [])
    state.remove_ptys("com.example.None", [1])
    assert said == [False]
    state.remove_ptys(app, {2: row})
    assert app_state.AppState().ptys == {other: {"1": row}}


def test_a_pending_migration_ends_in_the_durable_write(app_state, monkeypatch):
    app_state._STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    app_state._STATE_FILE.write_text("{}")
    state = app_state.AppState()  # a reader: the split is not committed at load
    assert state._migration_pending
    said = _durables(app_state, monkeypatch)
    state.set_service_run("com.example.A", boot="b1", started=1, stopped=0, keeper=None)
    assert said == [True] and not state._migration_pending
