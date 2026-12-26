"""The quit's GTK-free rules (PR 605's review, should-fixes 2 and 5)."""

from collins import quitrules
from collins.quitrules import CLOSE, DETACH, KEEP, RELEASE, has_text, records_as_open, switch_fate, tab_fate


def fate(**facts):
    base = {"behavior": "detach", "has_pty": True, "cli_exited": False, "unstarted": False}
    return tab_fate(**{**base, **facts})


def open_entry(**facts):
    base = {"has_pty": True, "cli_exited": False, "unstarted": False, "settling": False}
    return records_as_open(**{**base, **facts})


def test_a_plain_quit_detaches_a_running_session_and_records_it():
    assert fate() == DETACH
    assert open_entry() is True


def test_stop_sessions_releases_every_pty():
    assert fate(behavior="exit") == RELEASE
    assert fate(behavior="exit", unstarted=True) == RELEASE


def test_a_shell_left_after_its_cli_is_released_whatever_the_setting():
    for behavior in ("detach", "ask", "hide", "background", "exit"):
        assert fate(behavior=behavior, cli_exited=True) == RELEASE
    assert open_entry(cli_exited=True) is False


def test_an_unstarted_new_thread_is_torn_down_and_never_recorded():
    """Should-fix 2: an unstarted CLI at its empty first prompt has a
    running command, so the old rule detached it and the next launch
    reopened a 'New session' row for every thread opened and abandoned."""
    assert fate(unstarted=True) == RELEASE
    assert fate(behavior="ask", unstarted=True) == RELEASE
    assert open_entry(unstarted=True) is False


def test_a_tab_whose_cli_is_still_coming_up_counts_as_open():
    """Should-fix 5: within the first second after a spawn or an attach the
    mirror's `running_command` is still False; the tab is open all the
    same, so a quit then keeps it and records it."""
    assert fate(cli_exited=False) == DETACH
    assert open_entry(cli_exited=False) is True


def test_a_tab_with_no_pty_or_mid_close_is_nothing_to_the_quit():
    assert fate(has_pty=False) is None
    assert open_entry(has_pty=False) is False
    assert open_entry(settling=True) is False


# -- a switch to another tab (one session tab a window) -------------------------------


def switched(**facts):
    base = {
        "terminal": True, "settling": False, "new_chat": False, "has_pty": True,
        "cli_exited": False, "editor_dirty": False, "panel_busy": False,
        "unsent": False, "untouched": False, "keeps_shells": True,
    }
    return switch_fate(**{**base, **facts})


def test_a_switch_detaches_a_running_session():
    assert switched() == DETACH


def test_a_switch_detaches_a_tab_whose_facts_have_not_landed():
    """Right after a spawn or an attach the mirror has a pty and has not
    seen the CLI: that is no exited CLI, and closing would end the session."""
    assert switched(has_pty=True, cli_exited=False) == DETACH


def test_a_switch_never_asks_whether_a_thread_is_unstarted():
    """A thread whose first prompt was just sent reads as unstarted until
    its transcript appears, so a switch must not end one: a tab with a pty
    detaches, and the fact is no input at all."""
    import inspect

    assert "unstarted" not in inspect.signature(switch_fate).parameters
    assert switched() == DETACH


def test_a_switch_ends_a_new_session_nobody_touched():
    """Left running it is a CLI at an empty box and a "New session" row for
    every one opened and left; what the tab holds still keeps it."""
    assert switched(untouched=True) == CLOSE
    for held in ("editor_dirty", "panel_busy", "unsent", "settling"):
        assert switched(untouched=True, **{held: True}) == KEEP


def test_what_only_the_tab_holds_keeps_a_running_session_open():
    for keeps in (True, False):
        assert switched(editor_dirty=True, keeps_shells=keeps) == KEEP
        assert switched(unsent=True, keeps_shells=keeps) == KEEP


def test_a_command_in_the_panel_keeps_a_tab_only_where_the_switch_would_end_it():
    """The shells of a detached session run on, where the service keeps them:
    the tab goes with its command running. One that is closed ends them, and
    so does a detach on a service that keeps none."""
    assert switched(panel_busy=True) == DETACH
    assert switched(panel_busy=True, keeps_shells=False) == KEEP
    assert switched(keeps_shells=False) == DETACH
    closing = (
        {"cli_exited": True}, {"untouched": True}, {"has_pty": False}, {"new_chat": True, "has_pty": False},
    )
    for facts in closing:
        for keeps in (True, False):
            assert switched(panel_busy=True, keeps_shells=keeps, **facts) == KEEP
            assert switched(keeps_shells=keeps, **facts) == CLOSE


def test_what_a_session_is_lent_is_no_reason_to_keep_its_tab():
    """Client access outlives the tab, so the rule does not even ask."""
    import inspect

    assert "lending" not in inspect.signature(switch_fate).parameters


def test_it_keeps_a_new_chat_and_an_ended_session_too():
    for held in ("editor_dirty", "panel_busy", "unsent"):
        assert switched(new_chat=True, has_pty=False, **{held: True}) == KEEP
        assert switched(cli_exited=True, **{held: True}) == KEEP


def test_a_switch_closes_what_runs_nothing():
    assert switched(new_chat=True, has_pty=False) == CLOSE
    assert switched(has_pty=False) == CLOSE
    assert switched(cli_exited=True) == CLOSE


def test_a_switch_closes_a_page_that_is_no_session():
    assert switched(terminal=False, has_pty=False) == CLOSE


def test_a_page_that_is_settling_is_left_alone_whatever_it_is():
    assert switched(settling=True) == KEEP
    assert switched(settling=True, terminal=False) == KEEP
    assert switched(settling=True, new_chat=True, has_pty=False) == KEEP
    assert switched(settling=True, cli_exited=True) == KEEP


def test_a_box_has_text_only_when_something_is_in_it():
    assert not has_text([])
    assert not has_text(["", "  \n\t ", None, 7, ["text"]])
    assert has_text(["", " a word "])


def test_the_module_is_gtk_free():
    import sys

    assert not any(name.startswith("gi.repository.Gtk") for name in sys.modules)
    assert quitrules.__doc__


# -- the dialog's words (should-fix 3) -----------------------------------------------


def test_the_heading_counts_the_agents_not_a_busy_panel():
    from collins.quitrules import quit_heading

    assert quit_heading(1, False) == "1 session keeps running in the Collins service"
    assert quit_heading(3, True) == "3 sessions keep running in the Collins service"
    # A tab busy only in its terminal panel is no session that keeps running.
    assert quit_heading(0, True) == "A command is running in a terminal panel"


def test_the_body_names_a_panels_command_only_when_one_runs():
    from collins.quitrules import quit_body

    facts = {"other_windows": False, "tray_present": True, "first_notice": False}
    quiet = quit_body(panel_busy=False, keeps_shells=False, **facts)
    busy = quit_body(panel_busy=True, keeps_shells=False, **facts)
    assert "terminal panel" not in quiet
    assert "terminal panel" in busy and "Only Keep Running keeps it" in busy
    assert busy.index("terminal panel") < busy.index("Keep Running hides")
    assert quiet.startswith("Quit closes Collins")
    assert quit_body(other_windows=True, panel_busy=False, keeps_shells=False, tray_present=True,
                     first_notice=False).startswith("This window closes")


def test_the_body_says_that_a_kept_panels_command_runs_on():
    from collins.quitrules import quit_body

    facts = {"other_windows": False, "tray_present": True, "first_notice": False}
    kept = quit_body(panel_busy=True, keeps_shells=True, **facts)
    assert ("A command running in a terminal panel keeps running with its session. "
            "Stop Sessions ends it.") in kept
    assert "ends either way" not in kept and "Only Keep Running keeps it" not in kept
    assert kept.index("terminal panel") < kept.index("Keep Running hides")
    # Nothing runs in one: nothing to say, whoever keeps the shells.
    assert quit_body(panel_busy=False, keeps_shells=True, **facts) == quit_body(
        panel_busy=False, keeps_shells=False, **facts
    )


def test_the_restart_body_counts_background_agents_as_surviving():
    """D52 (`KillMode=process`): a service restart ends the foreground
    sessions and leaves the CLI's /bg daemon and its agents running, so the
    dialog's blast radius names them as surviving, never as ending."""
    from collins.quitrules import restart_body

    quiet = restart_body(sessions=0, busy=0, background=0)
    assert quiet.startswith("No session is running.") and "/bg" not in quiet
    assert quiet.endswith("stay while the service restarts.")
    ending = restart_body(sessions=3, busy=1, background=0)
    assert ending.startswith("3 sessions end with it, 1 of them working.") and "/bg" not in ending
    one = restart_body(sessions=3, busy=1, background=1)
    assert "The background (/bg) agent keeps running" in one
    assert one.index("end with it") < one.index("keeps running") < one.index("status icon stay")
    two = restart_body(sessions=0, busy=0, background=2)
    assert "The 2 background (/bg) agents keep running" in two
    assert "end with it" not in two


def test_the_bodys_optional_sentences():
    from collins.quitrules import quit_body

    body = quit_body(other_windows=False, panel_busy=False, keeps_shells=True, tray_present=False,
                     first_notice=True)
    assert "Without a status icon" in body and "status icon leaves with the window" in body
    assert body.index("Without a status icon") < body.index("status icon leaves")
    base = quit_body(other_windows=False, panel_busy=False, keeps_shells=True, tray_present=True,
                     first_notice=False)
    assert "Without a status icon" not in base and "leaves with the window" not in base


def test_the_body_says_what_access_a_quit_ends():
    from collins.quitrules import quit_body

    facts = {"panel_busy": False, "keeps_shells": True, "tray_present": True, "first_notice": False}
    quiet = quit_body(other_windows=False, **facts)
    assert "access" not in quiet and quit_body(other_windows=False, lent=0, **facts) == quiet
    one = quit_body(other_windows=False, lent=1, **facts)
    assert "Quitting ends the access 1 session has to this computer." in one
    many = quit_body(other_windows=False, lent=3, **facts)
    assert "Quitting ends the access 3 sessions have to this computer." in many
    assert many.index("Quitting ends") < many.index("Keep Running hides")
    # With other windows open Collins goes on, and so does the access.
    assert "access" not in quit_body(other_windows=True, lent=3, **facts)


def test_mismatch_over_a_forward_never_offers_restart():
    """Q1 of PR 623's review (ruled 2026-10-29): a service reached over ssh
    that speaks another protocol gets *Connect to This Computer* only,
    whichever side is newer; the body names the connection and the side
    to upgrade."""
    heading, body, choices = quitrules.mismatch_words(remote_name="box", service=1, client=2)
    assert "box" in heading
    assert "upgrade Collins on box" in body and "protocol 1" in body and "protocol 2" in body
    assert [c[0] for c in choices] == [quitrules.MISMATCH_LOCAL]
    assert not any(c[0] == "restart" for c in choices)
    _h, body, choices = quitrules.mismatch_words(remote_name="box", service=3, client=2)
    assert "upgrade Collins here" in body and [c[0] for c in choices] == [quitrules.MISMATCH_LOCAL]
    _h, body, choices = quitrules.mismatch_words(remote_name="box", service=None, client=2)
    assert "protocol ?" in body and "restart" not in [c[0] for c in choices]


def test_an_unreachable_remote_offers_retry_as_the_default():
    """A remote the first connect could not reach: *Connect to This
    Computer*, then *Retry*, the last choice and so the dialog's default;
    the body carries the forward's own word."""
    heading, body, choices = quitrules.unreachable_words(
        remote_name="box", detail="ssh could not connect to box: Permission denied"
    )
    assert heading == "Could not connect to box"
    assert body.startswith("ssh could not connect to box: Permission denied\n\n")
    assert [c[0] for c in choices] == [quitrules.UNREACHABLE_LOCAL, quitrules.UNREACHABLE_RETRY]
    assert choices[-1][2] == "suggested"


def test_connecting_words_name_the_remote_and_its_target():
    heading, body, quit_label = quitrules.connecting_words(
        remote_name="build box", target="collins@build.example.net:2222"
    )
    assert heading == "Connecting to build box"
    assert "collins@build.example.net:2222" in body
    assert quit_label == "Quit"
    assert quitrules.CONNECTING_QUIT == "cancel"
