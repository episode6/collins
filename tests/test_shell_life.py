# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""How long a session's panel shells live, and what finds them again
(`collins.service.panelshells`, `~/specs/collins/panel-shells-survive-detach.md`
§3.1 to §3.4), against real ptys through the loopback.

A shell belongs to its session and a client's page is a view of it: it ends with
its own child or its client's close of it (L1), with its session being stopped
(L2) or put away (L3), and with nothing else (L4), but for one no session could
ever find (L5). `panel.list` names a session's shells, and the service settles
their ordinals."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
import uuid
from dataclasses import replace
from types import SimpleNamespace

import inproc as loopback
import pytest
from test_core import (  # noqa: F401  (fixtures)
    IGNORES_KEYS,
    Client,
    FakeBoxHost,
    away,
    fake_cli,
    forking,
    pump,
    stage_cli,
)
from test_keeper import ENV, KeeperProcess, Sink, kill_child
from test_sandboxgrants import BOX, _call, _plan, _settle, _World

from collins import mcptools, newchat, panelhistory, providers, sandboxplan
from collins.api import protocol
from collins.service import core as core_mod
from collins.service import keeper, panelshells, ptyserver
from collins.service.core import ServiceCore


@pytest.fixture(autouse=True)
def history(tmp_path, monkeypatch):
    monkeypatch.setattr(panelhistory, "_HISTORY_DIR", tmp_path / "panel_history")


@pytest.fixture
def life(away, monkeypatch):  # noqa: F811
    """`away` (a core with a store over staged sessions, a client on it) and
    what the tests below do with a shell."""
    away.shells = []

    def handle(pty: int) -> str:
        return away.core.sessions[pty].handle

    def shell(client=None, attach=True, mark=True, **fields) -> int:
        """A panel shell, attached by the client that opened it, with a line in
        it that its history would show (`mark-42`)."""
        client = client or away.client
        reply = client.request(
            {"t": "spawn", "kind": "shell", "cwd": str(away.tmp), "cols": 80, "rows": 24, **fields}
        )
        pty = reply["pty"]
        away.shells.append(reply)
        if attach:
            client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        if mark:
            client.send_input(pty, b"echo mark-$((40+2))\r")
            assert pump(5, lambda: "mark-42" in away.core.ptys.get(pty).screen.capture_contents())
        return pty

    def other(device="desk"):
        ends = Client()
        return away.server.connect(ends.on_output, ends.on_event, device=device), ends

    def listed(client=None, **by) -> list[int]:
        reply = (client or away.client).request({"t": "panel.list", **by})
        return [entry["pty"] for entry in reply["shells"]]

    def alive(*ptys, seconds=0.6) -> bool:
        pump(seconds)
        return all(pty in away.core.ptys.ptys and away.core.ptys.get(pty).master >= 0 for pty in ptys)

    away.handle, away.shell, away.other, away.listed, away.alive = handle, shell, other, listed, alive
    return away


def saved(session_id: str, ordinal: int = 0) -> str:
    return panelhistory.load(session_id, ordinal) or ""


# -- what ends no shell (L4) -----------------------------------------------------


@pytest.mark.parametrize("leaves", ["detach", "close"])
def test_a_client_that_leaves_ends_no_shell(life, leaves):
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    window, _ends = life.other()
    pty = life.shell(window, history=sid, handle=life.handle(agent))
    window.request({"t": "attach", "pty": agent, "cols": 80, "rows": 24})
    if leaves == "detach":
        window.request({"t": "detach", "pty": pty})
        window.request({"t": "detach", "pty": agent})
    else:
        window.close()
    assert not life.core.ptys.get(pty).attachments
    assert life.alive(pty, agent)
    assert life.core.shells._holds == {}  # its session finds it: no hold either
    # Another client finds it, attaches and types.
    desk, ends = life.other()
    assert life.listed(desk, session=sid) == [pty]
    desk.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    desk.send_input(pty, b"echo again-$((1+1))\r")
    assert pump(5, lambda: b"again-2" in ends.live(pty))


@pytest.mark.parametrize("how", ["exits", "killed"])
def test_an_agent_that_leaves_by_itself_ends_no_shell(life, how):
    """The CLI exits and the shell it was typed into is closed by the service,
    nobody showing it (`close_if_orphan_shell`), or that shell is killed: the
    session was not stopped, whoever looks."""
    sid = life.ids["alpha1"]
    agent = life.run(sid, body="sleep 306")  # found by its name: the service knows it was up
    window, _ends = life.other()
    window.request({"t": "attach", "pty": agent, "cols": 80, "rows": 24})
    pty = life.shell(window, history=sid, handle=life.handle(agent))
    window.close()
    record = life.core.sessions[agent]
    if how == "exits":
        os.killpg(life.core.ptys.get(agent).foreground_pgrp(), signal.SIGKILL)
    else:
        os.kill(life.core.ptys.get(agent).child_pid(), signal.SIGKILL)
    assert life.gone(agent)
    assert record.stopped is False
    assert life.alive(pty)
    assert life.listed(session=sid) == [pty]
    assert saved(sid) == ""  # it runs: nothing of it was written


def test_an_agent_that_leaves_with_its_tab_on_screen_ends_no_shell(life):
    """What the window then does with the tab is a close of its own, of each
    shell (L1): the service ends none for it."""
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    life.client.request({"t": "attach", "pty": agent, "cols": 80, "rows": 24})
    pty = life.shell(history=sid, handle=life.handle(agent))
    os.kill(life.core.ptys.get(agent).child_pid(), signal.SIGKILL)
    assert life.gone(agent)
    assert life.alive(pty)
    life.client.request({"t": "close", "pty": pty, "mode": "kill"})
    assert life.gone(pty) and "mark-42" in saved(sid)


def test_a_restart_in_the_same_pty_ends_no_shell(life):
    """*Restart to enable* and *Restart to apply* exit the CLI and resume it in
    the same pty: nobody stopped the session."""
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    pty = life.shell(history=sid, handle=life.handle(agent))
    record = life.core.sessions[agent]
    first = life.core.ptys.get(agent).foreground_pgrp()
    assert record.session.restart_reach(False)
    assert pump(
        10,
        lambda: life.core.ptys.get(agent).has_running_command()
        and life.core.ptys.get(agent).foreground_pgrp() != first,
    )
    assert record.stopped is False
    assert life.alive(pty, agent)
    assert life.core.ptys.get(pty).owner == agent
    # And the restarted one leaving by itself still ends none.
    os.kill(life.core.ptys.get(agent).child_pid(), signal.SIGKILL)
    assert life.gone(agent) and life.alive(pty)


def test_a_close_the_service_asks_for_itself_is_nobody_stopping_the_session(life):
    """`ServiceCore.ask` (start_session ends a launch that failed) is no
    client's close."""
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    pty = life.shell(history=sid, handle=life.handle(agent))
    life.core.ask({"t": "close", "pty": agent, "mode": "kill"})
    assert life.gone(agent)
    assert life.alive(pty)


def test_a_shell_that_names_only_its_session_is_filed_under_its_id(life, short_hold):
    """A client that spawns with a `handle` and no `history`, in a session that
    has its id by then: `rekey` came before it, so the spawn files it. Found by
    its agent's pty alone it would be nobody's once that agent left by itself,
    and closed after the hold."""
    sid = life.ids["alpha1"]
    first = life.run(sid)
    filed = life.shell(history=sid, handle=life.handle(first))
    pty = life.shell(handle=life.handle(first), attach=False, mark=False)
    shell = life.core.ptys.get(pty)
    assert shell.history == sid and shell.ordinal == 1  # told apart from the other
    assert life.shells[-1]["ordinal"] == 1
    row = life.state.get_ptys(life.core.app_id)[pty]
    assert row["history"] == sid and row["ordinal"] == 1
    assert life.listed(session=sid) == life.listed(pty=first) == [filed, pty]
    os.kill(life.core.ptys.get(first).child_pid(), signal.SIGKILL)
    assert life.gone(first)
    assert life.core.shells._holds == {}
    assert life.alive(pty, seconds=1.0)  # past the hold
    assert life.listed(session=sid) == [filed, pty]
    second = life.run(sid, body="exec sleep 301")
    assert shell.owner == second


def test_a_shell_of_a_session_with_no_id_yet_is_filed_under_nothing(life):
    agent = life.run()
    pty = life.shell(handle=life.handle(agent))
    assert life.core.ptys.get(pty).history is None
    assert life.listed(pty=agent) == [pty]


def test_a_close_called_off_stops_nothing(life, monkeypatch):
    """A client asks for a close and then calls it off (`close.end` on a pty
    still open: a handoff that did not take, say): the session runs on, and
    its agent leaving by itself later ends no shell. A second close counts
    again."""
    sid = life.ids["alpha1"]
    agent = life.run(sid, body=IGNORES_KEYS)
    pty = life.shell(history=sid, handle=life.handle(agent))
    record = life.core.sessions[agent]
    life.client.request({"t": "close", "pty": agent, "mode": "background", "text": "\x03\x03"})
    assert record.stopped is True and record.session.closing
    life.client.request({"t": "close.end", "pty": agent})
    assert record.stopped is False and not record.session.closing
    os.kill(life.core.ptys.get(agent).child_pid(), signal.SIGKILL)
    assert life.gone(agent) and life.alive(pty)
    again = life.run(sid, body="exec sleep 301")
    life.client.request({"t": "close", "pty": again, "mode": "exit", "text": "\x03\x03"})
    life.client.request({"t": "close.end", "pty": again})
    life.client.request({"t": "close", "pty": again, "mode": "kill"})
    assert life.gone(again) and life.gone(pty)


def test_the_close_poll_ended_after_the_kill_takes_nothing_back(life):
    """A closing page sends both, on two channels: whichever lands first, a pty
    that is hung up was stopped."""
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    pty = life.shell(history=sid, handle=life.handle(agent))
    record = life.core.sessions[agent]
    life.client.request({"t": "close", "pty": agent, "mode": "kill"})
    assert agent in life.core.ptys.ptys and life.core.ptys.get(agent).master < 0  # not reaped yet
    life.client.request({"t": "close.end", "pty": agent})
    assert record.stopped is True
    assert life.gone(agent) and life.gone(pty)


def test_no_close_called_off_keeps_the_shells_of_a_session_put_away(life):
    sid = life.ids["alpha1"]
    agent = life.run(sid, body=IGNORES_KEYS)
    pty = life.shell(history=sid, handle=life.handle(agent))
    record = life.core.sessions[agent]
    life.archive(sid)
    assert agent in life.core.ptys.ptys and record.put_away
    life.client.request({"t": "close.end", "pty": agent})
    assert record.stopped is True
    life.client.request({"t": "close", "pty": agent, "mode": "kill"})
    assert life.gone(agent) and life.gone(pty)


# -- a session that is stopped (L2) ------------------------------------------------


@pytest.mark.parametrize(
    "close",
    [
        {"mode": "exit"},
        {"mode": "background", "text": "\x03\x03"},
        {"mode": "kill"},
        {"mode": "exit", "force": True},
    ],
    ids=["exit", "background", "kill", "force"],
)
def test_a_clients_close_ends_the_shells_once_the_agent_has_gone(life, monkeypatch, close):
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    filed = life.shell(history=sid, handle=life.handle(agent))
    # One its pages never filed: it is the agent pty's all the same.
    unfiled = life.shell(handle=life.handle(agent))
    # Another session's, and one of nobody's.
    others = life.run(life.ids["beta1"], body="exec sleep 301", cwd="beta")
    kept = life.shell(history=life.ids["beta1"], handle=life.handle(others))
    stray = life.shell()
    ends, order = life.core.ptys.close, []

    def close_pty(pty_id):
        order.append((pty_id, agent in life.core.ptys.ptys and not life.core.ptys.get(agent)._finished))
        return ends(pty_id)

    monkeypatch.setattr(life.core.ptys, "close", close_pty)
    life.client.request({"t": "close", "pty": agent, **close})
    assert life.gone(agent) and life.gone(filed) and life.gone(unfiled)
    # Neither was asked to go before the agent's own pty had.
    assert [seen for pty_id, seen in order if pty_id in (filed, unfiled)] == [False, False]
    assert "mark-42" in saved(sid)
    assert life.alive(kept, stray, others)


def test_a_close_whose_budget_runs_out_ends_the_shells_too(life, monkeypatch):
    from collins.service import session as session_mod

    monkeypatch.setattr(session_mod, "EXIT_FORCE_TICKS", 2)
    monkeypatch.setattr(session_mod, "EXIT_NUDGE_TICKS", ())
    sid = life.ids["alpha1"]
    agent = life.run(sid, body=IGNORES_KEYS)
    pty = life.shell(history=sid, handle=life.handle(agent))
    life.client.request({"t": "close", "pty": agent, "mode": "exit"})
    assert pty in life.core.ptys.ptys
    assert life.gone(agent) and life.gone(pty)
    assert "mark-42" in saved(sid)


@pytest.mark.parametrize("fails", ["feed", "activity", "background"])
def test_a_stopped_sessions_shells_end_whatever_else_its_exit_does(life, monkeypatch, fails):
    """The exit tells the rows, the tracker and the background agents of it: one
    of them failing leaves no shell behind, which nothing
    would ever end."""
    def broken(*_args):
        raise RuntimeError("no")

    sid = life.ids["alpha1"]
    agent = life.run(sid)
    pty = life.shell(history=sid, handle=life.handle(agent))
    name = {"activity": "ended", "background": "session_ended"}.get(fails)
    with monkeypatch.context() as patched:
        if name is None:
            patched.setattr(life.core.feed, "refresh_running", broken)
        else:
            patched.setattr(life.core, fails, SimpleNamespace(**{name: broken}))
        # Marked and hung up, so that nothing but the exit is under test.
        life.core.sessions[agent].stopped = True
        life.core.ptys.close(agent)
        assert life.gone(agent) and life.gone(pty)


def test_a_close_that_is_refused_stops_nothing(life, monkeypatch):
    """The agent of a session that could not be handed over runs on, and so
    does what it is asked to do later by itself."""
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    pty = life.shell(history=sid, handle=life.handle(agent))
    record = life.core.sessions[agent]
    monkeypatch.setattr(record.session.provider, "background_exit", lambda self: "")
    with pytest.raises(loopback.RequestRefused):
        life.client.request({"t": "close", "pty": agent, "mode": "background"})
    assert record.stopped is False
    os.kill(life.core.ptys.get(agent).child_pid(), signal.SIGKILL)
    assert life.gone(agent) and life.alive(pty)


def test_the_last_word_of_a_stopped_sessions_shell_survives_its_windows_save(life):
    """The window saves its shells' text as it hears that the agent has gone,
    and by then the service has closed them: a pty that has just ended is not
    read as one with nothing in it (`PanelShells.last_text`). The file of one
    whose page was closed for good is still cleared."""
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    first = life.shell(history=sid, handle=life.handle(agent))
    second = life.shell(history=sid, handle=life.handle(agent), ordinal=1)
    life.client.request({"t": "close", "pty": agent, "mode": "kill"})
    assert life.gone(agent) and life.gone(first) and life.gone(second)
    shells = [{"ordinal": 0, "pty": first}, {"ordinal": 1, "pty": second}]
    life.client.request({"t": "panel.history", "key": sid, "shells": shells})
    assert "mark-42" in saved(sid, 0) and "mark-42" in saved(sid, 1)
    # Under another ordinal than the one it was written at, as well.
    life.client.request({"t": "panel.history", "key": sid, "shells": [{"ordinal": 3, "pty": first}]})
    assert panelhistory.ordinals(sid) == [3] and "mark-42" in saved(sid, 3)
    third = life.shell(history=sid)
    life.client.request({"t": "panel.key", "pty": third, "history": None})
    life.client.request({"t": "close", "pty": third, "mode": "kill"})
    assert life.gone(third)
    life.client.request({"t": "panel.history", "key": sid, "shells": [{"ordinal": 3, "pty": third}]})
    assert panelhistory.ordinals(sid) == []


def test_only_the_last_shells_ends_are_remembered(life, monkeypatch):
    monkeypatch.setattr(panelshells, "ENDED_MAX", 2)
    sid = life.ids["alpha1"]
    ptys = [life.shell(history=sid, ordinal=n + 1, attach=False, mark=False) for n in range(3)]
    for pty in ptys:
        life.client.request({"t": "close", "pty": pty, "mode": "kill"})
        assert life.gone(pty)
    assert list(life.core.shells._ended) == ptys[1:]


# -- a session that is put away (L3) -----------------------------------------------


def put_away(life, how: str, sid: str) -> None:
    if how == "archive":
        life.archive(sid)
    elif how == "archive-project":
        life.client.request({"t": "store.archive-project", "project": "alpha", "archived": True})
    elif how == "trash":
        assert life.trash(sid) == {}
    else:
        life.client.request({"t": "store.delete", "session": sid})


@pytest.mark.parametrize("running", [True, False], ids=["running", "not running"])
@pytest.mark.parametrize("how", ["archive", "archive-project", "trash", "delete"])
def test_putting_a_session_away_ends_its_shells(life, how, running):
    sid, beta = life.ids["alpha1"], life.ids["beta1"]
    agent = life.run(sid) if running else None
    fields = {"handle": life.handle(agent)} if running else {}
    pty = life.shell(history=sid, **fields)
    kept = life.shell(history=beta)
    put_away(life, how, sid)
    if how in ("trash", "delete"):
        # The reply waits for its shells as it does for its agent: their last
        # word is a file of the session's.
        assert pty not in life.core.ptys.ptys and agent not in life.core.ptys.ptys
        assert life.path(sid) is None
    assert life.gone(pty)
    assert agent is None or life.gone(agent)
    assert life.alive(kept)


@pytest.mark.parametrize("named", [True, False], ids=["its panel", "only filed under it"])
def test_the_shells_of_a_running_session_put_away_go_after_its_agent(life, named):
    """So that whoever shows them hears of the agent's exit first, as when a
    session is stopped: by the agent's pty or by the session's id alone."""
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    fields = {"handle": life.handle(agent)} if named else {}
    pty = life.shell(history=sid, **fields)
    life.archive(sid)
    assert life.core.ptys.get(pty).master >= 0  # nothing closed it yet
    assert life.gone(agent) and life.gone(pty)


def test_an_archived_sessions_restore_ends_nothing(life):
    sid = life.ids["alpha1"]
    pty = life.shell(history=sid)
    life.archive(sid, archived=False)
    life.client.request({"t": "store.archive-project", "project": "alpha", "archived": False})
    assert life.alive(pty)


def test_a_row_put_away_ends_the_shells_of_the_ids_it_speaks_for(life):
    """The ids `session_ptys` goes by: the row's own and those it was continued
    under that have no row of their own."""
    a, b, stub = life.ids["alpha1"], life.ids["alpha2"], str(uuid.uuid4())
    life.state.forward_session(a, b)
    life.state.forward_session(b, stub)
    on_a, on_b, on_stub = (life.shell(history=sid) for sid in (a, b, stub))
    life.archive(a)
    assert life.gone(on_a) and life.alive(on_b, on_stub)
    life.archive(b)
    assert life.gone(on_b) and life.gone(on_stub)


def test_a_shell_of_a_session_with_no_record_is_not_left_to_the_bound(life):
    """An agent pty the service has no session for (one whose adoption failed)
    is closed at once, and marks nothing: its shells go at once too."""
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    pty = life.shell(history=sid, handle=life.handle(agent))
    life.core.sessions.pop(agent)
    life.core.ptys.get(agent).session = sid
    life.core.end_sessions([agent], sessions=[sid])
    assert life.gone(pty, 3) and life.gone(agent, 3)


# -- a resume takes them over -------------------------------------------------------


def test_a_resume_finds_the_shells_its_last_agent_left(life):
    life.core.start_tools()
    sid = life.ids["alpha1"]
    first = life.run(sid)
    pty = life.shell(history=sid, handle=life.handle(first))
    os.kill(life.core.ptys.get(first).child_pid(), signal.SIGKILL)
    assert life.gone(first)
    assert life.listed(session=sid) == [pty]
    assert life.core.tools.find_shell_owner(life.core.ptys.get(pty).child_pid()) is None  # nobody's now
    second = life.run(sid, body="exec sleep 301")
    shell = life.core.ptys.get(pty)
    assert shell.owner == second and shell.handle == life.handle(second)
    owner = life.core.tools.find_shell_owner(shell.child_pid())
    assert owner is life.core.sessions[second].session
    assert life.state.get_ptys(life.core.app_id)[pty]["owner"] == second
    assert life.listed(session=sid) == life.listed(pty=second) == [pty]
    life.client.request({"t": "close", "pty": second, "mode": "kill"})
    assert life.gone(second) and life.gone(pty)


def test_a_fork_takes_nothing_of_its_origins(life):
    """One of a CLI with no `--session-id`, which wears its origin's id."""
    sid = life.ids["alpha1"]
    pty = life.shell(history=sid)
    fork = life.run(sid, fork=True)
    assert life.core.ptys.get(pty).owner is None
    assert life.listed(pty=fork) == []
    life.client.request({"t": "close", "pty": fork, "mode": "kill"})
    assert life.gone(fork) and life.alive(pty)


def test_a_fork_under_an_id_of_its_own_takes_nothing_either(life, forking):  # noqa: F811
    """Its launch names the origin too (`Session.fork_of`), which may run
    meanwhile: the origin's shell stays the origin's, through the fork's start,
    its first prompt and its end."""
    sid = life.write(life.tmp / "alpha")
    origin = life.run(sid)
    pty = life.shell(history=sid, handle=life.handle(origin))
    fork = forking.fork(sid)
    mine = life.shell(handle=life.handle(fork))
    own = forking.prompt(fork)
    assert own != sid
    assert life.core.ptys.get(pty).owner == origin and life.core.ptys.get(mine).owner == fork
    assert life.listed(session=sid) == life.listed(pty=origin) == [pty]
    assert life.listed(session=own) == life.listed(pty=fork) == [mine]
    life.client.request({"t": "close", "pty": fork, "mode": "kill"})
    assert life.gone(fork) and life.gone(mine) and life.alive(pty, origin)


def test_a_continue_that_binds_an_old_session_takes_its_shells(life):
    sid = life.ids["alpha1"]
    pty = life.shell(history=sid)
    agent = life.run(continue_recent=True)
    mine = life.shell(handle=life.handle(agent))
    assert life.core.ptys.get(pty).ordinal == life.core.ptys.get(mine).ordinal == 0
    record = life.core.sessions[agent]
    record.session.session_id = sid
    record.session_resolved(sid)
    assert life.core.ptys.get(pty).owner == agent
    # The two are one session's now: told apart, and the row says so.
    assert life.listed(session=sid) == [pty, mine]
    assert life.core.ptys.get(mine).ordinal == 1 and life.core.ptys.get(mine).history == sid
    row = life.state.get_ptys(life.core.app_id)[mine]
    assert row["ordinal"] == 1 and row["history"] == sid


def test_a_shell_that_cannot_be_taken_over_costs_no_launch(life, monkeypatch):
    def fail(*_args):
        raise RuntimeError("no")

    monkeypatch.setattr(life.core.shells, "take_over", fail)
    agent = life.run(life.ids["alpha1"])
    assert life.alive(agent)


def test_a_resume_over_a_shell_alone_keeps_or_ends_them_by_what_was_asked(life, monkeypatch):
    """The CLI left and the shell it was typed into is still there as the
    session is resumed: the resume closes that pty and takes the session's
    shells, unless a client had closed it and they were to go with it."""
    from collins.service import hosting

    monkeypatch.setattr(hosting, "ATTACH_WAIT_S", 600.0)
    kept_sid, stopped_sid = life.ids["alpha1"], life.ids["alpha2"]
    left = life.run(kept_sid, up=False)
    kept = life.shell(history=kept_sid, handle=life.handle(left))
    second = life.run(kept_sid)
    assert life.gone(left) and life.alive(kept, second)
    assert life.core.ptys.get(kept).owner == second

    stopped = life.run(stopped_sid, body="exec sleep 302", up=False)
    ended = life.shell(history=stopped_sid, handle=life.handle(stopped))
    life.core.sessions[stopped].stopped = True  # its close has not ended it yet
    third = life.run(stopped_sid, body="exec sleep 303")
    assert life.gone(stopped) and life.gone(ended) and life.alive(third)


def test_a_late_exit_ends_no_shell_of_the_agent_that_took_over(life):
    """A shell of the session's next agent is that one's, though the exit of
    the one before, which was stopped, comes after it was opened."""
    sid = life.ids["alpha1"]
    first = life.run(sid)
    second = life.run(life.ids["alpha2"], body="exec sleep 301")
    pty = life.shell(history=sid, handle=life.handle(second))
    life.client.request({"t": "close", "pty": first, "mode": "kill"})
    assert life.gone(first) and life.alive(pty, second)


# -- a shell no session could find (L5) ----------------------------------------------


@pytest.fixture
def short_hold(monkeypatch):
    monkeypatch.setattr(panelshells, "SHELL_ORPHAN_HOLD_S", 0.4)


def test_the_hold_is_a_day_long():
    assert panelshells.SHELL_ORPHAN_HOLD_S == 24 * 60 * 60


@pytest.mark.parametrize("filed", ["under nothing", "under a draft"])
def test_a_shell_nobody_could_find_is_closed_after_its_hold(life, short_hold, filed):
    """A new-chat screen's whose window died before Send: the key it has, a
    draft's, is no session's."""
    draft = newchat.new_draft_id()
    window, _ends = life.other()
    pty = life.shell(window, **({"history": draft} if filed == "under a draft" else {}))
    assert life.alive(pty, seconds=0.8)  # shown: no hold
    window.close()
    assert life.alive(pty, seconds=0.1)
    assert life.gone(pty, 3)
    # Written nowhere: the draft may have been opened again, with another shell.
    assert panelhistory.ordinals(draft) == []


def test_an_attach_calls_the_hold_off_and_the_next_detach_begins_another(life, short_hold):
    window, _ends = life.other()
    pty = life.shell(window)
    window.close()
    assert pump(0.1, lambda: pty in life.core.shells._holds)
    life.client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert life.core.shells._holds == {}
    assert life.alive(pty, seconds=0.8)
    life.client.request({"t": "detach", "pty": pty})
    assert life.gone(pty, 3)


def test_a_shell_whose_session_is_known_after_all_loses_its_hold(life, short_hold):
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    by_key, by_owner, by_neither = (life.shell(attach=False, mark=False) for _ in range(3))
    assert set(life.core.shells._holds) == {by_key, by_owner, by_neither}
    life.client.request({"t": "panel.key", "pty": by_key, "history": sid})
    life.client.request({"t": "panel.key", "pty": by_owner, "history": None, "handle": life.handle(agent)})
    life.client.request({"t": "panel.key", "pty": by_neither, "history": None, "handle": "nobody"})
    assert set(life.core.shells._holds) == {by_neither}
    assert life.gone(by_neither, 3) and life.alive(by_key, by_owner)


def test_a_shell_only_its_agents_pty_could_find_gets_the_hold_as_that_goes(life, short_hold):
    """A new session's whose agent left before it had an id: no resume ever
    names it."""
    agent = life.run()
    pty = life.shell(handle=life.handle(agent), attach=False)
    shown = life.shell(handle=life.handle(agent))
    assert life.core.shells._holds == {}
    os.kill(life.core.ptys.get(agent).child_pid(), signal.SIGKILL)
    assert life.gone(agent)
    assert life.gone(pty, 3)
    assert life.alive(shown)


def test_a_stopping_service_drops_its_holds(life):
    pty = life.shell(attach=False, mark=False)
    assert pty in life.core.shells._holds
    life.core.shells.stop()
    assert life.core.shells._holds == {}


# -- under the keeper ------------------------------------------------------------------


@pytest.fixture
def kept_app(app_state, tmp_path, monkeypatch):
    """Two services in turn over one keeper and one state."""
    runtime = tempfile.mkdtemp(prefix="ck-")
    proc = KeeperProcess(runtime)
    state = app_state.AppState()
    app = "com.example.Shells"
    made = []

    def service() -> ServiceCore:
        core = ServiceCore(state=state, state_dir=tmp_path / "pty", app_id=app)
        core.attach_keeper(proc.client())
        made.append(core)
        return core

    service.state, service.app = state, app
    children = []
    service.child = lambda core, pty_id: children.append(core.ptys.get(pty_id).pid) or children[-1]
    yield service
    for pid in children:
        kill_child(pid)
    pump(0.2)
    proc.close()
    import shutil

    shutil.rmtree(runtime, ignore_errors=True)


def test_an_adoption_ends_no_shell_and_judges_each(kept_app, tmp_path, monkeypatch):
    """A restarted service has every shell the last one had. One whose session
    is known, or whose agent came back too, is left alone; one nobody could
    find gets its hold; and one the state has no row for, which may be an
    agent, is never ended for it, by this service or by the next."""
    monkeypatch.setattr(panelshells, "SHELL_ORPHAN_HOLD_S", 0.4)
    first = kept_app()
    sid = str(uuid.uuid4())

    def spawn(kind="shell", **fields) -> int:
        pty_id = first.ptys.spawn(kind, ["sleep", "312"], str(tmp_path), ENV, 80, 24, **fields)
        kept_app.child(first, pty_id)
        return pty_id

    agent = spawn("agent", session=str(uuid.uuid4()))
    filed = spawn(history=sid, ordinal=2)
    owned = spawn(owner=agent, ordinal=1)
    nobodys = spawn()
    left = spawn(owner=9999)
    lost = spawn("agent", session="lost")
    pids = {pty_id: first.ptys.get(pty_id).pid for pty_id in (filed, owned, nobodys, left, lost)}
    first.ptys.suspend()
    kept_app.state.remove_pty(kept_app.app, lost)

    second = kept_app()
    assert sorted(second.adopt_ptys()) == sorted([agent, *pids])
    assert set(second.shells._holds) == {nobodys, left}
    assert [pty.id for pty in second.shells.listed(session_id=sid)] == [filed]
    # Its ordinal was in its row, though it was filed under no key yet.
    assert [(pty.id, pty.ordinal) for pty in second.shells.listed(agent=agent)] == [(owned, 1)]
    assert pump(5, lambda: nobodys not in second.ptys.ptys and left not in second.ptys.ptys)
    assert second.ptys.get(lost).unrecorded and keeper.pid_alive(pids[lost])
    second.ptys.suspend()
    second.shells.stop()

    third = kept_app()
    third.adopt_ptys()
    assert third.shells._holds == {}
    pump(0.8)
    assert third.ptys.get(lost).unrecorded and keeper.pid_alive(pids[lost])
    # Attached and left again, as any client may: still nothing ends it.
    sink = Sink()
    third.ptys.attach(lost, sink, 80, 24)
    third.ptys.detach(lost, sink)
    assert third.shells._holds == {}
    assert all(keeper.pid_alive(pids[pty_id]) for pty_id in (filed, owned, lost))
    third.ptys.suspend()


def stopped_with_quick_shells(kept_app, tmp_path, monkeypatch):
    """An agent and two shells that end inside the agent's exit as it is
    stopped: ``(core, agent, shells, sink on all three, what the keeper said)``."""
    core = kept_app()

    def spawn(kind, **fields) -> int:
        pty_id = core.ptys.spawn(kind, ["sleep", "314"], str(tmp_path), ENV, 80, 24, **fields)
        kept_app.child(core, pty_id)
        return pty_id

    agent = spawn("agent")
    shells = [spawn("shell", owner=agent, ordinal=n) for n in (0, 1)]
    sink = Sink()
    for pty_id in (agent, *shells):
        core.ptys.attach(pty_id, sink, 80, 24)
    reap, hook, inside = core.ptys.keeper.reap, core.ptys._on_exit, []

    def reap_quickly(pty_id, wait=0):
        """The shell dies of its SIGHUP before the keeper is asked."""
        status, alive = reap(pty_id, wait=2 if pty_id in shells else wait)
        inside.append((pty_id, alive, agent in core.ptys.ptys))
        return status, alive

    def stopped(pty):
        hook(pty)
        if pty.id == agent:
            core.shells.agent_exited(pty, None, stopped=True)

    monkeypatch.setattr(core.ptys.keeper, "reap", reap_quickly)
    monkeypatch.setattr(core.ptys, "_on_exit", stopped)
    return core, agent, shells, sink, inside


def told_exits(sink) -> list[int]:
    return [event["pty"] for event in sink.events if event["t"] == "pty-exited"]


def test_a_stopped_agents_exit_is_told_before_its_shells(kept_app, tmp_path, monkeypatch):
    """The keeper can have a shell's end at once, in the middle of its agent's.
    A client told of the shell first closes its page, and the tab's saved layout
    loses it."""
    core, agent, shells, sink, inside = stopped_with_quick_shells(kept_app, tmp_path, monkeypatch)
    core.ptys.close(agent)
    assert pump(8, lambda: not core.ptys.ptys)
    assert [entry for entry in inside if entry[0] in shells] == [(n, False, True) for n in shells]
    assert told_exits(sink) == [agent, *shells]


def test_a_shell_that_cannot_be_finished_keeps_no_other_waiting(kept_app, tmp_path, monkeypatch, caplog):
    """Of two that ended during their agent's exit, the first one's finish
    fails: the second is finished all the same, in the same turn and not by a
    timer that happens to run."""
    monkeypatch.setattr(ptyserver, "EOF_AFTER_REAP_MS", 2000)
    core, agent, shells, sink, _inside = stopped_with_quick_shells(kept_app, tmp_path, monkeypatch)
    finish_now, failed = core.ptys._finish_now, []

    def fails_once(pty):
        if pty.id == shells[0] and not failed:
            failed.append(pty.id)
            raise RuntimeError("no finish")
        finish_now(pty)

    monkeypatch.setattr(core.ptys, "_finish_now", fails_once)
    core.ptys.close(agent)
    assert pump(8, lambda: failed)
    assert list(core.ptys.ptys) == [shells[0]]
    assert told_exits(sink) == [agent, shells[1]]
    assert f"pty {shells[0]}: finishing it after another's exit failed" in caplog.text
    assert pump(8, lambda: not core.ptys.ptys)  # its own timer has it in the end


def test_a_shell_re_filed_is_found_by_the_next_service(kept_app, tmp_path):
    """The key a session's resolve or a `panel.key` gave it is in its row."""
    first = kept_app()
    sid = str(uuid.uuid4())
    pty_id = first.ptys.spawn("shell", ["sleep", "313"], str(tmp_path), ENV, 80, 24, owner=77)
    kept_app.child(first, pty_id)
    first.shells.file(first.ptys.get(pty_id), sid)
    first.ptys.suspend()
    second = kept_app()
    assert second.adopt_ptys() == [pty_id]
    assert [pty.id for pty in second.shells.listed(session_id=sid)] == [pty_id]
    assert second.shells._holds == {}
    second.ptys.suspend()


def test_an_unread_keeper_touches_no_shell(app_state, tmp_path, monkeypatch):
    monkeypatch.setattr(panelshells, "SHELL_ORPHAN_HOLD_S", 0.05)
    state, app = app_state.AppState(), "com.example.Unread"
    row = {"kind": "shell", "cwd": "/tmp", "cols": 80, "rows": 24}
    state.set_pty(app, 5, dict(row))

    class Unreadable:
        connected = True
        pid = 4242
        socket_path = "/nonexistent"

        def list(self, with_fds=True):
            raise keeper.KeeperError(74, "the keeper's list and its fds differ")

        def close(self):
            pass

    core = ServiceCore(state=state, state_dir=tmp_path / "pty", app_id=app)
    core.attach_keeper(Unreadable())
    assert core.adopt_ptys() == [] and core.keeper_unread is True
    assert core.shells._holds == {}
    pump(0.2)
    assert state.get_ptys(app) == {5: row}


# -- panel.list ----------------------------------------------------------------------------


def test_a_sessions_shells_are_listed_by_its_id_and_by_its_pty(life):
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    second = life.shell(history=sid, ordinal=5)
    first = life.shell(handle=life.handle(agent), ordinal=3)
    life.shell(history=life.ids["alpha2"])
    reply = life.client.request({"t": "panel.list", "session": sid})
    assert reply["shells"] == life.client.request({"t": "panel.list", "pty": agent})["shells"]
    assert [(e["pty"], e["ordinal"]) for e in reply["shells"]] == [(first, 3), (second, 5)]
    assert reply["shells"][0] == {
        "pty": first, "ordinal": 3, "sandboxed": False, "cwd": str(life.tmp), "cols": 80, "rows": 24,
        "running_command": False,
    }
    life.client.send_input(first, b"exec sleep 304\r")
    life.client.send_input(second, b"sleep 305\r")

    def running() -> list[bool]:
        shells = life.client.request({"t": "panel.list", "pty": agent})["shells"]
        return [entry["running_command"] for entry in shells]

    assert pump(5, lambda: running() == [False, True])


def test_an_unknown_session_has_no_shells_and_a_shells_pty_is_refused(life):
    pty = life.shell(history=life.ids["alpha1"])
    assert life.listed(session=str(uuid.uuid4())) == []
    assert life.listed(pty=4242) == []
    with pytest.raises(loopback.RequestRefused) as refused:
        life.listed(pty=pty)
    assert refused.value.error == protocol.ERROR_REFUSED
    with pytest.raises(loopback.RequestRefused) as invalid:
        life.listed(session=life.ids["alpha1"], pty=pty)
    assert invalid.value.error == protocol.ERROR_INVALID
    neither = protocol.validate({"t": "panel.list", "id": 7}, protocol.CLIENT)
    assert neither.error == protocol.ERROR_INVALID


def test_the_list_is_bounded_and_keeps_the_lowest_ordinals(life, monkeypatch):
    monkeypatch.setattr(protocol, "PANEL_SHELLS_MAX", 2)
    sid = life.ids["alpha1"]
    by_ordinal = {n: life.shell(history=sid, ordinal=n, attach=False, mark=False) for n in (4, 2, 7, 1)}
    assert life.listed(session=sid) == [by_ordinal[1], by_ordinal[2]]


def test_a_shell_being_closed_is_not_listed(life):
    sid = life.ids["alpha1"]
    pty = life.shell(history=sid)
    life.client.request({"t": "close", "pty": pty, "mode": "kill"})
    assert life.listed(session=sid) == []


def test_a_sandboxed_shell_says_so_and_holds_its_box(life, monkeypatch, tmp_path):
    """It runs on in the box its agent was started in: that box is not removed
    under it as the agent leaves, and is once it has gone, unless a session
    names it."""
    calls = []

    class Host(FakeBoxHost):
        def __init__(self):
            super().__init__()
            self.holds = []

        def hold(self, box):
            self.holds.append(box)

        def release(self, box):
            self.holds.remove(box)

        def held(self, box):
            return box in self.holds

        def forget_box(self, box):
            calls.append(box)

    host = life.core.sandbox_host = Host()
    plan = tmp_path / "plan.json"
    plan.write_text("{}")
    monkeypatch.setattr(life.core, "_sandbox_plan", {"box-1": str(plan), "box-2": str(plan)}.get)
    monkeypatch.setattr(providers, "sandboxed_shell_argv", lambda plan, shell: ["/bin/sh"])
    monkeypatch.setattr(core_mod.sandboxplan, "load_plan", lambda path: None)
    named = {"box-2": life.ids["alpha2"]}
    monkeypatch.setattr(life.core, "session_for_box", named.get)
    sid = life.ids["alpha1"]
    one, two, other = (
        life.shell(history=sid, sandbox=True, sandbox_box=box) for box in ("box-1", "box-1", "box-2")
    )
    entries = life.client.request({"t": "panel.list", "session": sid})["shells"]
    assert [entry["sandboxed"] for entry in entries] == [True, True, True]
    assert host.holds == ["box-1", "box-1", "box-2"]
    for pty in (one, other):
        life.client.request({"t": "close", "pty": pty, "mode": "kill"})
        assert life.gone(pty)
    assert host.holds == ["box-1"] and calls == []
    life.client.request({"t": "close", "pty": two, "mode": "kill"})
    assert life.gone(two)
    assert host.holds == [] and calls == ["box-1"]


@pytest.mark.parametrize("named", [True, False], ids=["a session's box", "nobody's box"])
def test_a_sandboxed_shell_whose_agent_left_runs_on_in_its_box(life, tmp_path, monkeypatch, named):
    """With the real host and the real live grants over a pretend bindfs (no
    test here may mount one): the plan file goes with the agent, and what it
    was allowed while it ran is unmounted, so the shell's box is left with no
    mount in it and nothing makes one there. The box stays for as long as the
    shell runs in it, then goes with it unless a session names it."""
    monkeypatch.setenv("COLLINS_SANDBOX_ROOT", str(life.tmp / "boxes"))
    monkeypatch.setattr(providers, "sandboxed_shell_argv", lambda plan, shell: ["/bin/sh"])
    sid, allowed = life.ids["alpha1"], life.tmp / "lib"
    allowed.mkdir()
    agent = life.run(sid)
    record, core = life.core.sessions[agent], life.core
    host = core.sandbox_host = sandboxplan.SandboxHost("com.example.Boxed", life.state)
    world = _World(life.tmp, life.state)
    grants = core.sandbox_grants = world.grants(host)
    try:
        plan = tmp_path / "plan.json"
        plan.write_text(json.dumps(_plan(life.tmp, life.tmp)))
        record.session.sandbox_box, record.session.sandbox_plan_path = BOX, str(plan)
        host.hold(BOX)
        if named:
            life.state.set_sandboxed(sid, True, box=BOX)
        grants.register(sandboxplan.load_plan(str(plan)))
        life.state.set_sandbox_grants(BOX, [str(allowed)])
        _call(grants.allow, BOX, str(allowed))
        assert grants.live_paths(BOX) == [str(allowed)] and len(world.table.points()) == 1
        pty = life.shell(history=sid, handle=record.handle, sandbox=True, sandbox_box=BOX)

        os.kill(core.ptys.get(agent).child_pid(), signal.SIGKILL)
        assert life.gone(agent) and life.alive(pty)
        _settle(grants)
        assert not plan.exists()
        assert world.table.points() == [] and all(proc.poll() is not None for proc in world.procs)
        assert not grants.registered(BOX)
        _call(grants.allow, BOX, str(allowed))
        assert world.table.points() == []
        assert host.held(BOX) and os.path.isdir(sandboxplan.box_dir(BOX))
        assert core.shells.of_session({sid}) == [core.ptys.get(pty)]

        life.client.request({"t": "close", "pty": pty, "mode": "kill"})
        assert life.gone(pty) and not host.held(BOX)
        removed = pump(1 if named else 5, lambda: not os.path.isdir(sandboxplan.box_dir(BOX)))
        assert removed is not named
    finally:
        grants.shutdown()
        core.sandbox_grants = None


def test_a_sandboxed_shell_whose_plan_is_gone_is_adopted_in_its_box(kept_app, tmp_path, monkeypatch):
    """Its agent left, its plan file with it, and then the service was started
    again. The row still names the plan, which nothing reads: the shell runs
    on, is found as a sandboxed one, and its box is held before the sweeps."""
    first = kept_app()
    sid, box = str(uuid.uuid4()), "0123456789abcdef" * 2
    plan = tmp_path / "gone.json"
    pty_id = first.ptys.spawn(
        "shell", ["sleep", "314"], str(tmp_path), ENV, 80, 24, history=sid, box=box, plan=str(plan)
    )
    pid = kept_app.child(first, pty_id)
    first.ptys.suspend()

    held = {}
    second = kept_app()

    def sweep_plans(_app_id, keep=()):
        held["plans"] = (second.sandbox_host.held(box), set(keep))
        return 0

    monkeypatch.setenv("COLLINS_SANDBOX_ROOT", str(tmp_path / "boxes"))
    monkeypatch.setattr(sandboxplan, "sweep_plans", sweep_plans)
    monkeypatch.setattr(
        sandboxplan.SandboxHost, "sweep_boxes", lambda host: held.setdefault("boxes", host.held(box)) and 0
    )
    monkeypatch.setattr(sandboxplan, "probe_async", lambda _done: None)
    assert second.adopt_ptys() == [pty_id]
    second.start_sandbox_host(kept_app.app)
    try:
        assert pump(5, lambda: "boxes" in held)
        assert held == {"plans": (True, set()), "boxes": True}
        assert not second.sandbox_grants.registered(box)
        assert second.ptys.get(pty_id).plan == str(plan) and not plan.exists()
        rows = panelshells.rows(second.shells.listed(session_id=sid))
        assert [(row["pty"], row["sandboxed"]) for row in rows] == [(pty_id, True)]
        assert keeper.pid_alive(pid) and second.shells._holds == {}
    finally:
        second.sandbox_grants.shutdown()
        second.sandbox_grants = None
        second.ptys.suspend()


def test_an_adopted_sandboxed_shells_box_is_held_before_the_sweep(life):
    held = []
    life.core.sandbox_host = None
    pty = life.shell(attach=False, mark=False)
    life.core.ptys.get(pty).box = "box-9"
    life.core.sandbox_host = type("Host", (), {"hold": lambda self, box: held.append(box)})()
    life.core.shells.hold_boxes()
    life.core.shells.hold_boxes()
    assert held == ["box-9"]
    life.core.shells._boxes.clear()
    life.core.sandbox_host = FakeBoxHost()


# -- the ordinals ------------------------------------------------------------------------------


def test_the_service_settles_a_shells_ordinal(life):
    sid = life.ids["alpha1"]
    agent = life.run(sid)

    def opened(**fields) -> int:
        pty = life.shell(attach=False, mark=False, **fields)
        said = life.shells[-1]["ordinal"]
        assert life.core.ptys.get(pty).ordinal == said
        assert life.state.get_ptys(life.core.app_id)[pty].get("ordinal", 0) == said
        return said

    assert opened(history=sid) == 0
    assert opened(history=sid, ordinal=4) == 4
    assert opened(history=sid, ordinal=2) == 2  # free: as asked
    assert opened(history=sid, ordinal=4) == 5  # a live shell's
    assert opened(history=sid) == 6  # none asked for: the next one
    assert opened(handle=life.handle(agent)) == 7  # the same session's, by its agent
    assert opened(history=sid, ordinal=panelshells.ORDINAL_MAX) == panelshells.ORDINAL_MAX
    # Past what a `panel.history` could name: the lowest that is free.
    assert opened(history=sid) == 1
    assert opened(history=life.ids["alpha2"]) == 0  # another session's own
    assert opened(ordinal=4) == 4 and opened(ordinal=4) == 4  # of no session: as asked
    assert opened() == 0


def test_an_ordinal_0_that_is_asked_for_is_like_any_other(life):
    """A window reopening a tab spawns its shells in the order its layout has
    them, each asking for the ordinal its history file has: 0 may come last."""
    sid = life.ids["alpha1"]
    second = life.shell(history=sid, ordinal=2, mark=False)
    first = life.shell(history=sid, ordinal=0)
    assert [reply["ordinal"] for reply in life.shells] == [2, 0]
    rows = life.state.get_ptys(life.core.app_id)
    assert (rows[second]["ordinal"], rows[first].get("ordinal", 0)) == (2, 0)
    assert life.core.ptys.get(first).ordinal == 0
    life.shell(history=sid, ordinal=0, mark=False)  # a live shell's
    assert life.shells[-1]["ordinal"] == 3
    # Its own file and no other's is written as it goes.
    life.client.request({"t": "close", "pty": first, "mode": "kill"})
    assert life.gone(first)
    assert "mark-42" in saved(sid, 0) and saved(sid, 2) == "" and saved(sid, 3) == ""


def test_a_shell_being_closed_leaves_its_ordinal_to_the_next(life):
    """A tab put away and opened again right after spawns its shells while the
    ones it closed are still going."""
    sid = life.ids["alpha1"]
    pty = life.shell(history=sid, ordinal=3)
    life.client.request({"t": "close", "pty": pty, "mode": "kill"})
    assert life.core.ptys.get(pty).master < 0
    life.shell(history=sid, ordinal=3, mark=False)
    assert life.shells[-1]["ordinal"] == 3


def test_a_shell_filed_where_its_ordinal_is_taken_gets_the_next(life):
    sid = life.ids["alpha1"]
    here = life.shell(history=sid, ordinal=1)
    came = life.shell(ordinal=1)
    life.client.request({"t": "panel.key", "pty": came, "history": sid})
    assert (life.core.ptys.get(here).ordinal, life.core.ptys.get(came).ordinal) == (1, 2)
    # Filed again under the key it has: as it is.
    life.client.request({"t": "panel.key", "pty": came, "history": sid})
    assert life.core.ptys.get(came).ordinal == 2
    assert life.state.get_ptys(life.core.app_id)[came]["ordinal"] == 2


# -- one in its session's client network (client-network-terminals §3.4, §3.5) -------------------


@pytest.fixture
def network(life, monkeypatch):
    """A session that stands on a client's network which is lent to it, and
    shells of it in there: as the service has them, the line that joins the
    namespace left out (`_reach_join_argv`)."""
    core, client = life.core, life.client
    client.reach_open = True
    holders = {}
    monkeypatch.setattr(core, "_reach_join_argv", lambda _owner, command: command)

    def lend(agent: int) -> None:
        holders[agent] = subprocess.Popen(["sleep", "320"])
        core.debug_reach_forwarder(agent)
        core.debug_reach_holder(agent, holders[agent].pid)
        session = core.sessions[agent].session
        session.options = replace(session.options or providers.SessionOptions(), reach_config="/run/it.json")
        client.send_event(
            {"t": "reach.offer", "pty": agent, "net": True, "routes": ["192.0.2.0/24"], "exec": False}
        )

    def over(agent: int) -> None:
        """The launch's namespace ends, as it does with its agent's CLI."""
        holders[agent].kill()
        holders[agent].wait()
        core.debug_reach_forwarder(agent, False)

    def shell(agent: int, client=None, **fields) -> int:
        return life.shell(client, handle=life.handle(agent), reach=True, **fields)

    def facts(**by) -> dict:
        shells = client.request({"t": "panel.list", **by})["shells"]
        return {entry["pty"]: entry.get("reach") for entry in shells}

    def key(pty: int, **fields) -> None:
        """A `panel.key`, answered as any is."""
        reply = client.request({"t": "panel.key", "pty": pty, "history": None, **fields})
        assert set(reply) <= {"re", "t", "ok"}, reply

    yield SimpleNamespace(lend=lend, over=over, shell=shell, facts=facts, key=key)
    for holder in holders.values():
        holder.kill()
        holder.wait()


def row_of(life, pty: int) -> dict:
    return life.state.get_ptys(life.core.app_id)[pty]


def test_a_refused_network_shell_takes_no_ordinal(life, network):
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    life.shell(history=sid)
    rows = life.state.get_ptys(life.core.app_id)
    for _ in range(2):
        with pytest.raises(loopback.RequestRefused) as refused:
            network.shell(agent, history=sid)
        assert refused.value.error == protocol.ERROR_REFUSED
        with pytest.raises(loopback.RequestRefused):
            network.shell(agent, ordinal=5)
    assert life.state.get_ptys(life.core.app_id) == rows
    network.lend(agent)
    network.shell(agent, mark=False)
    assert life.shells[-1]["ordinal"] == 1


def test_a_network_shell_is_filed_as_any_other(life, network):
    """Under its session's id with a handle alone, at the ordinal it asks for
    if that is free."""
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    network.lend(agent)
    life.shell(history=sid, ordinal=2)
    said = {}
    for asked in (5, 2, None, 0):
        fields = {} if asked is None else {"ordinal": asked}
        pty = network.shell(agent, mark=False, **fields)
        shell = life.core.ptys.get(pty)
        assert (shell.history, shell.owner, shell.reach["pty"]) == (sid, agent, agent)
        assert life.shells[-1]["ordinal"] == shell.ordinal == row_of(life, pty).get("ordinal", 0)
        assert life.shells[-1]["reach"] == "joined"
        said[asked] = shell.ordinal
    assert said == {5: 5, 2: 6, None: 7, 0: 0}


def test_a_network_shell_is_its_own_sessions_whatever_key_it_asks_for(life, network):
    """The session's whose network it is in, which another's id in the request
    takes it from in nothing: not in a list, nor at that one's resume, nor as
    that one is put away. An ordinary shell goes where it asks, as it did."""
    alpha, beta = life.ids["alpha1"], life.ids["beta1"]
    agent = life.run(alpha)
    network.lend(agent)
    pty = network.shell(agent, history=beta, mark=False)
    plain = life.shell(handle=life.handle(agent), history=beta, mark=False)
    shell, ordinary = life.core.ptys.get(pty), life.core.ptys.get(plain)
    assert (shell.history, shell.owner) == (alpha, agent) and row_of(life, pty)["history"] == alpha
    assert (ordinary.history, ordinary.owner) == (beta, agent)
    assert network.facts(session=alpha) == {pty: "joined", plain: None}  # (both its agent's)
    assert network.facts(session=beta) == {plain: None}
    other = life.run(beta, body="exec sleep 301", cwd="beta")
    assert (shell.owner, shell.handle) == (agent, life.handle(agent))
    assert (ordinary.owner, ordinary.handle) == (other, life.handle(other))
    assert network.facts(session=beta) == network.facts(pty=other) == {plain: None}
    life.archive(beta)
    assert life.gone(other) and life.gone(plain) and life.alive(pty, agent)
    assert network.facts(session=alpha) == {pty: "joined"}


def test_a_network_shell_outlives_its_tab_its_client_and_its_agent(life, network):
    """And its network ends with the launch it was opened beside, which the
    list says of it and nothing of the ordinary one."""
    sid = life.ids["alpha1"]
    agent = life.run(sid, body="sleep 306")
    network.lend(agent)
    window, _ends = life.other()
    pty = network.shell(agent, window)
    plain = life.shell(window, handle=life.handle(agent))
    assert network.facts(session=sid) == network.facts(pty=agent) == {pty: "joined", plain: None}
    window.request({"t": "detach", "pty": pty})
    assert life.alive(pty) and network.facts(session=sid) == {pty: "joined", plain: None}
    window.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    window.close()
    assert life.alive(pty, plain, agent) and network.facts(session=sid) == {pty: "joined", plain: None}
    network.over(agent)
    os.kill(life.core.ptys.get(agent).child_pid(), signal.SIGKILL)
    assert life.gone(agent)
    assert life.alive(pty, plain) and network.facts(session=sid) == {pty: "ended", plain: None}
    assert row_of(life, pty)["reach"]["ended"] is True
    assert life.core.shells._holds == {}  # its session finds it, as the other
    life.client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    life.client.send_input(pty, b"echo still-$((1+1))\r")
    assert pump(5, lambda: b"still-2" in life.ends.live(pty))


def test_a_resume_takes_a_network_shell_over_and_moves_it_nowhere(life, network):
    """Whom it acts for is the session's next agent, and the namespace it is
    in stays the one it was opened in, which is over."""
    life.core.start_tools()
    sid = life.ids["alpha1"]
    first = life.run(sid)
    network.lend(first)
    pty = network.shell(first)
    shell = life.core.ptys.get(pty)
    launch = dict(shell.reach)
    network.over(first)
    os.kill(life.core.ptys.get(first).child_pid(), signal.SIGKILL)
    assert life.gone(first)
    assert shell.owner == first and life.core._reach_caller(shell.child_pid()) is None
    second = life.run(sid, body="exec sleep 301")
    network.lend(second)
    life.core._reach_shells_look()
    assert (shell.owner, shell.handle) == (second, life.handle(second))
    assert life.core._reach_caller(shell.child_pid()) == second
    assert shell.reach == launch and launch["pty"] == first and shell.reach_fact == "ended"
    assert row_of(life, pty)["owner"] == second and row_of(life, pty)["reach"] == {**launch, "ended": True}
    assert network.facts(session=sid) == network.facts(pty=second) == {pty: "ended"}
    # And the next one is in the new launch's.
    again = network.shell(second, mark=False)
    assert network.facts(pty=second) == {pty: "ended", again: "joined"}
    life.client.request({"t": "close", "pty": second, "mode": "kill"})
    assert life.gone(second) and life.gone(pty) and life.gone(again)


@pytest.mark.parametrize("how", ["close", "archive", "archive-project", "trash", "delete"])
def test_a_session_that_is_stopped_or_put_away_ends_its_network_shells(life, network, how):
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    network.lend(agent)
    joined, ended = network.shell(agent), network.shell(agent)
    life.core.ptys.set_reach_ended(life.core.ptys.get(ended))
    if how == "close":
        life.client.request({"t": "close", "pty": agent, "mode": "exit"})
    else:
        put_away(life, how, sid)
    assert life.gone(agent) and life.gone(joined) and life.gone(ended)
    assert life.core._reach_holders == {}


def test_no_client_takes_a_network_shell_to_another_session(life, network):
    """What would is answered and left out: each part by itself. The ordinary
    shell beside it goes where it is told, as it always did."""
    alpha, beta = life.ids["alpha1"], life.ids["beta1"]
    agent = life.run(alpha)
    other = life.run(beta, body="exec sleep 301", cwd="beta")
    network.lend(agent)
    pty, plain = network.shell(agent, mark=False), life.shell(handle=life.handle(agent), mark=False)
    shell, ordinary = life.core.ptys.get(pty), life.core.ptys.get(plain)

    def stands(which) -> tuple:
        row = row_of(life, which.id)
        assert (row.get("owner"), row.get("history")) == (which.owner, which.history)
        return which.owner, which.handle, which.history

    here = (agent, life.handle(agent), alpha)
    assert stands(shell) == stands(ordinary) == here
    # As the tab that has it says it again, and with either half alone.
    for fields in ({"handle": life.handle(agent), "history": alpha}, {"history": alpha}):
        network.key(pty, **fields)
        assert stands(shell) == here
    network.key(pty, handle=life.handle(other), history=alpha)
    assert stands(shell) == here
    network.key(pty, handle=life.handle(agent), history=beta)
    assert stands(shell) == here
    network.key(pty, handle="nobody", history=str(uuid.uuid4()))
    assert stands(shell) == here
    assert network.facts(session=beta) == network.facts(pty=other) == {}
    network.key(plain, handle="nobody", history=alpha)
    assert stands(ordinary) == (None, "nobody", alpha)
    network.key(plain, handle=life.handle(other), history=beta)
    assert stands(ordinary) == (other, life.handle(other), beta)
    # Its page closed for good: filed under nothing, and still nobody else's.
    network.key(pty, handle=life.handle(agent))
    assert stands(shell) == (agent, life.handle(agent), None)
    network.key(pty, handle=life.handle(other), history=beta)
    assert stands(shell) == (agent, life.handle(agent), None)
    network.key(pty, history=alpha)  # its own again
    assert stands(shell) == here
    assert shell.reach_fact == "joined" and shell.reach["pty"] == agent


def test_a_tab_that_comes_back_names_its_network_shell_as_any_other(life, network):
    """Whose agent left, and is another by now: by the session it runs, though
    nobody had taken the shell over."""
    sid = life.ids["alpha1"]
    first = life.run(sid)
    network.lend(first)
    pty = network.shell(first)
    os.kill(life.core.ptys.get(first).child_pid(), signal.SIGKILL)
    assert life.gone(first)
    network.key(pty, history=sid, handle="gone")
    shell = life.core.ptys.get(pty)
    assert shell.owner == first and shell.history == sid
    second = life.run(sid, body="exec sleep 301")
    life.core.ptys.set_owner(shell, None)
    shell.handle = None
    network.key(pty, history=sid, handle=life.handle(second))
    assert (shell.owner, shell.handle, shell.history) == (second, life.handle(second), sid)


def test_a_network_shell_opened_before_its_session_has_an_id_follows_it(life, network):
    agent = life.run()
    network.lend(agent)
    pty = network.shell(agent, history=life.ids["beta1"], mark=False)
    shell = life.core.ptys.get(pty)
    assert shell.history is None and network.facts(pty=agent) == {pty: "joined"}
    assert network.facts(session=life.ids["beta1"]) == {}
    network.key(pty, history=life.ids["beta1"])
    assert shell.history is None
    sid = life.write(life.tmp / "alpha")
    life.core.shells.rekey(life.core.sessions[agent], sid)
    assert shell.history == sid and shell.owner == agent and shell.reach_fact == "joined"
    assert network.facts(session=sid) == {pty: "joined"}


# -- the shell run_in_terminal opens for a session no client shows ------------------------------


def test_the_tools_shell_is_a_shell_of_its_session_like_any_other(life):
    """It ends with a session that is stopped, and with no agent that left by
    itself."""
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    life.shell(history=sid)
    pty = life.core._spawn_tool_shell(life.core.sessions[agent].session, sandboxed=False)
    shell = life.core.ptys.get(pty)
    assert (shell.history, shell.owner, shell.ordinal) == (sid, agent, 1)
    assert pty in life.listed(session=sid)
    os.kill(life.core.ptys.get(agent).child_pid(), signal.SIGKILL)
    assert life.gone(agent) and life.alive(pty)
    second = life.run(sid, body="exec sleep 301")
    assert shell.owner == second
    life.client.request({"t": "close", "pty": second, "mode": "kill"})
    assert life.gone(second) and life.gone(pty)


def tool_shells(life, agent: int) -> list[int]:
    return [pty.id for pty in life.core._tool_shells(life.core.sessions[agent].session)]


def tool_shell(life, agent: int) -> int:
    return life.core._spawn_tool_shell(life.core.sessions[agent].session, sandboxed=False)


def test_the_terminal_tools_reach_the_sessions_shells_by_ordinal(life, network):
    """Those filed under its id and those of its agent, one in its network in
    its ordinal's place whether that is there or over, and no other session's."""
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    network.lend(agent)
    last = life.shell(history=sid, ordinal=6, mark=False)
    joined = network.shell(agent, ordinal=4, mark=False)
    ended = network.shell(agent, ordinal=1, mark=False)
    life.core.ptys.set_reach_ended(life.core.ptys.get(ended))
    first = life.shell(handle=life.handle(agent), ordinal=0, mark=False)
    life.shell(history=life.ids["alpha2"], mark=False)
    assert tool_shells(life, agent) == [first, ended, joined, last]
    # (Two plain ones and two in the network, one of each kind of end.)
    assert [life.core.ptys.get(pty).reach_fact for pty in tool_shells(life, agent)] == [
        None, "ended", "joined", None,
    ]


@pytest.fixture
def no_hold(monkeypatch):
    """A shell typed into is free again as soon as nothing runs in it."""
    monkeypatch.setattr(mcptools, "TOOL_TYPED_HOLD_S", 0)
    monkeypatch.setattr(mcptools, "TOOL_TYPED_HOLD_MAX_S", 0)


def test_a_session_with_no_id_yet_finds_its_shells_by_its_agent(life, no_hold):
    """And opens no other at every call."""
    life.core.start_tools()
    agent = life.run()
    session = life.core.sessions[agent].session
    assert session.session_id is None and tool_shells(life, agent) == []
    first = life.core.tools._headless_run_in_terminal(session, {"command": "cat"})
    assert first == (True, "Running in new Terminal 1." + mcptools.RAN_UNSEEN)
    (pty,) = tool_shells(life, agent)
    shell = life.core.ptys.get(pty)
    assert (shell.history, shell.owner, shell.session) == (None, agent, None)
    assert pump(5, shell.has_running_command)
    os.killpg(shell.foreground_pgrp(), signal.SIGKILL)
    assert pump(5, lambda: not shell.has_running_command())
    assert life.core.tools._headless_run_in_terminal(session, {"command": "true"})[1].startswith(
        "Running in Terminal 1."
    )
    assert tool_shells(life, agent) == [pty]
    # Filed as the session gets its id, and found by either from then on.
    sid = life.write(life.tmp / "alpha")
    life.core.shells.rekey(life.core.sessions[agent], sid)
    session.session_id = sid
    assert shell.history == sid and tool_shells(life, agent) == [pty]


def test_a_fork_that_wears_its_origins_id_reaches_its_own_shells_alone(life):
    """With a CLI that has no `--session-id`: the id is another session's."""
    sid = life.ids["alpha1"]
    origin = life.run(sid)
    kept = life.shell(history=sid, handle=life.handle(origin), mark=False)
    fork = life.run(sid, body="exec sleep 301", fork=True)
    session = life.core.sessions[fork].session
    assert session.fork and session.session_id == sid
    assert tool_shells(life, fork) == []
    own = tool_shell(life, fork)
    shell = life.core.ptys.get(own)
    assert (shell.history, shell.owner, shell.ordinal) == (None, fork, 0)
    assert "history" not in row_of(life, own) and "session" not in row_of(life, own)
    assert tool_shells(life, fork) == [own] and tool_shells(life, origin) == [kept]


def test_no_shell_is_opened_for_a_session_that_has_ended(life):
    """A call on its way to a tab that closed, and the session stopped with it."""
    agent = life.run(life.ids["alpha1"])
    session = life.core.sessions[agent].session
    life.client.request({"t": "close", "pty": agent, "mode": "kill"})
    assert life.gone(agent)
    assert life.core._spawn_tool_shell(session, sandboxed=False) is None
    assert life.core.ptys.ptys == {}


def test_two_commands_together_run_in_a_shell_each(life, monkeypatch):
    """The first shell is still starting: it has not read its line, which is
    all that says so."""
    slow = life.tmp / "slow-sh"
    slow.write_text("#!/bin/sh\nsleep 2\nexec sh\n")
    slow.chmod(0o755)
    monkeypatch.setenv("SHELL", str(slow))
    monkeypatch.setattr(mcptools, "TOOL_TYPED_HOLD_S", 0)
    life.core.start_tools()
    agent = life.run(life.ids["alpha1"])
    session = life.core.sessions[agent].session
    said = []
    for n in (1, 2):
        command = {"command": f"echo ran-{n}-$((40+2))"}
        said.append(life.core.tools._headless_run_in_terminal(session, command))
        # The kernel hands a written line to the terminal's other end in a
        # moment of its own, which the hold by time is there for.
        last = life.core.ptys.get(tool_shells(life, agent)[-1])
        assert pump(1, last.input_pending)
    assert [ok for ok, _text in said] == [True, True]
    assert [text.split(".")[0] for _ok, text in said] == [
        "Running in new Terminal 1", "Running in new Terminal 2",
    ]
    shells = [life.core.ptys.get(pty) for pty in tool_shells(life, agent)]
    # Written to each, and read by neither.
    assert [shell.input_pending() for shell in shells] == [True, True]
    assert all(shell._queued == 0 for shell in shells)

    def ran(n):
        return [f"ran-{n}-42" in shell.screen.capture_contents() for shell in shells]

    assert pump(8, lambda: any(ran(1)) and any(ran(2)))
    assert ran(1) == [True, False] and ran(2) == [False, True]
    assert pump(2, lambda: not any(shell.input_pending() for shell in shells))


# -- which shell a returning client brings forward ----------------------------------------------


def fronts(life, **by) -> list[int]:
    shells = life.client.request({"t": "panel.list", **by})["shells"]
    assert all(entry["front"] is True for entry in shells if "front" in entry)
    return [entry["pty"] for entry in shells if "front" in entry]


def test_the_shell_typed_into_last_is_the_one_brought_forward(life, no_hold):
    life.core.start_tools()
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    session = life.core.sessions[agent].session
    plain = life.shell(history=sid, attach=False, mark=False)
    other = life.shell(history=life.ids["alpha2"], attach=False, mark=False)
    life.core.shells.typed_unseen(life.core.ptys.get(other))
    assert fronts(life, session=sid) == []

    def run(**args):
        ok, text = life.core.tools._headless_run_in_terminal(session, {"command": "true", **args})
        assert ok, text

    run()
    assert fronts(life, session=sid) == fronts(life, pty=agent) == [plain]
    opened = tool_shell(life, agent)
    run(terminal=2)
    assert fronts(life, session=sid) == [opened]  # one of a session at most, the last
    assert fronts(life, session=life.ids["alpha2"]) == [other]
    # Asking takes nothing away, nor does another shell's attach or the agent's.
    for pty in (agent, plain):
        life.client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert fronts(life, session=sid) == [opened]
    # An attach that fails is no attach.
    with pytest.raises(loopback.RequestRefused):
        life.client.request({"t": "attach", "pty": 424242, "cols": 80, "rows": 24})
    assert fronts(life, session=sid) == [opened]
    life.client.request({"t": "attach", "pty": opened, "cols": 80, "rows": 24})
    assert fronts(life, session=sid) == []
    life.client.request({"t": "detach", "pty": opened})
    assert fronts(life, session=sid) == []  # once
    run(terminal=1)
    assert fronts(life, session=sid) == [plain]


def test_a_shell_that_joins_a_sessions_others_leaves_one_to_bring_forward(life):
    """A `--continue` typed into before it had its id goes on with a session
    that has such a shell of its own."""
    sid = life.ids["alpha1"]
    had = life.shell(history=sid, attach=False, mark=False)
    life.core.shells.typed_unseen(life.core.ptys.get(had))
    agent = life.run()
    came = life.shell(handle=life.handle(agent), attach=False, mark=False)
    life.core.shells.typed_unseen(life.core.ptys.get(came))
    life.core.shells.rekey(life.core.sessions[agent], sid)
    assert life.listed(session=sid) == [had, came] and fronts(life, session=sid) == [came]


# -- a command nobody sees -------------------------------------------------------------------------


@pytest.fixture
def quick_look(monkeypatch):
    monkeypatch.setattr(panelshells, "SHELL_BUSY_POLL_MS", 50)


def told(life, sid: str) -> list[bool]:
    """What the subscriber was told of the row's `unseen_command`, in order."""
    return [
        event["unseen_command"]
        for event in life.ends.events
        if event["t"] == "item" and event["session"] == sid and "unseen_command" in event
    ]


def busy(life, pty: int, command: str) -> None:
    life.core.ptys.write(pty, command.encode() + b"\r")
    assert pump(5, life.core.ptys.get(pty).has_running_command)


def end_command(life, pty: int) -> None:
    os.killpg(life.core.ptys.get(pty).foreground_pgrp(), signal.SIGKILL)
    assert pump(5, lambda: not life.core.ptys.get(pty).has_running_command())


def test_the_look_is_as_often_as_the_agents():
    assert panelshells.SHELL_BUSY_POLL_MS == 2000


@pytest.mark.parametrize("shown_by", ["the shell", "the agent"])
def test_a_command_in_a_session_nobody_shows_is_told_on_its_row(life, quick_look, shown_by):
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    pty = life.shell(history=sid, handle=life.handle(agent), attach=False, mark=False)
    pump(0.3)
    assert life.core.shells.unseen == frozenset() and told(life, sid) == [False]
    busy(life, pty, "sleep 330")
    assert pump(2, lambda: told(life, sid) == [False, True]) and life.core.shells.unseen == {sid}
    # Shown and left again: at once, with no look between.
    viewed = {"t": "attach", "pty": pty if shown_by == "the shell" else agent, "cols": 80, "rows": 24}
    window, _ends = life.other()
    window.request(viewed)
    assert told(life, sid) == [False, True, False]
    window.request({"t": "detach", "pty": viewed["pty"]})
    assert told(life, sid) == [False, True, False, True]
    window.request(viewed)
    window.close()  # and by a client that goes
    assert told(life, sid) == [False, True, False, True, False, True]
    end_command(life, pty)
    assert pump(2, lambda: told(life, sid)[-1] is False) and life.core.shells.unseen == frozenset()


def test_a_shell_that_is_closed_takes_its_mark_with_it(life, quick_look):
    """Of a session that does not run, too."""
    sid = life.ids["alpha1"]
    pty = life.shell(history=sid, attach=False, mark=False)
    busy(life, pty, "sleep 331")
    assert pump(2, lambda: told(life, sid)[-1] is True)
    life.client.request({"t": "close", "pty": pty, "mode": "kill"})
    assert life.gone(pty)
    assert told(life, sid)[-1] is False
    # The look ends with the last shell there is to look at.
    assert pump(2, lambda: life.core.shells._unseen_poll == 0)
    assert life.shell(history=sid, attach=False, mark=False) and life.core.shells._unseen_poll


def test_a_shell_of_no_row_is_never_counted(life, quick_look):
    """A new-chat screen's, and one of a session with no id yet: there is no
    row to say it on, and nothing is looked at for them."""
    agent = life.run()
    draft = life.shell(history=newchat.new_draft_id(), attach=False, mark=False)
    unkeyed = life.shell(handle=life.handle(agent), attach=False, mark=False)
    for pty in (draft, unkeyed):
        busy(life, pty, "sleep 332")
    pump(0.3)
    assert life.core.shells.unseen == frozenset() and life.core.shells._unseen_poll == 0
    # Its session has its id: from there on it is.
    sid = life.write(life.tmp / "alpha")
    life.core.shells.rekey(life.core.sessions[agent], sid)
    assert life.core.shells.unseen == {sid} and told(life, sid)[-1] is True


def test_no_shell_of_a_session_somebody_shows_is_looked_at(life, quick_look, monkeypatch):
    sid, hidden = life.ids["alpha1"], life.ids["alpha2"]
    agent = life.run(sid)
    life.client.request({"t": "attach", "pty": agent, "cols": 80, "rows": 24})
    shown = life.shell(history=sid, attach=False, mark=False)
    left = life.shell(history=hidden, attach=False, mark=False)
    asked = []
    for pty in (shown, left):
        shell = life.core.ptys.get(pty)
        monkeypatch.setattr(shell, "has_running_command", lambda pty=pty: bool(asked.append(pty)))
    pump(0.3)
    assert left in asked and shown not in asked


@pytest.mark.parametrize("fact", ["joined", "ended"])
def test_a_network_shell_is_brought_forward_and_told_of_as_any_other(life, network, quick_look, fact):
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    network.lend(agent)
    pty = network.shell(agent, attach=False, mark=False)
    if fact == "ended":
        life.core.ptys.set_reach_ended(life.core.ptys.get(pty))
    life.core.shells.typed_unseen(life.core.ptys.get(pty))
    assert fronts(life, session=sid) == [pty] and network.facts(session=sid) == {pty: fact}
    busy(life, pty, "sleep 333")
    assert pump(2, lambda: life.core.shells.unseen == {sid})
    life.client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert life.core.shells.unseen == frozenset() and fronts(life, session=sid) == []


def test_a_row_says_it_for_a_later_id_it_speaks_for(life, quick_look):
    """A session that went on under an id with no row of its own."""
    sid, stub = life.ids["alpha1"], str(uuid.uuid4())
    life.state.forward_session(sid, stub)
    pty = life.shell(history=stub, attach=False, mark=False)
    busy(life, pty, "sleep 334")
    assert pump(2, lambda: life.core.shells.unseen == {stub})
    assert life.core.unseen_command(sid) and life.core.unseen_command(stub)
    assert not life.core.unseen_command(life.ids["alpha2"])
    life.scan()
    assert told(life, sid)[-1] is True


def test_a_row_that_spoke_for_a_later_id_is_told_when_it_is_over(life, quick_look):
    """What moved is an id with no row, and the row that said it is told."""
    sid, stub = life.ids["alpha1"], str(uuid.uuid4())
    life.state.forward_session(sid, stub)
    pty = life.shell(history=stub, attach=False, mark=False)
    busy(life, pty, "sleep 336")
    assert pump(2, lambda: life.core.shells.unseen == {stub})
    life.scan()
    assert told(life, sid)[-1] is True
    # Something else moves: it goes on saying it.
    other = life.shell(history=life.ids["alpha2"], attach=False, mark=False)
    busy(life, other, "sleep 337")
    assert pump(2, lambda: len(life.core.shells.unseen) == 2) and told(life, sid)[-1] is True
    end_command(life, pty)
    assert pump(2, lambda: life.core.shells.unseen == {life.ids["alpha2"]})
    assert told(life, sid)[-1] is False


def test_an_agent_that_leaves_by_itself_shows_its_session_no_more(life, monkeypatch):
    """The mark moves with its exit: no look comes by here."""
    sid = life.ids["alpha1"]
    agent = life.run(sid)
    life.client.request({"t": "attach", "pty": agent, "cols": 80, "rows": 24})
    pty = life.shell(history=sid, attach=False, mark=False)
    busy(life, pty, "sleep 338")
    monkeypatch.setattr(panelshells, "SHELL_BUSY_POLL_MS", 600_000)
    pump(2.2)  # the last look that was due before that
    assert life.core.shells.unseen == frozenset()
    os.kill(life.core.ptys.get(agent).child_pid(), signal.SIGKILL)
    assert life.gone(agent)
    assert life.core.shells.unseen == {sid} and told(life, sid)[-1] is True


def test_a_mark_that_cannot_be_told_fails_no_attach(life, quick_look, monkeypatch):
    def broken(*_args):
        raise RuntimeError("no")

    sid = life.ids["alpha1"]
    pty = life.shell(history=sid, attach=False, mark=False)
    busy(life, pty, "sleep 335")
    assert pump(2, lambda: life.core.shells.unseen == {sid})
    monkeypatch.setattr(life.core.feed, "refresh_running", broken)
    life.client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert life.core.shells.unseen == frozenset()


def test_no_client_writes_the_mark(life, quick_look):
    sid = life.ids["alpha1"]
    before = told(life, sid)
    with pytest.raises(ValueError, match="is required"):  # `invalid`, before it is sent
        life.client.request({"t": "store.flags", "session": sid, "unseen_command": True})
    life.client.request({"t": "store.flags", "session": sid, "status": "open", "unseen_command": True})
    assert life.store.get_item(sid).status == "open"
    life.scan()
    assert told(life, sid) == before and not life.core.unseen_command(sid)


def test_a_stopping_service_looks_no_more(life, quick_look):
    sid = life.ids["alpha1"]
    pty = life.shell(history=sid, attach=False, mark=False)
    assert life.core.shells._unseen_poll
    life.core.shells.stop()
    assert life.core.shells._unseen_poll == 0
    life.client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert life.core.shells._unseen_poll == 0


def test_the_hello_lists_shells_kept_beside_shells():
    assert protocol.CAP_SHELLS_KEPT in protocol.CAPABILITIES
    assert protocol.TYPES["panel.list"].family == protocol.CAP_SHELLS
