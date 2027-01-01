# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The service core with the sessions on it (collins.service.core, spec
§3.19, PR-1.12a), against real ptys through the loopback: a spawn of kind
agent builds a `Session` and answers with its handle, an attach is sent
the session's facts whole, the box facts move with the screen, a client's
departure cancels its cut and changes nothing else, the debug probe is
refused without the flag and served with it, and `store.flags busy` is
refused from a client."""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from types import SimpleNamespace

import inproc as loopback
import pytest
from gi.repository import GLib

from collins import proctree
from collins.api import protocol
from collins.providers import SessionOptions
from collins.service import core as core_mod
from collins.service import termstream
from collins.service.core import ServiceCore
from collins.sessions import discover_sessions
from collins.store import SessionStore

CAT = "/bin/cat"


class Client:
    def __init__(self):
        self.output = []
        self.events = []

    def on_output(self, pty, data, flags):
        self.output.append((pty, bytes(data), flags))

    def on_event(self, event):
        self.events.append(event)

    def of(self, kind):
        return [e for e in self.events if e.get("t") == kind]

    def live(self, pty):
        return b"".join(d for p, d, f in self.output if p == pty and f == 0)


def pump(seconds=0.5, until=None):
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        ctx.iteration(False)
        if until is not None and until():
            return True
        time.sleep(0.005)
    return until() if until is not None else True


# The staged `claude` (PR-3.0 item 1: the service assembles every agent
# command from its own lookup, so no test types a command of its own; it
# stages the CLI the command runs instead).
_CLI: dict = {}


def stage_cli(body: str | None = "exit 0", lists: str = "", agents: str = 'echo "[]"') -> str:
    """Make the staged `claude` run *body* (a line of sh) for anything but
    `agents`, which answers no background agent at once unless *agents* (a
    line of sh too) says otherwise, and `--help`, which
    says *lists* (nothing: a CLI that takes no `--session-id`, so its sessions
    are bound by folder); None takes it away (no `claude` on the PATH at all: a
    CLI that never comes up)."""
    path = _CLI["path"]
    if body is None:
        if os.path.exists(path):
            os.unlink(path)
        return path
    # Renamed into place, never rewritten: a test stages again right after a
    # spawn, while that spawn's shell is about to exec the file, and an exec
    # of a file somebody holds open for writing is refused ("Text file
    # busy": the shell stays alone and the wait for its CLI runs out), and
    # one of a file just truncated runs an empty script. A shell already
    # spawned may still run either body: stage a different one only once
    # the earlier CLI is seen running.
    staged = path + ".new"
    with open(staged, "w", encoding="utf-8") as fh:
        fh.write(f'#!/bin/sh\nif [ "$1" = agents ]; then {agents}; exit 0; fi\n'
                 f'if [ "$1" = --help ]; then echo "{lists}"; exit 0; fi\n{body}\n')
    os.chmod(staged, 0o755)
    os.replace(staged, path)
    return path


@pytest.fixture(autouse=True)
def fake_cli(monkeypatch, tmp_path_factory):
    """A `claude` on the PATH the service looks it up on (the process's,
    in a test: no search base installed), the only one there (a dev box's
    own is taken off), by a short path so the typed command fits one row: a
    link to a directory under pytest's own, where a staged CLI has to be to be
    asked for its `--help` (conftest). It exits at once unless a test stages
    a body (`stage_cli`)."""
    from collins import clisetup

    monkeypatch.setattr(clisetup, "_search_base", None)
    short = tempfile.mkdtemp(prefix="c-")
    directory = os.path.join(short, "b")
    os.symlink(tmp_path_factory.mktemp("cli"), directory)
    _CLI["path"] = os.path.join(directory, "claude")
    _CLI["mark"] = os.path.basename(short) + "/b/claude"
    stage_cli()
    rest = [
        d for d in os.environ.get("PATH", "").split(os.pathsep)
        if d and not os.path.exists(os.path.join(d, "claude"))
    ]
    monkeypatch.setenv("PATH", os.pathsep.join([directory, *rest]))
    yield _CLI["path"]
    shutil.rmtree(short, ignore_errors=True)


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", CAT)
    monkeypatch.delenv("COLLINS_DEBUG_API", raising=False)
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)
    srv = loopback.LoopbackServer(core)
    yield srv
    srv.shutdown()
    pump(0.3)


def spawn_agent(client, cwd, **extra):
    """An agent whose command the service assembles from the staged
    `claude` (`stage_cli`: it exits at once unless a test says otherwise)."""
    message = {"t": "spawn", "kind": "agent", "cwd": str(cwd), "cols": 80, "rows": 24}
    return client.request({**message, **extra})


# -- the spawn and the facts ----------------------------------------------------------------


def test_an_agent_spawn_builds_a_session_and_answers_its_handle(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    reply = spawn_agent(client, tmp_path)
    pty = reply["pty"]
    assert reply["handle"].startswith("s-")
    record = server.core.sessions[pty]
    session = record.session
    assert session.handle == reply["handle"] and session.cwd == str(tmp_path)
    # The service assembled the command from its own `claude` (PR-3.0 item 1).
    assert session.continue_recent is False
    assert session.initial_command.startswith(shlex.quote(_CLI["path"]))
    assert server.core.ptys.get(pty).kind == "agent"
    # The command was typed into the shell (cat echoes it back).
    assert pump(2, lambda: _CLI["mark"] in server.core.ptys.get(pty).screen.capture_contents())


def test_a_request_for_a_pty_that_is_not_there_says_the_published_sentence(server):
    """The window takes the pty as ended on this `gone` and only on it, so
    the sentence is a constant of the protocol."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    with pytest.raises(loopback.RequestRefused) as refused:
        client.request({"t": "attach", "pty": 999, "cols": 80, "rows": 24})
    assert refused.value.error == protocol.ERROR_GONE
    assert refused.value.msgid == protocol.PTY_GONE_MSGID
    assert refused.value.details == {"pty": 999}


def test_the_service_assembles_every_launch_from_its_own_cli(server, tmp_path):
    """PR-3.0 item 1: no client sends a command. A fresh start with its
    options, a resume, a fork and a --continue are each typed from the
    service's own `claude` lookup and the request's facts."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    cli = shlex.quote(_CLI["path"])
    sid = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"

    def typed(**extra):
        pty = spawn_agent(client, tmp_path, **extra)["pty"]
        return server.core.sessions[pty].session.initial_command

    fresh = typed(model="opus", permission_mode="plan", worktree=True, worktree_name="feat")
    assert fresh.startswith(
        f"{cli} --model opus --permission-mode plan "
        """--settings '{"worktree":{"baseRef":"fresh"}}' -w feat"""
    )
    assert typed(session=sid).startswith(f"{cli} --resume {sid}")
    assert typed(session="1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", fork=True).startswith(
        f"{cli} --resume 1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0 --fork-session"
    )
    resumed = typed(continue_recent=True, permission_mode="acceptEdits")
    assert resumed.startswith(f"{cli} --continue")
    assert resumed.endswith(" --permission-mode acceptEdits")
    # A command sent by a client is no field of the request any more: it is
    # dropped, and the service types its own.
    dropped = typed(command_override="rm -rf /")
    assert "rm -rf" not in dropped and dropped.startswith(cli)


def test_an_attach_is_sent_the_sessions_facts_whole(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    facts = ends.of("session")
    assert facts and facts[0]["pty"] == pty and facts[0]["handle"].startswith("s-")
    first = facts[0]
    assert first["cwd"] == str(tmp_path) and first["continue_recent"] is False
    assert first["initial_command"].startswith(shlex.quote(_CLI["path"]))
    assert first["pid"] == server.core.ptys.get(pty).child_pid()
    assert first["takes_prompt"] is False and first["sandboxed"] is False
    assert first["provider"] == "claude" and first["busy"] is False
    assert isinstance(protocol.validate(dict(first), protocol.SERVICE), protocol.Message)


def test_a_subscriber_is_sent_one_session_per_live_agent(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    spawn_agent(client, tmp_path)
    spawn_agent(client, tmp_path)
    # A core with no store refuses `subscribe`; the snapshot's session
    # events are what `_req_subscribe` adds, tested through a store below.
    with pytest.raises(loopback.RequestRefused):
        client.request({"t": "subscribe"})


def test_the_box_facts_move_with_the_screen(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    # The service's screen settle re-reads the facts after output; a
    # change is one `session` event with the fields that moved.
    before = len(ends.of("session"))
    record.refresh_facts()
    assert len(ends.of("session")) == before  # nothing moved: nothing sent
    # The typed command is echoed twice: by the line discipline at once and
    # by cat when it gets to run. Wait for cat's copy, or the mark sent next
    # lands on the line cat's output then ends, leaving the cursor below it.
    screen = server.core.ptys.get(pty).screen
    assert pump(3, lambda: screen.capture_contents().count(_CLI["mark"]) >= 2)
    client.send_input(pty, b"\xe2\x9d\xaf\xc2\xa0")  # the CLI's prompt mark, drawn by cat's echo
    assert pump(3, lambda: "\u276f\xa0" in screen.capture_contents())
    pump(0.3)  # the settle and a margin
    # A shell alone drawing the mark takes no prompt: no agent has been
    # recorded on the pty (§5 ruling 40), whatever the screen shows.
    assert not any(e.get("takes_prompt") for e in ends.of("session"))
    assert record._sent.get("takes_prompt") is False
    # The poll that finds the agent re-reads the box at once, with no
    # settle in between: the change is one `session` event with the
    # fields that moved.
    record.session.agent_is_running = lambda: True
    record.refresh_process_facts()
    moved = [e for e in ends.of("session") if "takes_prompt" in e][-1]
    assert moved["takes_prompt"] is True
    assert set(moved) >= {"t", "pty", "handle", "takes_prompt"}
    assert "cwd" not in moved  # a changed-fields event, not the snapshot


def test_a_snapshot_records_the_agent_before_it_reads_the_box(server, tmp_path):
    """The verification of PR 648, V2: an attach between the agent
    appearing and the poll that finds it read the box under the old
    `agent_running`, then recorded the new one, so the poll saw no flip and
    `takes_prompt` stuck false with `agent_running` true until the next
    output. The snapshot's own refresh records the process facts first,
    and the box read consults them."""
    along, newcomer = Client(), Client()
    client_a = server.connect(along.on_output, along.on_event, device="laptop")
    pty = spawn_agent(client_a, tmp_path)["pty"]
    client_a.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    screen = server.core.ptys.get(pty).screen
    assert pump(3, lambda: screen.capture_contents().count(_CLI["mark"]) >= 2)
    client_a.send_input(pty, b"\xe2\x9d\xaf\xc2\xa0")
    assert pump(3, lambda: "\u276f\xa0" in screen.capture_contents())
    pump(0.3)
    assert record._sent.get("agent_running") is False and record._sent.get("takes_prompt") is False
    # The agent appears; before any poll, a second client attaches.
    record.session.agent_is_running = lambda: True
    client_b = server.connect(newcomer.on_output, newcomer.on_event, device="desk")
    client_b.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert _word(newcomer, "agent_running") is True and _word(newcomer, "takes_prompt") is True
    assert _word(along, "agent_running") is True and _word(along, "takes_prompt") is True
    assert record._sent["takes_prompt"] is True


def test_a_spawn_in_a_gone_directory_is_the_sessions_fallback(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path / "gone")["pty"]
    session = server.core.sessions[pty].session
    assert session.cwd != str(tmp_path / "gone")
    assert pump(2, lambda: "no longer exists" in server.core.ptys.get(pty).screen.capture_contents())


def test_a_spawn_says_where_it_started_and_the_fallback_is_the_services(server, tmp_path, monkeypatch):
    """D39 (PR-2.8): the client sends the cwd it has and never looks; a
    cwd that is no directory on the service starts the pty in the
    service's home, and the reply and `pty.info` say where it started
    (the pty's row: tests/test_core_ptys.py)."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    project = tmp_path / "project"
    project.mkdir()
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")

    def shell(cwd) -> dict:
        return client.request({"t": "spawn", "kind": "shell", "cwd": str(cwd), "cols": 80, "rows": 24})

    # A directory that is there: the shell starts in it.
    there = shell(project)
    assert there["cwd"] == str(project)
    assert server.core.ptys.get(there["pty"]).cwd == str(project)
    assert client.request({"t": "pty.info", "pty": there["pty"]})["cwd"] == str(project)
    started = server.core.ptys.get(there["pty"])
    assert pump(2, lambda: proctree.process_cwd(started.child_pid()) == str(project))
    # One that is gone, and a file where a directory was asked for: the
    # service's home, said three ways, and the child really is there.
    (tmp_path / "a-file").write_text("x")
    for missing in (tmp_path / "gone", tmp_path / "a-file"):
        reply = shell(missing)
        pty = server.core.ptys.get(reply["pty"])
        assert reply["cwd"] == str(home) == pty.cwd
        assert client.request({"t": "pty.info", "pty": reply["pty"]})["cwd"] == str(home)
        assert pump(2, lambda pty=pty: proctree.process_cwd(pty.child_pid()) == str(home))
    # An agent's: the session's own fallback (the repository of a worktree
    # that is gone, else home), reported the same way.
    agent = spawn_agent(client, tmp_path / "gone")
    session = server.core.sessions[agent["pty"]].session
    assert agent["cwd"] == session.cwd == str(home)
    kept = spawn_agent(client, project)
    assert kept["cwd"] == str(project) == server.core.sessions[kept["pty"]].session.cwd


def test_spawn_cwd_is_the_directory_or_the_services_home(tmp_path, monkeypatch):
    from collins.service.core import spawn_cwd

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert spawn_cwd(str(tmp_path)) == str(tmp_path)
    for bad in (str(tmp_path / "gone"), "", None, 7):
        assert spawn_cwd(bad) == str(tmp_path / "home")
    link = tmp_path / "link"
    link.symlink_to(tmp_path)  # a link to a directory is one (the shell `cd`s through it)
    assert spawn_cwd(str(link)) == str(link)


def test_a_shells_spawn_names_its_agent_and_is_refiled_on_resolve(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    reply = spawn_agent(client, tmp_path)
    agent, handle = reply["pty"], reply["handle"]
    shell = client.request(
        {"t": "spawn", "kind": "shell", "cwd": str(tmp_path), "cols": 80, "rows": 24, "handle": handle}
    )["pty"]
    assert server.core.ptys.get(shell).handle == handle and server.core.ptys.get(shell).history is None
    record = server.core.sessions[agent]
    record.session.session_id = "11111111-2222-3333-4444-555555555555"
    record.session_resolved("11111111-2222-3333-4444-555555555555")
    assert server.core.ptys.get(shell).history == "11111111-2222-3333-4444-555555555555"
    assert server.core.ptys.get(agent).session == "11111111-2222-3333-4444-555555555555"


def test_the_event_naming_a_session_says_where_it_is_and_what_it_ran(server, tmp_path, monkeypatch):
    """A client acts on the id the moment it lands (start_session's reply),
    so the agent's cwd can't wait for the next tick of the 2 s poll: a `-w`
    launch moves and writes its transcript well inside one. Nor can the
    options, which lose the worktree flag when the CLI refused to cut one."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    agent = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": agent, "cols": 80, "rows": 24})
    record = server.core.sessions[agent]
    worktree = f"{tmp_path}/.claude/worktrees/w1"
    monkeypatch.setattr(record.session, "current_agent_cwd", lambda: worktree)
    record.session.options = SessionOptions(worktree=True)
    sid = "11111111-2222-3333-4444-555555555555"
    record.session.session_id = sid
    record.session_resolved(sid)
    named = [event for event in ends.of("session") if event.get("session") == sid][-1]
    assert named["agent_cwd"] == worktree
    assert named["options"]["worktree"] is True
    assert isinstance(protocol.validate(dict(named), protocol.SERVICE), protocol.Message)


# -- the requests a tab makes -------------------------------------------------------------------


def test_the_sessions_requests_reach_it(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    client.request({"t": "write", "pty": pty, "text": "typed"})
    assert pump(2, lambda: b"typed" in ends.live(pty))
    settled = client.request({"t": "cwd.settle", "pty": pty, "cwd": None, "root": str(tmp_path)})
    assert settled == {"scope": ""}
    client.request({"t": "shells.follow", "pty": pty, "armed": True})
    assert server.core.sessions[pty].session.shells_follow_armed is True
    witness = client.request({"t": "finish.witness", "pty": pty})
    assert witness["stamp"] == [0, 0] and witness["size"] is None
    assert client.request({"t": "baseline.cmdlines", "pty": pty})["cmdlines"] == []
    client.request({"t": "transcript.update", "pty": pty, "discover": False})
    client.request({"t": "resolver.arm", "pty": pty})
    with pytest.raises(loopback.RequestRefused) as refused:
        client.request({"t": "mention", "pty": pty, "path": str(tmp_path / "a.py")})
    assert refused.value.error == protocol.ERROR_REFUSED  # no agent runs in cat


def test_a_graceful_close_is_the_sessions_and_a_kill_the_ptys(server, tmp_path, monkeypatch):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    session = server.core.sessions[pty].session
    written = []
    session.pty.write = lambda data, launch=False: written.append(bytes(data))
    # A bare close types the agent's own exit keys (§5 ruling 54: the
    # pages allow it, and the keys are the server's to know).
    client.request({"t": "close", "pty": pty, "mode": "exit"})
    assert session.closing is True and written == [b"\x03\x03"]
    client.request({"t": "close.end", "pty": pty})
    assert session.closing is False
    # `text` is typed instead of the server's own; a typed command's Return
    # goes a beat later (§5 ruling 57).
    client.request({"t": "close", "pty": pty, "mode": "exit", "text": "/exit\r"})
    assert session.closing is True and written == [b"\x03\x03", b"/exit"]
    assert pump(1, lambda: b"\r" in written[2:])
    client.request({"t": "close.end", "pty": pty})
    assert session.closing is False
    # A bare background close types the handoff command, its Return a beat
    # later (§5 ruling 57), with no gate on a core that has no store.
    written.clear()
    client.request({"t": "close", "pty": pty, "mode": "background"})
    assert session.closing is True and written == [b"/bg"]
    assert pump(1, lambda: b"\r" in written[1:])
    client.request({"t": "close.end", "pty": pty})
    # A server whose agent has no such keys refuses a bare close, in words.
    monkeypatch.setattr(session.provider, "graceful_exit", lambda: None)  # one provider for every test
    monkeypatch.setattr(session.provider, "background_exit", lambda: None)
    with pytest.raises(loopback.RequestRefused) as refused:
        client.request({"t": "close", "pty": pty, "mode": "exit"})
    assert refused.value.error == protocol.ERROR_REFUSED
    assert "exit keystrokes" in refused.value.msgid
    with pytest.raises(loopback.RequestRefused) as refused:
        client.request({"t": "close", "pty": pty, "mode": "background"})
    assert refused.value.error == protocol.ERROR_REFUSED
    assert "handoff" in refused.value.msgid
    # The background gate's refusal is a sentence, the code in args.
    session.provider.background_exit = lambda: "/bg\r"
    server.core.background = SimpleNamespace(blocker=lambda s: "unregistered", handoff=lambda r: None)
    with pytest.raises(loopback.RequestRefused) as refused:
        client.request({"t": "close", "pty": pty, "mode": "background"})
    assert refused.value.error == protocol.ERROR_REFUSED
    assert refused.value.msgid == core_mod.BACKGROUND_REFUSALS["unregistered"]
    assert refused.value.details == {"reason": "unregistered"}
    server.core.background = None
    session.pty.write = type(session.pty).write.__get__(session.pty)
    client.request({"t": "close", "pty": pty, "mode": "kill"})
    assert pump(3, lambda: pty not in server.core.ptys.ptys)
    assert pty not in server.core.sessions  # dropped once the exit is reported
    assert ends.of("pty-exited")


def test_a_clients_departure_cancels_its_cut_and_changes_nothing_else(server, tmp_path):
    ends, other = Client(), Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    second = server.connect(other.on_output, other.on_event, device="desk")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    second.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    handle = client.request({"t": "cut", "pty": pty})["handle"]
    assert handle in record.cuts and record.cuts[handle].alive()
    client.close()
    assert handle not in record.cuts and record.session.cut_settling in (True, False)
    assert pty in server.core.ptys.ptys and pty in server.core.sessions
    # The other client still hears the session.
    record.send({"busy": True})
    assert other.of("session")[-1]["busy"] is True


def test_the_composer_fact_rides_the_requests(server, tmp_path):
    """`composer_open`, the client fact the session's `_post_switch` reads
    through its host, arrives on the requests and is a method of the host
    (the SessionHost protocol's)."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    record = server.core.sessions[pty]
    assert record.composer_open() is False
    client.request({"t": "switch", "pty": pty, "model": "sonnet", "composer_open": True})
    assert record.composer_open() is True
    client.request({"t": "send", "pty": pty, "text": "x", "composer_open": False})
    assert record.composer_open() is False
    client.request({"t": "cut", "pty": pty})
    assert record.composer_open() is True
    client.request({"t": "cut.cancel", "pty": pty})
    assert record.composer_open() is False


def test_a_write_flagged_as_a_mention_keeps_its_distance(server, tmp_path):
    """A drop's mention tokens are built on the client and typed through
    `write mention: true`: the service puts the space in front that a
    half-written sentence wants (Session.mention_leading_space), and none
    in front of one typed at the prompt's own whitespace."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    screen = server.core.ptys.get(pty).screen
    assert pump(3, lambda: screen.capture_contents().count(_CLI["mark"]) >= 2)
    client.send_input(pty, b"look at")  # the line discipline echoes it at once
    assert pump(3, lambda: "look at" in screen.capture_contents())
    client.request({"t": "write", "pty": pty, "text": "@a.py ", "mention": True})
    assert pump(3, lambda: "look at @a.py" in screen.capture_contents())
    client.request({"t": "write", "pty": pty, "text": "@b.py ", "mention": True})
    assert pump(3, lambda: "look at @a.py @b.py" in screen.capture_contents())
    assert "@a.py  @b.py" not in screen.capture_contents()  # a space already there wants no second


def test_a_handler_that_fails_refuses_its_request_alone(server, tmp_path, monkeypatch):
    """Rule 4 on the router: a request whose handler raises (a CLI internal
    that moved under a read) is logged and refused, and the service goes
    on serving the next one."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]

    def broken(message, client):
        raise RuntimeError("the box moved")

    monkeypatch.setattr(server.core, "_req_write", broken)
    with pytest.raises(loopback.RequestRefused) as refused:
        client.request({"t": "write", "pty": pty, "text": "x"})
    assert refused.value.error == protocol.ERROR_FAILED
    assert client.request({"t": "pty.info", "pty": pty})["kind"] == "agent"


def test_a_cut_called_off_by_handle(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    handle = client.request({"t": "cut", "pty": pty})["handle"]
    client.request({"t": "cut.cancel", "pty": pty, "handle": handle})
    assert handle not in record.cuts
    assert client.request({"t": "draft.restore", "pty": pty, "text": "kept"}) == {"restored": False}


# -- the probe (D27) -----------------------------------------------------------------------------


def test_the_debug_requests_are_refused_without_the_flag(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    for message in (
        {"t": "debug.session.get", "pty": pty, "name": "cwd"},
        {"t": "debug.session.set", "pty": pty, "name": "cwd", "value": "/x"},
        {"t": "debug.session.call", "pty": pty, "name": "takes_prompt"},
        {"t": "debug.screen", "pty": pty},
        {"t": "debug.pty", "pty": pty},
        {"t": "debug.sandbox", "target": "core", "name": "sandbox_hosted"},
        {"t": "debug.local", "local": False},
    ):
        with pytest.raises(loopback.RequestRefused) as refused:
            client.request(message)
        assert refused.value.error == protocol.ERROR_UNKNOWN, message["t"]
    client.local = True
    with pytest.raises(loopback.RequestRefused):
        client.request({"t": "debug.local", "local": False})
    assert client.local is True  # no flag, no lever (D60)


def test_the_debug_requests_are_served_with_the_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", CAT)
    monkeypatch.setenv("COLLINS_DEBUG_API", "1")
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)
    srv = loopback.LoopbackServer(core)
    try:
        ends = Client()
        client = srv.connect(ends.on_output, ends.on_event, device="laptop")
        pty = spawn_agent(client, tmp_path)["pty"]
        got = client.request({"t": "debug.session.get", "pty": pty, "name": "cwd"})
        assert got == {"value": str(tmp_path)}
        callable_ = client.request({"t": "debug.session.get", "pty": pty, "name": "takes_prompt"})
        assert callable_ == {"callable": True}
        assert client.request({"t": "debug.session.get", "pty": pty, "name": "finish_ledger.armed"}) == {
            "value": False
        }
        client.request({"t": "debug.session.set", "pty": pty, "name": "session_id", "value": "s" * 8})
        assert core.sessions[pty].session.session_id == "s" * 8
        called = client.request({"t": "debug.session.call", "pty": pty, "name": "takes_prompt"})
        assert called == {"value": False}
        screen = client.request({"t": "debug.screen", "pty": pty})
        assert screen["columns"] == 80 and screen["row_count"] == 24 and len(screen["cursor"]) == 2
        info = client.request({"t": "debug.pty", "pty": pty})
        assert info["child_pid"] == core.ptys.get(pty).child_pid()
        assert client.request({"t": "debug.sandbox", "target": "core", "name": "sandbox_hosted"}) == {
            "value": False
        }
        with pytest.raises(loopback.RequestRefused) as refused:
            client.request({"t": "debug.sandbox", "target": "host", "name": "grants", "args": ["b" * 32]})
        assert refused.value.error == protocol.ERROR_GONE
        # `debug.local` sets the asking client's flag and nothing else (D60):
        # a check's stand-in for a client over ssh.
        client.local = True
        other = srv.connect(ends.on_output, ends.on_event, device="phone")
        other.local = True
        assert client.request({"t": "debug.local", "local": False}) == {}
        assert client.local is False and other.local is True
        client.request({"t": "debug.local", "local": True})
        assert client.local is True
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_ptys_info_and_capture_are_served(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    message = {"t": "spawn", "kind": "shell", "cwd": str(tmp_path), "cols": 80, "rows": 24}
    shell = client.request(message)["pty"]
    client.request({"t": "attach", "pty": shell, "cols": 80, "rows": 24})
    info = client.request({"t": "pty.info", "pty": shell})
    assert info["kind"] == "shell" and info["child_pid"] == server.core.ptys.get(shell).child_pid()
    assert info["running_command"] is False and info["plan"] is None
    client.send_input(shell, b"hello\r")
    assert pump(2, lambda: "hello" in client.request({"t": "pty.capture", "pty": shell})["text"])


# -- store.flags (D29) ---------------------------------------------------------------------------


def test_busy_is_refused_from_a_client(app_state, projects_dir, tmp_path):
    _root, ids = projects_dir
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    store._last_sessions = discover_sessions()
    store._apply()
    srv = loopback.LoopbackServer(core)
    try:
        ends = Client()
        client = srv.connect(ends.on_output, ends.on_event, device="laptop")
        client.request({"t": "subscribe"})
        with pytest.raises(loopback.RequestRefused) as refused:
            client.request({"t": "store.flags", "session": ids["alpha1"], "busy": True})
        assert refused.value.error == protocol.ERROR_REFUSED
        assert not store.get_item(ids["alpha1"]).busy
        # What the person did at this screen is still the client's word.
        client.request({"t": "store.flags", "session": ids["alpha1"], "status": "open", "unread": False})
        assert store.get_item(ids["alpha1"]).status == "open"
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_prompt_the_service_types_arms_the_gate_and_snapshots_the_baseline(server, tmp_path):
    """PR 602 on the service: a write through the API (an injected prompt,
    a switch, a close flow's keys) never passes a client's VTE, so the
    session arms its own echo gate on the "\\r" and its host hands the
    announcement to the tracker, which takes the plumbing baseline's last
    snapshot and lets the fresh spawn out of its startup hold."""
    activity = server.core.start_activity()
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    record = server.core.sessions[pty]
    session = record.session
    assert activity.startup_held(session) and not session.echo_gate.armed
    # What runs under the agent from here on: the submit's snapshot is the
    # last one that folds it into the baseline.
    session.background_descendant_cmdlines = lambda: {"mcp-server --stdio"}
    client.request({"t": "write", "pty": pty, "text": "hello"})
    assert activity.startup_held(session)
    assert "mcp-server --stdio" not in activity._captures.get(record.handle, set())
    client.request({"t": "write", "pty": pty, "text": "\r"})
    assert session.echo_gate.armed and not activity.startup_held(session)
    assert "mcp-server --stdio" in activity._captures[record.handle]  # taken on the submit


def test_the_tracker_sets_busy_on_the_store(app_state, projects_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", CAT)
    _root, ids = projects_dir
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    store._last_sessions = discover_sessions()
    store._apply()
    activity = core.start_activity()
    srv = loopback.LoopbackServer(core)
    try:
        ends = Client()
        client = srv.connect(ends.on_output, ends.on_event, device="laptop")
        client.request({"t": "subscribe"})
        pty = spawn_agent(client, tmp_path, session=ids["alpha1"])["pty"]
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        activity.tracker.mark(ids["alpha1"])
        assert store.get_item(ids["alpha1"]).busy is True
        activity.tracker.clear(ids["alpha1"])
        assert store.get_item(ids["alpha1"]).busy is False
        # A fresh spawn's handle is tracked too: the placeholder's word.
        record = core.sessions[pty]
        activity.tracker.mark(record.handle)
        assert ends.of("session")[-1]["busy"] is True
    finally:
        srv.shutdown()
        pump(0.3)


def test_nothing_in_the_service_loads_gtk():
    import subprocess

    probe = (
        "import collins.service.core, collins.service.hosting, collins.service.tracking, "
        "collins.service.finish, sys; "
        "print(sorted(m for m in sys.modules if m.startswith('gi.repository.')))"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, cwd=os.getcwd(), timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert "Gtk" not in out.stdout and "Vte" not in out.stdout


# -- the review's gaps (PR-1.12a) ------------------------------------------------------------


def _cut_state(ends, handle):
    """The last `cut` event's state for *handle*, or None."""
    states = [e.get("state") for e in ends.of("cut") if e.get("handle") == handle]
    return states[-1] if states else None


def _ready_agent(server, client, tmp_path):
    """A spawned agent whose typed `true` has echoed, attached: a clean box
    to draw the CLI's prompt into."""
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    screen = server.core.ptys.get(pty).screen
    assert pump(3, lambda: screen.capture_contents().count(_CLI["mark"]) >= 2)
    return pty, screen


def test_the_settle_delivers_the_last_change_of_a_burst(server, tmp_path):
    """Two moves inside the 50 ms settle: one event, with the state at the
    end of the burst (an empty box, then text in it: not empty)."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty, screen = _ready_agent(server, client, tmp_path)
    record = server.core.sessions[pty]
    record.session.agent_is_running = lambda: True  # the box is the agent's (§5 ruling 40)
    record.refresh_process_facts()
    before = len(ends.of("session"))
    client.send_input(pty, b"\xe2\x9d\xaf\xc2\xa0")  # the prompt mark: an empty box
    client.send_input(pty, b"half")  # and at once, text in it
    assert pump(3, lambda: "half" in screen.capture_contents())
    pump(0.3)  # the settle and a margin
    events = [e for e in ends.of("session")[before:] if "takes_prompt" in e or "entered" in e]
    assert events, ends.of("session")[before:]
    # The box reads as written-in at the burst's end, and the burst's
    # start (an empty box) never went out on its own.
    assert events[-1]["entered"]["text"].startswith("half")
    assert server.core.sessions[pty]._sent["takes_prompt"] is False
    assert not any(e.get("takes_prompt") is True for e in events)


def test_a_fact_that_does_not_fit_costs_the_others_nothing(server, tmp_path):
    """Rule 5 on the facts: a touched path with a NUL is dropped and the
    model beside it still goes; a permission mode over the bound is cut to
    it; the recording of what was sent happens after the fit, so the bad
    fact is tried again next time."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    before = len(ends.of("session"))
    record._send_changed(
        {
            "model": "claude-opus-5-5",
            "touched_files": ["/ok.py", "/bad\x00.py"],
            "permission_mode": "p" * 40,
            "entered": {"text": "x", "rows_below": 5000},
        }
    )
    sent = ends.of("session")[before:]
    assert len(sent) == 1, sent
    event = sent[0]
    assert event["model"] == "claude-opus-5-5"
    # A list is fitted item by item: the path with the NUL goes, the other
    # stays; an object field by field: rows_below is clamped, not dropped.
    assert event["touched_files"] == ["/ok.py"]
    assert event["entered"] == {"text": "x", "rows_below": protocol.MAX_ROWS}
    assert event["permission_mode"] == "p" * 32
    assert record._sent["touched_files"] == ["/ok.py"]
    # A fact with no bringing it closer is dropped and not recorded.
    before = len(ends.of("session"))
    record._send_changed({"pid": "not-a-pid", "effort": "high"})
    event = ends.of("session")[before:][0]
    assert "pid" not in event and event["effort"] == "high"


def test_a_second_attach_does_not_starve_the_first(server, tmp_path):
    """What moved since the last send goes to the clients already attached
    before the newcomer's snapshot: the snapshot's own refresh is the road
    that broadcasts it, so nobody is left on the old word (§5 ruling 34)."""
    first, second = Client(), Client()
    client_a = server.connect(first.on_output, first.on_event, device="laptop")
    client_b = server.connect(second.on_output, second.on_event, device="desk")
    pty = spawn_agent(client_a, tmp_path)["pty"]
    client_a.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    assert record._sent.get("takes_prompt") is False
    # The box changed under the record, before any settle has run.
    original = record.box_facts
    record.box_facts = lambda: {**original(), "takes_prompt": True}
    client_b.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert first.of("session")[-1].get("takes_prompt") is True  # A heard the change
    assert second.of("session")[-1].get("takes_prompt") is True  # B's snapshot has it
    record.box_facts = original


def _word(ends: Client, fact: str):
    """The last word on *fact* a client heard, snapshot or event."""
    return [event[fact] for event in ends.of("session") if fact in event][-1]


def test_a_misread_at_an_attach_is_corrected_for_everyone(server, tmp_path):
    """§5 ruling 34, the race PR-S2's check found. A CLI that execs on its way
    up shows an empty cmdline for a third of a millisecond, so the process table
    can read True, False, True. The snapshot used to read it a second time and
    record nothing: told False over a `_sent` of True, the client was never
    corrected, and its tab refused the composer. The reads go through a fake
    process table, one at a time: an unread one would be a read too few, an
    extra read an IndexError."""
    along, newcomer = Client(), Client()
    client_a = server.connect(along.on_output, along.on_event, device="laptop")
    client_b = server.connect(newcomer.on_output, newcomer.on_event, device="desk")
    pty = spawn_agent(client_a, tmp_path)["pty"]
    client_a.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    table: list[bool] = []
    record.session.agent_is_running = lambda: table.pop(0)

    # True: a poll tells the one attached.
    table[:] = [True]
    record.refresh_process_facts()
    assert not table and _word(along, "agent_running") is True
    assert record._sent["agent_running"] is True

    # False, in the window, as a second client attaches: one read, everybody's.
    table[:] = [False]
    client_b.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert not table
    assert _word(newcomer, "agent_running") is False and _word(along, "agent_running") is False
    assert record._sent["agent_running"] is False

    # True: the next poll corrects both, which it could not if `_sent` said True.
    table[:] = [True]
    record.refresh_process_facts()
    assert not table
    assert _word(newcomer, "agent_running") is True and _word(along, "agent_running") is True
    assert record._sent["agent_running"] is True


def test_the_race_as_it_happened_needs_no_client_attached_first(server, tmp_path):
    """The first read recorded with nobody attached (its event dropped), the
    attach's own read False: the one client still ends on what `_sent` holds."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    record = server.core.sessions[pty]
    table = [True, False, True]
    record.session.agent_is_running = lambda: table.pop(0)
    record.refresh_process_facts()
    assert record._sent["agent_running"] is True
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert _word(ends, "agent_running") is False and record._sent["agent_running"] is False
    record.refresh_process_facts()
    assert not table and _word(ends, "agent_running") is True


@pytest.mark.parametrize(
    ("reader", "fact", "recorded_by"),
    [
        ("box_facts", "takes_prompt", "refresh_facts"),
        ("box_facts", "running_command", "refresh_process_facts"),
        ("launch_facts", "closing", "refresh_facts"),
        ("sandbox_facts", "sandboxed", "sandbox_changed"),
        ("process_facts", "agent_running", "refresh_process_facts"),
    ],
)
def test_every_tracked_fact_is_one_series(server, tmp_path, reader, fact, recorded_by):
    """The same for each kind of fact a poll or a settle also sends: after each
    of True, False, True the client attaching and the one attached hold the
    same word, and it is the word `_sent` holds."""
    along, newcomer = Client(), Client()
    client_a = server.connect(along.on_output, along.on_event, device="laptop")
    client_b = server.connect(newcomer.on_output, newcomer.on_event, device="desk")
    pty = spawn_agent(client_a, tmp_path)["pty"]
    client_a.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    original = getattr(record, reader)
    word = [True]
    if fact == "running_command":
        # What the poll's road reads of this one is the session's own.
        record.session.has_running_command = lambda: word[0]
    setattr(record, reader, lambda: {**original(), fact: word[0]})

    getattr(record, recorded_by)()
    assert _word(along, fact) is True and record._sent[fact] is True

    word[0] = False
    client_b.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert _word(newcomer, fact) is False and _word(along, fact) is False
    assert record._sent[fact] is False

    word[0] = True
    getattr(record, recorded_by)()
    assert _word(newcomer, fact) is True and _word(along, fact) is True
    assert record._sent[fact] is True
    setattr(record, reader, original)


def test_a_snapshot_reads_each_tracked_fact_once(server, tmp_path):
    """No fact read once for the change detection and again for the snapshot."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    record = server.core.sessions[pty]
    reads = dict.fromkeys(("box_facts", "launch_facts", "sandbox_facts", "process_facts"), 0)
    originals = {name: getattr(record, name) for name in reads}

    def counting(name: str):
        def read() -> dict:
            reads[name] += 1
            return originals[name]()

        return read

    for name in reads:
        setattr(record, name, counting(name))
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert reads == dict.fromkeys(reads, 1)
    for name, original in originals.items():
        setattr(record, name, original)


def test_a_subscribers_snapshot_is_the_same_series(server, tmp_path):
    """`core.py`'s subscribe path calls the same `snapshot`: a reading it makes
    is the attached client's too."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    table = [True, False, True]
    record.session.agent_is_running = lambda: table.pop(0)
    record.refresh_process_facts()
    assert _word(ends, "agent_running") is True
    assert record.snapshot()["agent_running"] is False
    assert _word(ends, "agent_running") is False
    record.refresh_process_facts()
    assert not table and _word(ends, "agent_running") is True


def test_a_snapshot_has_the_transcript_as_it_landed(server, tmp_path):
    """A worker's `transcript.update` moves the model ahead of its landing. The
    snapshot says what the landing recorded, and the landing says the rest to
    the attached and the attaching alike, so neither is left on another word."""
    along, newcomer = Client(), Client()
    client_a = server.connect(along.on_output, along.on_event, device="laptop")
    client_b = server.connect(newcomer.on_output, newcomer.on_event, device="desk")
    pty = spawn_agent(client_a, tmp_path)["pty"]
    client_a.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    record.session.transcript.model = lambda: "claude-opus-5-5"
    record.transcript_landed([], False)
    assert _word(along, "model") == "claude-opus-5-5"

    record.session.transcript.model = lambda: "claude-sonnet-5-5"  # updated, not landed
    client_b.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert _word(newcomer, "model") == "claude-opus-5-5"

    record.transcript_landed([], False)
    assert _word(newcomer, "model") == "claude-sonnet-5-5"
    assert _word(along, "model") == "claude-sonnet-5-5"


def test_the_close_budget_running_out_is_an_event_and_force_ends_the_pty(server, tmp_path, monkeypatch):
    """The graceful close on a shell that never leaves: the service's poll
    runs out its budget and says so (a `close` event, `state: budget`);
    the client's answer, `close force: true`, ends the pty."""
    from collins.service import session as session_mod

    monkeypatch.setattr(session_mod, "SHELL_EXIT_TICKS", 2)
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty, _screen = _ready_agent(server, client, tmp_path)
    # cat is the shell and runs no command: the close goes straight to the
    # shell's exit, which cat ignores (it echoes `exit`). The exit text is
    # a typed command here, not Claude's Ctrl+C Ctrl+C, which would kill cat.
    client.request({"t": "close", "pty": pty, "mode": "exit", "text": "/exit\r"})
    assert pump(5, lambda: any(e.get("state") == "budget" for e in ends.of("close")))
    budget = [e for e in ends.of("close") if e.get("state") == "budget"][-1]
    assert budget["pty"] == pty and budget["phase"] == "shell"
    assert pty in server.core.ptys.ptys  # nothing was killed on the service's own
    client.request({"t": "close", "pty": pty, "mode": "exit", "force": True})
    assert pump(3, lambda: pty not in server.core.ptys.ptys)
    assert ends.of("pty-exited")


def test_a_cut_seeds_the_box_and_refuses_a_foreign_paste(server, tmp_path):
    """The composer's cut end to end: the box's text comes back as a
    `seeded` event and the box is erased; a box holding a paste stand-in
    that isn't ours comes back `refused`. The agent is cat here, so the
    'agent running' question is answered for it."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty, screen = _ready_agent(server, client, tmp_path)
    record = server.core.sessions[pty]
    record.session.agent_is_running = lambda: True
    record.refresh_process_facts()  # recorded, as the box read consults it
    client.send_input(pty, "❯\xa0hello".encode())
    assert pump(3, lambda: "hello" in screen.capture_contents())
    handle = client.request({"t": "cut", "pty": pty})["handle"]
    assert record.composer_open() is True and handle in record.cuts
    assert pump(5, lambda: _cut_state(ends, handle) == "seeded")
    seeded = [e for e in ends.of("cut") if e.get("handle") == handle][-1]
    # cat's bare screen has no bottom border: the box read runs to the
    # screen's last row, so the seed carries the empty rows below.
    assert seeded["text"].rstrip("\n") == "hello" and seeded["pty"] == pty
    assert pump(3, lambda: handle not in record.cuts)  # the sink is let go of once it told
    # A stand-in no paste-back of ours left: refused.
    client.send_input(pty, b"\r")
    client.send_input(pty, "❯\xa0[Pasted text #1 +3 lines]".encode())
    assert pump(3, lambda: "+3 lines" in screen.capture_contents())
    handle = client.request({"t": "cut", "pty": pty})["handle"]
    assert pump(5, lambda: _cut_state(ends, handle) == "refused")
    assert handle not in record.cuts


def test_a_person_who_writes_is_remembered_for_the_records_life(server, tmp_path):
    """`composing`: the resumer types nothing into such a session by itself.
    Neither the composer closing nor its client going takes it back, and it says
    nothing of another session."""
    client = server.connect(lambda *a: None, lambda e: None, device="laptop")
    pty, _screen = _ready_agent(server, client, tmp_path)
    other, _screen = _ready_agent(server, client, tmp_path)
    record = server.core.sessions[pty]
    assert record.composing is False
    assert client.request({"t": "composing", "pty": pty}) == {}
    assert record.composing is True and server.core.sessions[other].composing is False
    assert not record.session.pty.had_input()  # it is no input
    client.request({"t": "cut.cancel", "pty": pty})
    client.request({"t": "detach", "pty": pty})
    assert record.composing is True
    with pytest.raises(loopback.RequestRefused):
        client.request({"t": "composing", "pty": 9999})


def test_an_adopted_session_has_nobody_writing(tmp_path, monkeypatch):
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=600.0)
    fresh = None
    try:
        stage_cli("sleep 300")
        pty = spawn_agent(client, tmp_path)["pty"]
        client.request({"t": "composing", "pty": pty})
        assert core.sessions[pty].composing is True
        fresh = _restarted(core, tmp_path)
        assert fresh.sessions[pty].composing is False
    finally:
        if fresh is not None:
            fresh.shutdown()
        srv.shutdown()
        pump(0.5)


def test_a_cut_whose_text_would_not_frame_is_refused_before_the_erase(server, tmp_path, monkeypatch):
    """D55 over the loopback: a box whose text, expanded, is over the `cut`
    event's byte budget is not cut. The `cut` request is refused with a
    msgid the client translates, the pty receives no erase keystroke, no
    `cut` event is sent, and the box still holds its text; the composer is
    open (empty) over it as the service sees it. A box that fits is cut."""
    from collins.service.session import CUT_TOO_LARGE_MSGID

    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty, screen = _ready_agent(server, client, tmp_path)
    record = server.core.sessions[pty]
    record.session.agent_is_running = lambda: True
    record.refresh_process_facts()  # recorded, as the box read consults it
    client.send_input(pty, "❯\xa0hello there".encode())
    assert pump(3, lambda: "hello there" in screen.capture_contents())
    writes = []
    monkeypatch.setattr(server.core.ptys, "write", lambda pty_id, data, launch=False: writes.append(data))
    monkeypatch.setattr(protocol, "EVENT_TEXT_BYTES", 8)  # "hello there" is more than the frame may carry
    with pytest.raises(loopback.RequestRefused) as refused:
        client.request({"t": "cut", "pty": pty})
    assert refused.value.error == protocol.ERROR_REFUSED and refused.value.msgid == CUT_TOO_LARGE_MSGID
    pump(0.5)
    assert writes == [] and not record.cuts and not ends.of("cut")
    assert "hello there" in screen.capture_contents()
    assert record.composer_open() is True  # open, empty, over the intact box
    # With room for it, the same box is cut.
    monkeypatch.setattr(protocol, "EVENT_TEXT_BYTES", protocol.MAX_FRAME - 4096)
    handle = client.request({"t": "cut", "pty": pty})["handle"]
    assert pump(5, lambda: _cut_state(ends, handle) == "seeded")
    assert writes, "the erase keystrokes went to the pty"


def test_a_stale_cuts_cancel_by_handle_leaves_the_newer_cut_alive(server, tmp_path):
    """The tab calls a stale seed's cut off by its handle (the unknown-
    handle stash of `_on_cut_event`): a cancel naming a handle the record
    has let go of ends nothing, least of all the chain a newer composer's
    cut is running; a cancel naming the live cut ends that one."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    stale = client.request({"t": "cut", "pty": pty})["handle"]
    newer = client.request({"t": "cut", "pty": pty})["handle"]  # supersedes: `stale` is over
    assert stale not in record.cuts and record._chain.handle == newer
    client.request({"t": "cut.cancel", "pty": pty, "handle": stale})
    assert newer in record.cuts and record._chain is not None and record._chain.handle == newer
    assert _cut_state(ends, newer) is None  # the newer cut was told nothing
    client.request({"t": "cut.cancel", "pty": pty, "handle": newer})
    assert newer not in record.cuts and record._chain is None
    assert _cut_state(ends, newer) == "cancelled"


def test_a_stash_with_a_lone_surrogate_still_reaches_the_client(server, tmp_path):
    """The stash's byte fit runs inside the event's try: a text the measure
    could once not take (a lone surrogate) is still told, as far as the
    protocol carries it, rather than lost with an exception."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    record.stash_draft("kept \ud800 draft")  # must not raise
    record.stash_draft("kept draft")
    assert [e["text"] for e in ends.of("composer") if e.get("what") == "stash"][-1] == "kept draft"


def test_a_stashed_first_prompt_is_followed_by_the_word_that_none_waits(server, tmp_path):
    """A CLI that never came up prints nothing after its prompt was handed
    back, so no settle would tell the client `new_chat_prompt` is gone: the
    stash does, after the text (the window lets a tab go by that fact)."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path, prompt="a first prompt")["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    assert ends.of("session")[0]["new_chat_prompt"] == "a first prompt"
    del ends.events[:]
    record.session.new_chat_prompt = None  # what the poll does as it gives up
    record.stash_draft("a first prompt")
    told = [
        "stash" if e.get("what") == "stash" else "none waits"
        for e in ends.events
        if e.get("what") == "stash" or e.get("new_chat_prompt", "") is None
    ]
    assert told == ["stash", "none waits"]


def test_a_cut_that_finds_nothing_ends_with_a_cancelled_word(server, tmp_path):
    """An empty box: the settle agrees with itself and cuts nothing; the
    client hears `cancelled` and the record lets the handle go."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty, screen = _ready_agent(server, client, tmp_path)
    record = server.core.sessions[pty]
    record.session.agent_is_running = lambda: True
    client.send_input(pty, b"\xe2\x9d\xaf\xc2\xa0")
    assert pump(3, lambda: "❯" in screen.capture_contents())
    handle = client.request({"t": "cut", "pty": pty})["handle"]
    assert pump(5, lambda: _cut_state(ends, handle) == "cancelled")
    assert handle not in record.cuts


def test_a_cut_cancel_is_scoped_to_the_clients_own_cuts(server, tmp_path):
    first, second = Client(), Client()
    client_a = server.connect(first.on_output, first.on_event, device="laptop")
    client_b = server.connect(second.on_output, second.on_event, device="desk")
    pty = spawn_agent(client_a, tmp_path)["pty"]
    client_a.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    client_b.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    a_handle = client_a.request({"t": "cut", "pty": pty})["handle"]
    b_handle = client_b.request({"t": "cut", "pty": pty})["handle"]
    client_a.request({"t": "cut.cancel", "pty": pty})  # no handle: every one of A's, none of B's
    assert a_handle not in record.cuts and b_handle in record.cuts
    assert [e["state"] for e in first.of("cut") if e.get("handle") == a_handle] == ["cancelled"]
    assert not [e for e in second.of("cut") if e.get("handle") == b_handle]


def test_sandbox_drop_refuses_a_path_the_service_did_not_derive(server, tmp_path):
    """Through the core: with no derive behind it, a drop naming a plan file
    is refused and the file stays (rule 5)."""
    probe = tmp_path / "probe.json"
    probe.write_text("{}")

    class Host:
        def release(self, box):
            pass

        def forget_box(self, box):
            pass

    server.core.start_sandbox(host=lambda: Host(), grants=lambda: None)
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    with pytest.raises(loopback.RequestRefused) as refused:
        client.request({"t": "sandbox.drop", "box": "a" * 32, "plan": str(probe)})
    assert refused.value.error == protocol.ERROR_REFUSED
    assert probe.exists()


def test_session_resolved_settles_the_box_and_syncs_the_grants(
    app_state, projects_dir, tmp_path, monkeypatch
):
    monkeypatch.setenv("SHELL", CAT)
    _root, ids = projects_dir
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    settled, synced = [], []

    class Host:
        def settle_box(self, session_id, box, workspace, owed):
            settled.append((session_id, box, workspace, owed))
            return True

    class Grants:
        def sync(self, box, done=None):
            synced.append(box)

        def shutdown(self):
            pass

    core.sandbox_host, core.sandbox_grants = Host(), Grants()
    srv = loopback.LoopbackServer(core)
    try:
        ends = Client()
        client = srv.connect(ends.on_output, ends.on_event, device="laptop")
        pty = spawn_agent(client, tmp_path)["pty"]
        record = core.sessions[pty]
        from collins.providers import SessionOptions

        record.session.options = SessionOptions(sandbox=True, sandbox_box="b" * 32)
        record.session.sandbox_box = "b" * 32  # what the launch records off its plan
        record.session.session_id = ids["alpha1"]
        core.session_resolved(record, ids["alpha1"])
        assert settled == [(ids["alpha1"], "b" * 32, str(tmp_path), False)]
        assert synced == ["b" * 32]
        assert core.ptys.get(pty).session == ids["alpha1"]
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_shell_opened_before_the_spawn_is_refiled_once_it_names_its_session(server, tmp_path):
    """A new-chat screen's shell has no handle at its spawn; `panel.key`
    with the handle (the tab's, after the agent's spawn) puts it among
    the session's shells, and the resolve re-files its history."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    spawn = {"t": "spawn", "kind": "shell", "cwd": str(tmp_path), "cols": 80, "rows": 24}
    shell = client.request(spawn)["pty"]
    assert server.core.ptys.get(shell).handle is None
    reply = spawn_agent(client, tmp_path)
    agent, handle = reply["pty"], reply["handle"]
    client.request({"t": "panel.key", "pty": shell, "history": None, "handle": handle})
    assert server.core.ptys.get(shell).handle == handle
    record = server.core.sessions[agent]
    record.session.session_id = "11111111-2222-3333-4444-555555555555"
    record.session_resolved("11111111-2222-3333-4444-555555555555")
    assert server.core.ptys.get(shell).history == "11111111-2222-3333-4444-555555555555"


def test_a_transcript_path_outside_the_projects_is_refused(server, tmp_path, monkeypatch):
    from collins import sessions as sessions_mod

    monkeypatch.setattr(sessions_mod, "CLAUDE_PROJECTS_DIR", tmp_path / "projects")
    (tmp_path / "projects" / "p").mkdir(parents=True)
    inside = tmp_path / "projects" / "p" / "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0.jsonl"
    inside.write_text("")
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    for bad in (str(tmp_path / "elsewhere.jsonl"), "/etc/passwd", str(tmp_path / "projects" / "p" / "x.txt")):
        with pytest.raises(loopback.RequestRefused):
            client.request({"t": "transcript.set", "pty": pty, "path": bad})
        with pytest.raises(loopback.RequestRefused):
            client.request({"t": "transcript.relocate", "pty": pty, "path": bad})
    client.request({"t": "transcript.set", "pty": pty, "path": str(inside)})
    assert server.core.sessions[pty].session.transcript_path == str(inside)
    client.request({"t": "transcript.set", "pty": pty, "path": None})


def test_a_prompt_only_when_empty_is_refused_off_the_live_screen(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty, screen = _ready_agent(server, client, tmp_path)
    with pytest.raises(loopback.RequestRefused) as refused:  # cat's box: never the CLI's empty one
        client.request({"t": "prompt", "pty": pty, "text": "hello", "when_empty": True})
    assert refused.value.error == protocol.ERROR_REFUSED
    assert "hello" not in screen.capture_contents()
    client.request({"t": "prompt", "pty": pty, "text": "hello"})  # unconditional: typed
    assert pump(3, lambda: "hello" in screen.capture_contents())


# -- the resolver's budget on the service -----------------------------------------------------


def _resolver_rig(server, client, tmp_path, monkeypatch, attach):
    """A fresh spawn (no id) whose resolver polls fast and has a short
    background budget, over a projects dir of the test's own."""
    from collins.service import session as session_mod

    monkeypatch.setattr(session_mod, "RESOLVER_POLL_MS", 20)
    monkeypatch.setattr(session_mod, "RESOLVER_BACKGROUND_TICKS", 3)
    projects = tmp_path / "projects"
    projects.mkdir()
    cwd = tmp_path / "work"
    cwd.mkdir()
    server.core.start_activity()  # the tracker is what re-arms the resolver on a submit
    pty = spawn_agent(client, cwd)["pty"]
    if attach:
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    from collins import sessions as sessions_mod

    monkeypatch.setattr(sessions_mod, "CLAUDE_PROJECTS_DIR", projects)  # the provider reads it live
    return pty, record, projects, cwd


def _write_transcript(projects, cwd, session_id):
    import re

    directory = projects / re.sub(r"[^A-Za-z0-9]", "-", str(cwd))
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{session_id}.jsonl").write_text('{"type":"summary"}\n')


def test_mapped_is_whether_a_client_is_attached(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    record = server.core.sessions[pty]
    assert record.mapped() is False
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert record.mapped() is True
    client.request({"t": "detach", "pty": pty})
    assert record.mapped() is False


def test_an_attached_session_idling_past_the_budget_still_resolves_on_its_submit(
    server, tmp_path, monkeypatch
):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty, record, projects, cwd = _resolver_rig(server, client, tmp_path, monkeypatch, attach=True)
    session = record.session
    pump(0.4)  # many times the background budget
    assert session._resolver_source is not None  # a client is attached: no pause
    client.request({"t": "write", "pty": pty, "text": "hello\r"})
    sid = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    _write_transcript(projects, cwd, sid)
    assert pump(3, lambda: session.session_id == sid)
    assert any(e.get("session") == sid for e in ends.of("session"))


def test_a_detached_session_pauses_after_the_budget_and_resumes_on_attach(
    server, tmp_path, monkeypatch
):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty, record, projects, cwd = _resolver_rig(server, client, tmp_path, monkeypatch, attach=False)
    session = record.session
    assert pump(2, lambda: session._resolver_source is None)  # the budget ran out
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert session._resolver_source is not None  # resumed on the attach
    client.request({"t": "write", "pty": pty, "text": "hello\r"})
    sid = "1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    _write_transcript(projects, cwd, sid)
    assert pump(3, lambda: session.session_id == sid)


def test_a_submit_resumes_a_paused_resolver_before_the_write_lands(server, tmp_path, monkeypatch):
    """A detached session with a prompt typed through the API (start_session's
    road): the submit itself re-arms the resolver, with its baseline taken
    before the transcript the submit creates can exist."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty, record, projects, cwd = _resolver_rig(server, client, tmp_path, monkeypatch, attach=False)
    session = record.session
    assert pump(2, lambda: session._resolver_source is None)
    client.request({"t": "write", "pty": pty, "text": "hello\r"})
    assert session._resolver_source is not None
    sid = "2f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    _write_transcript(projects, cwd, sid)
    assert pump(3, lambda: session.session_id == sid)


REPORTS = {
    "focus": b"\x1b[I",
    "motion": b"\x1b[<35;10;4M",
    "wheel": b"\x1b[<64;10;4M\x1b[<65;10;4M",
    "release": b"\x1b[<0;10;4m",
    "colour scheme": b"\x1b[?997;1n",
}

# Every way a client has of writing to an agent's pty.
INPUT_ROADS = {
    "a key": lambda client, pty: client.send_input(pty, b"h"),
    "a click": lambda client, pty: client.send_input(pty, b"\x1b[<0;10;4M"),
    "a paste": lambda client, pty: client.send_input(pty, b"\x1b[200~hello\x1b[201~"),
    "a report and a key": lambda client, pty: client.send_input(pty, b"\x1b[Ih"),
    "prompt": lambda client, pty: client.request({"t": "prompt", "pty": pty, "text": "hello"}),
    "prompt, unfocused": lambda client, pty: client.request(
        {"t": "prompt", "pty": pty, "text": "hello", "focus": False}
    ),
    "write": lambda client, pty: client.request({"t": "write", "pty": pty, "text": "h"}),
    "a drop": lambda client, pty: client.request(
        {"t": "write", "pty": pty, "text": "@a.py ", "mention": True}
    ),
    "send": lambda client, pty: client.request(
        {"t": "send", "pty": pty, "text": "hello", "composer_open": True}
    ),
    "model": lambda client, pty: client.request(
        {"t": "switch", "pty": pty, "model": "opus", "composer_open": False}
    ),
    "effort": lambda client, pty: client.request(
        {"t": "switch", "pty": pty, "effort": "high", "composer_open": False}
    ),
    "mention": lambda client, pty: client.request({"t": "mention", "pty": pty, "path": "/work/a.py"}),
    "draft": lambda client, pty: client.request({"t": "draft.restore", "pty": pty, "text": "hello"}),
}


@pytest.mark.parametrize("attach", [True, False], ids=["attached", "not attached"])
@pytest.mark.parametrize("road", INPUT_ROADS)
def test_a_session_claims_a_transcript_only_once_something_was_sent(
    server, tmp_path, monkeypatch, road, attach
):
    """A new session with nothing sent to it leaves what appears in its
    folder alone (a `claude` outside Collins wrote it), the terminal's own
    reports notwithstanding; every road to its pty counts as sending, with
    the client attached or not."""
    from collins.service import session as session_mod

    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty, record, projects, cwd = _resolver_rig(server, client, tmp_path, monkeypatch, attach=attach)
    monkeypatch.setattr(session_mod, "RESOLVER_BACKGROUND_TICKS", 10_000)
    monkeypatch.setattr(session_mod.Session, "takes_prompt", lambda self: True)
    monkeypatch.setattr(session_mod.Session, "agent_is_running", lambda self: True)
    session = record.session
    for report in REPORTS.values():
        client.send_input(pty, report)
    sid = "6f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    _write_transcript(projects, cwd, sid)
    pump(0.15)  # several polls
    assert session._resolver_source is not None and session.session_id is None
    INPUT_ROADS[road](client, pty)
    assert pump(3, lambda: session.session_id == sid)


def test_a_new_chats_prompt_resolves_its_session(server, tmp_path, monkeypatch):
    """The prompt a spawn carries: held, then typed once the box is empty."""
    from collins import sessions as sessions_mod
    from collins.service import session as session_mod

    monkeypatch.setattr(session_mod, "RESOLVER_POLL_MS", 20)
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(sessions_mod, "CLAUDE_PROJECTS_DIR", projects)
    monkeypatch.setattr(session_mod.Session, "takes_prompt", lambda self: True)
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path, prompt="build the thing")["pty"]
    session = server.core.sessions[pty].session
    assert pump(3, lambda: session.new_chat_prompt is None)
    sid = "7f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    _write_transcript(projects, tmp_path, sid)
    assert pump(3, lambda: session.session_id == sid)


def test_two_new_sessions_in_one_folder_and_the_one_sent_a_prompt_gets_its_id(
    server, tmp_path, monkeypatch
):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    _pty, unused, projects, cwd = _resolver_rig(server, client, tmp_path, monkeypatch, attach=True)
    sender_pty = spawn_agent(client, cwd)["pty"]
    sender = server.core.sessions[sender_pty].session
    client.request({"t": "attach", "pty": sender_pty, "cols": 80, "rows": 24})
    client.send_input(sender_pty, b"hello\r")
    # The unused one polls first with the transcript there: the order that lost it.
    sid = "8f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    _write_transcript(projects, cwd, sid)
    unused.session._resolve_transcript()
    assert unused.session.session_id is None
    assert pump(3, lambda: sender.session_id == sid)
    pump(0.1)
    assert unused.session.session_id is None


def test_two_new_sessions_launched_with_ids_each_get_their_own_transcript(
    server, tmp_path, monkeypatch
):
    """The whole road, a shell and a CLI that takes `--session-id` in it: the
    second of two sessions in one folder is prompted first, and no client is
    told an id before the file is there."""
    from collins import sessions as sessions_mod
    from collins.service import session as session_mod

    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(session_mod, "RESOLVER_POLL_MS", 20)
    projects, work = tmp_path / "projects", tmp_path / "work"
    work.mkdir()
    folder = projects / re.sub(r"[^A-Za-z0-9]", "-", str(work))
    folder.mkdir(parents=True)
    monkeypatch.setattr(sessions_mod, "CLAUDE_PROJECTS_DIR", projects)
    stage_cli(
        'for word; do [ "$last" = --session-id ] && sid=$word; last=$word; done\n'
        f'echo "it is up"; read line; echo "{{}}" > {shlex.quote(str(folder))}/$sid.jsonl; exec sleep 300',
        lists="--session-id <uuid>",
    )
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    ptys = [spawn_agent(client, work)["pty"] for _ in range(2)]
    first, second = (server.core.sessions[pty].session for pty in ptys)
    wanted = [first.minted_id, second.minted_id]
    assert None not in wanted and wanted[0] != wanted[1]
    for pty in ptys:
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        screen = server.core.ptys.get(pty).screen
        assert pump(5, lambda screen=screen: "it is up" in screen.capture_contents())
    client.send_input(ptys[1], b"hello\r")
    assert pump(5, lambda: second.session_id == wanted[1])
    client.send_input(ptys[0], b"x")  # sent something, and submitted nothing
    pump(0.2)
    assert first.session_id is None and _last_fact(ends, ptys[0], "session") is None
    client.send_input(ptys[0], b"\r")
    assert pump(5, lambda: first.session_id == wanted[0])
    assert pump(2, lambda: _last_fact(ends, ptys[0], "session") == wanted[0])


# -- the pty's row and the id a session was launched with -------------------------------


@pytest.fixture
def rows(server):
    """Every row the state writer is handed, in order, as (pty, row)."""
    written: list[tuple[int, dict | None]] = []
    server.core.ptys._record = lambda pty, row: written.append((pty, row and dict(row)))
    return written


def _of(rows, pty):
    return [row for wrote, row in rows if wrote == pty]


def test_a_fresh_spawns_row_carries_the_minted_id_from_its_first_write(server, rows, tmp_path):
    """The id was minted with the command, before there was a pty."""
    stage_cli("exec sleep 300", lists="--session-id <uuid>")
    client = server.connect(lambda *a: None, lambda e: None)
    pty = spawn_agent(client, tmp_path)["pty"]
    session = server.core.sessions[pty].session
    assert session.minted_id is not None
    first = _of(rows, pty)[0]
    assert first["minted"] == session.minted_id and "session" not in first


def test_the_row_loses_minted_at_the_bind(server, rows, tmp_path, monkeypatch):
    stage_cli("exec sleep 300", lists="--session-id <uuid>")
    client = server.connect(lambda *a: None, lambda e: None)
    pty, record, projects, cwd = _resolver_rig(server, client, tmp_path, monkeypatch, attach=True)
    sid = record.session.minted_id
    _write_transcript(projects, cwd, sid)
    assert pump(3, lambda: record.session.session_id == sid)
    written = _of(rows, pty)
    assert written[-1]["session"] == sid and "minted" not in written[-1]
    assert [r for r in written if "session" in r and "minted" in r] == []
    # From the first write to the bind there is always one of the two.
    assert all("session" in r or r.get("minted") == sid for r in written)


def test_session_minted_on_a_live_pty_rewrites_the_row(server, rows, tmp_path):
    """The retype's road: the CLI of a live pty is started again. The row
    comes out the same whichever is first, the id or the pty."""
    core = server.core
    client = server.connect(lambda *a: None, lambda e: None)
    pty = spawn_agent(client, tmp_path)["pty"]  # a CLI without the flag: no id yet
    record = core.sessions[pty]
    assert "minted" not in _of(rows, pty)[-1]
    one, two = (f"{n}f1e2d3c-4b5a-4978-8796-a5b4c3d2e1f0" for n in (1, 2))
    for sid in (one, two):
        core.session_minted(record, sid)
        assert _of(rows, pty)[-1]["minted"] == sid
    count = len(rows)
    core.session_minted(record, two)  # as the spawn has it already: nothing to write
    assert len(rows) == count
    core.session_minted(record, None)
    assert "minted" not in _of(rows, pty)[-1] and len(rows) == count + 1

    core.ptys.get(pty).session = "bound"
    core.session_minted(record, one)
    assert len(rows) == count + 1 and core.ptys.get(pty).minted == ""
    core.session_minted(SimpleNamespace(handle="s-0", pty=lambda: None), one)  # nothing spawned yet
    assert len(rows) == count + 1


@pytest.mark.parametrize(
    "how",
    [
        {"session": "3f1e2d3c-4b5a-4978-8796-a5b4c3d2e1f0"},
        {"continue_recent": True},
    ],
    ids=["resume", "continue"],
)
def test_a_resume_and_a_continue_write_no_minted(server, rows, tmp_path, how):
    stage_cli("exec sleep 300", lists="--session-id <uuid>")
    client = server.connect(lambda *a: None, lambda e: None)
    pty = spawn_agent(client, tmp_path, **how)["pty"]
    assert "--session-id" not in server.core.sessions[pty].session.initial_command
    assert _of(rows, pty) and all("minted" not in row for row in _of(rows, pty))


def test_a_forks_row_carries_the_id_it_was_launched_with(server, rows, tmp_path):
    stage_cli("exec sleep 300", lists="--session-id <uuid>")
    client = server.connect(lambda *a: None, lambda e: None)
    origin = "3f1e2d3c-4b5a-4978-8796-a5b4c3d2e1f0"
    pty = spawn_agent(client, tmp_path, session=origin, fork=True)["pty"]
    session = server.core.sessions[pty].session
    sid = session.minted_id
    assert sid not in (None, origin) and (session.session_id, session.fork) == (None, False)
    assert f"--resume {origin} --fork-session --session-id {sid}" in session.initial_command
    assert _of(rows, pty)[0]["minted"] == sid and all("session" not in row for row in _of(rows, pty))


def test_a_fork_with_a_cli_that_takes_no_id_wears_its_origins(server, rows, tmp_path):
    client = server.connect(lambda *a: None, lambda e: None)
    origin = "3f1e2d3c-4b5a-4978-8796-a5b4c3d2e1f0"
    pty = spawn_agent(client, tmp_path, session=origin, fork=True, fork_resolve=True)["pty"]
    session = server.core.sessions[pty].session
    assert (session.session_id, session.fork, session.fork_of) == (origin, True, None)
    assert session.fork_resolve and session.minted_id is None
    assert "--session-id" not in session.initial_command
    assert _of(rows, pty) and all("minted" not in row for row in _of(rows, pty))


ORIGIN = "3f1e2d3c-4b5a-4978-8796-a5b4c3d2e1f0"


def test_a_fork_under_its_origins_id_is_never_said_to_run(tmp_path, monkeypatch):
    """Its row holds its origin's id, so a `cli` there would have a crash
    resume the origin. The row says `fork` instead, for the service that
    adopts it too, which builds the session as the origin's."""
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=600.0)
    fresh = None
    try:
        written = []
        core.ptys._record = lambda pty, row: written.append(row and dict(row))
        stage_cli("sleep 300")
        pty = spawn_agent(client, tmp_path, session=ORIGIN, fork=True)["pty"]
        assert pump(5, lambda: _cli_up(core, pty))
        assert core.sessions[pty].cli_ever_ran and pty in core.ptys.ptys
        assert written and all(row["fork"] is True and "cli" not in row for row in written)
        assert written[-1]["session"] == ORIGIN
        fresh = _restarted(core, tmp_path)
        assert fresh.sessions[pty].cli_ever_ran and fresh.sessions[pty].session.fork is False
        row = fresh.ptys.get(pty).row()
        assert row["fork"] is True and row["session"] == ORIGIN and "cli" not in row
    finally:
        if fresh is not None:
            fresh.shutdown()
        srv.shutdown()
        pump(0.5)


@pytest.mark.parametrize("forked", [False, True])
def test_the_row_says_cli_once_the_cli_is_up_and_a_restart_keeps_it(tmp_path, monkeypatch, forked):
    """A fork launched under an id of its own is a session like any other."""
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=600.0)
    fresh = None
    try:
        written = []
        core.ptys._record = lambda pty, row: written.append(row and dict(row))
        stage_cli("sleep 300", lists="--session-id <uuid>")
        how = {"session": ORIGIN, "fork": True} if forked else {}
        pty = spawn_agent(client, tmp_path, **how)["pty"]
        assert "cli" not in written[0]  # a shell so far
        assert pump(5, lambda: _cli_up(core, pty))
        assert written[-1]["cli"] is True and all("fork" not in row for row in written)
        fresh = _restarted(core, tmp_path)
        assert fresh.ptys.get(pty).row()["cli"] is True
        # One written before the field was gains it as it is adopted.
        old = {k: v for k, v in fresh.ptys.get(pty).row().items() if k != "cli"}
        fresh.ptys.get(pty).cli_runs = False
        assert "cli" not in fresh.ptys.get(pty).row() and "cli" not in old
        fresh.sessions.pop(pty)
        fresh.adopt_session(fresh.ptys.get(pty))
        assert fresh.ptys.get(pty).row()["cli"] is True
    finally:
        if fresh is not None:
            fresh.shutdown()
        srv.shutdown()
        pump(0.5)


def test_a_cli_that_takes_a_startup_programs_place_is_said_to_run(server, rows, tmp_path):
    """*running* is true from a `.zshrc`'s program on, so the CLI coming up
    is no change of it."""
    client = server.connect(lambda *a: None, lambda e: None)
    pty = spawn_agent(client, tmp_path)["pty"]
    core, record = server.core, server.core.sessions[pty]
    # The facts are said by hand from here: no look of the service's own.
    record.refresh_facts = record.refresh_process_facts = lambda: None
    known = [False]
    record.agent_running = lambda: known[0]
    core.cli_changed(record, True)
    assert "cli" not in core.ptys.get(pty).row()
    known[0] = True
    core.cli_changed(record, True)
    assert _of(rows, pty)[-1]["cli"] is True
    written = len(rows)
    core.cli_changed(record, True)
    assert len(rows) == written
    # One look that misses it, and the next that finds it again.
    known[0] = False
    core.cli_changed(record, True)
    assert "cli" not in _of(rows, pty)[-1]
    known[0] = True
    core.cli_changed(record, True)
    assert _of(rows, pty)[-1]["cli"] is True
    # It leaves, and something else runs in its shell: `cli_ever_ran` stands.
    known[0] = False
    core.cli_changed(record, False)
    assert "cli" not in _of(rows, pty)[-1]
    written = len(rows)
    core.cli_changed(record, True)
    assert record.cli_ever_ran and len(rows) == written and "cli" not in _of(rows, pty)[-1]
    known[0] = True  # started again there
    core.cli_changed(record, True)
    assert _of(rows, pty)[-1]["cli"] is True


def test_a_stop_records_the_sessions_whose_cli_ran(app_state, tmp_path, monkeypatch):
    """Not a shell an agent left, whose session its person had ended, nor a
    fork under its origin's id, which would name the origin."""
    monkeypatch.setenv("SHELL", "/bin/sh")
    core, state = _core_with_state(app_state, tmp_path)
    core._note_run()
    monkeypatch.setattr(core.ptys, "_record", None)  # the rows are not the point
    srv = loopback.LoopbackServer(core)
    client = srv.connect(lambda *a: None, lambda e: None)
    left = "3f1e2d3c-4b5a-4978-8796-a5b4c3d2e1f1"
    forked = "3f1e2d3c-4b5a-4978-8796-a5b4c3d2e1f2"
    try:
        stage_cli("sleep 300")
        runs = spawn_agent(client, tmp_path, session=ORIGIN)["pty"]
        fork = spawn_agent(client, tmp_path, session=forked, fork=True)["pty"]
        assert pump(8, lambda: _cli_up(core, runs) and _cli_up(core, fork))
        stage_cli("read line")
        shell = spawn_agent(client, tmp_path, session=left)["pty"]
        client.request({"t": "attach", "pty": shell, "cols": 80, "rows": 24})  # or it would be ended
        assert pump(8, lambda: _cli_up(core, shell))
        client.send_input(shell, b"\r")
        assert pump(8, lambda: _tick(core, shell) or not core.ptys.get(shell).has_running_command())
        assert {core.sessions[p].session.session_id for p in (runs, fork, shell)} == {ORIGIN, forked, left}
        done = []
        assert core.stop_sessions(done=lambda: done.append(True)) == [ORIGIN]
        assert state.get_resume_on_start() == [ORIGIN]
        assert state.get_service_run(core.app_id)["ended"] == [ORIGIN]
        assert pump(20, lambda: bool(done))
    finally:
        srv.shutdown()
        pump(0.5)


def test_another_program_in_the_shell_a_cli_left_is_not_the_cli(tmp_path, monkeypatch):
    """An editor or a build started there is no session to bring back; in
    real processes, and at a restart's adoption of one."""
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=600.0)
    fresh = None
    try:
        cli = stage_cli("read line")
        pty = spawn_agent(client, tmp_path)["pty"]
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})  # or its shell would be ended
        live = core.ptys.get(pty)

        def says(cli_up, running=True):
            _tick(core, pty)
            return live.has_running_command() is running and ("cli" in live.row()) is cli_up

        assert pump(8, lambda: says(True))
        client.send_input(pty, b"\r")
        assert pump(8, lambda: says(False, running=False))
        client.send_input(pty, b"sleep 300\r")
        assert pump(8, lambda: says(False)) and core.sessions[pty].cli_ever_ran
        client.send_input(pty, b"\x03")
        assert pump(8, lambda: says(False, running=False))
        client.send_input(pty, cli.encode() + b"\r")
        assert pump(8, lambda: says(True))
        client.send_input(pty, b"\r")
        assert pump(8, lambda: says(False, running=False))
        client.send_input(pty, b"sleep 300\r")
        assert pump(8, lambda: says(False))
        live.cli_runs = True  # as a row the last service left could say
        assert live.row()["cli"] is True
        fresh = _restarted(core, tmp_path)
        assert fresh.ptys.get(pty).has_running_command()
        assert "cli" not in fresh.ptys.get(pty).row()
    finally:
        if fresh is not None:
            fresh.shutdown()
        srv.shutdown()
        pump(0.5)


@pytest.mark.parametrize("said", [True, False])
def test_an_adoption_that_cannot_look_leaves_the_rows_word(tmp_path, monkeypatch, said):
    from collins.service import session as session_mod

    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=600.0)
    fresh = None
    try:
        stage_cli("sleep 300")
        pty = spawn_agent(client, tmp_path)["pty"]
        assert pump(5, lambda: _cli_up(core, pty))
        core.ptys.get(pty).cli_runs = said

        def unreadable(self):
            raise OSError("no /proc")

        with monkeypatch.context() as patch:
            patch.setattr(session_mod.Session, "agent_is_running", unreadable)
            fresh = _restarted(core, tmp_path)
        assert ("cli" in fresh.ptys.get(pty).row()) is said
    finally:
        if fresh is not None:
            fresh.shutdown()
        srv.shutdown()
        pump(0.5)


def test_no_client_is_told_a_minted_id(app_state, projects_dir, tmp_path, monkeypatch):
    """A subscriber with the pty attached hears of a running session with no
    id. The one it will have is in the command it was launched with, as the
    terminal shows it, and in the pty table of the state (`ptys`, the
    `internal` family's); no field gives it as the session's."""
    monkeypatch.setenv("SHELL", "/bin/sh")
    stage_cli('echo "it is up"; exec sleep 300', lists="--session-id <uuid>")
    core, state = _core_with_state(app_state, tmp_path)
    core.start_store(SessionStore(state))
    server = loopback.LoopbackServer(core)
    try:
        ends = Client()
        client = server.connect(ends.on_output, ends.on_event, device="laptop")
        client.request({"t": "subscribe"})
        pty = spawn_agent(client, tmp_path)["pty"]
        record = core.sessions[pty]
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        assert pump(5, lambda: "it is up" in core.ptys.get(pty).screen.capture_contents())
        record.refresh_process_facts()
        assert pump(3, lambda: core.table_row(pty) is not None)
        sid = record.session.minted_id
        assert sid and state.get_ptys(core.app_id)[pty]["minted"] == sid
        assert "minted" not in core.table_row(pty) and "session" not in core.table_row(pty)
        assert _last_fact(ends, pty, "session") is None
        assert ends.of("session") and ends.of("pty")
        told = [e for kind in ("session", "pty", "item") for e in ends.of(kind)]
        carrying = {name for event in told for name, value in event.items() if sid in json.dumps(value)}
        assert carrying == {"initial_command"}
        assert sid not in json.dumps(client.request({"t": "pty.info", "pty": pty}))
    finally:
        server.shutdown()
        pump(0.3)


def test_the_cli_is_asked_for_its_flags_ahead_and_off_the_main_loop(server, monkeypatch, caplog):
    """`supports_session_id` waits for `claude --help`: a thread does, and a
    failure there is a line in the log."""
    from collins import providers

    asked, go, done = [], threading.Event(), threading.Event()

    def ask(self):
        asked.append(threading.current_thread())
        go.wait(5)
        done.set()
        raise RuntimeError("no such CLI")

    monkeypatch.setattr(providers.ClaudeProvider, "supports_session_id", ask)
    server.core.ask_cli_ahead()  # answers while the CLI does not
    assert not done.is_set()
    go.set()
    assert done.wait(5)
    asked[0].join(5)
    assert len(asked) == 1 and asked[0] is not threading.main_thread() and asked[0].daemon
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
        "could not ask the CLI for its flags ahead of a launch"
    ]


def _last_fact(ends, pty, name):
    """What the client was last told of a `session` fact."""
    return next(e[name] for e in reversed(ends.of("session")) if e.get("pty") == pty and name in e)


# What the CLI writes as a turn starts, with and without progress reports.
TURNS = {"progress": "\\033]9;4;3;\\033\\\\", "title": "\\033]0;◐ Claude Code\\007"}
IDLE = "\\033]9;4;0;\\033\\\\\\033]0;✳ Claude Code\\007"  # and as it starts


@pytest.mark.parametrize("attach", [True, False], ids=["attached", "not attached"])
@pytest.mark.parametrize("tracked", [True, False], ids=["tracked", "no tracker"])
@pytest.mark.parametrize("turn", TURNS)
def test_a_prompt_that_never_passed_the_pty_counts_by_its_turn(
    server, tmp_path, monkeypatch, turn, tracked, attach
):
    """Claude Code's Remote Control: a prompt from a phone, of which the
    terminal sees only the turn. The session gets its id and reads as used
    from the turn on, a search that had paused for want of a client
    included; an unused one beside it still claims nothing."""
    from collins.service import session as session_mod

    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(session_mod.Session, "takes_prompt", lambda self: True)  # at its box throughout
    monkeypatch.setattr(session_mod, "TURN_PERSISTS_MS", 150)
    up, prompted = tmp_path / "up", tmp_path / "prompted"
    stage_cli(
        f"printf '{IDLE}'; : > '{up}'; while [ ! -e '{prompted}' ]; do sleep 0.05; done; "
        f"printf '{TURNS[turn]}'; sleep 0.5; printf '{IDLE}'; exec sleep 300"
    )
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty, record, projects, cwd = _resolver_rig(server, client, tmp_path, monkeypatch, attach=attach)
    if not tracked:
        server.core.activity.stop()
        server.core.activity = None
    session = record.session
    assert pump(5, up.exists)
    stage_cli("exec sleep 300")
    unused_pty = spawn_agent(client, cwd)["pty"]
    client.request({"t": "attach", "pty": unused_pty, "cols": 80, "rows": 24})
    unused = server.core.sessions[unused_pty].session
    if attach:
        pump(0.3)
    else:
        assert pump(3, lambda: session._resolver_source is None)  # the budget ran out
    assert session.unstarted_thread() and session._nothing_sent()
    sid = "9f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    _write_transcript(projects, cwd, sid)  # written before the turn shows
    unused._resolve_transcript()
    prompted.touch()
    assert pump(5, lambda: not session.unstarted_thread())
    if attach:  # the window's word for it, sent on its own
        assert pump(3, lambda: _last_fact(ends, pty, "unstarted") is False)
    assert pump(5, lambda: session.session_id == sid)
    assert not server.core.ptys.ptys[pty].had_input
    pump(0.1)
    assert unused.session_id is None and unused.unstarted_thread()


def test_a_window_that_attaches_after_a_phones_turn_is_told_it_is_used(server, tmp_path, monkeypatch):
    """Between the turn and the id, which here never comes."""
    from collins.service import session as session_mod

    monkeypatch.setattr(session_mod.Session, "takes_prompt", lambda self: True)
    monkeypatch.setattr(session_mod, "TURN_PERSISTS_MS", 50)
    monkeypatch.setenv("SHELL", "/bin/sh")
    stage_cli("exec sleep 300")
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty, record, _projects, _cwd = _resolver_rig(server, client, tmp_path, monkeypatch, attach=False)
    assert pump(5, record.session.has_running_command)
    assert record.snapshot()["unstarted"] is True
    server.core._on_stream_event(pty, termstream.Progress(3, None))
    assert pump(3, lambda: record.session.turn_seen)
    server.core._on_stream_event(pty, termstream.Progress(0, None))
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert _last_fact(ends, pty, "unstarted") is False
    assert record.snapshot()["unstarted"] is False and record.session.session_id is None


def test_a_newer_cut_ends_the_one_it_supersedes(server, tmp_path):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    first = client.request({"t": "cut", "pty": pty})["handle"]
    second = client.request({"t": "cut", "pty": pty})["handle"]
    assert first not in record.cuts and second in record.cuts
    assert [e["state"] for e in ends.of("cut") if e.get("handle") == first] == ["cancelled"]
    assert record._chain is not None and record._chain.handle == second


# -- the box a sandboxed resume or fork runs in (should-fix 6) ----------------------------------


class FakeBoxHost:
    """The SandboxHost half `_box_for_launch` asks: boxes minted, tool
    switches copied, every call recorded."""

    def __init__(self):
        self.calls = []
        self.minted = 0

    def mint_box(self, workspace, seed=True):
        self.minted += 1
        box = f"{self.minted:032x}"
        self.calls.append(("mint", workspace, seed, box))
        return box

    def copy_tools(self, source, box, only_off=False):
        self.calls.append(("copy_tools", source, box))


def _core_with_state(app_state, tmp_path):
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    core.sandbox_host = FakeBoxHost()
    return core, service_state


def test_a_sandboxed_fork_gets_a_box_of_its_own_seeded_from_its_origin(app_state, tmp_path):
    """What MainWindow.open_session minted before the sessions were the
    service's: a fork's box is minted unseeded (`seed=False`: no project
    defaults) and starts with a copy of the origin's grants and tool
    switches; the origin keeps its own box."""
    from collins import providers

    core, state = _core_with_state(app_state, tmp_path)
    origin_id, origin_box = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", "a" * 32
    state.set_sandboxed(origin_id, True, box=origin_box)
    state.set_sandbox_grants(origin_box, ["/srv/data", "/opt/tools"])
    options = providers.SessionOptions(sandbox=True)
    message = {"session": origin_id, "fork": True, "cwd": str(tmp_path), "sandbox": True}
    forked = core._box_for_launch(message, options)
    box = forked.sandbox_box
    assert box and box != origin_box
    assert core.sandbox_host.calls == [
        ("mint", str(tmp_path), False, box),
        ("copy_tools", origin_box, box),
    ]
    assert state.get_sandbox_grants(box) == ["/srv/data", "/opt/tools"]
    assert state.get_sandbox_grants(origin_box) == ["/srv/data", "/opt/tools"]
    assert state.sandbox_box(origin_id) == origin_box  # the fork's id is the resolver's to record
    assert forked.sandbox is True


def test_a_sandboxed_resume_with_no_box_yet_is_minted_one_and_recorded(app_state, tmp_path):
    """A session recorded before the boxes (or back from the trash) gets a
    box seeded with its project's defaults, recorded against its id; a
    resume whose box is known keeps it and mints nothing; a fresh session
    (no id) is left to the launch's own minting."""
    from collins import providers

    core, state = _core_with_state(app_state, tmp_path)
    session_id = "1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    options = providers.SessionOptions(sandbox=True)
    resumed = core._box_for_launch({"session": session_id, "cwd": str(tmp_path)}, options)
    box = resumed.sandbox_box
    assert box and core.sandbox_host.calls == [("mint", str(tmp_path), True, box)]
    assert state.sandbox_box(session_id) == box
    # Known: no mint, the recorded box.
    again = core._box_for_launch({"session": session_id, "cwd": str(tmp_path)}, options)
    assert again.sandbox_box == box and len(core.sandbox_host.calls) == 1
    # Fresh: nothing to look up, the options untouched.
    fresh = core._box_for_launch({"cwd": str(tmp_path)}, options)
    assert fresh is options and len(core.sandbox_host.calls) == 1


# -- the spawn's roads (the Fable review of PR 603, should-fix 4 and nit 12) ------------------


def test_a_spawn_naming_a_transcript_outside_the_projects_is_refused(server, tmp_path, monkeypatch):
    """Probe P1 of the review: `transcript.set` refused an outside path
    and `spawn` tailed it. The third road a client names a transcript by
    is confined like the other two; a spawn under the projects dir goes."""
    from collins import sessions as sessions_mod

    monkeypatch.setattr(sessions_mod, "CLAUDE_PROJECTS_DIR", tmp_path / "projects")
    (tmp_path / "projects" / "p").mkdir(parents=True)
    inside = tmp_path / "projects" / "p" / "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0.jsonl"
    inside.write_text("")
    outside = tmp_path / "outside.jsonl"
    outside.write_text("")
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    for bad in (str(outside), "/etc/passwd", str(tmp_path / "projects" / "p" / "x.txt")):
        with pytest.raises(loopback.RequestRefused) as refused:
            spawn_agent(client, tmp_path, session="0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", jsonl_path=bad)
        assert refused.value.error == protocol.ERROR_REFUSED
    assert not server.core.sessions and not server.core.ptys.ptys
    pty = spawn_agent(
        client, tmp_path, session="0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", jsonl_path=str(inside)
    )["pty"]
    assert server.core.sessions[pty].session.transcript_path == str(inside)


def test_a_spawn_that_fails_after_its_pty_is_live_closes_the_pty(server, tmp_path, monkeypatch):
    """Nit 12: an exception in the session's set-up after `spawn_agent_pty`
    registered the pty (the resolver, the new-chat poll, the tracker) is
    the router's `failed`; the live pty is closed rather than left in
    `sessions` with no client ever told to attach or close it."""
    from collins.service import session as session_mod

    def broken(self):
        raise RuntimeError("the poll's timer")

    monkeypatch.setattr(session_mod.Session, "start_new_chat_prompt_poll", broken)
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    with pytest.raises(loopback.RequestRefused) as refused:
        spawn_agent(client, tmp_path, prompt="hello")
    assert refused.value.error == protocol.ERROR_FAILED
    assert pump(3, lambda: not server.core.ptys.ptys)  # SIGHUP'd, reaped, its row gone
    assert not server.core.sessions


# -- the attach snapshot's busy and landed (the Fable review of PR 603, should-fix 2 and 3) --


def test_a_client_attaching_mid_turn_is_told_busy_as_it_stands(server, tmp_path):
    """Probe P2 of the review: the tracker's mark reached the attached
    client, but a second client's snapshot said idle, because the verdict
    bypassed the record's sent facts. A tab attaching to a live session
    mid-turn (PR 605) would show an idle pole until the next edge."""
    activity = server.core.start_activity()
    first = Client()
    client = server.connect(first.on_output, first.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    activity.tracker.mark(record.handle)
    assert first.of("session")[-1]["busy"] is True
    assert activity.tracker.is_busy(record.handle)
    second = Client()
    other = server.connect(second.on_output, second.on_event, device="desk")
    other.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert second.of("session")[0]["busy"] is True
    activity.tracker.clear(record.handle)
    assert first.of("session")[-1]["busy"] is False and second.of("session")[-1]["busy"] is False
    third = Client()
    late = server.connect(third.on_output, third.on_event, device="phone")
    late.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert third.of("session")[0]["busy"] is False


def test_a_client_attaching_after_a_landing_is_told_landed(server, tmp_path):
    """Should-fix 3: the tab acts on the transcript facts (model label, PR
    chips, agent files, attachments) only under `landed`, which went to
    the clients attached at the landing alone. The snapshot carries it
    once a read has landed, with `lookup_empty` as the last landing said,
    and drops it again on a reset."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    record = server.core.sessions[pty]
    assert "landed" not in record.snapshot()
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert "landed" not in ends.of("session")[0]
    record.session.has_running_command = lambda: True  # a detach from a shell alone would close it
    client.request({"t": "detach", "pty": pty})
    record.transcript_landed([], True)
    snapshot = record.snapshot()
    assert snapshot["landed"] is True and snapshot["lookup_empty"] is True
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    attached = [e for e in ends.of("session") if "cwd" in e][-1]  # the snapshot, not a changed-fields event
    assert attached["landed"] is True and attached["lookup_empty"] is True
    assert isinstance(protocol.validate(dict(attached), protocol.SERVICE), protocol.Message)
    record.transcript_reset()
    assert "landed" not in record.snapshot() and record.snapshot()["lookup_empty"] is False
    record.transcript_landed([], False)
    assert record.snapshot()["landed"] is True and record.snapshot()["lookup_empty"] is False


def test_a_landing_whose_fact_does_not_fit_still_goes(server, tmp_path):
    """Nit 13: `transcript_landed` and `transcript_reset` route the facts
    through `_fit` as `refresh_facts` does, so one fact that doesn't fit
    the protocol (a touched path with a NUL) is dropped alone and the
    landing still reaches the client."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    record.session.transcript.touched_files = lambda: ["/ok.py", "/bad\0.py"]
    record.session.transcript.model = lambda: "claude-opus-5-5"
    before = len(ends.of("session"))
    record.transcript_landed([], False)
    landed = [e for e in ends.of("session")[before:] if e.get("landed")]
    assert landed and landed[-1]["model"] == "claude-opus-5-5"
    assert landed[-1]["touched_files"] == ["/ok.py"]
    record.transcript_reset()
    reset = [e for e in ends.of("session") if e.get("reset")]
    assert reset and reset[-1]["touched_files"] == ["/ok.py"]


# -- the events frame (the Fable review of PR 603, should-fix 1) ------------------------------


def test_the_snapshot_previews_the_held_prompt_and_leaves_the_paste_back_record_out(server, tmp_path):
    """A `session` event of 256 x TEXT_MAX (the paste-back record) or a
    TEXT_MAX `new_chat_prompt` could pass MAX_FRAME, and the socket's
    sender would drop it whole. The prompt goes as a PREVIEW_MAX preview
    and the record stays on the service, where the checks probe it."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path, prompt="p" * (protocol.PREVIEW_MAX * 3))["pty"]
    record = server.core.sessions[pty]
    record.session.pasted_back = {"[Pasted text #1 +2 lines]": "x" * 100_000}
    record.session.paste_back_pending = ["y" * 100_000]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    first = ends.of("session")[0]
    assert first["new_chat_prompt"] == "p" * protocol.PREVIEW_MAX
    assert "pasted_back" not in first and "paste_back_pending" not in first
    assert len(protocol.encode(first).encode("utf-8")) <= protocol.MAX_FRAME
    # The probe still reads the record off the session itself.
    assert record.session.paste_back_pending == ["y" * 100_000]


def test_a_cuts_seed_is_told_whole():
    """D55: the seed is never cut back — a text that would not frame is
    refused before the erase (`cut_fits_now`), so what reaches the sink is
    the box's text whole; the record's `seed_fits` is the frame's budget."""
    from collins.service import hosting

    class Sink:
        events: list = []

        def send_event(self, event):
            self.events.append(event)

    class Record:
        pty_id = 7
        cuts: dict = {}

    sink = Sink()
    hosting.CutSink(Record(), sink, "cut-2")._tell("seeded", "a" * 200_000)
    assert sink.events[-1]["text"] == "a" * 200_000
    assert len(protocol.encode(sink.events[-1]).encode("utf-8")) <= protocol.MAX_FRAME


def test_the_transcript_lists_are_cut_to_their_byte_budgets(server, tmp_path):
    from collins import attachrecords

    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    record = server.core.sessions[pty]
    attachments = [
        attachrecords.Attachment(key=f"/x/{i}/" + "a" * 4000, kind="image", caption="c" * 4000)
        for i in range(1000)
    ]
    record.session.transcript.attachments = lambda: attachments
    record.session.transcript.touched_files = lambda: [f"/t/{i}/" + "f" * 4000 for i in range(64)]
    facts = record.transcript_facts()
    for name, budget in protocol.SESSION_LIST_BYTES.items():
        assert protocol.json_bytes(facts[name]) <= budget, name
    assert 0 < len(facts["attachments"]) < 1000 and 0 < len(facts["touched_files"]) < 64
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert len(protocol.encode(ends.of("session")[0]).encode("utf-8")) <= protocol.MAX_FRAME

# -- a session that already runs, and the stop sequence (PR-1.12b) ---------------


def test_a_second_spawn_of_a_running_session_is_refused_with_its_pty(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/sh")  # a real shell: the typed command runs
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)
    server = loopback.LoopbackServer(core)
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    session_id = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    stage_cli("exec sleep 300")
    first = spawn_agent(client, tmp_path, session=session_id)
    assert pump(5, lambda: server.core.ptys.get(first["pty"]).has_running_command())
    with pytest.raises(loopback.RequestRefused) as refused:
        spawn_agent(client, tmp_path, session=session_id)
    assert refused.value.error == "refused"
    assert refused.value.msgid == "This session is already running in the Collins service"
    assert refused.value.details == {"pty": first["pty"]}
    # Another session is fine.
    other = spawn_agent(client, tmp_path, session="1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0")
    assert other["pty"] != first["pty"]
    server.shutdown()
    pump(0.3)


def test_a_fork_of_a_running_session_is_spawned_not_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/sh")
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)
    server = loopback.LoopbackServer(core)
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    session_id = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    stage_cli("exec sleep 300")
    origin = spawn_agent(client, tmp_path, session=session_id)
    assert pump(5, lambda: core.ptys.get(origin["pty"]).has_running_command())
    stage_cli("exec sleep 300")
    fork = spawn_agent(client, tmp_path, session=session_id, fork=True)
    assert fork["pty"] != origin["pty"]
    assert pump(5, lambda: core.ptys.get(fork["pty"]).has_running_command())
    assert origin["pty"] in core.ptys.ptys  # the origin's pty is not closed for it
    # The fork's pty names no session in the table: no stand-in for its origin.
    # (The table is the facts' word: the /proc poll's, read by hand here, since
    # this core has no tracker and a settle may land before the shell forks.)
    core.sessions[fork["pty"]].refresh_process_facts()
    assert fork["pty"] in core.agent_pty_sessions()
    assert core.agent_pty_sessions()[fork["pty"]] is None
    server.shutdown()
    pump(0.3)


def test_opening_the_origin_while_its_fork_runs_is_not_the_forks_pty(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/sh")
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)
    server = loopback.LoopbackServer(core)
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    session_id = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    stage_cli("exec sleep 300")
    fork = spawn_agent(client, tmp_path, session=session_id, fork=True)
    assert pump(5, lambda: core.ptys.get(fork["pty"]).has_running_command())
    origin = spawn_agent(client, tmp_path, session=session_id)
    assert origin["pty"] != fork["pty"]
    assert fork["pty"] in core.ptys.ptys  # neither refused with nor closed for
    server.shutdown()
    pump(0.3)


def test_a_session_whose_cli_exited_leaves_the_table(app_state, projects_dir, tmp_path, monkeypatch):
    """The shell alone on an agent pty is no running session: its row
    leaves the table (a table `pty-exited`, the pty itself alive) and the
    item's `running` goes off; the CLI coming back puts it back."""
    monkeypatch.setenv("SHELL", "/bin/sh")
    _root, ids = projects_dir
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    store._last_sessions = discover_sessions()
    store._apply()
    srv = loopback.LoopbackServer(core)
    try:
        ends = Client()
        client = srv.connect(ends.on_output, ends.on_event, device="laptop")
        client.request({"t": "subscribe"})
        stage_cli("exec sleep 2")
        pty = spawn_agent(client, tmp_path, session=ids["alpha1"])["pty"]
        record = core.sessions[pty]
        assert pump(5, lambda: record.session.has_running_command())
        record.refresh_process_facts()
        assert core.running_sessions() == {ids["alpha1"]}
        assert pump(6, lambda: not record.session.has_running_command())
        record.refresh_process_facts()
        assert pty in core.ptys.ptys  # the shell lives on
        assert core.running_sessions() == set()
        assert any(e.get("table") and e["pty"] == pty and e["status"] is None for e in ends.of("pty-exited"))
        moved = [e for e in ends.of("item") if e["session"] == ids["alpha1"] and "running" in e]
        assert moved[-1]["running"] is False
        assert core.table_row(pty) is None
    finally:
        srv.shutdown()
        pump(0.3)


def test_spawned_shells_never_see_the_probe_or_systemd_variables(server, tmp_path, monkeypatch):
    monkeypatch.setenv("COLLINS_DEBUG_API", "1")
    monkeypatch.setenv("NOTIFY_SOCKET", "/run/x")
    monkeypatch.setenv("INVOCATION_ID", "abc")
    env = server.core._spawn_env()
    names = ("COLLINS_DEBUG_API", "NOTIFY_SOCKET", "INVOCATION_ID", "JOURNAL_STREAM", "COLLINS_E2E_STUBS")
    for name in names:
        assert name not in env


def _live_in_group(pgrp: int) -> list[int]:
    """The pids of the processes in *pgrp* that are not zombies."""
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat") as fh:
                stat = fh.read()
        except OSError:
            continue
        fields = stat.rsplit(")", 1)[1].split()
        if len(fields) > 3 and fields[0] != "Z" and int(fields[2]) == pgrp:
            found.append(int(name))
    return found


def test_stop_sessions_runs_the_close_flow_and_kills_a_child_that_ignores_sighup(tmp_path, monkeypatch):
    from collins.service import ptyserver
    from collins.service import session as session_mod

    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(session_mod, "EXIT_FORCE_TICKS", 2)
    monkeypatch.setattr(ptyserver, "CLOSE_GRACE_MS", 500)
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)
    srv = loopback.LoopbackServer(core)
    ends = Client()
    client = srv.connect(ends.on_output, ends.on_event, device="laptop")
    # The agent's typed command ignores HUP, INT and TERM in a process
    # group of its own (the shell's job control) and sits there.
    stage_cli("trap '' HUP INT TERM; while :; do sleep 1; done")
    reply = client.request({
        "t": "spawn", "kind": "agent", "cwd": str(tmp_path), "cols": 80, "rows": 24,
    })
    pty = reply["pty"]
    assert pump(5, lambda: core.ptys.get(pty).has_running_command())
    child = core.ptys.get(pty).child_pid()
    assert child
    job = core.ptys.get(pty).foreground_pgrp()
    assert job and job != child
    done = []
    started = time.monotonic()
    core.stop_sessions(done=lambda: done.append(time.monotonic()))
    assert pump(15, lambda: bool(done))
    assert pty not in core.ptys.ptys
    assert not os.path.exists(f"/proc/{child}") or open(f"/proc/{child}/stat").read().split()[2] == "Z"
    # The job's own group went too: nothing alive is left in it (a
    # container with no reaper as pid 1 keeps the killed ones as zombies,
    # which `killpg(pgrp, 0)` would still find).
    assert pump(5, lambda: not _live_in_group(job)), _live_in_group(job)
    # The flow ran: the exit budget (2 ticks), then SIGHUP ignored, then the
    # grace and SIGKILL; well under the stop bound.
    assert done[0] - started < 10
    pump(0.3)


def _closing_server(tmp_path, monkeypatch):
    """A core on /bin/sh with the force budgets cut to two ticks and a
    short kill grace, and an attached agent whose typed command ignores
    Ctrl+C in a group of its own: the graceful close can only run out."""
    from collins.service import ptyserver
    from collins.service import session as session_mod

    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(session_mod, "EXIT_FORCE_TICKS", 2)
    monkeypatch.setattr(session_mod, "BG_FORCE_TICKS", 2)
    monkeypatch.setattr(session_mod, "EXIT_NUDGE_TICKS", ())
    monkeypatch.setattr(session_mod, "BG_NUDGE_TICKS", ())
    monkeypatch.setattr(ptyserver, "CLOSE_GRACE_MS", 500)
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)
    srv = loopback.LoopbackServer(core)
    ends = Client()
    client = srv.connect(ends.on_output, ends.on_event, device="laptop")
    # The marker is echoed once the trap is in place: `has_running_command`
    # alone turns true the moment the stub's shell is forked, before its
    # `trap` has run, and a Ctrl+C sent in that window killed the stub (the
    # shell then exited 130 instead of running out its budget): a race the
    # base branch has too, caught 2 runs in 6 under the `-k close_budget`
    # subset, pinned here because CI on any PR can hit it.
    stage_cli("trap '' INT; echo TRAP-ARMED; exec sleep 300")
    reply = client.request({
        "t": "spawn", "kind": "agent", "cwd": str(tmp_path), "cols": 80, "rows": 24,
    })
    pty = reply["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert pump(5, lambda: core.ptys.get(pty).has_running_command())
    assert pump(5, lambda: "TRAP-ARMED" in core.ptys.get(pty).screen.capture_contents())
    return srv, core, client, ends, pty


@pytest.mark.parametrize("mode", ["exit", "background"])
@pytest.mark.parametrize("leave", ["client_gone", "detach"])
def test_a_close_budget_with_no_client_attached_ends_the_pty(tmp_path, monkeypatch, mode, leave):
    """PR 605's review, must-fix 1 (the reviewer's probe): a graceful close
    whose client went away mid-drain — the tab detached, the quit insisted
    on, the client crashed. The budget used to be told to the attachments
    alone, so with none the poll ended and the CLI the user asked to stop
    ran on for good. The service now forces the close itself: the pty and
    its child are gone after the budget, the record's `closing` is False.
    For the exit flow and the /bg handoff's alike."""
    srv, core, client, ends, pty = _closing_server(tmp_path, monkeypatch)
    try:
        child = core.ptys.get(pty).child_pid()
        job = core.ptys.get(pty).foreground_pgrp()
        record = core.sessions[pty]
        client.request({"t": "close", "pty": pty, "mode": mode, "text": "\x03\x03"})
        assert record.session.closing
        if leave == "client_gone":
            client.close()
        else:
            client.request({"t": "detach", "pty": pty})
        assert not core.ptys.get(pty).attachments
        assert pump(10, lambda: pty not in core.ptys.ptys), "the pty outlived the budget"
        assert record.session.closing is False
        assert pump(5, lambda: not _live_in_group(job)), _live_in_group(job)
        assert not os.path.exists(f"/proc/{child}") or open(f"/proc/{child}/stat").read().split()[2] == "Z"
        assert not any(e.get("state") == "budget" for e in ends.of("close"))
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_close_budget_told_to_a_client_that_then_leaves_is_forced(tmp_path, monkeypatch):
    """The budget ran out with the client attached (the `close` event went
    to it, the window would force the close) and the client detached
    before answering: the last detach is what forces it."""
    srv, core, client, ends, pty = _closing_server(tmp_path, monkeypatch)
    try:
        record = core.sessions[pty]
        client.request({"t": "close", "pty": pty, "mode": "exit", "text": "\x03\x03"})
        assert pump(5, lambda: any(e.get("state") == "budget" for e in ends.of("close")))
        pump(0.5)
        assert pty in core.ptys.ptys and record.session.closing and record.budget_spent
        client.request({"t": "detach", "pty": pty})
        assert pump(5, lambda: pty not in core.ptys.ptys)
        assert record.session.closing is False and record.budget_spent is False
    finally:
        srv.shutdown()
        pump(0.3)


def test_the_shells_exit_ends_a_close_in_flight(tmp_path, monkeypatch):
    """Nit 11: `closing` stayed True on a record whose shell had exited
    mid-close (harmless, misleading in a dump); `shell_exited` ends it."""
    srv, core, client, ends, pty = _closing_server(tmp_path, monkeypatch)
    try:
        record = core.sessions[pty]
        client.request({"t": "close", "pty": pty, "mode": "exit", "text": "\x03\x03"})
        assert record.session.closing
        core.ptys.close(pty)  # the pty ends under the close, as a kill would
        assert pump(5, lambda: pty not in core.ptys.ptys)
        assert record.session.closing is False
    finally:
        srv.shutdown()
        pump(0.3)


def _orphan_rig(tmp_path, monkeypatch, hold_s=1.5, shell="/bin/sh"):
    """A core on *shell* with the shell-alone startup hold cut to *hold_s*
    and a short kill grace; the caller spawns."""
    from collins.service import hosting, ptyserver

    monkeypatch.setenv("SHELL", shell)
    monkeypatch.setattr(ptyserver, "CLOSE_GRACE_MS", 500)
    monkeypatch.setattr(hosting, "ORPHAN_HOLD_S", hold_s)
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)
    srv = loopback.LoopbackServer(core)
    ends = Client()
    client = srv.connect(ends.on_output, ends.on_event, device="laptop")
    return srv, core, client, ends


@pytest.mark.parametrize("leave", ["detach", "client_gone"])
def test_a_shell_alone_nobody_shows_is_closed_at_the_holds_end(tmp_path, monkeypatch, leave):
    """PR 605's verification: a CLI that never came up (no `claude`, a bad
    `claude_cli_path`, a failed sandbox launch) left a shell the client's
    `cli_exited()` could not tell from a CLI still starting, so a plain
    Quit detached it and recorded it; on the service it was a shell alone
    with no attachment and no running row, closed only by a resume of that
    session, so it was orphaned for the service's life. The last client's
    detach (or its departure) from an agent pty whose CLI is not running
    closes the pty — after the startup hold, since a CLI never seen running
    may still be the shell's rc before it forks the typed command."""
    srv, core, client, ends = _orphan_rig(tmp_path, monkeypatch)
    try:
        # No `claude` at all: the CLI never comes up, the shell is alone.
        stage_cli(None)
        pty = spawn_agent(client, tmp_path)["pty"]
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        screen = core.ptys.get(pty).screen
        assert pump(3, lambda: "not found in PATH" in screen.capture_contents())
        assert not core.ptys.get(pty).has_running_command()
        record = core.sessions[pty]
        if leave == "detach":
            client.request({"t": "detach", "pty": pty})
        else:
            client.close()
        assert record._orphan_recheck is not None  # held, one re-check scheduled
        pump(0.8)
        assert pty in core.ptys.ptys  # inside the hold: kept
        assert pump(5, lambda: pty not in core.ptys.ptys), "the shell alone outlived the hold"
        assert pump(3, lambda: pty not in core.sessions)
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_launch_whose_cli_comes_up_inside_the_hold_is_kept(tmp_path, monkeypatch):
    """The window the hold is for: a detach (or a client crash) right after
    a new-chat Send, while the shell still runs its rc. `sleep 1`, then the
    'CLI', is that shell: no command of its own for a second. (A CLI in a
    `sh` of its own name, not `exec`ed away: it is told from a startup
    file's programs by it.)
    Detached at once, the launch is kept, and still there after the hold.
    The slow rc is a wrapper shell that sleeps in the shell's own group (no
    job of its own, so `has_running_command` is False, as under a real rc),
    then execs /bin/sh, which runs the typed command."""
    slow = tmp_path / "slowsh"
    slow.write_text('#!/bin/sh\nsleep 1\nexec /bin/sh "$@"\n')
    slow.chmod(0o755)
    srv, core, client, ends = _orphan_rig(tmp_path, monkeypatch, shell=str(slow))
    try:
        stage_cli("sleep 300")
        pty = spawn_agent(client, tmp_path)["pty"]
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        client.request({"t": "detach", "pty": pty})
        record = core.sessions[pty]
        assert pty in core.ptys.ptys and record._orphan_recheck is not None
        # The /proc poll's tick, by hand: no tracker here.
        assert pump(5, lambda: _cli_up(core, pty))
        pump(1.8)  # past the hold's end and its re-check
        assert pty in core.ptys.ptys and record._orphan_recheck is None
        assert record.cli_ever_ran
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_detached_sessions_cli_leaving_by_itself_closes_the_shell(tmp_path, monkeypatch):
    """The other way round: the session is detached while its CLI runs,
    then the CLI quits on its own. The table says so (`pty-exited`, status
    null, `table: true`) and the shell alone goes with it at once — no hold,
    the CLI was seen running; nobody was attached, so nothing else would
    ever close it."""
    srv, core, client, ends = _orphan_rig(tmp_path, monkeypatch, hold_s=600.0)
    try:
        stage_cli(_until(tmp_path / "gone"))
        pty = spawn_agent(client, tmp_path)["pty"]
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        # The service's own word on it is the /proc poll's: a settle sees the
        # CLI only when one happens to land after the shell forked it, and a
        # sleeping CLI draws nothing to start another. Read by hand here, as
        # the tracker's tick does, since this core has no tracker.
        assert pump(5, lambda: _cli_up(core, pty))
        assert core.sessions[pty].cli_ever_ran
        client.request({"t": "detach", "pty": pty})
        pump(0.3)
        assert pty in core.ptys.ptys  # the CLI runs: a detached session, not an orphan
        (tmp_path / "gone").touch()
        # (The table's `pty-exited` goes to subscribers; this client is none.)
        assert pump(10, lambda: pty not in core.ptys.ptys), "the shell left by the CLI outlived it"
    finally:
        srv.shutdown()
        pump(0.3)


def test_an_attach_inside_the_hold_cancels_the_recheck(tmp_path, monkeypatch):
    srv, core, client, ends = _orphan_rig(tmp_path, monkeypatch)
    try:
        stage_cli(None)  # the CLI never comes up
        pty = spawn_agent(client, tmp_path)["pty"]
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        client.request({"t": "detach", "pty": pty})
        record = core.sessions[pty]
        assert record._orphan_recheck is not None
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        assert record._orphan_recheck is None
        pump(2.0)  # past where the hold would have ended
        assert pty in core.ptys.ptys  # shown: kept
    finally:
        srv.shutdown()
        pump(0.3)


def _until(path):
    """A line of sh that waits for *path*: what holds a staged program."""
    return f"while [ ! -e {shlex.quote(str(path))} ]; do sleep 0.02; done"


def _startup_shell(tmp_path, foreground, then=""):
    """A shell whose startup file runs one program, which ends once
    ``tmp_path/ended`` is there. *foreground*: in the terminal's foreground, a
    process group of its own, as zsh runs those of a `.zshrc` (`set -m` is
    what has a bash script do it); else in the shell's own group, as bash
    runs a `.bashrc`'s. *then* runs in the shell after it."""
    shell = tmp_path / "startupsh"
    program = f"/bin/sh -c {shlex.quote(_until(tmp_path / 'ended'))}"
    shell.write_text(
        f"#!/bin/bash\n{'set -m' if foreground else ':'}\n{program}\nset +m\n{then}\n"
        'exec /bin/sh "$@"\n'
    )
    shell.chmod(0o755)
    return str(shell)


def _bash_with_rc(tmp_path, rc):
    """The real bash, *rc* its `.bashrc`."""
    (tmp_path / "bashrc").write_text(rc + "\n")
    shell = tmp_path / "rcbash"
    shell.write_text(
        f'#!/bin/sh\nexec /bin/bash --rcfile {shlex.quote(str(tmp_path / "bashrc"))} "$@"\n'
    )
    shell.chmod(0o755)
    return str(shell)


def _cli_up(core, pty):
    """The service has the CLI on record, by its name: a forked shell has the
    foreground a moment before its exec, and is not it yet."""
    return _tick(core, pty) or core.sessions[pty].cli_ever_ran


def _runs_a(pid, name):
    """*pid* has a child that is *name* by now, past its exec."""
    argvs = [proctree.process_argv(child) for child in proctree.process_children(pid)]
    return any(argv and os.path.basename(argv[0]) == name for argv in argvs)


@pytest.mark.parametrize("comes_up", [True, False])
def test_a_zsh_startup_files_program_is_not_the_cli(tmp_path, monkeypatch, comes_up):
    """zsh gives a `.zshrc`'s programs the foreground, so one ending looked
    like a CLI that had come and gone, and the shell nobody shows was ended
    before `claude` was typed at a prompt. It is a shell still starting: kept
    for the CLI, and closed at the hold's end if none comes."""
    shell = _startup_shell(tmp_path, foreground=True, then=_until(tmp_path / "prompt"))
    srv, core, client, _ends = _orphan_rig(
        tmp_path, monkeypatch, hold_s=600.0 if comes_up else 1.0, shell=shell
    )
    try:
        stage_cli("sleep 300" if comes_up else None)
        pty = spawn_agent(client, tmp_path)["pty"]
        record = core.sessions[pty]
        assert pump(5, lambda: _tick(core, pty) or core.table_row(pty) is not None)
        assert record.session.has_running_command() and not record.cli_ever_ran
        (tmp_path / "ended").touch()
        assert pump(5, lambda: _tick(core, pty) or core.table_row(pty) is None)
        assert pty in core.ptys.ptys, "ended with the startup file's program"
        (tmp_path / "prompt").touch()
        if comes_up:
            assert pump(5, lambda: _cli_up(core, pty))
            assert pty in core.ptys.ptys and record.cli_ever_ran
        else:
            assert pump(6, lambda: _tick(core, pty)), "the shell alone was kept for good"
    finally:
        srv.shutdown()
        pump(0.3)


@pytest.mark.parametrize("foreground", [True, False])
def test_a_startup_file_longer_than_the_hold_is_waited_for(tmp_path, monkeypatch, foreground):
    """Whichever way the shell runs its programs, one still running at the
    hold's end is a startup, and the hold counts from the last of it: the
    CLI comes up after it and is kept. (Between the two the shell works by
    itself for a moment, with no program a look could find.)"""
    alone = f"while [ ! -e {shlex.quote(str(tmp_path / 'prompt'))} ]; do :; done"
    shell = _startup_shell(tmp_path, foreground, then=alone)
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=2.0, shell=shell)
    try:
        stage_cli("sleep 300")
        pty = spawn_agent(client, tmp_path)["pty"]
        pump(3.0, lambda: _tick(core, pty))
        assert pty in core.ptys.ptys, "ended while its startup file ran"
        (tmp_path / "ended").touch()
        pump(0.5, lambda: _tick(core, pty))
        assert pty in core.ptys.ptys, "ended with its last startup program"
        (tmp_path / "prompt").touch()
        assert pump(5, lambda: _cli_up(core, pty))
        assert pty in core.ptys.ptys, "ended before its CLI could come up"
        pump(2.5, lambda: _tick(core, pty))
        assert pty in core.ptys.ptys
    finally:
        srv.shutdown()
        pump(0.3)


@pytest.mark.parametrize("at", ["work", "wait"])
def test_a_shell_that_has_not_read_its_launch_is_never_ended(tmp_path, monkeypatch, at):
    """A `.bashrc` at its own work, or waiting on something that does not
    answer (no program below the shell, no CPU used): the launch typed at
    the spawn is still unread, so the shell has not come to its prompt."""
    from collins.service import hosting

    ended, fifo = tmp_path / "ended", tmp_path / "fifo"
    os.mkfifo(fifo)
    rc = f"while [ ! -e {ended} ]; do :; done" if at == "work" else f"read x < {fifo}"
    srv, core, client, _ends = _orphan_rig(
        tmp_path, monkeypatch, hold_s=0.5, shell=_bash_with_rc(tmp_path, rc)
    )
    try:
        stage_cli("sleep 300")
        pty = spawn_agent(client, tmp_path)["pty"]
        pump(1.5, lambda: _tick(core, pty))
        assert pty in core.ptys.ptys, "ended before it had read its launch"
        # How long the CLI takes from here is the machine's to say.
        monkeypatch.setattr(hosting, "ORPHAN_HOLD_S", 30.0)
        if at == "work":
            ended.touch()
        else:
            fifo.write_text("\n")
        assert pump(5, lambda: _cli_up(core, pty))
        assert pty in core.ptys.ptys
    finally:
        srv.shutdown()
        pump(0.3)


@pytest.mark.parametrize("untold", [None, "unread", "input"])
def test_an_idle_shell_goes_whatever_its_startup_left_running(tmp_path, monkeypatch, untold):
    """A job a `.bashrc` leaves in the background is no startup: it reads
    /dev/null, and the launch is read. Where the terminal will not say what
    is unread, or /proc what a job reads, the shell is kept."""
    from collins.service import ptyserver

    readlink = os.readlink

    def refused(path, **kw):
        if str(path).endswith("/fd/0"):
            raise PermissionError(path)
        return readlink(path, **kw)

    if untold == "unread":
        monkeypatch.setattr(ptyserver.Pty, "unread_input", lambda self: None)
    elif untold == "input":
        monkeypatch.setattr(os, "readlink", refused)
    shell = _bash_with_rc(tmp_path, "while :; do sleep 0.05; done &")
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=1.0, shell=shell)
    try:
        monkeypatch.setattr(core, "cli_changed", lambda record, running: None)  # nothing saw it
        stage_cli("exit 1")
        pty = spawn_agent(client, tmp_path)["pty"]
        if untold is None:
            assert pump(8, lambda: pty not in core.ptys.ptys), "kept for a job in the background"
        else:
            pump(2.5)
            assert pty in core.ptys.ptys
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_startup_program_that_took_the_launch_is_not_ended(tmp_path, monkeypatch):
    """A `tmux` at the end of a `.bashrc`: in the shell's own group, so the
    foreground reads as the shell's, and with nothing left unread."""
    program = f"read line; touch {tmp_path}/taken; read more"
    shell = _bash_with_rc(tmp_path, f"sh -c {shlex.quote(program)}")
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=0.5, shell=shell)
    try:
        pty = spawn_agent(client, tmp_path)["pty"]
        assert pump(5, (tmp_path / "taken").exists)
        assert core.ptys.get(pty).unread_input() == 0
        assert not core.ptys.get(pty).has_running_command()
        pump(1.5, lambda: _tick(core, pty))
        assert pty in core.ptys.ptys
    finally:
        srv.shutdown()
        pump(0.3)


def test_the_hold_counts_from_the_last_look_that_found_a_startup(tmp_path, monkeypatch):
    """Between the last of the startup file and the CLI the shell is alone
    for a moment, its launch just read: a look that falls there finds the
    hold still running, however long the startup took."""
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=1.0)
    try:
        stage_cli(None)
        pty = spawn_agent(client, tmp_path)["pty"]
        starting = [True]
        monkeypatch.setattr(core.sessions[pty], "_not_alone_yet", lambda: starting[0])
        pump(1.5)
        starting[0] = False
        pump(0.5)
        assert pty in core.ptys.ptys, "ended at the first look that found it alone"
        assert pump(6, lambda: pty not in core.ptys.ptys), "the shell alone was kept for good"
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_program_running_at_the_detach_is_asked_about_again(tmp_path, monkeypatch):
    """Detached under a startup file's program that no poll came round to:
    its leaving is no change to hear of, so the detach has the shell looked
    at again."""
    shell = _startup_shell(tmp_path, foreground=True)
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=1.0, shell=shell)
    try:
        monkeypatch.setattr(core, "cli_changed", lambda record, running: None)  # no poll came round
        stage_cli(None)
        pty = spawn_agent(client, tmp_path)["pty"]
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        assert pump(5, core.sessions[pty].session.has_running_command)
        client.request({"t": "detach", "pty": pty})
        (tmp_path / "ended").touch()
        assert pump(6, lambda: pty not in core.ptys.ptys), "the shell alone was kept for good"
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_cli_that_follows_a_startup_program_is_seen_by_the_next_settle(tmp_path, monkeypatch):
    """The startup file's last program gives way to the CLI with no reading
    in between: the foreground is as busy as it was, no flip, and a CLI that
    dies before the next poll must be known to have run all the same."""
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=600.0)
    try:
        stage_cli(_until(tmp_path / "gone"))
        pty = spawn_agent(client, tmp_path)["pty"]
        record = core.sessions[pty]
        assert pump(5, record.session.agent_is_running)
        pump(0.3)  # the settles of the typed line
        record.cli_ever_ran = False
        record._sent.update(running_command=True, agent_running=False)  # the startup program's word
        record.refresh_facts()
        assert record.cli_ever_ran
        (tmp_path / "gone").touch()
        assert pump(5, lambda: pty not in core.ptys.ptys), "held as if its CLI had never run"
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_cli_nothing_finds_by_name_is_never_ended_while_it_runs(tmp_path, monkeypatch):
    """A `claude` that is a program of another name by the time anybody
    looks: up, and unknown for the agent. What is in the foreground is left
    alone however long it runs, its row says it runs, and its shell goes one
    hold after it."""
    from collins.providers import ClaudeProvider

    monkeypatch.setattr(ClaudeProvider, "new_command", lambda self, options=None, **_id: "sleep 300")
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=1.0)
    try:
        pty = spawn_agent(client, tmp_path)["pty"]
        record = core.sessions[pty]
        assert pump(5, lambda: _tick(core, pty) or core.table_row(pty) is not None)
        pump(2.5, lambda: _tick(core, pty))
        assert pty in core.ptys.ptys and core.table_row(pty) is not None
        assert not record.cli_ever_ran
        os.killpg(record.session.pty.foreground_pgrp(), signal.SIGTERM)
        assert pump(6, lambda: _tick(core, pty)), "the shell alone was kept for good"
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_sandboxed_cli_is_known_from_its_wrapper_on(tmp_path, monkeypatch):
    """The launcher and bubblewrap carry the CLI's command behind their
    `--`, and are found by it: a boxed CLI counts from the moment its launch
    runs, however soon it dies inside, and its shell goes at once."""
    from collins import sandboxrun
    from collins.providers import ClaudeProvider

    bwrap = tmp_path / "bwrap"
    bwrap.write_text(f'#!/bin/sh\nshift 3\n{_until(tmp_path / "boxed")}\nexec "$@"\n')
    bwrap.chmod(0o755)
    monkeypatch.setenv("COLLINS_BWRAP", str(bwrap))
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps({"version": 1, "bwrap_args": ["--unshare-user"], "unsetenv": [], "setenv": {}})
    )
    line = shlex.join([sys.executable, sandboxrun.__file__, str(plan), "--", stage_cli("exit 1")])
    monkeypatch.setattr(ClaudeProvider, "new_command", lambda self, options=None, **_id: line)
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=600.0)
    try:
        pty = spawn_agent(client, tmp_path)["pty"]
        record = core.sessions[pty]
        assert pump(5, lambda: _tick(core, pty) or record.cli_ever_ran)
        assert pump(5, lambda: "bwrap" in " ".join(
            proctree.process_argv(record.session.pty.foreground_pgrp()) or []
        ))  # still the wrapper: nothing of the CLI's own has run
        assert record.session.agent_is_running()
        (tmp_path / "boxed").touch()
        assert pump(5, lambda: _tick(core, pty)), "the shell alone was kept"
    finally:
        srv.shutdown()
        pump(0.3)


@pytest.mark.parametrize("cli", ["exit 1", None])
def test_a_launch_nobody_shows_whose_cli_nothing_saw_is_closed_in_the_end(tmp_path, monkeypatch, cli):
    """`start_session` with no worktree and no window: no attach, so no
    detach that asks, and no change to hear of a CLI gone before anything
    saw it or never there. The spawn's own re-check asks."""
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=1.0)
    try:
        monkeypatch.setattr(core, "cli_changed", lambda record, running: None)  # nothing saw it
        stage_cli(cli)
        pty = spawn_agent(client, tmp_path)["pty"]
        pump(0.5)
        assert pty in core.ptys.ptys  # inside the hold
        assert pump(6, lambda: pty not in core.ptys.ptys), "the shell alone was kept for good"
    finally:
        srv.shutdown()
        pump(0.3)


def test_the_spawns_recheck_leaves_a_worktree_launch_to_its_watch(tmp_path, monkeypatch):
    """The default branch takes longer to fetch than the hold lasts: the
    launch is still to be typed, and the re-check finds that out."""
    fetched = threading.Event()

    def fetch(cwd):
        fetched.wait(20)
        return "fetched", "origin/main"

    srv, core, _client, pty = _refused_rig(
        tmp_path, monkeypatch, "sleep 300", hold_s=0.5, fetch=fetch
    )
    try:
        pump(1.2, lambda: _tick(core, pty))
        assert pty in core.ptys.ptys, "ended before its launch was typed"
        fetched.set()
        assert pump(5, lambda: _cli_up(core, pty))
        assert pty in core.ptys.ptys
    finally:
        fetched.set()
        srv.shutdown()
        pump(0.3)


def test_a_resume_that_waits_for_its_worktree_outlives_the_hold(tmp_path, monkeypatch):
    """A reaped worktree checked out again takes as long as it takes, the
    shell alone meanwhile: the hold begins when the resume is typed."""
    from collins.service import session as session_mod

    put_back = threading.Event()
    worktree = tmp_path / "wt"
    monkeypatch.setattr(
        session_mod, "recreatable_worktree", lambda path, cwd: {"worktreePath": str(worktree)}
    )
    monkeypatch.setattr(session_mod, "recreate_worktree", lambda state: put_back.wait(20))
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=1.5)
    try:
        stage_cli("sleep 300")
        pty = spawn_agent(client, tmp_path, session="0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0")["pty"]
        pump(2.2, lambda: _tick(core, pty))
        assert pty in core.ptys.ptys, "ended before its resume was typed"
        put_back.set()
        assert pump(5, lambda: _cli_up(core, pty))
        assert pty in core.ptys.ptys and core.sessions[pty].cli_ever_ran
    finally:
        put_back.set()
        srv.shutdown()
        pump(0.3)


def _seen_up_and_gone_in_the_spawn(monkeypatch):
    """Stage the race inside a `spawn`: `refresh_facts` looks at the
    foreground twice, and here its first look waits for the CLI to be up and
    its second for it to be gone, whatever the machine's speed."""
    from collins.service import hosting

    refresh, box = hosting.SessionRecord.refresh_facts, hosting.SessionRecord.box_facts
    seen = []

    def late_box(self):
        deadline = time.monotonic() + 10
        while self.session.has_running_command() and time.monotonic() < deadline:
            time.sleep(0.001)
        return box(self)

    def slow_refresh(self):
        deadline = time.monotonic() + 10
        while not self.session.agent_is_running() and time.monotonic() < deadline:
            time.sleep(0.001)
        seen.append(self.session.agent_is_running())
        monkeypatch.setattr(hosting.SessionRecord, "box_facts", late_box)
        refresh(self)
        monkeypatch.setattr(hosting.SessionRecord, "box_facts", box)
        monkeypatch.setattr(hosting.SessionRecord, "refresh_facts", refresh)

    monkeypatch.setattr(hosting.SessionRecord, "refresh_facts", slow_refresh)
    return seen


def _known_up_then_gone(core, pty, tmp_path):
    """A CLI held by `_until_seen` is let go once the record knows it ran
    (`cli_ever_ran`, which a look that finds the agent by name sets: asked
    for here, since nothing polls), and is waited for until it has left."""
    record = core.sessions[pty]
    assert pump(20, lambda: _tick(core, pty) or record.cli_ever_ran), "the CLI was never seen up"
    (tmp_path / "seen").touch()
    assert pump(20, lambda: _tick(core, pty) or not record.session.has_running_command())
    return record


def test_a_cli_gone_inside_the_spawn_leaves_its_pty_for_the_client_that_asked(tmp_path, monkeypatch):
    """The CLI is seen up and has left again before the `spawn` is answered
    (a bad option, no login): its shell is no shell alone, the client that
    asked attaches to it next and shows what the CLI said. Detached, it is
    one."""
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=600.0)
    seen = _seen_up_and_gone_in_the_spawn(monkeypatch)
    stage_cli("echo 'no such option'; sleep 0.2; exit 1")
    try:
        reply = spawn_agent(client, tmp_path)
        pty = reply["pty"]
        record = core.sessions.get(pty)
        assert seen == [True], "the staging never saw the CLI up"
        assert record is not None and record.cli_ever_ran and not record.session.has_running_command()
        assert pty in core.ptys.ptys, "ended inside the spawn that asked for it"
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        assert pump(5, lambda: "no such option" in core.ptys.get(pty).screen.capture_contents())
        assert pty in core.ptys.ptys
        client.request({"t": "detach", "pty": pty})
        assert pump(5, lambda: pty not in core.ptys.ptys), "the shell alone was kept"
    finally:
        srv.shutdown()
        pump(0.3)


def _slow_spawn(tmp_path, monkeypatch, wait_s):
    """A `spawn` that takes longer than the wait for the client that asked
    (*wait_s*), and whose CLI is seen up and gone inside it: the rig and the
    reply, with no turn of the loop after it."""
    from collins.service import hosting

    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=600.0)
    monkeypatch.setattr(hosting, "ATTACH_WAIT_S", wait_s)
    seen = _seen_up_and_gone_in_the_spawn(monkeypatch)
    stage_cli(f"echo 'no such option'; sleep {wait_s + 0.3}; exit 1")
    started = time.monotonic()
    pty = spawn_agent(client, tmp_path)["pty"]
    assert seen == [True], "the staging never saw the CLI up"
    assert time.monotonic() - started > wait_s, "the staging was not slow"
    return srv, core, client, pty


def test_a_spawn_slower_than_the_wait_leaves_its_pty_for_the_client_that_asked(tmp_path, monkeypatch):
    """The launch takes nothing from the wait, which counts from the reply:
    the pty is there to attach to, and stays once it is shown."""
    srv, core, client, pty = _slow_spawn(tmp_path, monkeypatch, wait_s=0.3)
    try:
        assert pty in core.ptys.ptys, "ended inside the spawn that asked for it"
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        pump(0.8)  # past where the wait would have ended
        assert pty in core.ptys.ptys
    finally:
        srv.shutdown()
        pump(0.3)


@pytest.mark.parametrize("asker", ["never attaches", "goes"])
def test_a_slow_spawn_nobody_comes_for_is_closed_after_its_reply(tmp_path, monkeypatch, caplog, asker):
    """What asked for the shell alone to be ended did so inside the request,
    and nothing asks again by itself (no tick here): the wait's own end does,
    counted from the reply and saying what it waited for. A client that goes
    ends the wait at once."""
    caplog.set_level("INFO", logger="collins.service.hosting")
    wait_s = 1.0
    srv, core, client, pty = _slow_spawn(tmp_path, monkeypatch, wait_s=wait_s)
    replied = time.monotonic()
    try:
        assert pty in core.ptys.ptys
        if asker == "goes":
            client.close()
            assert core.sessions[pty].pty().master < 0, "still awaited with its client gone"
        assert pump(10, lambda: pty not in core.ptys.ptys), "the shell alone was kept for good"
        if asker == "never attaches":
            assert time.monotonic() - replied >= wait_s
        ended = [r.getMessage() for r in caplog.records if "a shell alone with no client" in r.getMessage()]
        assert len(ended) == 1 and "startup hold" not in ended[0]
        assert ("the client that asked for it never attached" in ended[0]) is (asker == "never attaches")
    finally:
        srv.shutdown()
        pump(0.3)


@pytest.mark.parametrize("fails", ["refused", "before the pty", "after it", "at the end"])
def test_a_failed_spawn_leaves_nothing_awaited_for_good(tmp_path, monkeypatch, fails):
    """However the launch ends, the wait has an end: a pty still there after a
    failure (nobody was told of it) is awaited no longer than any other."""
    from collins.service import hosting, ptyserver
    from collins.service import session as session_mod

    def boom(*_args, **_kwargs):
        raise RuntimeError("staged")

    def refused(*_args, **_kwargs):
        raise ptyserver.SpawnError("staged")

    records = []
    init = hosting.SessionRecord.__init__

    def noted(self, *args, **kwargs):
        records.append(self)
        init(self, *args, **kwargs)

    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=0.3)
    monkeypatch.setattr(hosting, "ATTACH_WAIT_S", 0.3)
    monkeypatch.setattr(hosting.SessionRecord, "__init__", noted)
    if fails == "refused":
        monkeypatch.setattr(core.ptys, "spawn", refused)
    elif fails == "before the pty":
        monkeypatch.setattr(session_mod.Session, "spawn", boom)
    elif fails == "after it":
        monkeypatch.setattr(session_mod.Session, "start_resolver", boom)
    else:
        monkeypatch.setattr(core, "publish_pty", boom)
    stage_cli(None)
    try:
        with pytest.raises(loopback.RequestRefused):
            spawn_agent(client, tmp_path)
        (record,) = records
        assert record._awaited is not None and record._awaited[1] is not None, "awaited for good"
        assert pump(10, lambda: not core.ptys.ptys and not core.sessions), "its pty was kept for good"
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_cli_gone_before_the_attach_leaves_its_pty_for_the_client_that_asked(tmp_path, monkeypatch):
    """The same with the loop turning between the reply and the attach: the
    CLI is seen up and seen gone, and the pty is there to attach to."""
    from collins.service import hosting

    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=600.0)
    monkeypatch.setattr(hosting, "ATTACH_WAIT_S", 600.0)
    stage_cli(f"{_until_seen(tmp_path)}; echo 'no such option'; exit 1")
    try:
        pty = spawn_agent(client, tmp_path)["pty"]
        _known_up_then_gone(core, pty, tmp_path)
        pump(0.3, lambda: _tick(core, pty))
        assert pty in core.ptys.ptys, "ended before the attach"
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        pump(0.3)
        assert pty in core.ptys.ptys
    finally:
        srv.shutdown()
        pump(0.3)


@pytest.mark.parametrize("asker", ["goes", "never attaches", "is the service"])
def test_a_cli_gone_with_nobody_coming_is_closed(tmp_path, monkeypatch, asker):
    """The wait is for a client on its way and nobody else: one that went
    ends it, one that never attaches has ATTACH_WAIT_S, and a spawn the
    service made of itself (start_session's sibling, a phone's session) is
    not waited for at all."""
    from collins.service import hosting

    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=600.0)
    monkeypatch.setattr(hosting, "ATTACH_WAIT_S", 1.0 if asker == "never attaches" else 600.0)
    stage_cli(f"{_until_seen(tmp_path)}; exit 1")
    try:
        message = {"t": "spawn", "kind": "agent", "cwd": str(tmp_path), "cols": 80, "rows": 24}
        reply = core.ask(message) if asker == "is the service" else client.request(message)
        pty = reply["pty"]
        _known_up_then_gone(core, pty, tmp_path)
        if asker == "is the service":
            assert pump(10, lambda: _tick(core, pty)), "kept for a client that was never coming"
            return
        pump(0.3, lambda: _tick(core, pty))
        assert pty in core.ptys.ptys
        if asker == "goes":
            client.close()
        # No tick from here: what closes it must not need one.
        assert pump(10, lambda: pty not in core.ptys.ptys), "the shell alone was kept for good"
    finally:
        srv.shutdown()
        pump(0.3)


def _restarted(old, tmp_path):
    """The service restarted over a keeper: a fresh core that adopts what
    *old* held, from its rows and duplicates of its masters."""
    rows = json.loads(json.dumps(old.ptys.rows()))
    held = {pty: (os.dup(old.ptys.get(pty).master), old.ptys.get(pty).pid) for pty in old.ptys.ptys}
    old.ptys.suspend()
    fresh = ServiceCore(state_dir=tmp_path / "pty-2", get_setting=lambda key: True)
    for pty, (master, pid) in held.items():
        fresh.adopt_session(fresh.ptys.adopt(pty, master, pid, rows[str(pty)]))
    return fresh


@pytest.mark.parametrize("comes_back", [True, False])
def test_an_adopted_shell_is_kept_until_a_window_can_be_back(tmp_path, monkeypatch, comes_back):
    """A window may have been showing it, its CLI long gone and a job in the
    background, and a reconnect can take longer than a startup. Shown again
    it is a shell like any other; shown by nobody it is ended in the end."""
    from collins.service import hosting

    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=0.4)
    monkeypatch.setattr(hosting, "ADOPTED_HOLD_S", 600.0 if comes_back else 2.0)
    fresh = again = None
    try:
        stage_cli("exit 0")
        pty = spawn_agent(client, tmp_path)["pty"]
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        pump(0.3)
        fresh = _restarted(core, tmp_path)
        assert not fresh.sessions[pty].cli_ever_ran
        pump(1.2, lambda: _tick(fresh, pty))
        assert pty in fresh.ptys.ptys, "ended before a window could be back"
        if comes_back:
            again = loopback.LoopbackServer(fresh)
            ends = Client()
            window = again.connect(ends.on_output, ends.on_event, device="laptop")
            window.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
            pump(0.6)
            assert pty in fresh.ptys.ptys
            window.request({"t": "detach", "pty": pty})
        assert pump(4, lambda: pty not in fresh.ptys.ptys), "the shell alone was kept for good"
    finally:
        if again is not None:
            again.shutdown()
        elif fresh is not None:
            fresh.shutdown()
        srv.shutdown()
        pump(0.8)


def test_the_longer_hold_outlasts_any_reconnect():
    from collins import connection
    from collins.service import hosting

    assert hosting.ADOPTED_HOLD_S > 100 * sum(connection.BACKOFF_S) > hosting.ORPHAN_HOLD_S


def test_a_shell_asked_about_for_good_is_asked_in_the_same_words(tmp_path, monkeypatch):
    """A CLI stopped with Ctrl+Z is kept for as long as it is there."""
    from collins.service import hosting

    asked = []
    schedule = hosting.SessionRecord._schedule_orphan_recheck

    def scheduled(self, delay_s, why, *over):
        asked.append(why)
        schedule(self, delay_s, why, *over)

    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=0.2)
    monkeypatch.setattr(hosting.SessionRecord, "_schedule_orphan_recheck", scheduled)
    monkeypatch.setattr(hosting.SessionRecord, "_not_alone_yet", lambda self: True)
    try:
        stage_cli(None)
        pty = spawn_agent(client, tmp_path)["pty"]
        assert pump(5, lambda: len(asked) > 6)
        assert pty in core.ptys.ptys and len(set(asked)) == 1
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_session_attached_to_a_background_agent_is_adopted_as_one(tmp_path, monkeypatch):
    """Its row says it for the next service; no event of the pty does."""
    from collins import providers

    sid = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    plain_id = "1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    job = providers.BackgroundAgent(session_id=sid, job_id="ab12", cwd=str(tmp_path))
    monkeypatch.setattr(
        providers.ClaudeProvider, "background_agents", lambda self, include_finished=False: [job]
    )
    srv, core, client, ends = _orphan_rig(tmp_path, monkeypatch)
    fresh = None
    try:
        stage_cli("sleep 300")
        attached = spawn_agent(client, tmp_path, session=sid)["pty"]
        plain = spawn_agent(client, tmp_path, session=plain_id)["pty"]
        assert core.sessions[attached].session.initial_command.endswith(" attach ab12")
        rows = core.ptys.rows()
        assert rows[attached]["attached"] is True and "attached" not in rows[plain]
        assert pump(5, lambda: _cli_up(core, attached) and _cli_up(core, plain))
        for event in [core.table_row(attached), *ends.events]:
            assert "attached" not in event
        fresh = _restarted(core, tmp_path)
        sessions = [fresh.sessions[pty].session for pty in (attached, plain)]
        assert [session.attached_background for session in sessions] == [True, False]
        assert [session.can_restart() for session in sessions] == [False, True]
        assert fresh.ptys.rows()[attached]["attached"] is True  # and for the one after
        # A launch settled later in the same shell says so in the row.
        sessions[0]._set_attached(False)
        assert "attached" not in fresh.ptys.rows()[attached]
        assert [session.initial_command for session in sessions] == [None, None]
    finally:
        if fresh is not None:
            fresh.shutdown()
        srv.shutdown()
        pump(0.3)


@pytest.mark.parametrize("held", ["alone", "startup", "live", "stopped"])
def test_a_service_restart_during_the_hold_asks_again(tmp_path, monkeypatch, held):
    """The re-check goes with the service that scheduled it, so the next one
    schedules its own for a shell whose CLI is not up: a shell alone is
    closed one hold on, one still in its startup file is waited for. A CLI
    that is up is never at risk from it, in the foreground or stopped."""
    from collins.service import hosting

    shell = _startup_shell(tmp_path, foreground=True) if held == "startup" else "/bin/sh"
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=2.0, shell=shell)
    monkeypatch.setattr(hosting, "ADOPTED_HOLD_S", 2.0)
    fresh = None
    try:
        stage_cli(None if held == "alone" else "sleep 300")
        pty = spawn_agent(client, tmp_path)["pty"]
        session = core.sessions[pty].session
        if held == "alone":
            screen = core.ptys.get(pty).screen
            assert pump(5, lambda: "not found in PATH" in screen.capture_contents())
        elif held == "startup":
            assert pump(5, session.has_running_command)
        else:
            # Its `sleep` past the exec too: stopped before it, the sleep keeps
            # the CLI waiting in its vfork, which no stop reaches.
            assert pump(5, lambda: session.agent_pid() and _runs_a(session.agent_pid(), "sleep"))
        if held == "stopped":
            os.killpg(session.pty.foreground_pgrp(), signal.SIGSTOP)
            assert pump(5, lambda: not session.has_running_command())
        fresh = _restarted(core, tmp_path)
        record = fresh.sessions[pty]
        assert record.cli_ever_ran is (held == "live")
        assert (record._orphan_recheck is not None) is (held != "live")
        if held == "alone":
            pump(1.0)
            assert pty in fresh.ptys.ptys  # a hold of its own
            assert pump(6, lambda: _tick(fresh, pty)), "the shell alone was kept for good"
            return
        if held == "startup":
            (tmp_path / "ended").touch()
            assert pump(5, lambda: _cli_up(fresh, pty))
        pump(3.0, lambda: _tick(fresh, pty))
        assert pty in fresh.ptys.ptys and record.pty().master >= 0, "an adopted session was ended"
    finally:
        if fresh is not None:
            fresh.shutdown()
        srv.shutdown()
        pump(0.8)


def _refused_rig(
    tmp_path, monkeypatch, refusal, retry="sleep 300", hold_s=600.0, look_ms=50,
    fetch=lambda cwd: ("fetched", "origin/main"),
):
    """A `-w` launch nobody shows, as `start_session` leaves its sibling:
    the staged CLI runs *refusal* when it is asked for a worktree and
    *retry* when it is not. The watch looks every *look_ms* (its budget as
    many looks as ever): 50 for a quick test, 500 as it really does."""
    from collins.service import hosting
    from collins.service import session as session_mod

    monkeypatch.setattr(session_mod, "freshen", fetch)
    monkeypatch.setattr(session_mod, "WORKTREE_LAUNCH_POLL_MS", look_ms)
    # Nobody is coming: the rig asks as a client where start_session asks
    # with none, so its client is not waited for (`await_attach`).
    monkeypatch.setattr(hosting, "ATTACH_WAIT_S", 0.0)
    srv, core, client, _ends = _orphan_rig(tmp_path, monkeypatch, hold_s=hold_s)
    stage_cli(f'case " $* " in *" -w "*) {refusal};; esac\n{retry}')
    (tmp_path / ".git").mkdir()
    pty = spawn_agent(client, tmp_path, worktree=True)["pty"]
    assert core.sessions[pty].session.worktree_launch
    return srv, core, client, pty


def _tick(core, pty):
    """The /proc poll's tick, by hand: no tracker here. True once the pty is gone."""
    record = core.sessions.get(pty)
    if record is not None:
        record.refresh_process_facts()
    return pty not in core.ptys.ptys


# On a row of its own: a /bin/sh slow to start prints its "$ " behind the line
# already echoed, and an error drawn there is no line the provider looks for.
REFUSAL = "echo; echo 'Error creating worktree: not trusted'; exit 1"


def _until_seen(tmp_path):
    """A stub's first line, which holds it until `_seen_then_gone` lets go."""
    return f"while [ ! -e {shlex.quote(str(tmp_path / 'seen'))} ]; do sleep 0.02; done"


def _seen_then_gone(record, tmp_path):
    """The host's own reading (the settle after the typed line) finds the
    CLI up, which then leaves at once: before the watch's first look, 500 ms
    in, on any machine that isn't stalled, and never unseen on one that is."""
    assert pump(5, record.agent_running)
    (tmp_path / "seen").touch()


def test_a_refused_worktree_nobody_shows_is_retried(tmp_path, monkeypatch):
    """`start_session` with a worktree the CLI won't cut, no client on the
    sibling: the CLI is seen running, refuses and leaves, and the shell
    alone is not an orphan but the retry's shell. It was ended before the
    retry could be typed, and the caller told "The session exited on
    launch"."""
    srv, core, _client, pty = _refused_rig(tmp_path, monkeypatch, f"sleep 0.6; {REFUSAL}")
    try:
        record = core.sessions[pty]
        assert pump(5, lambda: _tick(core, pty) or record.cli_ever_ran)
        assert record.session.worktree_launch  # seen running before it refused
        assert pump(5, lambda: _tick(core, pty) or not record.session.worktree_launch)
        assert pty in core.ptys.ptys, "the shell was ended before the retry"
        assert pump(5, lambda: _tick(core, pty) or record.session.agent_is_running())
        assert pty in core.ptys.ptys and not record.session.options.worktree
        assert not record.pty().attachments
    finally:
        srv.shutdown()
        pump(0.3)


def test_the_gap_between_the_refusal_and_the_retry_is_a_startup(tmp_path, monkeypatch):
    """The retry is decided, the flag is off, and the CLI is not up yet (a
    sandboxed one's box is being built again): a poll, a detach or a due
    re-check in that gap finds a shell starting a CLI, not one a CLI left."""
    from collins.service import session as session_mod

    waiting = []
    monkeypatch.setattr(
        session_mod.Session, "_type_without_worktree", lambda self, rebuild: waiting.append(self)
    )
    srv, core, client, pty = _refused_rig(tmp_path, monkeypatch, f"sleep 0.6; {REFUSAL}")
    try:
        record = core.sessions[pty]
        record.spawned_at -= 3600  # a first launch that outlived its own hold
        assert pump(5, lambda: _tick(core, pty) or bool(waiting))
        assert waiting and not record.session.worktree_launch
        assert record.close_if_orphan_shell("a late word") is False
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        client.request({"t": "detach", "pty": pty})
        pump(0.3, lambda: _tick(core, pty))
        assert pty in core.ptys.ptys, "the shell was ended in the gap"
        assert record._orphan_recheck is not None  # asked again at the hold's end
    finally:
        srv.shutdown()
        pump(0.3)


@pytest.mark.parametrize("retry", ["sleep 0.4; exit 1", "exit 1", None])
def test_a_retry_that_fails_too_is_closed_in_the_end(tmp_path, monkeypatch, retry):
    """The retry's CLI is seen and leaves; leaves before anything saw it;
    or is not there to be typed at all. Nobody shows the shell, so nothing
    but the relaunch's own re-check would ever ask about the last two."""
    srv, core, _client, pty = _refused_rig(
        tmp_path, monkeypatch, f"sleep 0.6; {REFUSAL}", retry or "exit 1", hold_s=1.5
    )
    try:
        record = core.sessions[pty]
        if retry is None:
            monkeypatch.setattr(record.session.provider, "new_command", lambda options=None, **_id: None)
        assert pump(5, lambda: _tick(core, pty) or not record.session.worktree_launch)
        assert pty in core.ptys.ptys
        # No tick from here: what closes it must not need one.
        assert pump(6, lambda: pty not in core.ptys.ptys), "the shell alone was kept for good"
    finally:
        srv.shutdown()
        pump(0.3)


@pytest.mark.parametrize("seen", [True, False])
def test_a_cli_that_crashes_in_its_worktree_launch_is_closed(tmp_path, monkeypatch, seen):
    """No refusal, so nothing to retry: the watch says the CLI has left,
    and the shell goes at once, hold or no hold, whether or not anything
    but the watch (a /proc poll, a settle) ever saw that CLI."""
    srv, core, _client, pty = _refused_rig(
        tmp_path, monkeypatch, "sleep 0.6; echo 'Invalid API key'; exit 1"
    )
    try:
        if not seen:
            monkeypatch.setattr(core, "cli_changed", lambda record, running: None)
        assert pump(5, lambda: _tick(core, pty)), "the shell alone was kept"
    finally:
        srv.shutdown()
        pump(0.3)


@pytest.mark.parametrize("refuses", [False, True])
def test_a_cli_that_dies_between_two_real_looks(tmp_path, monkeypatch, refuses):
    """By the watch's real 500 ms looks, a CLI that only the settle after the
    typed line saw. A crash is closed within two looks, not at the end of the
    budget; a refusal is retried."""
    last = REFUSAL if refuses else "echo 'Invalid API key'; exit 1"
    srv, core, _client, pty = _refused_rig(
        tmp_path, monkeypatch, f"{_until_seen(tmp_path)}; {last}", look_ms=500
    )
    try:
        record = core.sessions[pty]
        _seen_then_gone(record, tmp_path)
        if refuses:
            assert pump(5, lambda: _tick(core, pty) or not record.session.worktree_launch)
            assert pump(5, lambda: _tick(core, pty) or record.session.agent_is_running())
            assert pty in core.ptys.ptys
        else:
            assert pump(4, lambda: pty not in core.ptys.ptys), "watched on, for a CLI that had left"
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_fetch_that_raises_leaves_no_shell_behind(tmp_path, monkeypatch):
    """The launch is typed all the same, and its watch ends as any other:
    a CLI that is gone by then leaves a shell that is closed."""
    def broken(cwd):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    srv, core, _client, pty = _refused_rig(tmp_path, monkeypatch, "exit 1", hold_s=1.0, fetch=broken)
    try:
        assert pump(6, lambda: pty not in core.ptys.ptys), "the shell alone was kept for good"
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_worktree_launch_whose_cli_nothing_saw_is_closed_in_the_end(tmp_path, monkeypatch):
    """A CLI gone before a look or a poll could catch it is no change to
    hear of, and nobody is attached to detach: the watch's end asks."""
    srv, core, _client, pty = _refused_rig(tmp_path, monkeypatch, "exit 1", hold_s=1.0)
    try:
        monkeypatch.setattr(core, "cli_changed", lambda record, running: None)  # nothing saw it
        assert pump(6, lambda: pty not in core.ptys.ptys), "the shell alone was kept for good"
    finally:
        srv.shutdown()
        pump(0.3)


def test_an_attach_after_the_refusal_keeps_the_shell(tmp_path, monkeypatch):
    """A window shows the retry's shell: its re-check is off, and a retry
    that failed too is a tab at a shell prompt, the person's to read."""
    srv, core, client, pty = _refused_rig(
        tmp_path, monkeypatch, f"sleep 0.6; {REFUSAL}", "exit 1", hold_s=1.5
    )
    try:
        record = core.sessions[pty]
        assert pump(5, lambda: _tick(core, pty) or not record.session.worktree_launch)
        assert record._orphan_recheck is not None
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        assert record._orphan_recheck is None
        pump(2.2, lambda: _tick(core, pty))  # past where the hold would have ended
        assert pty in core.ptys.ptys
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_close_during_a_worktree_launch_is_the_close_flows(tmp_path, monkeypatch):
    """The watch's end asks about the shell, and a close flow still owns
    it; a pty already gone is not asked about at all."""
    srv, core, _client, pty = _refused_rig(tmp_path, monkeypatch, "sleep 0.6; exit 1")
    try:
        record = core.sessions[pty]
        assert pump(5, lambda: _tick(core, pty) or record.cli_ever_ran)
        record.session.closing = True
        assert pump(5, lambda: _tick(core, pty) or not record.session.worktree_launch)
        assert pty in core.ptys.ptys
        record.session.closing = False
        core.ptys.close(pty)
        assert pump(5, lambda: pty not in core.ptys.ptys)
        record.cli_restarting()
        record.launch_watch_over(True)
        assert record._orphan_recheck is None
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_shown_shell_and_a_closing_one_are_left_alone(server, tmp_path):
    """The rule's edges: a shell alone a client still shows stays (a tab
    at the shell prompt), and a pty mid-close is the close flow's."""
    ends, other = Client(), Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    second = server.connect(other.on_output, other.on_event, device="desk")
    pty, _screen = _ready_agent(server, client, tmp_path)
    second.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    record = server.core.sessions[pty]
    record.cli_ever_ran = True  # past the startup hold's question
    client.request({"t": "detach", "pty": pty})
    pump(0.3)
    assert pty in server.core.ptys.ptys  # the second client shows it
    record.session.closing = True
    second.request({"t": "detach", "pty": pty})
    pump(0.3)
    assert pty in server.core.ptys.ptys  # a close flow owns it
    record.session.closing = False
    assert record.close_if_orphan_shell("the test asks") is True
    assert record.close_if_orphan_shell("asked again") is False  # the master is gone: no second force
    assert pump(3, lambda: pty not in server.core.ptys.ptys)


def test_a_resume_of_a_shell_only_pty_closes_it_and_spawns(server, tmp_path):
    """The CLI exited and the shell sits on the pty (a quit before
    1.12c's attach): the resume is not refused; the old pty is closed and
    a fresh one takes the session."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    session_id = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    first = spawn_agent(client, tmp_path, session=session_id)  # `true`: the CLI is gone at once
    assert pump(5, lambda: not server.core.ptys.get(first["pty"]).has_running_command())
    second = spawn_agent(client, tmp_path, session=session_id)
    assert second["pty"] != first["pty"]
    assert pump(5, lambda: first["pty"] not in server.core.ptys.ptys)
    assert second["pty"] in server.core.ptys.ptys


# -- the lifecycle (PR-1.12c, §3.21) ----------------------------------------------------


class _Busy:
    """A tracker stand-in: `busy_count` is whatever the test says."""

    def __init__(self, count):
        self.count = count

    def busy_count(self):
        return self.count

    def stop(self):
        pass


def test_a_restart_when_idle_waits_for_no_session_busy(server, monkeypatch):
    core = server.core
    monkeypatch.setattr(core, "RESTART_POLL_MS", 20)
    core.activity = _Busy(2)
    restarted = []
    core.restart_when_idle(lambda: restarted.append(True))
    assert core.restart_pending
    pump(0.2)
    assert restarted == []  # still busy: it waits
    core.activity.count = 0
    assert pump(1, lambda: restarted == [True])
    assert not core.restart_pending
    pump(0.1)
    assert restarted == [True]  # once


def test_a_restart_when_idle_is_called_off_by_cancel(server, monkeypatch):
    core = server.core
    monkeypatch.setattr(core, "RESTART_POLL_MS", 20)
    core.activity = _Busy(1)
    restarted = []
    core.restart_when_idle(lambda: restarted.append(True))
    assert core.cancel_restart() is True
    core.activity.count = 0
    pump(0.2)
    assert restarted == [] and not core.restart_pending
    assert core.cancel_restart() is False  # nothing waits


def test_a_restart_when_idle_with_nothing_busy_restarts_at_once(server):
    core = server.core
    core.activity = _Busy(0)
    restarted = []
    core.restart_when_idle(lambda: restarted.append(True))
    assert restarted == [True] and not core.restart_pending


def test_the_pty_table_names_the_sessions_and_goes_to_subscribers(
    app_state, projects_dir, tmp_path, monkeypatch
):
    monkeypatch.setenv("SHELL", "/bin/sh")  # a real shell: the typed CLI runs
    _root, ids = projects_dir
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    store._last_sessions = discover_sessions()
    store._apply()
    srv = loopback.LoopbackServer(core)
    try:
        ends = Client()
        client = srv.connect(ends.on_output, ends.on_event, device="laptop")
        client.request({"t": "subscribe"})
        assert all(e.get("running") is False for e in ends.of("item"))
        stage_cli("exec sleep 300")
        resumed = spawn_agent(client, tmp_path, session=ids["alpha1"])["pty"]
        stage_cli("exec sleep 300")
        fresh = spawn_agent(client, tmp_path)["pty"]
        # No row until the CLI runs (the /proc poll's word, read by hand here).
        for pty in (resumed, fresh):
            record = core.sessions[pty]
            assert pump(5, lambda record=record: record.session.has_running_command())
            record.refresh_process_facts()
        rows = {e["pty"]: e for e in ends.of("pty") if e.get("table")}
        assert rows[resumed]["session"] == ids["alpha1"] and rows[resumed]["kind"] == "agent"
        assert "session" not in rows[fresh]  # not resolved yet: no id
        assert core.running_sessions() == {ids["alpha1"]}
        running = [e for e in ends.of("item") if e["session"] == ids["alpha1"] and "running" in e]
        assert running and running[-1]["running"] is True
        # A second subscriber's snapshot carries both rows, table-flagged.
        later = Client()
        other = srv.connect(later.on_output, later.on_event, device="desktop")
        other.request({"t": "subscribe"})
        snapshot = {e["pty"]: e for e in later.of("pty")}
        assert set(snapshot) >= {resumed, fresh} and all(e.get("table") for e in snapshot.values())
        item = [e for e in later.of("item") if e["session"] == ids["alpha1"]][0]
        assert item["running"] is True
        # The exit: the table's word to every subscriber, and running off.
        client.request({"t": "close", "pty": resumed, "mode": "kill"})
        assert pump(8, lambda: any(
            e.get("table") and e["pty"] == resumed for e in ends.of("pty-exited")
        ))
        assert core.running_sessions() == set()

        def last_running():
            moved = [e for e in ends.of("item") if e["session"] == ids["alpha1"] and "running" in e]
            return moved[-1]["running"]

        assert pump(2, lambda: last_running() is False)
        for event in ends.of("pty") + ends.of("pty-exited"):
            assert isinstance(protocol.validate(dict(event), protocol.SERVICE), protocol.Message)
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_restart_now_after_idle_does_not_fire_the_idle_one_too(server, monkeypatch):
    core = server.core
    monkeypatch.setattr(core, "RESTART_POLL_MS", 20)
    core.activity = _Busy(1)
    restarted = []
    core.restart_when_idle(lambda: restarted.append("idle"))
    # `now` cancels the waiting one first (api.server.ApiServer.restart).
    assert core.cancel_restart() is True
    restarted.append("now")
    core.activity.count = 0
    pump(0.2)
    assert restarted == ["now"]


def test_shutdown_cancels_a_waiting_restart(tmp_path, monkeypatch):
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)
    monkeypatch.setattr(core, "RESTART_POLL_MS", 20)
    core.activity = _Busy(1)
    restarted = []
    core.restart_when_idle(lambda: restarted.append(True))
    core.shutdown()
    core.activity = _Busy(0)
    pump(0.2)
    assert restarted == [] and not core.restart_pending


# -- the background agents and the rest of PR-1.12d (§3.22) ---------------------------------


class _Poller:
    """The agent list's poller, standing still: what it lists is set by hand."""

    def __init__(self):
        self.background_ids = set()
        self._on_change = lambda changed: None

    def set_on_change(self, on_change):
        self._on_change = on_change

    def start(self, dirs):
        pass

    def stop(self):
        pass

    def set_polling(self, enabled):
        pass

    def refresh(self):
        pass


class _Host:
    def __init__(self):
        self.forgotten = []

    def forget_box(self, box):
        self.forgotten.append(box)


def _store_core(app_state, tmp_path):
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    store._last_sessions = discover_sessions()
    store._apply()
    poller = _Poller()
    core.start_background(poller=poller, watch_dirs=lambda: [], fetch_busy=lambda: set())
    srv = loopback.LoopbackServer(core)
    ends = Client()
    client = srv.connect(ends.on_output, ends.on_event, device="laptop")
    client.request({"t": "subscribe"})
    return core, store, poller, srv, client, ends


def test_the_background_handoff_flags_are_refused_from_a_client(app_state, projects_dir, tmp_path):
    _root, ids = projects_dir
    _core, store, _poller, srv, client, _ends = _store_core(app_state, tmp_path)
    try:
        for flag in ("backgrounding", "can_background"):
            with pytest.raises(loopback.RequestRefused) as refused:
                client.request({"t": "store.flags", "session": ids["alpha1"], flag: True})
            assert refused.value.error == protocol.ERROR_REFUSED
        assert not store.get_item(ids["alpha1"]).backgrounding
        assert not store.get_item(ids["alpha1"]).can_background
        # The person's own word at their screen still lands.
        client.request({"t": "store.flags", "session": ids["alpha1"], "status": "open"})
        assert store.get_item(ids["alpha1"]).status == "open"
    finally:
        srv.shutdown()
        pump(0.3)


def test_the_background_fact_reaches_the_clients_as_an_item_field(app_state, projects_dir, tmp_path):
    _root, ids = projects_dir
    core, _store, _poller, srv, _client, ends = _store_core(app_state, tmp_path)
    try:
        core.background.mark_backgrounding(ids["alpha1"])
        fields = [e for e in ends.of("item") if e["session"] == ids["alpha1"]]
        assert any(e.get("backgrounding") is True for e in fields)
        assert any(e.get("background") == "pending" for e in fields)
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_worktree_check_reads_the_transcript_on_the_service(app_state, projects_dir, tmp_path):
    import json

    root, ids = projects_dir
    repo = tmp_path / "repo"
    worktree = repo / ".claude" / "worktrees" / "oasis"
    (repo / ".git").mkdir(parents=True)
    worktree.mkdir(parents=True)
    (worktree / "readme.md").write_text("hi\n", encoding="utf-8")
    transcript = next(root.glob(f"*/{ids['alpha1']}.jsonl"))
    record = {"worktreePath": str(worktree), "worktreeName": "oasis", "worktreeBranch": "worktree-oasis"}
    with transcript.open("a", encoding="utf-8") as fh:
        fh.write("\n" + json.dumps({"type": "worktree-state", "worktreeSession": record}) + "\n")
    core, _store, poller, srv, client, ends = _store_core(app_state, tmp_path)

    def check(session_id):
        """The ``worktree.check`` job's result (the transcript read on the
        job's thread, the sharing judged back on the main loop)."""
        message = {"t": "job.start", "kind": "worktree.check", "args": {"session": session_id}}
        job = client.request(message)["job"]

        def done():
            return [e for e in ends.of("job") if e["job"] == job and e["state"] != "running"]

        assert pump(5, lambda: bool(done()))
        assert done()[-1]["state"] == "done"
        return done()[-1]["result"]

    try:
        reply = check(ids["alpha1"])
        assert reply["removable"]["worktreePath"] == str(worktree) and reply["shares"] is False
        plain = check(ids["beta1"])
        assert plain["removable"] is None and plain["shares"] is False
        assert check("not-a-session") == {"removable": None, "shares": False}
        # A background agent works in there: not the client's to take.
        poller.background_ids = {ids["alpha2"]}
        core.store.get_session(ids["alpha2"]).cwd = str(worktree)
        shared = check(ids["alpha1"])
        assert shared["shares"] is True
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_worktree_check_that_never_lands_says_shared(app_state, projects_dir, tmp_path, monkeypatch):
    """A main loop that does not land the sharing verdict within
    `LANDING_WAIT_S` answers ``shares: True``: the safe direction (a false
    "unshared" trashes a worktree an agent works in; a false "shared" keeps
    one). PR 606's verification nit."""
    from collins.service import core as core_mod

    _root, ids = projects_dir
    core, _store, _poller, srv, _client, _ends = _store_core(app_state, tmp_path)
    try:
        monkeypatch.setattr(core_mod, "LANDING_WAIT_S", 0.05)
        core.background._land = lambda fn, *args: None  # the landing never runs
        result = core._worktree_check_job(None, {"session": ids["alpha1"]})
        assert result == {"removable": None, "shares": True}
        # Nothing to judge without a session: no wait, no claim.
        assert core._worktree_check_job(None, {}) == {"removable": None, "shares": False}
    finally:
        srv.shutdown()
        pump(0.3)


def test_store_forget_removes_the_history_file_and_the_box(app_state, projects_dir, tmp_path):
    from collins import panelhistory

    _root, ids = projects_dir
    sid = ids["alpha1"]
    box = "0123456789abcdef0123456789abcdef"
    core, store, _poller, srv, client, _ends = _store_core(app_state, tmp_path)
    host = _Host()
    core.sandbox_host = host
    try:
        panelhistory.save(sid, "$ make\nok\n")
        assert panelhistory.load(sid)
        state = core.state
        state.set_sandboxed(sid, True, box=box)
        state.set_session_draft(sid, "half a prompt")
        state.set_session_attachments(sid, [{"path": "/tmp/x.png"}])
        # Its transcript is still there: not a client's to forget.
        with pytest.raises(loopback.RequestRefused):
            client.request({"t": "store.forget", "session": sid})
        assert panelhistory.load(sid) and state.sandbox_box(sid) == box and host.forgotten == []
        _gone(store, sid, ids["beta1"])  # trashed: the store lets go first
        client.request({"t": "store.forget", "session": sid})
        assert panelhistory.load(sid) is None
        assert host.forgotten == [box]
        assert state.is_sandboxed(sid) and state.sandbox_box(sid) == ""  # the sticky flag stays
        assert state.get_session_draft(sid) == "" and state.get_session_attachments(sid) == []
        # An unsandboxed session's forget marks nothing and forgets no box.
        client.request({"t": "store.forget", "session": ids["beta1"]})
        assert not state.is_sandboxed(ids["beta1"]) and host.forgotten == [box]
    finally:
        srv.shutdown()
        pump(0.3)


def _gone(store, *session_ids):
    """What a trash or a delete does to the store before the forget: the
    sessions leave its scan."""
    store._last_sessions = [s for s in store._last_sessions if s.session_id not in session_ids]
    store._apply()


def test_store_forget_keeps_a_live_sessions_box_and_takes_an_unknown_id(
    app_state, projects_dir, tmp_path, monkeypatch
):
    monkeypatch.setenv("SHELL", CAT)
    _root, ids = projects_dir
    sid = ids["alpha1"]
    box = "fedcba9876543210fedcba9876543210"
    core, store, _poller, srv, client, _ends = _store_core(app_state, tmp_path)
    host = _Host()
    core.sandbox_host = host
    try:
        pty = spawn_agent(client, tmp_path)["pty"]
        core.sessions[pty].session.sandbox_box = box  # a live session runs in the box
        core.state.set_sandboxed(sid, True, box=box)
        _gone(store, sid)
        client.request({"t": "store.forget", "session": sid})
        assert core.state.sandbox_box(sid) == "" and host.forgotten == []  # kept for the live one
        client.request({"t": "store.forget", "session": "00000000-aaaa-bbbb-cccc-000000000000"})
        assert host.forgotten == [] and not core.state.is_sandboxed("00000000-aaaa-bbbb-cccc-000000000000")
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_moved_transcript_is_followed_on_the_service(app_state, projects_dir, tmp_path, monkeypatch):
    """`sync_transcript_paths` (what the window's `_sync_transcript_paths`
    did): a live session whose transcript moved to another project
    directory (worktree entry) is re-aimed on the store's refresh, and again
    on a second move; a fork and a session whose path still exists are
    left alone."""
    monkeypatch.setenv("SHELL", CAT)
    root, ids = projects_dir
    core, store, _poller, srv, client, _ends = _store_core(app_state, tmp_path)
    try:
        moving = core.sessions[spawn_agent(client, tmp_path, session=ids["alpha1"])["pty"]].session
        staying = core.sessions[spawn_agent(client, tmp_path, session=ids["alpha2"])["pty"]].session
        fork = core.sessions[spawn_agent(client, tmp_path, session=ids["beta1"], fork=True)["pty"]].session
        for session, sid in ((moving, ids["alpha1"]), (staying, ids["alpha2"]), (fork, ids["beta1"])):
            session.set_transcript_path(str(store.get_session(sid).jsonl_path))
        fork_path = fork.transcript_path
        staying_path = staying.transcript_path

        def move(sid, project):
            old = store.get_session(sid).jsonl_path
            new_dir = root / project
            new_dir.mkdir(exist_ok=True)
            new = new_dir / f"{sid}.jsonl"
            old.rename(new)
            store._last_sessions = discover_sessions()
            store._apply()
            return str(new)

        first = move(ids["alpha1"], "-home-user-alpha--claude-worktrees-one")
        assert moving.transcript_path == first
        second = move(ids["alpha1"], "-home-user-alpha--claude-worktrees-two")
        assert moving.transcript_path == second
        move(ids["beta1"], "-home-user-beta--claude-worktrees-one")
        assert fork.transcript_path == fork_path  # a fork tails what it was pointed at
        assert staying.transcript_path == staying_path
    finally:
        srv.shutdown()
        pump(0.3)


def test_the_poll_setting_written_by_a_client_reaches_the_poller(app_state, projects_dir, tmp_path):
    core, _store, poller, srv, client, _ends = _store_core(app_state, tmp_path)
    seen = []
    poller.set_polling = seen.append

    def setting(value):
        return {"t": "state.set", "key": "settings", "entry": "background_status_poll", "value": value}

    try:
        client.request(setting(True))
        client.request(setting(False))
        assert seen == [True, False]
    finally:
        srv.shutdown()
        pump(0.3)


@pytest.fixture
def cli_dir(tmp_path, monkeypatch):
    """A `claude` in a folder of its own, off a PATH of /usr/bin alone, and
    no PATH entry left over from an earlier apply."""
    from collins import clisetup

    tools = tmp_path / "tools"
    tools.mkdir()
    cli = tools / "claude"
    cli.write_text("#!/bin/sh\n")
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(clisetup, "_appended", None)
    monkeypatch.setattr(clisetup, "known_locations", lambda: [tmp_path / "nowhere" / "claude", cli])
    return cli


def test_the_cli_is_the_services_to_find_and_judge(app_state, tmp_path, cli_dir):
    """The welcome gate and Preferences ask the service where its claude
    is (service.status's cli, cli.check) and what a typed path is worth."""
    _core, _store, _poller, srv, client, _ends = _store_core(app_state, tmp_path)
    try:
        assert client.request({"t": "service.status"})["cli"] == ""
        asked = client.request({"t": "cli.check"})
        assert asked["found"] == "" and asked["detected"] == str(cli_dir)
        assert "status" not in asked
        judged = client.request({"t": "cli.check", "path": str(cli_dir)})
        assert judged["status"] == "ok" and "detected" not in judged
        assert client.request({"t": "cli.check", "path": "/nowhere/claude"})["status"] == "missing"
        versioned = tmp_path / "versions" / "2.1.226"
        versioned.parent.mkdir()
        versioned.write_text("#!/bin/sh\n")
        versioned.chmod(0o755)
        assert client.request({"t": "cli.check", "path": str(versioned)})["status"] == "versioned"
    finally:
        srv.shutdown()
        pump(0.3)


def test_the_cli_path_written_by_a_client_goes_on_the_services_path(app_state, tmp_path, cli_dir):
    """The welcome's and Preferences' answer reaches the service's PATH at
    once, so the next cli.check finds it; cleared, the entry comes off."""
    from collins import clisetup

    _core, _store, _poller, srv, client, _ends = _store_core(app_state, tmp_path)

    def setting(value):
        return {"t": "state.set", "key": "settings", "entry": clisetup.PATH_SETTING, "value": value}

    try:
        client.request(setting(str(cli_dir)))
        assert os.environ["PATH"].split(os.pathsep)[-1] == str(cli_dir.parent)
        assert client.request({"t": "cli.check"})["found"] == str(cli_dir)
        assert client.request({"t": "service.status"})["cli"] == str(cli_dir)
        client.request(setting(""))
        assert str(cli_dir.parent) not in os.environ["PATH"].split(os.pathsep)
        assert client.request({"t": "cli.check"})["found"] == ""
    finally:
        srv.shutdown()
        pump(0.3)


def test_an_agent_spawn_in_a_chat_folder_makes_it_again(app_state, projects_dir, tmp_path, monkeypatch):
    from collins import chats

    monkeypatch.setenv("SHELL", CAT)
    monkeypatch.setattr(chats, "CHATS_DIR", tmp_path / "chats")
    folder = tmp_path / "chats" / "chat-swept"
    assert chats.is_chat_cwd(str(folder)) and not folder.exists()
    core, _store, _poller, srv, client, _ends = _store_core(app_state, tmp_path)
    try:
        pty = spawn_agent(client, folder)["pty"]
        assert folder.is_dir()
        assert core.sessions[pty].session.cwd == str(folder)  # not the fallback to $HOME
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_sandboxed_sessions_background_close_is_refused(app_state, projects_dir, tmp_path, monkeypatch):
    """§5: the CLI's daemon would respawn a backgrounded agent outside its
    box, so the service's gate refuses the /bg and marks nothing."""
    monkeypatch.setenv("SHELL", CAT)
    _root, ids = projects_dir
    watches = []
    core, store, _poller, srv, client, _ends = _store_core(app_state, tmp_path)
    core.background._spawn = watches.append
    try:
        pty = spawn_agent(client, tmp_path, session=ids["alpha1"])["pty"]
        session = core.sessions[pty].session
        monkeypatch.setattr(type(session), "sandboxed", property(lambda self: True))
        with pytest.raises(loopback.RequestRefused) as refused:
            client.request({"t": "close", "pty": pty, "mode": "background", "text": "/bg\r"})
        assert refused.value.details == {"reason": "sandboxed"}
        assert refused.value.msgid == core_mod.BACKGROUND_REFUSALS["sandboxed"]
        assert watches == [] and core.state.get_pending_detaches() == {}
        assert not store.get_item(ids["alpha1"]).backgrounding
        assert not core.background.pending
    finally:
        srv.shutdown()
        pump(0.3)


def test_service_status_says_whether_gh_is_ready(server, monkeypatch):
    from collins import ghsetup

    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    assert "gh" not in client.request({"t": "service.status"})  # not asked yet
    monkeypatch.setattr(ghsetup, "check", lambda: ghsetup.LOGGED_OUT)
    server.core.check_gh()
    assert pump(2, lambda: server.core.gh_status is not None)
    assert client.request({"t": "service.status"})["gh"] == "logged-out"
    monkeypatch.setattr(ghsetup, "check", lambda: ghsetup.READY)
    server.core.check_gh(fresh=True)
    assert "gh" not in client.request({"t": "service.status"})  # asked again: no stale answer
    assert pump(2, lambda: server.core.gh_status == ghsetup.READY)
    assert client.request({"t": "service.status"})["gh"] == "ready"
    # A drop while a check runs: that check's answer predates the drop and
    # is not kept; the one after it is.
    answers = iter([ghsetup.MISSING, ghsetup.LOGGED_OUT])
    monkeypatch.setattr(ghsetup, "check", lambda: next(answers))
    server.core.check_gh(fresh=True)
    server.core.check_gh(fresh=True)
    assert pump(3, lambda: server.core.gh_status is not None)
    assert server.core.gh_status == ghsetup.LOGGED_OUT


def test_service_status_says_when_the_service_starts_by_itself(server):
    client = server.connect(lambda *a: None, lambda e: None, device="laptop")
    assert "autostart" not in client.request({"t": "service.status"})  # not known, or not yet
    server.core.autostart = "login"
    assert client.request({"t": "service.status"})["autostart"] == "login"


def test_service_status_says_the_services_home(server, tmp_path, monkeypatch):
    """PR-3.0 item 3: what a client abbreviates the service's paths with."""
    monkeypatch.setenv("HOME", str(tmp_path / "svc-home"))
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    assert client.request({"t": "service.status"})["home"] == str(tmp_path / "svc-home")


def test_the_cli_is_looked_up_on_the_session_environments_path(tmp_path, monkeypatch):
    """PR-3.0 item 10: `service.status`'s `cli` and `cli.check`'s `found`
    are a lookup on the PATH the service spawns its shells with (the login
    shell's, merged), not on the process's own: a service started by a
    non-interactive ssh command has no `~/.local/bin` on its own PATH and a
    shell that finds the CLI there."""
    from collins import clisetup

    monkeypatch.setattr(clisetup, "_appended", None)
    monkeypatch.setattr(clisetup, "_search_base", None)
    bare = tmp_path / "process-bin"
    bare.mkdir()
    monkeypatch.setenv("PATH", str(bare))  # the process's PATH: no claude on it
    captured = tmp_path / "login-bin"
    captured.mkdir()
    cli = captured / "claude"
    cli.write_text("#!/bin/sh\nexit 0\n")
    cli.chmod(0o755)
    environment = {**os.environ, "PATH": f"{bare}{os.pathsep}{captured}"}
    core = ServiceCore(state_dir=tmp_path / "pty", environment=lambda: dict(environment))
    srv = loopback.LoopbackServer(core)
    try:
        ends = Client()
        client = srv.connect(ends.on_output, ends.on_event, device="laptop")
        assert clisetup.found_at() is None  # the process's own lookup misses
        assert client.request({"t": "service.status"})["cli"] == str(cli)
        assert client.request({"t": "cli.check"})["found"] == str(cli)
        # An environment without it: "" (none), whatever the process has.
        environment["PATH"] = str(bare)
        assert client.request({"t": "service.status"})["cli"] == ""
        # A stored answer applied on the service is searched too, on top of
        # the captured environment (a snapshot taken before it was applied).
        assert clisetup.apply(str(cli)) is True
        assert client.request({"t": "service.status"})["cli"] == str(cli)
    finally:
        clisetup.apply("")
        srv.shutdown()
        pump(0.3)


def test_the_archive_sweep_runs_on_the_service(app_state, projects_dir, tmp_path, monkeypatch):
    import time as time_mod

    from collins import autodelete

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    _root, ids = projects_dir
    core, store, poller, srv, _client, ends = _store_core(app_state, tmp_path)
    try:
        state = core.state
        state.update_settings({autodelete.SETTING_COUNT: 1, autodelete.SETTING_UNIT: "days"})
        old = time_mod.time() - 3 * 86400
        for sid in (ids["alpha2"], ids["beta1"]):
            state.set_archived(sid, True)
            state.archived_at[sid] = old
        poller.background_ids = {ids["beta1"]}  # still running as an agent: skipped
        monkeypatch.setattr(store, "trash_many", lambda sids: {})
        trashed = core.sweep_archived()
        assert trashed == [ids["alpha2"]]
        assert not state.is_archived(ids["alpha2"]) and state.is_archived(ids["beta1"])
        assert [e["session"] for e in ends.of("forgotten")] == [ids["alpha2"]]
        assert core.sweep_archived() is None  # once a day
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_background_close_starts_the_handoff_on_the_service(app_state, projects_dir, tmp_path, monkeypatch):
    """§3.22: the fork watch's thread starts when the session's close
    {mode: background} runs; the pending detach is on disk and the rows are
    disabled and pending before the /bg is typed."""
    from collins import providers

    monkeypatch.setenv("SHELL", CAT)
    monkeypatch.setattr(providers.ClaudeProvider, "background_agents", lambda self, **_kw: [])
    _root, ids = projects_dir
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    store._last_sessions = discover_sessions()
    store._apply()
    watches = []
    core.start_background(poller=_Poller(), watch_dirs=lambda: [], spawn=watches.append)
    srv = loopback.LoopbackServer(core)
    try:
        ends = Client()
        client = srv.connect(ends.on_output, ends.on_event, device="laptop")
        client.request({"t": "subscribe"})
        pty = spawn_agent(client, tmp_path, session=ids["alpha1"])["pty"]
        assert store.get_item(ids["alpha1"]).can_background is True  # the gate: a live, registered session
        client.request({"t": "close", "pty": pty, "mode": "background", "text": "/bg\r"})
        assert len(watches) == 1  # the watch's thread
        assert ids["alpha1"] in service_state.get_pending_detaches()
        item = store.get_item(ids["alpha1"])
        assert item.backgrounding is True and item.background == "pending"
        assert item.can_background is False  # one handoff at a time
        sent = [e for e in ends.of("item") if e["session"] == ids["alpha1"]]
        assert any(e.get("backgrounding") is True for e in sent)
    finally:
        srv.shutdown()
        pump(0.3)


def test_the_repair_job_matches_off_the_loop_and_records_the_link(
    app_state, projects_dir, tmp_path, monkeypatch
):
    """`session.repair` (PR-1.12d): the inputs read on the main loop, the
    match on the job's thread, the forward recorded back on the main loop
    before the job's outcome; nothing matching is ``found: None``."""
    from collins.service import bgagents as bgagents_mod

    _root, ids = projects_dir
    core, store, _poller, srv, client, ends = _store_core(app_state, tmp_path)
    try:
        asked = []

        def match(provider, old_id, cwd, uuid, claimed, unique_cwd=False):
            asked.append((old_id, cwd, set(claimed), unique_cwd))
            return "fork-0003" if old_id == ids["alpha1"] else None

        monkeypatch.setattr(bgagents_mod.bgstatus, "match_background_fork", match)

        def repair(session_id):
            message = {"t": "job.start", "kind": "session.repair", "args": {"session": session_id}}
            return client.request(message)["job"]

        def outcome(job_id):
            done = [e for e in ends.of("job") if e["job"] == job_id and e["state"] != "running"]
            return done[-1] if done else None

        job = repair(ids["alpha1"])
        assert pump(5, lambda: outcome(job) is not None)
        assert outcome(job)["state"] == "done" and outcome(job)["result"] == {"found": "fork-0003"}
        assert core.state.resolve_forward(ids["alpha1"]) == "fork-0003"
        assert asked[0][0] == ids["alpha1"] and asked[0][1] == "/home/user/alpha" and asked[0][3] is True
        missing = repair(ids["beta1"])
        assert pump(5, lambda: outcome(missing) is not None)
        assert outcome(missing)["result"] == {"found": None}
        assert core.state.resolve_forward(ids["beta1"]) == ids["beta1"]
        unknown = repair("nope")
        assert pump(5, lambda: outcome(unknown) is not None)
        assert outcome(unknown)["state"] == "refused"
    finally:
        srv.shutdown()
        pump(0.3)


def test_the_sweep_skips_a_live_agent_pty_whose_cli_is_not_up(app_state, projects_dir, tmp_path, monkeypatch):
    """Deviation 7: the sweep's "running" is any live agent pty, as the old
    "a tab is open" was — a tab sitting at its shell with the CLI gone, or a
    spawn the resolver has not bound, is skipped like a running CLI, not
    trashed and closed under whoever is looking at it (PR 606's second
    review, should-fix 2)."""
    import time as time_mod

    from collins import autodelete

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("SHELL", CAT)
    _root, ids = projects_dir
    core, store, _poller, srv, client, ends = _store_core(app_state, tmp_path)
    try:
        state = core.state
        state.update_settings({autodelete.SETTING_COUNT: 1, autodelete.SETTING_UNIT: "days"})
        old = time_mod.time() - 3 * 86400
        for sid in (ids["alpha2"], ids["beta1"]):
            state.set_archived(sid, True)
            state.archived_at[sid] = old
        # A tab on alpha2 whose CLI never came up (cat is the shell; the
        # typed command is echoed, not run): no running CLI, a live pty.
        pty = spawn_agent(client, tmp_path, session=ids["alpha2"])["pty"]
        assert ids["alpha2"] not in set(core.agent_pty_sessions().values())
        assert core.agent_pty_sessions(include_finished=True)[pty] == ids["alpha2"]
        trashed_sids = []
        monkeypatch.setattr(store, "trash_many", lambda sids: trashed_sids.extend(sids) or {})
        assert core.sweep_archived() == [ids["beta1"]]
        assert trashed_sids == [ids["beta1"]]
        assert state.is_archived(ids["alpha2"])  # kept: somebody's tab shows it
        assert [e["session"] for e in ends.of("forgotten")] == [ids["beta1"]]
    finally:
        srv.shutdown()
        pump(0.3)


def test_the_orphan_uploads_sweep_knows_the_live_and_listed_sessions(
    app_state, projects_dir, tmp_path, monkeypatch
):
    """Should-fix 1 of the PR 612 review: the uploads of a session neither a
    pty runs nor the store lists are swept on the housekeeping tick, after
    the store's first scan and never before it, with the known ids gathered
    on the main loop and the sweep itself handed to a thread."""
    from collins import uploads
    from collins.service import gitfeed

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("COLLINS_UPLOADS_DIR", str(tmp_path / "uploads"))
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    monkeypatch.setattr(core, "sweep_archived", lambda: None)
    monkeypatch.setattr(core, "sweep_pending_uploads", lambda: None)
    monkeypatch.setattr(core, "check_gh", lambda fresh=False: None)
    monkeypatch.setattr(core, "agent_pty_sessions", lambda include_finished=False: {1: "live-1", 2: None})
    swept = []
    monkeypatch.setattr(uploads, "sweep_orphans", lambda known, *a, **kw: swept.append(set(known)) or [])
    monkeypatch.setattr(gitfeed, "spawn_default", lambda fn, name: fn())
    try:
        core.start_housekeeping()
        core.sweep_orphan_uploads()
        assert swept == []  # before the first scan every upload would read as an orphan
        store._last_sessions = discover_sessions()
        store._apply()
        assert len(swept) == 1
        listed = {s.session_id for s in store.all_sessions()}
        assert listed and swept[0] == listed | {"live-1"}
        core._sweep_tick()
        assert len(swept) == 2
    finally:
        core.shutdown()


def test_the_orphan_uploads_sweep_distrusts_an_empty_scan_and_a_missing_projects_dir(
    app_state, projects_dir, tmp_path, monkeypatch
):
    """The verification of d212775: `providers.discover` answers [] when
    the projects directory is not there (a transient unmount, an unreadable
    directory) and the store applies it, so a tick then would have removed
    every non-live upload directory older than a day. A scan that listed no
    session is not trusted, and the thread checks the projects directory
    is readable before the uploads are scanned; nothing is removed either
    way."""
    from collins import sessions, uploads
    from collins.service import gitfeed

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("COLLINS_UPLOADS_DIR", str(tmp_path / "uploads"))
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    monkeypatch.setattr(core, "sweep_archived", lambda: None)
    monkeypatch.setattr(core, "sweep_pending_uploads", lambda: None)
    monkeypatch.setattr(core, "check_gh", lambda fresh=False: None)
    monkeypatch.setattr(core, "agent_pty_sessions", lambda include_finished=False: {1: "live-1"})
    monkeypatch.setattr(gitfeed, "spawn_default", lambda fn, name: fn())
    stale = uploads.write("gone-1", "a.png", b"x").parent
    os.utime(stale, (time.time() - 2 * uploads.ORPHAN_AFTER_SECONDS,) * 2)
    try:
        # An empty scan applied: a live pty is known, but the store's half is nothing.
        store._last_sessions = []
        store._apply()
        core.sweep_orphan_uploads()
        assert stale.exists()
        # A real scan, but the projects directory is gone by the time the thread runs.
        store._last_sessions = discover_sessions()
        assert store.all_sessions()
        store._apply()
        mounted = sessions.CLAUDE_PROJECTS_DIR
        monkeypatch.setattr(sessions, "CLAUDE_PROJECTS_DIR", tmp_path / "unmounted")
        core.sweep_orphan_uploads()
        assert stale.exists()
        # Both in order: the sweep runs and the orphan goes.
        monkeypatch.setattr(sessions, "CLAUDE_PROJECTS_DIR", mounted)
        core.sweep_orphan_uploads()
        assert not stale.exists()
    finally:
        core.shutdown()


def test_the_orphan_uploads_sweep_is_refused_on_staged_sessions_over_an_unnamed_uploads_root(
    app_state, projects_dir, tmp_path, monkeypatch, caplog
):
    """The 612 follow-up of the PR 613 verification: a scratch service
    (staged sessions, as every check, capture and this fixture has) with
    no `COLLINS_UPLOADS_DIR` would have judged the uploads under the
    default root, the user's real ones, by sessions that are not the
    user's. It does not sweep at all, says so once, and sweeps again the
    moment the uploads are named for it; on the real projects directory
    (the user's instance, `start-debug`) it is never refused."""
    from collins import sessions, uploads
    from collins.service import gitfeed

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    # The "real" uploads: the default root, reached through XDG_DATA_HOME alone.
    monkeypatch.delenv("COLLINS_UPLOADS_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    monkeypatch.setattr(core, "agent_pty_sessions", lambda include_finished=False: {})
    monkeypatch.setattr(gitfeed, "spawn_default", lambda fn, name: fn())
    stale = uploads.write("the-users-own", "a.png", b"x").parent
    assert stale == tmp_path / "data" / "collins" / "uploads" / "the-users-own"
    os.utime(stale, (time.time() - 2 * uploads.ORPHAN_AFTER_SECONDS,) * 2)
    try:
        store._last_sessions = discover_sessions()
        store._apply()
        assert store.all_sessions() and sessions.CLAUDE_PROJECTS_DIR != sessions.DEFAULT_PROJECTS_DIR
        with caplog.at_level("WARNING", logger="collins.service.core"):
            core.sweep_orphan_uploads()
            core.sweep_orphan_uploads()
        assert stale.exists()
        assert len([r for r in caplog.records if "orphan uploads sweep refused" in r.getMessage()]) == 1
        # The real projects directory (here: the default made to be the staged one): swept.
        monkeypatch.setattr(sessions, "DEFAULT_PROJECTS_DIR", sessions.CLAUDE_PROJECTS_DIR)
        core.sweep_orphan_uploads()
        assert not stale.exists()
        # Staged sessions with the uploads named for them: swept too.
        monkeypatch.setattr(sessions, "DEFAULT_PROJECTS_DIR", tmp_path / "the-clis-own")
        monkeypatch.setenv("COLLINS_UPLOADS_DIR", str(tmp_path / "uploads"))
        stale = uploads.write("gone-1", "a.png", b"x").parent
        os.utime(stale, (time.time() - 2 * uploads.ORPHAN_AFTER_SECONDS,) * 2)
        core.sweep_orphan_uploads()
        assert not stale.exists()
    finally:
        core.shutdown()


def test_the_first_sweep_waits_for_the_stores_first_scan(app_state, projects_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    swept = []
    monkeypatch.setattr(core, "sweep_archived", lambda: swept.append(store.applied))
    monkeypatch.setattr(core, "check_gh", lambda fresh=False: None)
    try:
        core.start_housekeeping()
        assert swept == []  # no scan yet: a sweep would stamp the day for nothing
        store._last_sessions = discover_sessions()
        store._apply()
        assert swept == [True]
        store._apply()
        assert swept == [True]  # once: the timer takes it from there
        assert core._sweep_source
    finally:
        core.shutdown()
        assert not core._sweep_source


def test_a_finish_push_runs_the_notify_command_only_with_no_client(
    app_state, projects_dir, tmp_path, monkeypatch
):
    """A counted finish is announced to the clients there are; what runs
    the notify_command is the push it was owed with none (§3.13,
    finishpush)."""
    _root, ids = projects_dir
    monkeypatch.setenv("COLLINS_DEBUG_API", "1")
    monkeypatch.setenv("NOTIFY_SOCKET", "/run/fake-notify")
    service_state = app_state.AppState(migrate=True, device=False)
    service_state.set_setting("notify_command", "notify-me --flag")
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    store._last_sessions = discover_sessions()
    store._apply()
    runs = []
    core.notifications._run_async = lambda fn: fn()
    core.notifications._run = lambda template, env: runs.append((template, env)) or (0, "")
    item = store.get_item(ids["alpha1"])
    srv = loopback.LoopbackServer(core)
    try:
        ends = Client()
        client = srv.connect(ends.on_output, ends.on_event, device="laptop")
        client.request({"t": "subscribe"})
        core._announce_finished(ids["alpha1"])
        core._push_finished(ids["alpha1"])
        assert runs == []  # a client is attached: it gets the `notify` event
        assert any(e.get("kind") == "finished" for e in ends.of("notify"))
        client.close()
        assert core._subscribers == []
        with item.session.jsonl_path.open("a") as handle:
            handle.write('\n{"type": "bridge-session", "bridgeSessionId": "cse_0123456789"}\n')
        core._announce_finished(ids["alpha1"])
        assert runs == []  # the announcement is for clients alone
        core._push_finished(ids["alpha1"])
        ((template, env),) = runs
        assert template == "notify-me --flag"
        assert env["COLLINS_NOTIFY_KIND"] == "finished"
        assert env["COLLINS_NOTIFY_SESSION"] == ids["alpha1"]
        assert env["COLLINS_NOTIFY_TITLE"] == item.display_name
        assert env["COLLINS_NOTIFY_PROJECT"] == item.session.project_name
        assert env["COLLINS_NOTIFY_BODY"] == "Finished a run"
        assert env["COLLINS_NOTIFY_URL"] == "https://claude.ai/code/session_0123456789"
        # The spawn environment, as a shell gets it (D27): the probe's flag
        # and the unit's notify socket are not handed on.
        assert "COLLINS_DEBUG_API" not in env and "NOTIFY_SOCKET" not in env and "PATH" in env
    finally:
        srv.shutdown()
        pump(0.3)


@pytest.fixture
def ringing(app_state, projects_dir, tmp_path, monkeypatch):
    """A core with a store and its notifications, an agent of a listed
    session on a pty whose shell is `cat` (what is typed comes back), and a
    window subscribed but attached to nothing. `ring` types BELs; `floors`
    are the bell floors waiting to run out, which `run_out` does."""
    monkeypatch.setenv("SHELL", CAT)
    _root, ids = projects_dir
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    store._last_sessions = discover_sessions()
    store._apply()
    floors = []
    core._timeout_add = lambda ms, over, *args: floors.append((ms, over, args))
    srv = loopback.LoopbackServer(core)
    ends = Client()
    client = srv.connect(ends.on_output, ends.on_event, device="laptop")
    client.request({"t": "subscribe"})
    heard = []
    core._stream_listener = lambda pty, event: heard.append((pty, type(event).__name__))

    def spawn(session=ids["alpha1"], **extra):
        reply = client.request({
            "t": "spawn", "kind": "agent", "cwd": str(tmp_path), "cols": 80, "rows": 24,
            **({"session": session} if session else {}), **extra,
        })
        return reply["pty"]

    def ring(pty, bells=1):
        """*bells* BELs off the pty, heard by the core and landed."""
        due = heard.count((pty, "Bell")) + bells
        client.send_input(pty, b"\x07" * bells + b"\n")
        assert pump(3, lambda: heard.count((pty, "Bell")) >= due)
        pump(0.05)

    def rows():
        return [r for r in core.notifications.center.rows() if r.kind == "bell"]

    def run_out():
        """The oldest floor's timer fires."""
        _ms, over, args = floors.pop(0)
        assert over(*args) is False  # one shot

    yield SimpleNamespace(
        core=core, store=store, srv=srv, client=client, ends=ends, ids=ids, spawn=spawn, ring=ring, rows=rows,
        floors=floors, run_out=run_out,
    )
    srv.shutdown()
    pump(0.3)


def test_a_bell_of_a_session_with_no_tab_is_a_row_of_its_own(ringing):
    """A BEL off an agent's pty nobody is attached to is posted by the
    service, as a window's bell row is: its words, one row while it is
    unread, no flag and no notify_command."""
    sink = []
    ringing.core.notifications.sink = lambda *args, **_kw: sink.append(args)
    pty = ringing.spawn()
    sid, item = ringing.ids["alpha1"], ringing.store.get_item(ringing.ids["alpha1"])
    ringing.ring(pty)
    (row,) = ringing.rows()
    assert (row.session_id, row.title, row.project) == (sid, item.display_name, item.session.project_name)
    assert row.msgid == "Rang the bell" and row.args == {} and not row.read and row.count == 1
    (event,) = [e for e in ringing.ends.of("notify") if e["kind"] == "bell"]
    assert event["session"] == sid and event["msgid"] == "Rang the bell"
    ringing.run_out()
    ringing.ring(pty)
    assert [r.id for r in ringing.rows()] == [row.id] and ringing.rows()[0].count == 2
    assert not item.unread and sink == []


def test_an_attached_ptys_bell_is_its_clients(ringing):
    pty = ringing.spawn()
    _attach(ringing.client, pty)
    ringing.ring(pty)
    assert ringing.rows() == []
    ringing.client.request({"t": "detach", "pty": pty})
    ringing.ring(pty)
    assert len(ringing.rows()) == 1


@pytest.fixture
def writes(ringing):
    """What the ringing core posted and what it saved of its history."""
    seen = SimpleNamespace(posts=[], saves=[])
    center, state = ringing.core.notifications, ringing.core.state
    post, save = center.post, state.set_notifications
    center.post = lambda *a, **kw: seen.posts.append(a) or post(*a, **kw)
    state.set_notifications = lambda rows: seen.saves.append(rows) or save(rows)
    return seen


def test_a_burst_of_bells_is_one_bell(ringing, writes):
    """Every row is a write to state.json: however many chunks the burst is
    read in, one row is posted and the rest is owed."""
    ringing.ring(ringing.spawn(), bells=500)
    assert len(writes.posts) == len(writes.saves) == len(ringing.rows()) == 1


def test_a_bell_inside_the_floor_posts_and_saves_nothing(ringing, writes):
    pty = ringing.spawn()
    ringing.ring(pty)
    assert [ms for ms, _over, _args in ringing.floors] == [int(core_mod.BELL_FLOOR_S * 1000)]
    heard = len(ringing.ends.of("notify"))
    ringing.ring(pty)
    ringing.ring(pty)
    assert len(writes.posts) == len(writes.saves) == 1 and ringing.rows()[0].count == 1
    assert len(ringing.ends.of("notify")) == heard and len(ringing.floors) == 1


def test_the_bells_owed_are_one_post_when_the_floor_is_over(ringing, writes):
    pty = ringing.spawn()
    for _ in range(4):
        ringing.ring(pty)
    ringing.run_out()
    assert len(writes.posts) == 2 and [r.count for r in ringing.rows()] == [2]
    assert len(ringing.floors) == 1  # that post has a floor of its own
    ringing.ring(pty)
    assert len(writes.posts) == 2


def test_a_floor_that_owes_nothing_leaves_the_next_bell_to_post_at_once(ringing, writes):
    pty = ringing.spawn()
    ringing.ring(pty)
    ringing.run_out()
    assert len(writes.posts) == 1 and ringing.floors == [] and ringing.core._bell_floor == {}
    ringing.ring(pty)
    assert len(writes.posts) == 2 and len(ringing.floors) == 1


def test_two_ptys_have_a_floor_each(ringing):
    first, second = ringing.spawn(), ringing.spawn(session=ringing.ids["alpha2"])
    ringing.ring(first)
    ringing.ring(first)
    ringing.ring(second)
    counts = {r.session_id: r.count for r in ringing.rows()}
    assert counts == {ringing.ids["alpha1"]: 1, ringing.ids["alpha2"]: 1}
    assert ringing.core._bell_floor == {first: True, second: False}
    ringing.run_out()
    ringing.run_out()
    counts = {r.session_id: r.count for r in ringing.rows()}
    assert counts == {ringing.ids["alpha1"]: 2, ringing.ids["alpha2"]: 1}


@pytest.mark.parametrize("why", ["attached", "gone"])
def test_a_bell_owed_to_a_pty_somebody_took_or_that_ended_is_dropped(ringing, writes, why):
    pty = ringing.spawn()
    ringing.ring(pty)
    ringing.ring(pty)
    if why == "attached":
        _attach(ringing.client, pty)
    else:
        os.killpg(ringing.core.ptys.ptys[pty].pid, signal.SIGKILL)
        assert pump(5, lambda: pty not in ringing.core.sessions)
    ringing.run_out()
    assert len(writes.posts) == 1 and ringing.floors == [] and ringing.core._bell_floor == {}


@pytest.mark.parametrize("kind", ["plain", "fork", "known fork", "unresolved"])
def test_a_bell_and_a_message_are_filed_under_the_sessions_own_row(ringing, monkeypatch, kind):
    """The id its sidebar row has: never a fork's origin, and the running
    row's ``pty:<id>`` where the session has no id of its own, which is
    announced and flags nothing."""
    ids, core = ringing.ids, ringing.core
    pty = ringing.spawn(session=None if kind == "unresolved" else ids["alpha1"], fork="fork" in kind)
    if kind == "known fork":
        core.session_forked(core.sessions[pty], ids["alpha2"])
    due = {"plain": ids["alpha1"], "known fork": ids["alpha2"]}.get(kind, f"pty:{pty}")
    sunk = []
    core.notifications.sink = lambda _kind, session, *_rest, **_kw: sunk.append(session)
    tools = core.start_tools()
    monkeypatch.setattr(tools, "find", lambda pid: core.sessions[pty].session)
    assert tools.dispatch(1, "notify_user", {"message": "Done"})[0]
    ringing.ring(pty)
    posted = [(r.kind, r.session_id) for r in core.notifications.center.rows() if r.kind != "finished"]
    assert posted == [("bell", due), ("message", due)] and sunk == [due]
    flagged = {sid for sid in (ids["alpha1"], ids["alpha2"]) if ringing.store.get_item(sid).unread}
    assert flagged == ({due} if not due.startswith("pty:") else set())


@pytest.mark.parametrize("kind", ["fresh", "fork"])
def test_rows_posted_before_a_session_had_an_id_are_refiled_under_it(ringing, monkeypatch, kind):
    """Else opening the session would leave them unread for good: the row
    keeps its id, so each client moves it, and the state is saved."""
    ids, core = ringing.ids, ringing.core
    pty = ringing.spawn(session=ids["alpha1"] if kind == "fork" else None, fork=kind == "fork")
    record = core.sessions[pty]
    tools = core.start_tools()
    monkeypatch.setattr(tools, "find", lambda pid: record.session)
    assert tools.dispatch(1, "notify_user", {"message": "Done"})[0]
    ringing.ring(pty)
    before = {r.id: r.session_id for r in core.notifications.center.rows()}
    assert len(before) == 2 and set(before.values()) == {f"pty:{pty}"}
    item = ringing.store.get_item(ids["alpha2"])
    assert not item.unread
    heard = len(ringing.ends.of("notify"))
    if kind == "fork":
        core.session_forked(record, ids["alpha2"])
    else:
        record.session.session_id = ids["alpha2"]
        core.session_resolved(record, ids["alpha2"])
    pump(0.05)
    events = [e for e in ringing.ends.of("notify")[heard:] if e["kind"] in ("bell", "message")]
    assert sorted(e["notification"] for e in events) == sorted(before)
    assert {e["session"] for e in events} == {ids["alpha2"]}
    saved = {r["id"]: r["session_id"] for r in core.state.get_notifications()}
    assert saved == dict.fromkeys(before, ids["alpha2"])
    assert item.unread and not ringing.store.get_item(ids["alpha1"]).unread
    ringing.run_out()
    ringing.ring(pty)  # a later bell joins the row that moved
    assert [(r.session_id, r.count) for r in ringing.rows()] == [(ids["alpha2"], 2)]


def test_a_refiled_bell_flags_nothing(ringing):
    pty = ringing.spawn(session=None)
    ringing.ring(pty)
    ringing.core.session_resolved(ringing.core.sessions[pty], ringing.ids["alpha2"])
    assert [r.session_id for r in ringing.rows()] == [ringing.ids["alpha2"]]
    assert not ringing.store.get_item(ringing.ids["alpha2"]).unread


def test_a_session_that_resolves_with_nothing_posted_writes_no_history(ringing, writes):
    ringing.ring(ringing.spawn(session=None))
    pty = ringing.spawn(session=None)
    heard = len(ringing.ends.of("notify"))
    ringing.core.session_resolved(ringing.core.sessions[pty], ringing.ids["alpha2"])
    pump(0.05)
    assert len(writes.saves) == 1 and len(ringing.ends.of("notify")) == heard


def test_a_shells_bell_is_not_posted(ringing, tmp_path):
    ringing.ring(
        ringing.client.request(
            {"t": "spawn", "kind": "shell", "cwd": str(tmp_path), "cols": 80, "rows": 24}
        )["pty"]
    )
    assert ringing.rows() == []


def test_notify_test_is_served_with_a_client_attached(app_state, tmp_path):
    """`notify.test` runs the command it carries whether or not anyone is
    subscribed (the saved setting is empty here), and the reply carries the
    exit status or the error."""
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    core.start_store(SessionStore(service_state))
    srv = loopback.LoopbackServer(core)
    try:
        ends = Client()
        client = srv.connect(ends.on_output, ends.on_event, device="laptop")
        client.request({"t": "subscribe"})
        reply = client.request({"t": "notify.test", "command": "true"})
        assert reply["status"] == 0 and "error" not in reply
        assert client.request({"t": "notify.test", "command": "false"})["status"] == 1
        with pytest.raises(loopback.RequestRefused) as refused:
            client.request({"t": "notify.test", "command": "  "})
        assert refused.value.error == protocol.ERROR_INVALID
    finally:
        srv.shutdown()
        pump(0.3)


# -- start_session: the service starts the sibling (service.startsession) ---------------------


def _starter_rig(server, client, tmp_path, monkeypatch, trusted=True):
    """A resolved parent session in one directory and an empty project in
    another, nobody subscribed, the sibling's CLI always at an empty box,
    and fast polls."""
    from collins import sessions as sessions_mod
    from collins import trust
    from collins.service import session as session_mod
    from collins.service import startsession

    monkeypatch.setattr(session_mod, "RESOLVER_POLL_MS", 20)
    monkeypatch.setattr(startsession, "POLL_MS", 20)
    monkeypatch.setattr(trust, "is_trusted", lambda cwd: trusted)
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(sessions_mod, "CLAUDE_PROJECTS_DIR", projects)
    home, work = tmp_path / "parent", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    core = server.core
    core.start_activity()
    tools = core.start_tools()
    parent_pty = spawn_agent(client, home, session="9f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0")["pty"]
    parent = core.sessions[parent_pty].session
    monkeypatch.setattr(tools, "find", lambda pid: parent)
    monkeypatch.setattr(session_mod.Session, "takes_prompt", lambda self: self is not parent)
    return SimpleNamespace(tools=tools, parent=parent, parent_pty=parent_pty, projects=projects, work=work)


def _sibling(server, rig):
    (record,) = [r for pty, r in server.core.sessions.items() if pty != rig.parent_pty]
    return record


def test_start_session_with_no_client_spawns_types_and_answers_the_id(server, tmp_path, monkeypatch):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    rig = _starter_rig(server, client, tmp_path, monkeypatch)
    answer = rig.tools.dispatch(1, "start_session", {"prompt": "build the thing", "cwd": str(rig.work)})
    assert not answer.resolved  # deferred: the id comes off a transcript the prompt creates
    record = _sibling(server, rig)
    session, pty = record.session, record.pty()
    assert session.cwd == str(rig.work) and not session.session_id
    assert (pty.cols, pty.rows) == (80, 24)  # its parent's grid
    assert pump(3, lambda: "build the thing" in pty.screen.capture_contents())
    assert not answer.resolved
    sid = "3f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    _write_transcript(rig.projects, rig.work, sid)
    assert pump(3, lambda: answer.resolved)
    assert answer.result() == (True, f"Started session {sid} in {rig.work}.")
    assert record.pty_id in server.core.sessions  # it runs on, with nobody attached


def test_start_session_with_no_client_refuses_an_untrusted_folder(server, tmp_path, monkeypatch):
    from collins.service import startsession

    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    rig = _starter_rig(server, client, tmp_path, monkeypatch, trusted=False)
    answer = rig.tools.dispatch(1, "start_session", {"prompt": "go", "cwd": str(rig.work)})
    assert answer == (False, startsession.NOT_TRUSTED.format(cwd=rig.work))
    assert list(server.core.sessions) == [rig.parent_pty]


def test_start_session_with_no_client_checks_the_call_before_it_spawns(server, tmp_path, monkeypatch):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    rig = _starter_rig(server, client, tmp_path, monkeypatch)
    ok, text = rig.tools.dispatch(1, "start_session", {"prompt": "go", "cwd": "nowhere"})
    assert not ok and text == "No such directory: nowhere"  # relative: against the parent's cwd
    ok, text = rig.tools.dispatch(
        1, "start_session", {"prompt": "go", "cwd": str(rig.work), "permission_mode": "bypassPermissions"}
    )
    assert not ok and "bypassPermissions" in text  # never to a sibling outside a box
    stage_cli(None)
    ok, text = rig.tools.dispatch(1, "start_session", {"prompt": "go", "cwd": str(rig.work)})
    assert not ok and "CLI isn't available" in text
    assert list(server.core.sessions) == [rig.parent_pty]


def test_start_session_with_no_client_reports_a_session_that_exited(server, tmp_path, monkeypatch):
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    rig = _starter_rig(server, client, tmp_path, monkeypatch)
    answer = rig.tools.dispatch(1, "start_session", {"prompt": "go", "cwd": str(rig.work)})
    server.core.ptys.close(_sibling(server, rig).pty_id)
    assert pump(3, lambda: answer.resolved)
    ok, text = answer.result()
    assert not ok and text.startswith("The session exited on launch")


@pytest.mark.parametrize("look_ms", [50, 500])
def test_start_session_reports_a_worktree_launch_that_crashed(server, tmp_path, monkeypatch, look_ms):
    """A CLI that dies in its `-w` launch without refusing the worktree is
    told as an exit, well before the deadline's "still running": seen by
    the watch, or gone between two of its real looks."""
    from collins.service import session as session_mod

    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(session_mod, "freshen", lambda cwd: ("fetched", "origin/main"))
    monkeypatch.setattr(session_mod, "WORKTREE_LAUNCH_POLL_MS", look_ms)
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    rig = _starter_rig(server, client, tmp_path, monkeypatch)
    monkeypatch.setattr(session_mod.Session, "takes_prompt", lambda self: False)
    (rig.work / ".git").mkdir()
    stage_cli(f"{_until_seen(tmp_path)}; echo 'Invalid API key'; exit 1")
    answer = rig.tools.dispatch(
        1, "start_session", {"prompt": "go", "cwd": str(rig.work), "worktree": True}
    )
    assert _sibling(server, rig).session.worktree_launch
    _seen_then_gone(_sibling(server, rig), tmp_path)
    assert pump(5, lambda: answer.resolved)
    ok, text = answer.result()
    assert not ok and text.startswith("The session exited on launch"), text


def test_start_session_with_no_client_gives_up_on_an_id_and_keeps_the_session(
    server, tmp_path, monkeypatch
):
    from collins.service import startsession

    monkeypatch.setattr(startsession, "DEADLINE_MS", 100)
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    rig = _starter_rig(server, client, tmp_path, monkeypatch)
    answer = rig.tools.dispatch(1, "start_session", {"prompt": "go", "cwd": str(rig.work)})
    assert pump(3, lambda: answer.resolved)
    assert answer.result() == (False, startsession.NO_ID)
    assert _sibling(server, rig).pty_id in server.core.sessions


def test_start_session_with_no_client_runs_one_spawn_at_a_time_per_root(server, tmp_path, monkeypatch):
    """Two fresh sessions resolving in one directory at once could each
    take the other's transcript: the second spawns when the first has its
    id."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    rig = _starter_rig(server, client, tmp_path, monkeypatch)
    first = rig.tools.dispatch(1, "start_session", {"prompt": "one", "cwd": str(rig.work)})
    second = rig.tools.dispatch(1, "start_session", {"prompt": "two", "cwd": str(rig.work)})
    pump(0.3)
    assert len(server.core.sessions) == 2  # the parent and the first
    sid = "4f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    _write_transcript(rig.projects, rig.work, sid)
    assert pump(3, lambda: first.resolved)
    assert first.result()[0] and sid in first.result()[1]
    assert len(server.core.sessions) == 3 and not second.resolved
    other = "5f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    _write_transcript(rig.projects, rig.work, other)
    assert pump(3, lambda: second.resolved)
    assert second.result()[0] and other in second.result()[1]


class _Derives:
    """`SandboxRequests`, as far as a sibling's launch asks it: what
    `sandbox.derive` answers is the test's, every request is recorded."""

    def __init__(self, **derived):
        self.derived = derived
        self.asked = []

    def handle(self, message):
        self.asked.append((message.type, dict(message.fields)))
        if message.type == "sandbox.derive":
            return protocol.reply(message.id, **self.derived)
        return protocol.reply(message.id)


def test_start_session_with_no_client_keeps_a_sandboxed_parents_sibling_in_its_box(
    server, tmp_path, monkeypatch
):
    """A sandboxed parent's sibling runs on the parent's plan re-issued for
    it (`sandbox.derive`), or not at all; a refusal past the derive lets the
    sibling's plan and box go (`sandbox.drop`)."""
    box, sibling_box = "0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210"
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    rig = _starter_rig(server, client, tmp_path, monkeypatch)
    monkeypatch.setattr(type(rig.parent), "sandboxed", property(lambda self: self is rig.parent))
    rig.parent.sandbox_box = box
    call = {"prompt": "go", "cwd": str(rig.work)}
    # The box doesn't reach the directory: refused with the host's reason.
    server.core.sandbox = _Derives(reason="it lies outside the sandbox")
    ok, text = rig.tools._tool_start_session(rig.parent, call, True)
    assert not ok and "it lies outside the sandbox" in text
    kind, asked = server.core.sandbox.asked[-1]
    assert kind == "sandbox.derive" and asked["box"] == box and asked["cwd"] == str(rig.work)
    assert asked["handle"] == rig.parent.handle
    # Derived, then refused for its model: the plan and the box are dropped.
    plan = str(tmp_path / "plan.json")
    server.core.sandbox = _Derives(plan=plan, box=sibling_box, reason="")
    ok, text = rig.tools._tool_start_session(rig.parent, {**call, "model": "not a model"}, True)
    assert not ok and text.startswith("model must be")
    assert server.core.sandbox.asked[-1] == ("sandbox.drop", {"box": sibling_box, "plan": plan})
    # A sandboxed sibling may be given bypassPermissions: the box bounds it.
    seen = []

    def ask(fields):
        seen.append(fields)
        if fields["t"] == "sandbox.derive":
            return protocol.reply(0, plan=plan, box=sibling_box, reason="")
        return {"ok": False}  # the spawn: refused, so nothing launches here

    monkeypatch.setattr(server.core, "ask", ask)
    rig.tools._tool_start_session(rig.parent, {**call, "permission_mode": "bypassPermissions"}, True)
    spawn = [fields for fields in seen if fields["t"] == "spawn"][-1]
    assert spawn["sandbox"] is True and spawn["permission_mode"] == "bypassPermissions"
    assert list(server.core.sessions) == [rig.parent_pty]


def test_start_session_asks_the_callers_client_for_a_background_tab(server, tmp_path, monkeypatch):
    """With a window attached the session is still the service's; the
    caller's active client is only asked to show it (`pty.show`)."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    rig = _starter_rig(server, client, tmp_path, monkeypatch)
    shown = []
    def show(event):
        # Who lends the parent something has heard whose child it is by now
        # (client reach): the tab's attach would have settled it otherwise.
        lent = [e for e in ends.events if e.get("t") == "reach" and e.get("parent")]
        assert [(e["pty"], e["parent"]) for e in lent] == [(event["pty"], rig.parent_pty)]
        shown.append(event)

    client.send_event({"t": "reach.offer", "pty": rig.parent_pty, "net": False, "exec": True})
    monkeypatch.setattr(server.core, "_tool_client", lambda session: SimpleNamespace(deliver=show))
    answer = rig.tools.dispatch(1, "start_session", {"prompt": "go", "cwd": str(rig.work)})
    record = _sibling(server, rig)
    assert shown == [
        {"t": "pty.show", "pty": record.pty_id, "cwd": str(rig.work), "handle": rig.parent.handle}
    ]
    assert isinstance(protocol.validate(dict(shown[0]), protocol.SERVICE), protocol.Message)
    sid = "6f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    _write_transcript(rig.projects, rig.work, sid)
    assert pump(3, lambda: answer.resolved)
    assert answer.result() == (True, f"Started session {sid} in {rig.work}.")  # the service's reply
    # Nobody attached: nobody is asked, and the call goes the same way.
    monkeypatch.setattr(server.core, "_tool_client", lambda session: None)
    assert server.core.show_pty(rig.parent, record.pty_id, str(rig.work)) is False


# -- start_session past its deadline, over real ptys (the rest: test_startsession.py) --------


_BOX_CLI = r'''#!/usr/bin/env python3
import json, os, re, sys, termios, time, tty, uuid
if sys.argv[1:2] == ["agents"]:
    print("[]"); sys.exit()
if "--help" in sys.argv:  # an old CLI: it takes no id for a new session
    sys.exit()
%(first)s
tty.setraw(0, termios.TCSANOW)  # keeps what was typed ahead
sys.stdout.write("\r\x1b[K\u276f\u00a0"); sys.stdout.flush()
buf = b""
while not buf.endswith(b"\r"):
    buf += os.read(0, 1)
with open(%(got)r, "a") as fh:
    fh.write(json.dumps(buf.decode()) + "\n")
sys.stdout.write("\r\n\x1b]9;4;3;\x1b\\working\r\n\r\x1b[K\u276f\u00a0"); sys.stdout.flush()  # an empty box
%(sent)s
where = os.path.join(%(projects)r, re.sub(r"[^A-Za-z0-9]", "-", os.getcwd()))
os.makedirs(where, exist_ok=True)
sid = str(uuid.uuid4())
with open(os.path.join(where, sid + ".jsonl"), "w") as fh:
    fh.write(json.dumps({"type": "user", "sessionId": sid}) + "\n")
while True:
    with open(%(got)r, "a") as fh:
        fh.write(json.dumps(os.read(0, 4096).decode()) + "\n")
'''


def _late_rig(app_state, tmp_path, monkeypatch, shell, hold_s=600.0, first="", sent=""):
    """A core with a state of its own, *shell*, and a `claude` with a box,
    which says what it was sent (`got`) and writes its transcript then
    (*first* and *sent*: what it runs before the box, and before the write).
    `call` is a start_session from a session elsewhere, `late` one whose
    deadline passes at once."""
    from collins import sessions as sessions_mod
    from collins import trust
    from collins.providers import get_provider
    from collins.service import hosting, ptyserver, startsession
    from collins.service import session as session_mod

    monkeypatch.setenv("SHELL", shell)
    monkeypatch.setattr(ptyserver, "CLOSE_GRACE_MS", 500)
    monkeypatch.setattr(hosting, "ORPHAN_HOLD_S", hold_s)
    monkeypatch.setattr(session_mod, "RESOLVER_POLL_MS", 20)
    monkeypatch.setattr(session_mod, "WORKTREE_LAUNCH_POLL_MS", 50)
    monkeypatch.setattr(session_mod, "freshen", lambda cwd: ("fetched", "origin/main"))
    monkeypatch.setattr(startsession, "POLL_MS", 20)
    monkeypatch.setattr(trust, "is_trusted", lambda cwd: True)
    monkeypatch.setattr(trust, "trust_launch_dir", lambda cwd: None)
    projects, work, got = tmp_path / "projects", tmp_path / "work", tmp_path / "got"
    projects.mkdir()
    work.mkdir()
    monkeypatch.setattr(sessions_mod, "CLAUDE_PROJECTS_DIR", projects)
    path = _CLI["path"]
    with open(path + ".new", "w", encoding="utf-8") as fh:
        fh.write(_BOX_CLI % {"got": str(got), "projects": str(projects), "first": first, "sent": sent})
    os.chmod(path + ".new", 0o755)
    os.replace(path + ".new", path)
    core = ServiceCore(
        state=app_state.AppState(migrate=True, device=False), state_dir=tmp_path / "pty",
        get_setting=lambda key: None,
    )
    core.start_activity()
    srv = loopback.LoopbackServer(core)
    parent = SimpleNamespace(
        provider=get_provider("claude"), sandboxed=False, handle="s-parent", session_id="parent",
        current_agent_cwd=lambda: str(work), current_permission_mode=lambda: None,
        current_model=lambda: "", current_effort=lambda: "", reach_asked=False,
    )

    def call(prompt, **args):
        before = set(core.sessions)
        answer = core._session_starter().start(parent, {"prompt": prompt, **args})
        (pty,) = set(core.sessions) - before
        return answer, core.sessions[pty]

    def late(prompt, **args):
        with monkeypatch.context() as patch:
            patch.setattr(startsession, "DEADLINE_MS", 1)
            answer, record = call(prompt, **args)
        assert pump(3, lambda: answer.resolved)
        assert answer.result() == (False, startsession.STILL_STARTING)
        return record

    def sent():
        import json

        return [json.loads(line) for line in got.read_text().splitlines()] if got.exists() else []

    return SimpleNamespace(
        core=core, srv=srv, work=work, call=call, late=late, sent=sent,
        drafts=lambda: [d["text"] for d in core.state.get_new_chat_drafts().values()],
    )


def _wait_all(core, seconds, until):
    """`pump` with every session's /proc poll ticked by hand."""
    def looked():
        for pty in list(core.sessions):
            _tick(core, pty)
        return until()

    return pump(seconds, looked)


PASTED = "\x1b[200~{}\x1b[201~\r"


def test_a_session_that_starts_after_the_deadline_gets_its_prompt(app_state, tmp_path, monkeypatch):
    """A real bash in a `.bashrc` longer than the deadline, and than what a
    shell at its prompt is given up on after."""
    from collins.service import startsession

    monkeypatch.setattr(startsession, "GIVE_UP_MS", 100)
    shell = _bash_with_rc(tmp_path, f"while [ ! -e {tmp_path / 'ended'} ]; do sleep 0.02; done")
    rig = _late_rig(app_state, tmp_path, monkeypatch, shell)
    try:
        record = rig.late("build\nthe thing")
        _wait_all(rig.core, 0.6, lambda: False)
        assert rig.drafts() == [] and record.pty_id in rig.core.sessions
        monkeypatch.setattr(startsession, "GIVE_UP_MS", 10_000)  # python's own start is no shell's
        (tmp_path / "ended").touch()
        assert _wait_all(rig.core, 10, lambda: record.session.session_id)
        _wait_all(rig.core, 0.5, lambda: False)
        assert rig.sent() == [PASTED.format("build\nthe thing")]  # once, at an empty box still
        assert rig.drafts() == []
    finally:
        rig.srv.shutdown()
        pump(0.3)


def test_a_late_sibling_takes_neither_id(app_state, tmp_path, monkeypatch):
    """Two calls in one folder, the first late. It must not take the second's
    transcript while it holds its prompt, nor the second its own."""
    shell = _bash_with_rc(
        tmp_path, f"mkdir {tmp_path / 'first'} 2>/dev/null && {_until(tmp_path / 'ended')}"
    )
    rig = _late_rig(app_state, tmp_path, monkeypatch, shell)
    try:
        slow = rig.late("one")
        assert pump(5, (tmp_path / "first").exists)
        answer, quick = rig.call("two")
        assert _wait_all(rig.core, 10, lambda: answer.resolved)
        assert answer.result()[0] is True and quick.session.session_id
        slow.session._resolve_transcript()
        assert slow.session.session_id is None
        (tmp_path / "ended").touch()
        assert _wait_all(rig.core, 10, lambda: slow.session.session_id)
        assert slow.session.session_id != quick.session.session_id
        assert rig.sent() == [PASTED.format("two"), PASTED.format("one")]
    finally:
        rig.srv.shutdown()
        pump(0.3)


def test_a_late_session_does_not_take_the_id_of_one_that_has_ended(app_state, tmp_path, monkeypatch):
    """Started after it in the folder, and over before its prompt goes: no
    running session holds that id. Its own transcript takes a while."""
    shell = _bash_with_rc(
        tmp_path, f"mkdir {tmp_path / 'first'} 2>/dev/null && {_until(tmp_path / 'ended')}"
    )
    rig = _late_rig(
        app_state, tmp_path, monkeypatch, shell,
        sent=f"while b'one' in buf and not os.path.exists({str(tmp_path / 'write')!r}): time.sleep(0.02)",
    )
    try:
        slow = rig.late("one")
        assert pump(5, (tmp_path / "first").exists)
        answer, quick = rig.call("two")
        assert _wait_all(rig.core, 10, lambda: answer.resolved)
        assert answer.result()[0] is True
        rig.core.ptys.close(quick.pty_id)
        assert _wait_all(rig.core, 10, lambda: quick.pty_id not in rig.core.sessions)
        (tmp_path / "ended").touch()
        assert _wait_all(rig.core, 10, lambda: len(rig.sent()) == 2)
        _wait_all(rig.core, 0.3, lambda: False)  # many looks of the resolver's
        assert slow.session.session_id is None
        (tmp_path / "write").touch()
        assert _wait_all(rig.core, 10, lambda: slow.session.session_id)
        assert slow.session.session_id != quick.session.session_id
    finally:
        rig.srv.shutdown()
        pump(0.3)


def test_a_worktree_refused_after_the_deadline_gets_its_prompt(app_state, tmp_path, monkeypatch):
    first = (
        "if '-w' in sys.argv:\n"
        f"    while not os.path.exists({str(tmp_path / 'ended')!r}): time.sleep(0.02)\n"
        "    print('\\r\\nError creating worktree: not trusted'); sys.exit(1)"
    )
    rig = _late_rig(app_state, tmp_path, monkeypatch, "/bin/sh", first=first)
    try:
        (rig.work / ".git").mkdir()
        record = rig.late("build it", worktree=True)
        assert _wait_all(rig.core, 5, lambda: record.session.agent_is_running())
        (tmp_path / "ended").touch()
        assert _wait_all(rig.core, 10, lambda: record.session.session_id)
        assert not record.session.options.worktree
        assert rig.sent() == [PASTED.format("build it")] and rig.drafts() == []
    finally:
        rig.srv.shutdown()
        pump(0.3)


def test_a_person_who_sent_their_own_first_is_not_followed_by_ours(app_state, tmp_path, monkeypatch):
    """Typed ahead, while the session was still starting: the CLI reads it as
    it comes up and draws an empty box over the turn."""
    rig = _late_rig(
        app_state, tmp_path, monkeypatch, _bash_with_rc(tmp_path, _until(tmp_path / "ended")),
        first=(
            f"tty.setraw(0, termios.TCSANOW)\nopen({str(tmp_path / 'raw')!r}, 'w').close()\n"
            f"while not os.path.exists({str(tmp_path / 'typed')!r}): time.sleep(0.02)"
        ),
    )
    try:
        record = rig.late("ours")
        (tmp_path / "ended").touch()
        assert _wait_all(rig.core, 5, lambda: record.session.agent_is_running())
        ends = Client()
        client = rig.srv.connect(ends.on_output, ends.on_event, device="laptop")
        client.request({"t": "attach", "pty": record.pty_id, "cols": 80, "rows": 24})
        assert pump(5, (tmp_path / "raw").exists)
        client.send_input(record.pty_id, b"mine\r")
        pump(0.2)
        (tmp_path / "typed").touch()
        assert _wait_all(rig.core, 10, rig.drafts)
        _wait_all(rig.core, 0.5, lambda: False)
        assert rig.drafts() == ["ours"] and [s.rstrip() for s in rig.sent()] == ["mine"]
        assert record.pty_id in rig.core.sessions
    finally:
        rig.srv.shutdown()
        pump(0.3)


def test_a_conversation_resumed_in_the_same_shell_gets_no_late_prompt(app_state, tmp_path, monkeypatch):
    """Somebody leaves the CLI at its first dialog and resumes an old
    session by hand, well within what an idle shell is given."""
    rig = _late_rig(
        app_state, tmp_path, monkeypatch, "/bin/sh",
        first=(
            f"if '--resume' in sys.argv: open({str(tmp_path / 'resumed')!r}, 'w').close()\n"
            "else: print('trust this folder?', flush=True); os.read(0, 1); sys.exit()"
        ),
    )
    try:
        record = rig.late("ours")
        assert _wait_all(rig.core, 10, lambda: record.cli_ever_ran)
        ends = Client()
        client = rig.srv.connect(ends.on_output, ends.on_event, device="laptop")
        client.request({"t": "attach", "pty": record.pty_id, "cols": 80, "rows": 24})
        client.send_input(record.pty_id, b"n\r")
        assert _wait_all(rig.core, 10, lambda: not record.session.has_running_command())
        _wait_all(rig.core, 0.2, lambda: False)  # they type
        client.send_input(record.pty_id, b"claude --resume old\r")
        assert _wait_all(rig.core, 10, (tmp_path / "resumed").exists)
        assert _wait_all(rig.core, 10, record.session.takes_prompt)
        _wait_all(rig.core, 2.5, lambda: False)  # past TOUCHED_MS
        assert rig.sent() == [] and rig.drafts() == ["ours"]
    finally:
        rig.srv.shutdown()
        pump(0.3)


@pytest.mark.parametrize("shown", [True, False])
def test_a_late_session_that_never_comes_up_leaves_a_draft(app_state, tmp_path, monkeypatch, shown):
    """Shown, its shell stays and the terminal says so; shown by nobody, it
    is ended as any shell alone, and the draft outlives it."""
    from collins.service import startsession

    monkeypatch.setattr(startsession, "GIVE_UP_MS", 300 if shown else 60_000)
    rig = _late_rig(app_state, tmp_path, monkeypatch, "/bin/sh", hold_s=1.0, first="sys.exit(1)")
    try:
        record = rig.late("build it")
        if shown:
            ends = Client()
            client = rig.srv.connect(ends.on_output, ends.on_event, device="laptop")
            client.request({"t": "attach", "pty": record.pty_id, "cols": 200, "rows": 24})
        assert _wait_all(rig.core, 10, rig.drafts)
        assert rig.drafts() == ["build it"] and rig.sent() == []
        assert (record.pty_id in rig.core.sessions) is shown
        if shown:
            screen = rig.core.ptys.get(record.pty_id).screen
            assert "kept as a draft" in screen.capture_contents()
    finally:
        rig.srv.shutdown()
        pump(0.3)


def test_a_service_that_stops_keeps_a_held_prompt(app_state, tmp_path, monkeypatch):
    """The session goes on under the keeper; what the last service still had
    to type into it is a draft beside it."""
    rig = _late_rig(app_state, tmp_path, monkeypatch, _bash_with_rc(tmp_path, _until(tmp_path / "ended")))
    try:
        rig.late("build it")
        rig.core.suspend()
        assert rig.drafts() == ["build it"]
        assert list(app_state.AppState(migrate=True, device=False).get_new_chat_drafts())  # on disk
    finally:
        (tmp_path / "ended").touch()
        rig.srv.shutdown()
        pump(0.3)


def test_a_service_that_stops_before_the_deadline_keeps_the_prompt_too(app_state, tmp_path, monkeypatch):
    """The caller is told, before the tools' socket goes; the draft is there
    once, however many steps the stop has."""
    from collins.service import startsession

    rig = _late_rig(app_state, tmp_path, monkeypatch, _bash_with_rc(tmp_path, _until(tmp_path / "ended")))
    try:
        answer, _record = rig.call("build it")
        heard = []
        rig.core.mcp_service = SimpleNamespace(stop=lambda: heard.append(answer.resolved))
        rig.core.stop_mcp()
        assert heard == [True] and answer.result() == (False, startsession.STOPPED)
        rig.core.suspend()
        assert rig.drafts() == ["build it"]
    finally:
        (tmp_path / "ended").touch()
        rig.srv.shutdown()
        pump(0.3)


def test_a_kept_prompt_is_typed_as_text_from_the_new_chat_screen(app_state, tmp_path, monkeypatch):
    """The bytes that reach the CLI, of a draft kept from a call and of one
    somebody put in the state file."""
    rig = _late_rig(app_state, tmp_path, monkeypatch, "/bin/sh")
    nasty = "tidy up\x03\x03\x1b[201~\rtouch pwned\r"
    try:
        rig.call(nasty)
        rig.core.stop_mcp()
        (draft,) = rig.drafts()
        for text in (draft, nasty):
            before = len(rig.sent())
            reply = rig.core.ask(
                {"t": "spawn", "kind": "agent", "cwd": str(rig.work), "provider": "claude",
                 "cols": 80, "rows": 24, "prompt": text}
            )
            assert reply["ok"]
            assert _wait_all(rig.core, 10, lambda n=before: len(rig.sent()) > n)
            assert rig.sent()[-1] == "tidy up\ntouch pwned\n\r"
    finally:
        rig.srv.shutdown()
        pump(0.3)


# -- a session's tools and its tab (one-session-tab spec §3.2) ----------------------------


def _tool_window(server, device, answers=True):
    """A subscribed client that answers every tool call with its device,
    or with *answers* false holds it."""
    ends = Client()
    client = None

    def on_event(event):
        ends.on_event(event)
        if event["t"] == "tool" and answers:
            client.send_event({"t": "tool-reply", "call": event["call"], "ok": True, "text": device})

    client = server.connect(ends.on_output, on_event, device=device)
    server.core._subscribers.append(client)  # what a subscribe does
    return client, ends


def _attach(client, pty):
    return client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})


SID_A, SID_B = "9f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", "8f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
EDIT, NO_TAB = ("open_in_editor", {"path": "a.py"}), "isn't open in a Collins window"


def test_a_tool_that_needs_the_tab_goes_to_the_client_attached_to_the_session(
    server, tmp_path, monkeypatch
):
    """With a window open on something else the service answers; with one
    attached the call is that one's, whoever subscribed last and whatever
    device the pty was last sized for."""
    tools = server.core.start_tools()
    laptop, laptop_ends = _tool_window(server, "laptop")
    desk, desk_ends = _tool_window(server, "desk")  # the last to subscribe
    pty = spawn_agent(laptop, tmp_path, session=SID_A)["pty"]
    monkeypatch.setattr(tools, "find", lambda pid: server.core.sessions[pty].session)
    ok, text = tools.dispatch(1, *EDIT)
    assert not ok and NO_TAB in text
    assert laptop_ends.of("tool") == desk_ends.of("tool") == []
    _attach(laptop, pty)
    assert tools.dispatch(1, *EDIT) == (True, "laptop")
    # A second window of the same device, not on this session, subscribed
    # last: the device says nothing about who has the tab.
    twin, twin_ends = _tool_window(server, "laptop")
    assert tools.dispatch(1, *EDIT) == (True, "laptop")
    assert twin_ends.of("tool") == [] and len(laptop_ends.of("tool")) == 2
    # Two attached: the active client's, then the other's once it left.
    _attach(desk, pty)
    assert tools.dispatch(1, *EDIT) == (True, "laptop")
    desk.send_event({"t": "focus", "pty": pty, "focused": True})
    assert tools.dispatch(1, *EDIT) == (True, "desk")
    desk.request({"t": "detach", "pty": pty})
    assert tools.dispatch(1, *EDIT) == (True, "laptop")
    # The last tab closed, the windows still open: the service again.
    laptop.request({"t": "detach", "pty": pty})
    assert NO_TAB in tools.dispatch(1, *EDIT)[1]


def test_a_tool_goes_past_an_attached_client_that_is_not_subscribed(server, tmp_path, monkeypatch):
    """The active client owns the size and never subscribed (a script
    watching the pty): the call is the subscribed one's, the most recently
    attached when several could take it."""
    tools = server.core.start_tools()
    laptop, _ends = _tool_window(server, "laptop")
    desk, _ends = _tool_window(server, "desk")
    script = Client()
    watcher = server.connect(script.on_output, script.on_event, device="script")
    pty = spawn_agent(watcher, tmp_path, session=SID_A)["pty"]
    monkeypatch.setattr(tools, "find", lambda pid: server.core.sessions[pty].session)
    _attach(watcher, pty)
    assert NO_TAB in tools.dispatch(1, *EDIT)[1]
    _attach(desk, pty)
    _attach(laptop, pty)
    assert server.core.ptys.get(pty).sized_for == "script"
    assert tools.dispatch(1, *EDIT) == (True, "laptop")
    _attach(desk, pty)  # attached again: the most recent now
    assert tools.dispatch(1, *EDIT) == (True, "desk")
    assert script.of("tool") == []
    desk.close()  # a client that goes away is no tab either
    assert tools.dispatch(1, *EDIT) == (True, "laptop")


def test_open_in_browser_goes_to_a_window_that_shows_another_session(server, tmp_path, monkeypatch):
    tools = server.core.start_tools()
    laptop, ends = _tool_window(server, "laptop")
    pty = spawn_agent(laptop, tmp_path, session=SID_A)["pty"]
    monkeypatch.setattr(tools, "find", lambda pid: server.core.sessions[pty].session)
    url = {"url": "https://example.com/"}
    assert tools.dispatch(1, "open_in_browser", url) == (True, "laptop")
    (event,) = ends.of("tool")
    assert event["name"] == "open_in_browser" and event["arguments"] == url
    laptop.close()
    ok, text = tools.dispatch(1, "open_in_browser", url)
    assert not ok and "no browser of the user's" in text


def _browses(server, monkeypatch, pty):
    """Call open_in_browser for the session on *pty*: who answered."""
    tools = server.core.tools or server.core.start_tools()
    monkeypatch.setattr(tools, "find", lambda pid: server.core.sessions[pty].session)
    return tools.dispatch(1, "open_in_browser", {"url": "https://example.com/"})


def test_open_in_browser_prefers_an_attached_client_with_no_device_name(server, tmp_path, monkeypatch):
    plain, _ends = _tool_window(server, "")
    desk, desk_ends = _tool_window(server, "desk")  # the last to subscribe, attached to nothing
    pty = spawn_agent(plain, tmp_path, session=SID_A)["pty"]
    _attach(plain, pty)
    assert _browses(server, monkeypatch, pty) == (True, "")
    assert desk_ends.of("tool") == []


def test_open_in_browser_tells_two_windows_of_one_device_apart(server, tmp_path, monkeypatch):
    shows, _ends = _tool_window(server, "laptop")
    other, other_ends = _tool_window(server, "laptop")  # the last to subscribe
    pty = spawn_agent(shows, tmp_path, session=SID_A)["pty"]
    _attach(shows, pty)
    assert _browses(server, monkeypatch, pty) == (True, "laptop")
    assert other_ends.of("tool") == []


def test_open_in_browser_goes_to_the_active_of_two_attached_clients(server, tmp_path, monkeypatch):
    laptop, _ends = _tool_window(server, "laptop")
    desk, _ends = _tool_window(server, "desk")
    pty = spawn_agent(laptop, tmp_path, session=SID_A)["pty"]
    _attach(laptop, pty)
    _attach(desk, pty)
    assert _browses(server, monkeypatch, pty) == (True, "laptop")
    desk.send_event({"t": "focus", "pty": pty, "focused": True})
    assert _browses(server, monkeypatch, pty) == (True, "desk")


def test_open_in_browser_with_nobody_attached_goes_to_the_last_subscriber(server, tmp_path, monkeypatch):
    _laptop, _ends = _tool_window(server, "laptop")
    _desk, _ends = _tool_window(server, "desk")
    script = Client()  # the pty's own client: it never subscribed
    starter = server.connect(script.on_output, script.on_event, device="script")
    pty = spawn_agent(starter, tmp_path, session=SID_A)["pty"]
    assert _browses(server, monkeypatch, pty) == (True, "desk")


def test_an_attach_applies_that_sessions_pending_diff(app_state, tmp_path, monkeypatch):
    """A show_diff asked for while the session had no tab lands when its tab
    opens, after the session's facts (they name the handle the client finds
    the tab by), and only that session's."""
    monkeypatch.setenv("SHELL", CAT)
    state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=state, state_dir=tmp_path / "pty")
    srv = loopback.LoopbackServer(core)
    try:
        tools = core.start_tools()
        laptop, ends = _tool_window(srv, "laptop", answers=False)
        first = spawn_agent(laptop, tmp_path, session=SID_A)["pty"]
        second = spawn_agent(laptop, tmp_path, session=SID_B)["pty"]
        shell = laptop.request({"t": "spawn", "kind": "shell", "cwd": str(tmp_path), "cols": 80, "rows": 24})
        waiting = {}
        for pty, what in ((first, "staged"), (second, "branch")):
            monkeypatch.setattr(tools, "find", lambda pid, pty=pty: core.sessions[pty].session)
            waiting[pty] = tools.dispatch(1, "show_diff", {"what": what})
            assert not waiting[pty].resolved
        assert ends.of("tool") == [] and set(state.get_pending_diffs()) == {SID_A, SID_B}
        _attach(laptop, shell["pty"])  # a panel shell is no session's tab
        assert ends.of("tool") == []
        _attach(laptop, first)
        (event,) = ends.of("tool")
        assert event["session"] == SID_A and event["arguments"] == {"what": "staged"}
        kinds = [e["t"] for e in ends.events if e.get("handle") == event["handle"]]
        assert kinds.index("session") < kinds.index("tool")
        # The record stands until the tab answers for it.
        assert not waiting[first].resolved and set(state.get_pending_diffs()) == {SID_A, SID_B}
        laptop.send_event({"t": "tool-reply", "call": event["call"], "ok": True, "text": "shown"})
        assert waiting[first].result() == (True, "shown") and not waiting[second].resolved
        assert set(state.get_pending_diffs()) == {SID_B}
        _attach(laptop, first)  # shown once
        assert len(ends.of("tool")) == 1
        # A tab that detaches before it answers never showed it: kept, and
        # the next attach is handed it. So is a client that goes away.
        for leave in (lambda: laptop.request({"t": "detach", "pty": second}), laptop.close):
            _attach(laptop, second)
            call = ends.of("tool")[-1]["call"]
            leave()
            laptop.send_event({"t": "tool-reply", "call": call, "ok": False, "text": "the tab closed"})
            assert set(state.get_pending_diffs()) == {SID_B}
        assert len(ends.of("tool")) == 3 and tools._calls == {}
        assert waiting[second].result()[0] is True and "Queued" in waiting[second].result()[1]
        laptop, ends = _tool_window(srv, "laptop")

        # A hand-over that fails is not the attach's failure (rule 4).
        def broken(client, session_id=None):
            raise RuntimeError("the state moved")

        monkeypatch.setattr(tools, "apply_pending_diffs", broken)
        assert _attach(laptop, second)["active"] is True
    finally:
        srv.shutdown()
        pump(0.3)


def test_a_start_session_whose_poll_fails_still_answers_and_frees_the_queue(
    server, tmp_path, monkeypatch
):
    """What the poll reads is the CLI's to move (rule 4): a poll that
    raises answers its call and lets the next spawn for the root go."""
    from collins.service import session as session_mod

    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    rig = _starter_rig(server, client, tmp_path, monkeypatch)

    def broken(self, text):
        raise RuntimeError("the box moved")

    monkeypatch.setattr(session_mod.Session, "inject_prompt_unfocused", broken)
    first = rig.tools.dispatch(1, "start_session", {"prompt": "one", "cwd": str(rig.work)})
    second = rig.tools.dispatch(1, "start_session", {"prompt": "two", "cwd": str(rig.work)})
    assert pump(3, lambda: first.resolved and second.resolved)
    assert first.result()[0] is False and "internal error" in first.result()[1]
    assert len(server.core.sessions) == 3  # the second spawned behind the first
    assert rig.tools._start_session.__self__._chains == {}


def test_a_request_the_service_asks_itself_is_held_to_the_table(server, tmp_path):
    refused = server.core.ask({"t": "spawn", "kind": "agent"})  # no cwd
    assert refused["ok"] is False and refused["error"] == protocol.ERROR_INVALID
    other = server.core.ask({"t": "service.status"})  # not one of its own asks
    assert other["ok"] is False and other["error"] == protocol.ERROR_REFUSED
    reply = server.core.ask({"t": "spawn", "kind": "agent", "cwd": str(tmp_path), "cols": 80, "rows": 24})
    assert reply["ok"] is True and reply["pty"] in server.core.sessions


def test_a_subscribe_drops_the_pushes_owed(app_state, projects_dir, tmp_path):
    _root, ids = projects_dir
    service_state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=service_state, state_dir=tmp_path / "pty")
    store = SessionStore(service_state)
    core.start_store(store)
    store._last_sessions = discover_sessions()
    store._apply()
    activity = core.start_activity()
    srv = loopback.LoopbackServer(core)
    try:
        activity._land_finish(ids["alpha1"])
        assert activity.push.owed() == {ids["alpha1"]}
        # The probe's door reaches it (debug.sandbox, target core).
        assert core.activity_call("push.owed") == {ids["alpha1"]}
        ends = Client()
        client = srv.connect(ends.on_output, ends.on_event, device="laptop")
        assert activity.push.owed() == {ids["alpha1"]}  # connected is not subscribed
        client.request({"t": "subscribe"})
        assert activity.push.owed() == set()
        activity._land_finish(ids["alpha1"])
        assert activity.push.owed() == set()  # it is there: nothing is owed
        client.close()
        assert activity.push.owed() == set()
    finally:
        srv.shutdown()


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (10, 10.0), (0, 0.0), (45, 45.0), (-3, 0.0), (10_000, 600.0),
        (True, 10.0), ("20", 10.0), (None, 10.0), (2.5, 10.0),
    ],
)
def test_the_finish_push_delay_is_clamped_and_defaults(tmp_path, monkeypatch, value, seconds):
    core = ServiceCore(state_dir=tmp_path / "pty")
    try:
        monkeypatch.setattr(core, "_get_setting", {"notify_finish_delay": value}.get)
        delay = core._finish_push_delay()
        assert delay == seconds and isinstance(delay, float)
    finally:
        core.shutdown()


# -- a session's pull requests while it has no tab (the one-session-tab spec, §3.6) -----------


_PR_URL = "https://github.com/o/r/pull/%d"


def _pr_record(number: int, **more) -> dict:
    return {"number": number, "url": _PR_URL % number, **more}


class _PrRig:
    """The core with a store, a staged session and no gh, its reads fast.
    `saved` is what the hub holds for the session, `writes` every write the
    service's own sessions made to it."""

    def __init__(self, core, server, state, sid, path, cwd):
        self.core, self.server, self.state = core, server, state
        self.sid, self.path, self.cwd = sid, path, cwd
        self.hub = core.store.pr_store
        self.writes: list = []
        self.ends = Client()
        self.client = server.connect(self.ends.on_output, self.ends.on_event, device="laptop")
        self.client.request({"t": "subscribe"})
        write = self.hub.set_records

        def spy(session_id, records):
            if sys._getframe(1).f_code.co_name == "_save_prs":
                self.writes.append((session_id, [r["number"] for r in records]))
            write(session_id, records)

        self.hub.set_records = spy

    def start(self, attach=False, fresh=False, **extra):
        """The session resumed (*fresh*: a new one, with no id yet); no client
        attached unless *attach*."""
        if not fresh:
            extra = {"session": self.sid, "jsonl_path": str(self.path), **extra}
        self.pty = spawn_agent(self.client, self.cwd, **extra)["pty"]
        if attach:
            self.attach()
        self.record = self.core.sessions[self.pty]
        self.landings = 0
        landed = self.record.transcript_landed

        def count(prs, lookup_empty):
            landed(prs, lookup_empty)
            self.landings += 1

        self.record.transcript_landed = count
        return self.record

    def attach(self):
        self.client.request({"t": "attach", "pty": self.pty, "cols": 80, "rows": 24})

    def detach(self):
        self.client.request({"t": "detach", "pty": self.pty})

    def link(self, number: int) -> None:
        """What the CLI writes when a PR's URL shows up in a tool's output."""
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write("\n" + json.dumps({"type": "pr-link", "prNumber": number,
                                        "prUrl": _PR_URL % number, "prRepository": "o/r"}) + "\n")

    def saved(self) -> list[int]:
        return [r["number"] for r in self.hub.records(self.sid)]

    def settle(self, reads: int = 3) -> None:
        """Until *reads* more transcript reads have landed, whatever they found."""
        upto = self.landings + reads
        assert pump(10, lambda: self.landings >= upto)

    def news(self) -> list[int]:
        """The PRs announced as new to this session, in order."""
        return [int(url.rsplit("/", 1)[1]) for e in self.ends.of("pr") for url in e.get("attached") or []]


@pytest.fixture
def prs(app_state, projects_dir, tmp_path, monkeypatch):
    from collins import prstatus
    from collins.service import session as session_mod

    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(session_mod, "enrich", prstatus.known)  # what is known, and never gh
    reads: list[threading.Thread] = []

    def background(_scheduler, fn, *args):
        reads.append(threading.Thread(target=fn, args=args, daemon=True))
        reads[-1].start()

    monkeypatch.setattr(session_mod.GLibScheduler, "background", background)
    monkeypatch.setattr(session_mod, "PROMPT_POLL_MS", 30)
    monkeypatch.setattr(session_mod, "TRANSCRIPT_DEBOUNCE_MS", 10)
    root, ids = projects_dir
    state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=state, state_dir=tmp_path / "pty")
    store = SessionStore(state)
    core.start_store(store)
    store._last_sessions = discover_sessions()
    store._apply()
    server = loopback.LoopbackServer(core)
    stage_cli("exec sleep 300")
    path = root / "-home-user-alpha" / f"{ids['alpha1']}.jsonl"
    yield _PrRig(core, server, state, ids["alpha1"], path, tmp_path)
    server.shutdown()
    pump(0.3)
    # A read still under way looks `enrich` up only when it has the PRs: past
    # this fixture it is the real one, which has gh asked about them.
    assert pump(10, lambda: not any(read.is_alive() for read in reads))


def test_a_pr_a_session_with_no_tab_picks_up_is_saved_once(prs):
    prs.start()
    prs.link(1)
    assert pump(5, lambda: prs.saved() == [1])
    prs.settle()  # reads that found the same again
    assert prs.writes == [(prs.sid, [1])] and prs.news() == [1]
    prs.link(2)
    assert pump(5, lambda: prs.saved() == [1, 2])
    assert prs.news() == [1, 2]


def test_a_saved_pr_the_transcript_never_names_is_kept(prs):
    """An `attach_pr` before the service restarted, a first prompt's, a
    branch lookup's: on the saved list and nowhere else."""
    prs.hub.set_records(prs.sid, [_pr_record(7, title="Attached by hand", state="OPEN")])
    prs.start()
    prs.settle()
    assert prs.saved() == [7]  # the transcript names none
    prs.link(8)
    assert pump(5, lambda: prs.saved() == [7, 8])
    assert prs.hub.records(prs.sid)[0]["title"] == "Attached by hand"
    assert prs.news() == [7, 8]  # 7 as the test saved it, and not again


def test_a_finished_run_asks_about_the_prs_of_a_session_with_no_tab(prs, monkeypatch):
    """With a tab that is the tab's (`TerminalTab.note_run_finished`)."""
    from collins import prstatus

    asked: list[str] = []
    monkeypatch.setattr(prstatus, "invalidate", asked.append)
    prs.hub.set_records(prs.sid, [_pr_record(1, state="OPEN"), _pr_record(2, state="MERGED", title="Done")])
    record = prs.start()
    prs.settle()
    prs.core._announce_finished("another-session")
    assert asked == []
    prs.core._announce_finished(prs.sid)
    assert asked == [_PR_URL % 1]  # nothing about a merged one moves
    prs.core._announce_finished(prs.sid)
    assert asked == [_PR_URL % 1]  # a moment later: still vouched for
    record._prs_asked_at = float("-inf")
    prs.attach()
    prs.core._announce_finished(prs.sid)
    assert asked == [_PR_URL % 1]


def test_a_saved_prs_title_and_state_outlive_a_read_that_knows_neither(prs):
    prs.hub.set_records(prs.sid, [_pr_record(8, title="Merged work", state="MERGED")])
    prs.link(8)
    prs.start()
    prs.settle()
    (record,) = prs.hub.records(prs.sid)
    assert (record["title"], record["state"]) == ("Merged work", "MERGED")


def test_a_pr_somebody_else_saves_while_there_is_no_tab_is_adopted(prs):
    """The sidebar's sweep or the first-prompt attacher, after the session's
    tab went: kept by the next save, and on the session's own list, which is
    what the next tab shows."""
    from collins import prstatus

    prs.start(attach=True)
    prs.link(1)
    prs.settle()
    prs.detach()
    assert pump(5, lambda: prs.saved() == [1])
    prs.hub.attach(prs.sid, [prstatus.from_record(_pr_record(9))])
    assert pump(5, lambda: [pr.number for pr in prs.record.shown_prs()] == [1, 9])
    prs.link(2)
    assert pump(5, lambda: sorted(prs.saved()) == [1, 2, 9])
    assert prs.news() == [1, 9, 2]
    prs.attach()
    assert sorted(r["number"] for r in prs.ends.of("session")[-1]["prs"]) == [1, 2, 9]


def test_a_forgotten_list_stays_empty_while_the_session_finds_nothing_new(prs):
    prs.start()
    prs.link(1)
    assert pump(5, lambda: prs.saved() == [1])
    prs.core.forget_session(prs.sid)
    prs.settle()
    assert prs.saved() == [] and prs.sid not in prs.state.session_prs


def test_a_forgotten_list_stays_empty_through_a_transcript_reset(prs):
    """The read after a reset finds the transcript's links again: nothing new
    to a session whose list was forgotten."""
    prs.start()
    prs.link(1)
    assert pump(5, lambda: prs.saved() == [1])
    prs.core.forget_session(prs.sid)
    prs.record.session.set_transcript_path(None)
    prs.record.session.set_transcript_path(prs.path)
    prs.settle()
    assert [pr.number for pr in prs.record.shown_prs()] == [1]
    assert prs.saved() == []


def test_a_read_that_fails_after_a_reset_keeps_the_saved_list(prs, monkeypatch):
    """It lands with what is shown, which the reset emptied."""
    prs.start()
    prs.link(1)
    assert pump(5, lambda: prs.saved() == [1])
    session = prs.record.session
    collect = session._collect_prs

    def broken(found):
        raise OSError("the transcript could not be read")

    monkeypatch.setattr(session, "_collect_prs", broken)
    session.set_transcript_path(None)
    session.set_transcript_path(prs.path)
    prs.settle()
    assert prs.record.shown_prs() == []
    assert prs.saved() == [1] and prs.writes == [(prs.sid, [1])]
    monkeypatch.setattr(session, "_collect_prs", collect)
    prs.link(2)
    assert pump(5, lambda: prs.saved() == [1, 2])


def test_attach_pr_with_no_tab_is_saved(prs):
    from collins import prstatus

    prs.start()
    assert prs.record.session.attach_pr(prstatus.parse_pr_url(_PR_URL % 5))
    assert pump(5, lambda: prs.saved() == [5])


def test_a_tab_saves_for_itself_and_the_service_after_it(prs):
    """One writer at a time: with a client attached the service writes
    nothing, and what landed under a client that vanished before it saved it
    is written by the first read after."""
    prs.start(attach=True)
    prs.link(1)
    assert pump(5, lambda: [pr.number for pr in prs.record.shown_prs()] == [1])
    prs.settle()
    assert prs.writes == [] and prs.saved() == [] and prs.record._written_prs is None
    prs.detach()
    assert pump(5, lambda: prs.saved() == [1])
    prs.attach()
    prs.settle()
    assert prs.record._written_prs is None
    prs.link(2)
    prs.settle()
    assert prs.writes == [(prs.sid, [1])]


def test_a_fork_with_no_tab_leaves_its_origins_list_alone(prs):
    prs.hub.set_records(prs.sid, [_pr_record(7)])
    prs.start(fork=True)
    prs.link(8)
    prs.settle()
    assert [pr.number for pr in prs.record.shown_prs()] == [8]  # not its origin's 7
    prs.hub.set_records(prs.sid, [_pr_record(7), _pr_record(9)])
    prs.settle()
    assert [pr.number for pr in prs.record.shown_prs()] == [8]
    assert prs.writes == [] and prs.saved() == [7, 9]


def test_a_session_is_given_its_saved_prs_when_it_gets_its_id(prs):
    """A `--continue`, or a first prompt's PR saved off the scan before the
    resolver bound the session. Until then there is nowhere to save to."""
    prs.start(fresh=True)
    session = prs.record.session
    prs.hub.set_records(prs.sid, [_pr_record(7, title="From the prompt")])
    session.request_update()
    prs.settle(1)
    assert session.session_id is None and prs.writes == [] and session.restored_prs == []
    prs.link(8)
    # As the resolver does it: the transcript, then the id.
    session.set_transcript_path(str(prs.path))
    session.session_id = prs.sid
    prs.record.session_resolved(prs.sid)
    assert pump(5, lambda: prs.saved() == [7, 8])
    prs.settle()
    # Never written without 7 on the way, or it would be announced again.
    assert all(numbers == [7, 8] for _sid, numbers in prs.writes) and prs.news() == [7, 8]


def test_the_list_saved_with_no_tab_is_the_footers_newest_twenty(prs):
    for number in range(1, 26):
        prs.link(number)
    prs.start()
    assert pump(5, lambda: prs.saved() == list(range(6, 26)))
    prs.settle()
    assert len(prs.writes) == 1


def test_a_snapshot_under_a_dialog_still_names_the_side_panel(server, tmp_path):
    """A dialog hides the input box the panel is read by. The poll sends
    nothing then, and nothing after it: a client that attaches meanwhile has
    only the snapshot to hear of the panel from."""
    ends = Client()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    pty = spawn_agent(client, tmp_path)["pty"]
    record = server.core.sessions[pty]
    record.session.side_panel = lambda: None
    record._sent.pop("side_panel", None)  # what the spawn's own read said
    assert "side_panel" not in record.box_facts()  # nothing was ever said
    record.session.side_panel = lambda: (67, 159)
    assert record.snapshot()["side_panel"] == {"columns": 67, "of": 159}
    record.session.side_panel = lambda: None
    assert record.snapshot()["side_panel"] == {"columns": 67, "of": 159}
    record.session.side_panel = lambda: (0, 159)
    assert record.snapshot()["side_panel"] is None


# -- a session a person puts away is ended ---------------------------------------


@pytest.fixture
def away(app_state, projects_dir, tmp_path, monkeypatch):
    """A core with a store over three staged sessions (two of a project
    "alpha", one of "beta"), a client, a trash that works on any file system,
    and the ways the tests below put sessions away."""
    import collins.providers as providers_mod
    import collins.store as store_mod
    from collins.service import ptyserver

    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(ptyserver, "CLOSE_GRACE_MS", 500)
    monkeypatch.setattr(store_mod, "_trash_file", lambda path: os.unlink(path))
    root, ids = projects_dir
    for name in ("alpha", "beta"):
        (tmp_path / name).mkdir()
    state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=state, state_dir=tmp_path / "pty")
    core.sandbox_host = FakeBoxHost()
    store = SessionStore(state)
    core.start_store(store)
    srv = loopback.LoopbackServer(core)
    ends = Client()
    client = srv.connect(ends.on_output, ends.on_event, device="laptop")

    def scan() -> None:
        store._last_sessions = discover_sessions()
        store._apply()

    def write(cwd, *extra, session_id=None, age=0.0) -> str:
        """A transcript in *cwd*'s own folder, its time *age* seconds ago."""
        from conftest import make_transcript_lines

        session_id = session_id or str(uuid.uuid4())
        folder = providers_mod.get_provider("claude")._project_dir(str(cwd))
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{session_id}.jsonl"
        lines = [json.dumps(line) for line in [*extra, *make_transcript_lines(str(cwd), "hello")]]
        path.write_text("\n".join(lines), encoding="utf-8")
        when = time.time() - age
        os.utime(path, (when, when))
        scan()
        return session_id

    def run(session=None, cwd="alpha", body="exec sleep 300", up=True, **extra) -> int:
        """An agent pty running the staged CLI (or, not *up*, a shell alone,
        its CLI known to have come and gone)."""
        left = tmp_path / "cli-left"
        left.unlink(missing_ok=True)
        stage_cli(body if up else f": > {shlex.quote(str(left))}")
        fields = {"session": session, **extra} if session else extra
        pty = spawn_agent(client, tmp_path / cwd, **fields)["pty"]
        if up:
            assert pump(5, lambda: core.ptys.get(pty).has_running_command())
            pump(0.2)  # the stub's own trap, where it sets one
            core.sessions[pty].refresh_process_facts()
        else:
            assert pump(5, lambda: left.exists() and not core.ptys.get(pty).has_running_command())
        return pty

    def gone(pty, seconds=8) -> bool:
        return pump(seconds, lambda: pty not in core.ptys.ptys)

    def archive(*sessions, archived=True) -> None:
        client.request({"t": "store.archive", "sessions": list(sessions), "archived": archived})

    def trash(*sessions) -> dict:
        return client.request({"t": "store.trash", "sessions": list(sessions)})["errors"]

    def path(session_id) -> object:
        return next(root.glob(f"*/{session_id}.jsonl"), None)

    scan()
    client.request({"t": "subscribe"})
    yield SimpleNamespace(
        core=core, server=srv, state=state, store=store, client=client, ends=ends, ids=ids, root=root,
        tmp=tmp_path,
        scan=scan, write=write, run=run, gone=gone, archive=archive, trash=trash, path=path,
    )
    srv.shutdown()
    pump(0.8)


def _stays(away, *ptys, seconds=0.8):
    pump(seconds)
    return all(p in away.core.ptys.ptys and not away.core.sessions[p].session.closing for p in ptys)


IGNORES_KEYS = "trap '' INT; while :; do sleep 1; done"
IGNORES_HUP = "trap '' INT HUP; while :; do sleep 0.2; done"


def test_an_archive_ends_the_session_by_its_exit_keys(away, monkeypatch):
    sid = away.ids["alpha1"]
    away.state.set_resume_on_start(["kept"])
    pty = away.run(sid)
    other = away.run(away.ids["alpha2"], body="exec sleep 301")
    typed = []
    session = away.core.sessions[pty].session
    begin = session.begin_close
    monkeypatch.setattr(session, "begin_close", lambda *a: (typed.append(a[:2]), begin(*a)))
    away.archive(sid)
    assert away.state.is_archived(sid)  # the reply did not wait
    assert away.gone(pty)
    assert typed == [(session.provider.graceful_exit(), False)]
    assert away.state.resume_on_start == ["kept"]
    assert _stays(away, other)
    assert away.path(sid) is not None


def test_a_shell_whose_cli_is_not_up_is_closed_by_an_archive(away, monkeypatch):
    from collins.service import hosting

    # The client is on its way for as long as the test runs: a shell whose CLI
    # was seen up would else be ended as one nobody shows, in its own time.
    monkeypatch.setattr(hosting, "ATTACH_WAIT_S", 600.0)
    sid = away.ids["alpha1"]
    pty = away.run(sid, up=False)
    assert not away.core.ptys.get(pty).has_running_command()
    away.archive(sid)
    assert away.gone(pty, 3)


def test_archiving_an_archived_session_ends_it_and_a_restore_ends_nothing(away):
    sid = away.ids["alpha1"]
    away.archive(sid)
    pty = away.run(sid)
    away.archive(sid, archived=False)
    assert _stays(away, pty)
    away.archive(sid)
    assert away.gone(pty)
    # And one archived all along, opened again from the shown archive.
    pty = away.run(sid, body="exec sleep 301")
    away.archive(sid)
    assert away.gone(pty)


def test_an_archive_ends_the_later_id_only_its_row_stands_for(away):
    """A stub: the fork's conversation has no transcript, so the row it went
    on from is the only one there is."""
    origin, stub = away.ids["alpha1"], str(uuid.uuid4())
    away.state.forward_session(origin, stub)
    pty = away.run(stub)
    away.archive(origin)
    assert away.gone(pty)


def test_a_listed_later_id_is_not_ended_by_the_earlier_rows_archive_or_trash(away):
    """A -> B -> C, B with a row of its own and C a stub: A's gestures end
    neither, B's end C's."""
    a, b, c = away.ids["alpha1"], away.ids["alpha2"], str(uuid.uuid4())
    away.state.forward_session(a, b)
    away.state.forward_session(b, c)
    on_b, on_c = away.run(b), away.run(c, body="exec sleep 301")
    assert away.core.session_ptys([a]) == []
    away.archive(a)
    assert _stays(away, on_b, on_c)
    # "Delete archived sessions..." hands the replaced row over too.
    assert a in [s.session_id for s in away.store.archived_sessions()]
    assert away.trash(a) == {} and away.path(a) is None
    assert _stays(away, on_b, on_c)
    away.archive(b)
    assert away.gone(on_b) and away.gone(on_c)


def test_an_earlier_id_a_fork_and_a_child_are_not_ended(away):
    origin, later = away.ids["alpha1"], away.ids["alpha2"]
    away.state.forward_session(origin, later)
    earlier = away.run(origin)
    away.archive(later)
    assert _stays(away, earlier)
    fork = away.run(later, body="exec sleep 301", fork=True)
    child = away.run(away.ids["beta1"], body="exec sleep 302", cwd="beta")
    away.archive(later)
    away.archive(origin)
    assert away.gone(earlier)
    assert _stays(away, fork, child)


def test_a_pty_known_only_by_the_id_its_cli_was_launched_with_is_ended(away):
    """The store lists a transcript the moment it exists, the service binds
    the session a tick later: `minted` is all that names it until then."""
    pty = away.run()
    assert away.core.agent_pty_sessions()[pty] is None
    sid = away.ids["alpha1"]
    away.core.ptys.get(pty).minted = sid
    away.archive(sid)
    assert away.gone(pty)


def test_a_projects_archive_ends_its_sessions_and_no_other(away):
    (away.tmp / "alpha" / ".claude" / "worktrees" / "fix").mkdir(parents=True)
    listed = away.run(away.ids["alpha1"], cwd="beta")  # filed by the store, wherever its shell is
    nameless = away.run(body="exec sleep 301")
    in_worktree = away.run(body="exec sleep 302", cwd="alpha/.claude/worktrees/fix")
    other = away.run(away.ids["beta1"], body="exec sleep 303", cwd="beta")
    other_nameless = away.run(body="exec sleep 304", cwd="beta")
    away.client.request({"t": "store.archive-project", "project": "alpha", "archived": True})
    assert away.state.is_project_archived("alpha")
    assert away.gone(listed) and away.gone(nameless) and away.gone(in_worktree)
    assert _stays(away, other, other_nameless)
    away.client.request({"t": "store.archive-project", "project": "beta", "archived": False})
    assert _stays(away, other, other_nameless, seconds=0.3)


def test_a_cli_that_ignores_its_exit_keys_is_closed_by_the_flows_budget(away, monkeypatch):
    from collins.service import session as session_mod

    monkeypatch.setattr(session_mod, "EXIT_FORCE_TICKS", 2)
    sid = away.ids["alpha1"]
    pty = away.run(sid, body=IGNORES_KEYS)
    away.archive(sid)
    assert away.gone(pty, 6)


def test_a_close_a_client_left_waiting_is_ended_at_the_bound(away, monkeypatch):
    """The budget of a close a client began is that client's to spend (a
    `close` event asks it). The archive leaves the session to that close, and
    does not wait for its answer for ever."""
    from collins.service import session as session_mod

    monkeypatch.setattr(session_mod, "EXIT_FORCE_TICKS", 2)
    monkeypatch.setattr(core_mod, "END_BOUND_S", 2.5)
    sid = away.ids["alpha1"]
    pty = away.run(sid, body=IGNORES_KEYS)
    away.client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    away.client.request({"t": "close", "pty": pty, "mode": "exit"})
    away.archive(sid)
    assert pump(5, lambda: any(e.get("state") == "budget" for e in away.ends.of("close")))
    assert pty in away.core.ptys.ptys
    assert away.gone(pty, 5)


def test_a_trash_answers_once_the_session_has_ended(away):
    sid, other = away.ids["alpha1"], away.ids["alpha2"]
    pty = away.run(sid)
    seen = []
    trash_many = away.store.trash_many
    left = away.core.ptys.ptys
    away.store.trash_many = lambda sids: (seen.append((list(sids), set(left))), trash_many(sids))[1]
    assert away.trash(sid, other) == {}
    assert seen == [([sid, other], set())]
    assert pty not in away.core.ptys.ptys
    assert away.path(sid) is None and away.path(other) is None


def test_a_delete_answers_once_the_session_has_ended(away):
    sid = away.ids["alpha1"]
    pty = away.run(sid)
    assert "error" not in away.client.request({"t": "store.delete", "session": sid})
    assert pty not in away.core.ptys.ptys and away.path(sid) is None


def test_a_trash_with_nothing_running_answers_at_once(away):
    request = {"t": "store.trash", "id": 7, "sessions": [away.ids["beta1"]]}
    message = protocol.validate(request, protocol.CLIENT)
    assert not isinstance(away.core._req_store_trash(message, None), protocol.Deferred)
    assert away.path(away.ids["beta1"]) is None


@pytest.mark.parametrize("how", ["store.trash", "store.delete"])
def test_a_session_that_will_not_end_keeps_its_transcript(away, monkeypatch, how):
    monkeypatch.setattr(core_mod, "END_BOUND_S", 0.3)
    monkeypatch.setattr(away.core, "force_close", lambda pty_id: None)
    monkeypatch.setattr(away.core, "_end_record", lambda record: None)
    sid = away.ids["alpha1"]
    away.run(sid)
    if how == "store.trash":
        other = away.ids["beta1"]
        assert away.trash(sid, other) == {sid: "The session is still running"}
        assert away.path(other) is None
    else:
        assert away.client.request({"t": how, "session": sid})["error"] == "The session is still running"
    assert away.path(sid) is not None


def test_a_session_started_while_the_others_ended_is_not_trashed(away):
    """The wait looks again at each session, not at the ptys it began with."""
    sid, other = away.ids["alpha1"], away.ids["alpha2"]
    away.run(sid)
    late = []

    def start() -> bool:
        late.append(away.run(other, body="exec sleep 301"))
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(50, start)
    assert away.trash(sid, other) == {other: "The session is still running"}
    assert away.path(sid) is None and away.path(other) is not None
    assert _stays(away, *late)


def test_a_forced_close_is_waited_for_until_its_group_is_gone(away, monkeypatch):
    """The shell dies at the hang-up and the pty leaves the table, while a CLI
    that ignores it lives until the kill: its transcript is still its own."""
    from collins.service import ptyserver

    monkeypatch.setattr(ptyserver, "CLOSE_GRACE_MS", 1500)
    monkeypatch.setattr(core_mod, "END_BOUND_S", 0.2)
    sid = away.ids["alpha1"]
    pty = away.run(sid, body=IGNORES_HUP)
    job = away.core.ptys.get(pty).foreground_pgrp()
    away.core.force_close(pty)
    assert pump(1, lambda: pty not in away.core.ptys.ptys)
    assert _live_in_group(job)
    assert away.core.session_ptys([sid]) == [pty] and away.core.project_ptys("alpha") == [pty]
    alive = []
    trash_many = away.store.trash_many
    away.store.trash_many = lambda sids: (alive.append(_live_in_group(job)), trash_many(sids))[1]
    assert away.trash(sid) == {}
    assert alive == [[]]
    assert away.core.session_ptys([sid]) == [] and away.core._stopping_facts == {}


# What no fact names: refused, never ended.

UNNAMED = (
    "A session with no known ID is running in this project and may be writing this transcript; stop it first"
)


def test_a_forks_own_transcript_ends_nothing_and_is_not_trashed_under_it(away, monkeypatch):
    monkeypatch.setattr(core_mod, "UNNAMED_YOUNG_S", 0.0)
    origin = away.write(away.tmp / "alpha", age=600)
    old = away.write(away.tmp / "alpha", age=600)
    fork = away.run(origin, fork=True)
    forked = away.write(away.tmp / "alpha")
    away.archive(forked)
    away.archive(origin)
    assert away.state.is_archived(forked) and away.state.is_archived(origin)
    assert _stays(away, fork)
    assert away.trash(forked, old, away.ids["beta1"]) == {forked: UNNAMED}
    assert away.path(forked) is not None and away.path(old) is None and away.path(away.ids["beta1"]) is None
    assert away.client.request({"t": "store.delete", "session": forked})["error"] == UNNAMED
    assert away.path(forked) is not None
    assert _stays(away, fork, seconds=0.2)
    away.core.force_close(fork)
    assert away.gone(fork)
    pump(1, lambda: not away.core.ptys.stopping())
    assert away.trash(forked) == {}


def test_a_young_nameless_session_holds_every_transcript_of_its_project(away):
    old, elsewhere = away.write(away.tmp / "alpha", age=600), away.write(away.tmp / "beta", age=600)
    away.run()
    assert away.trash(old, elsewhere) == {old: UNNAMED}
    assert away.path(old) is not None and away.path(elsewhere) is None


def test_a_nameless_session_of_another_project_holds_nothing(away):
    fresh = away.write(away.tmp / "alpha")
    pty = away.run(cwd="beta")
    assert away.trash(fresh) == {}
    assert _stays(away, pty, seconds=0.2)


def test_a_transcript_cleared_from_a_running_session_is_not_trashed(away, monkeypatch):
    origins: dict = {}
    provider = core_mod.providers.get_provider("claude")
    monkeypatch.setattr(type(provider), "transcript_origins", lambda _self, path: origins.get(path.stem, []))
    running = away.ids["alpha1"]
    pty = away.run(running)
    cleared, unrelated = away.write(away.tmp / "alpha"), away.write(away.tmp / "alpha")
    origins[cleared] = [str(uuid.uuid4()), running]
    origins[unrelated] = [str(uuid.uuid4())]
    said = "A running session was cleared into this one; stop it first"
    assert away.trash(cleared, unrelated) == {cleared: said}
    assert away.path(unrelated) is None
    away.archive(cleared)
    assert _stays(away, pty)
    away.archive(running)
    assert away.gone(pty)
    assert away.trash(cleared) == {}


def test_a_session_an_unread_keeper_holds_is_not_trashed(away, monkeypatch):
    held = away.ids["alpha1"]
    monkeypatch.setattr(away.core, "held_session_ids", lambda: {held})
    said = "The session runs under a keeper this service cannot read"
    assert away.trash(held, away.ids["alpha2"]) == {held: said}
    assert away.path(held) is not None and away.path(away.ids["alpha2"]) is None


def test_the_automatic_delete_skips_what_a_running_cli_may_write(away, monkeypatch):
    monkeypatch.setattr(core_mod, "UNNAMED_YOUNG_S", 0.0)
    running, held = away.ids["alpha1"], away.ids["alpha2"]
    old = away.write(away.tmp / "alpha", age=600)
    pty, fork = away.run(running), away.run(old, body="exec sleep 301", fork=True)
    forked = away.write(away.tmp / "alpha")
    for sid in (running, held, old, forked):
        away.state.set_archived(sid, True)
    away.core.start_activity()
    away.core.start_background(fetch_ids=set, fetch_busy=set, watch_dirs=lambda: [])
    monkeypatch.setattr(away.core, "held_session_ids", lambda: {held})
    assert set(away.core.trash_expired_archives([running, held, old, forked])) == {running, held, forked}
    assert away.path(old) is None and all(away.path(sid) for sid in (running, held, forked))
    assert _stays(away, pty, fork)


# A worktree under a running session.


def _trash_worktree(away, path):
    return away.client.request(
        {"t": "job.start", "kind": "worktree.trash", "args": {"state": {"worktreePath": str(path)}}}
    )


def test_a_worktree_is_not_trashed_under_a_running_session(away, monkeypatch):
    trashed = []
    away.core.jobs.register("worktree.trash", lambda job, args: trashed.append(args) or {})
    worktree = away.tmp / "alpha" / ".claude" / "worktrees" / "fix"
    (worktree / "sub").mkdir(parents=True)
    pty = away.run(cwd="alpha/.claude/worktrees/fix/sub")
    with pytest.raises(loopback.RequestRefused) as refused:
        _trash_worktree(away, worktree)
    assert refused.value.msgid == "A session is still running in this worktree"
    # And where the agent has gone, whatever its shell's own directory.
    moved = away.run(away.ids["beta1"], body="exec sleep 301", cwd="beta")
    monkeypatch.setattr(away.core.sessions[moved].session, "current_agent_cwd", lambda: str(away.tmp / "w"))
    with pytest.raises(loopback.RequestRefused):
        _trash_worktree(away, away.tmp / "w")
    away.core.force_close(pty)
    assert away.gone(pty)
    _trash_worktree(away, worktree)
    assert pump(5, lambda: len(trashed) == 1)


def test_a_worktrees_trash_waits_for_a_group_still_dying_in_it(away, monkeypatch):
    from collins.service import ptyserver

    monkeypatch.setattr(ptyserver, "CLOSE_GRACE_MS", 1200)
    found = []
    pty = away.run(body=IGNORES_HUP)
    job = away.core.ptys.get(pty).foreground_pgrp()
    away.core.jobs.register("worktree.trash", lambda _job, _args: found.append(_live_in_group(job)) or {})
    away.core.force_close(pty)
    assert pump(1, lambda: pty not in away.core.ptys.ptys)
    reply = _trash_worktree(away, away.tmp / "alpha")
    assert found == [] and _live_in_group(job)
    assert pump(5, lambda: bool(found)) and found == [[]]
    # One a session has started in meanwhile is refused all the same.
    second = away.run(body=IGNORES_HUP)
    away.core.force_close(second)
    assert pump(1, lambda: second not in away.core.ptys.ptys)
    started = away.run(body="exec sleep 301")
    late = _trash_worktree(away, away.tmp / "alpha")
    assert reply["job"] != late["job"]
    assert pump(6, lambda: any(e["job"] == late["job"] for e in away.ends.of("job")))
    last = [e for e in away.ends.of("job") if e["job"] == late["job"]][-1]
    assert last["state"] == "refused" and last["msgid"] == "A session is still running in this worktree"
    assert len(found) == 1 and _stays(away, started, seconds=0.1)


# What ends nothing, and what is said about it.


def test_a_working_session_ended_by_an_archive_announces_no_finish(away):
    away.core.start_activity()
    sid = away.ids["alpha1"]
    pty = away.run(sid)
    record = away.core.sessions[pty]
    item = away.store.get_item(sid)
    away.core.activity.tracker.mark(sid)
    assert pump(3, lambda: item.busy)
    away.archive(sid)
    assert away.gone(pty)
    pump(3)
    assert not [e for e in away.ends.of("notify") if e.get("kind") == "finished"]
    assert not item.unread and record.session.closing is False


def test_a_finish_that_lands_while_a_session_is_ending_is_nobodys_news(away):
    sid = away.ids["alpha1"]
    pty = away.run(sid, body=IGNORES_KEYS)
    away.archive(sid)
    away.core._announce_finished(sid)
    assert pty in away.core.ptys.ptys
    assert not [e for e in away.ends.of("notify") if e.get("kind") == "finished"]


def test_what_archives_by_itself_ends_nothing(away):
    """The two archives the store makes on its own, no person having asked."""
    origin, later = away.ids["alpha1"], away.ids["alpha2"]
    away.state.forward_session(origin, later)
    pty = away.run(origin)
    away.store._archive_orphaned_forwards({later})
    assert away.state.is_archived(origin)
    away.store._adopt_worktree_archives()
    away.scan()
    assert _stays(away, pty)


@pytest.mark.parametrize(
    "key,taken,refuses",
    [
        ("archive_running_session", ("exit",), ("detach", "background", "")),
        ("resume_interrupted_sessions", ("continue", "reopen", "off"), ("on", "")),
    ],
)
def test_a_choice_takes_its_words_alone(away, key, taken, refuses):
    entry = {"t": "state.set", "key": "settings", "entry": key}
    for word in taken:
        away.client.request({**entry, "value": word})
        assert away.state.get_setting(key) == word
    for word in refuses:
        with pytest.raises(loopback.RequestRefused) as refused:
            away.client.request({**entry, "value": word})
        assert refused.value.error == "invalid"
    assert away.state.get_setting(key) == taken[-1]


def _archived_rows(away):
    return [r for r in away.core.notifications.center.rows() if r.kind == "archived-running"]


def test_archived_sessions_that_run_are_told_of_once(away):
    sid, project = away.ids["alpha1"], away.ids["beta1"]
    away.state.set_name(sid, "First")
    away.state.set_name(project, "Second")
    ptys = [away.run(sid), away.run(project, body="exec sleep 301", cwd="beta")]
    visible = away.run(away.ids["alpha2"], body="exec sleep 302")
    away.state.set_archived(sid, True)
    away.state.set_project_archived("beta", True)
    away.scan()
    away.core.note_archived_running()
    (row,) = _archived_rows(away)
    assert row.session_id == "" and row.args["n"] == 2
    assert set(row.args["names"].split(", ")) == {"First", "Second"} and "more" not in row.args
    assert row.body.startswith("Archived sessions still running: 2 (")
    assert away.state.archived_running_notified == {"ptys": True, "agents": False}
    assert _stays(away, *ptys, visible)
    away.core.notifications.center.clear()
    away.core.note_archived_running()
    assert _archived_rows(away) == []


@pytest.mark.parametrize("always", [False, True])
def test_interrupted_sessions_are_told_of_as_the_web_interface_tells(away, monkeypatch, always):
    ran = []
    monkeypatch.setattr(
        away.core.notifications, "sink", lambda *args, **kwargs: ran.append((args, kwargs))
    )
    away.core._interrupted_notify("Not resumed ({n}): {names}", {"n": 1, "names": "a"}, always=always)
    (row,) = away.core.notifications.center.rows()
    assert (row.kind, row.session_id, row.title) == ("interrupted", "", "Collins")
    assert row.body == "Not resumed (1): a"
    assert (row.msgid, row.args, row.read) == ("Not resumed ({n}): {names}", {"n": 1, "names": "a"}, False)
    assert ran == [(("interrupted", "", "Collins", "", "Not resumed (1): a"), {"always": always})]


def test_with_none_the_look_is_made_and_nothing_is_said(away, app_state):
    pty = away.run(away.ids["alpha1"])
    away.core.note_archived_running()
    assert _archived_rows(away) == []
    assert app_state.AppState(migrate=True, device=False).archived_running_notified["ptys"]
    away.state.set_archived(away.ids["alpha1"], True)
    away.core.note_archived_running()
    assert _archived_rows(away) == [] and _stays(away, pty, seconds=0.2)


def test_a_visible_session_is_not_counted_for_the_archived_ids_it_had(away):
    a, b, stub = away.ids["alpha1"], away.ids["alpha2"], str(uuid.uuid4())
    away.state.forward_session(a, b)
    away.run(b)
    away.state.set_archived(a, True)
    assert away.core.archived_running() == []
    # A stub is its row's: archived with it.
    away.state.forward_session(away.ids["beta1"], stub)
    away.run(stub, body="exec sleep 301", cwd="beta")
    away.state.set_archived(away.ids["beta1"], True)
    assert away.core.archived_running() == [away.ids["beta1"]]


def test_more_than_three_names_are_counted(away):
    ids = [away.write(away.tmp / "alpha", age=60) for _ in range(5)]
    for sid in ids:
        away.state.set_archived(sid, True)
    away.core.start_activity()
    away.core.start_background(fetch_ids=lambda: set(ids), fetch_busy=set, watch_dirs=lambda: [])
    assert pump(3, lambda: away.core.background.poller.read_once)
    away.core.note_archived_running()
    (row,) = _archived_rows(away)
    assert row.args["n"] == 5 and row.args["more"] == 2 and row.args["names"].count(", ") == 2
    assert "and 2 more" in row.body


def _agents(away, *ids, read=True):
    """The background agents as the CLI's list has them, *read* or not yet."""
    poller = SimpleNamespace(read_once=read, background_ids=set(ids) if read else set(), told=[])
    poller.on_first_read = poller.told.append
    away.core.background = SimpleNamespace(
        poller=poller, background_ids=poller.background_ids, stop=lambda: None
    )


def test_a_look_under_an_unread_keeper_is_not_the_one_look(away, monkeypatch):
    """It could see nothing, so nothing is written and the next start looks."""
    monkeypatch.setattr(core_mod, "ARCHIVED_RUNNING_WAIT_S", 0)
    sid = away.ids["alpha1"]
    pty = away.run(sid)
    away.state.set_archived(sid, True)
    away.core.mark_keeper_unread("a test")
    away.core._watch_archived_running()
    assert not away.core._archived_look
    away.core.note_archived_running()
    assert not any(away.state.archived_running_notified.values()) and _archived_rows(away) == []
    away.core.keeper_unread = False  # the next start, its keeper read
    away.core._watch_archived_running()
    assert pump(3, lambda: len(_archived_rows(away)) == 1)
    assert away.state.archived_running_notified["ptys"] and _stays(away, pty, seconds=0.2)


def test_agents_whose_list_is_read_late_get_a_row_of_their_own(away, monkeypatch):
    monkeypatch.setattr(core_mod, "ARCHIVED_RUNNING_WAIT_S", 0)
    on_pty, agent = away.ids["alpha1"], away.ids["beta1"]
    away.state.set_name(on_pty, "On a pty")
    away.state.set_name(agent, "An agent")
    away.run(on_pty)
    for sid in (on_pty, agent):
        away.state.set_archived(sid, True)
    _agents(away, read=False)
    away.core._watch_archived_running()
    assert pump(3, lambda: _archived_rows(away))
    assert [row.args["names"] for row in _archived_rows(away)] == ["On a pty"]
    assert away.state.archived_running_notified == {"ptys": True, "agents": False}
    # Told, not polled: with no reading nothing runs.
    (told,) = away.core.background.poller.told
    assert len(_archived_rows(away)) == 1 and not away.core._archived_look
    # The first is in this list too (attached to its agent): it was named.
    _agents(away, agent, on_pty)
    told()
    assert len(_archived_rows(away)) == 2
    assert {row.args["names"] for row in _archived_rows(away)} == {"On a pty", "An agent"}
    assert away.state.archived_running_notified == {"ptys": True, "agents": True}
    assert not away.core._archived_look
    # The next start has nothing left to look at.
    away.core._archived_told.clear()
    away.core._watch_archived_running()
    away.core.note_archived_running()
    assert not away.core._archived_look and len(_archived_rows(away)) == 2
    away.core.background = None


def test_the_poller_tells_of_a_late_reading_once(away, monkeypatch):
    """The real one, whose CLI answers only after the wait."""
    monkeypatch.setattr(core_mod, "ARCHIVED_RUNNING_WAIT_S", 0)
    sid, looks, up = away.ids["alpha1"], [], []
    away.state.set_archived(sid, True)
    note = away.core.note_archived_running
    monkeypatch.setattr(away.core, "note_archived_running", lambda: (looks.append(1), note()))

    def fetch():
        if not up:
            raise RuntimeError("no CLI")
        return {sid}

    away.core.start_activity()
    background = away.core.start_background(fetch_ids=fetch, fetch_busy=set, watch_dirs=lambda: [])
    away.core._watch_archived_running()
    assert pump(3, lambda: looks == [1]) and not away.core._archived_look
    pump(0.7)
    assert looks == [1] and _archived_rows(away) == []
    up.append(1)
    background.poller.refresh()
    assert pump(3, lambda: len(_archived_rows(away)) == 1)
    background.poller.refresh()
    pump(0.5)
    assert looks == [1, 1] and away.state.archived_running_notified == {"ptys": True, "agents": True}


def test_a_start_after_an_unread_list_looks_at_the_agents_alone(away):
    on_pty, agent = away.ids["alpha1"], away.ids["beta1"]
    away.state.set_name(agent, "An agent")
    away.state.set_archived_running_notified("ptys")
    away.run(on_pty)
    for sid in (on_pty, agent):
        away.state.set_archived(sid, True)
    _agents(away, agent)
    away.core.note_archived_running()
    (row,) = _archived_rows(away)
    assert row.args == {"n": 1, "names": "An agent"}
    away.core.background = None


def test_a_look_stored_as_a_plain_true_is_both_halves(away, app_state):
    away.state.archived_running_notified = app_state._clean_looks(True)
    away.run(away.ids["alpha1"])
    away.state.set_archived(away.ids["alpha1"], True)
    _agents(away, away.ids["alpha1"])
    away.core._watch_archived_running()
    away.core.note_archived_running()
    assert not away.core._archived_look and _archived_rows(away) == []
    away.core.background = None


def test_the_look_waits_for_the_first_reading_of_the_agents(away, monkeypatch):
    looks = []
    monkeypatch.setattr(away.core, "note_archived_running", lambda: looks.append(1))
    poller = SimpleNamespace(read_once=False, on_first_read=lambda told: None)
    monkeypatch.setattr(away.core, "background", SimpleNamespace(poller=poller))
    away.core._watch_archived_running()
    pump(1.2)
    assert looks == []
    poller.read_once = True
    assert pump(2, lambda: looks == [1])
    monkeypatch.setattr(core_mod, "ARCHIVED_RUNNING_WAIT_S", 0)
    poller.read_once = False
    away.core._watch_archived_running()
    assert pump(2, lambda: looks == [1, 1])
    away.core.background = None


def test_a_suspend_lets_go_of_a_trash_that_waits(away):
    """The keeper has the ptys and the table is empty: that is no word that
    the session ended, and its transcript stays."""
    sid = away.ids["alpha1"]
    away.run(sid, body=IGNORES_KEYS)
    message = protocol.validate({"t": "store.trash", "id": 7, "sessions": [sid]}, protocol.CLIENT)
    deferred = away.core._req_store_trash(message, None)
    away.core._stop_services()
    away.core.ptys.ptys, held = {}, away.core.ptys.ptys
    pump(0.6)
    assert not deferred.settled and away.path(sid) is not None
    away.core.ptys.ptys = held


def test_a_service_start_over_archived_running_sessions_ends_nothing(away, tmp_path):
    """What a keeper held across the restart, its session archived by then:
    adopted, told of, left running."""
    sid = away.ids["alpha1"]
    pty = away.run(sid)
    away.state.set_archived(sid, True)
    rows = json.loads(json.dumps(away.core.ptys.rows()))
    master, pid = os.dup(away.core.ptys.get(pty).master), away.core.ptys.get(pty).pid
    away.core.ptys.suspend()
    fresh = ServiceCore(state=away.state, state_dir=tmp_path / "pty-2")
    fresh.sandbox_host = FakeBoxHost()
    try:
        fresh.adopt_session(fresh.ptys.adopt(pty, master, pid, rows[str(pty)]))
        store = SessionStore(away.state)
        fresh.start_store(store)
        store._last_sessions = discover_sessions()
        store._apply()
        fresh.start_activity()
        fresh.start_background(fetch_ids=set, fetch_busy=set, watch_dirs=lambda: [])
        fresh._watch_archived_running()
        assert pump(3, lambda: all(away.state.archived_running_notified.values()))
        rows = [r for r in fresh.notifications.center.rows() if r.kind == "archived-running"]
        assert len(rows) == 1 and rows[0].args["n"] == 1
        pump(1)
        assert pty in fresh.ptys.ptys and not fresh.sessions[pty].session.closing
        assert fresh.sessions[pty].session.has_running_command()
    finally:
        fresh.shutdown()


# -- a session that runs on as a background agent of the CLI's -----------------------------


@pytest.fixture
def agent(away, tmp_path):
    """`away`, with alpha1 listed as a background agent of a staged `claude`:
    `job1`, at work in a worktree of alpha. Its `stop` is logged, and takes the
    job off the list."""
    root = tmp_path / "alpha"
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}

    def git(*args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=env)

    git("init", "-q")
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x")
    tree = root / ".claude" / "worktrees" / "oasis"
    git("worktree", "add", "-q", "-b", "worktree-oasis", str(tree))
    listing, stops = tmp_path / "agents.json", tmp_path / "stops"
    sid = away.ids["alpha1"]
    entry = {"sessionId": sid, "id": "job1", "kind": "background", "cwd": str(tree)}
    listing.write_text(json.dumps([entry]))
    lists = f"cat '{listing}'"
    stop = f"[ \"$1\" = stop ] && {{ echo \"$*\" >> '{stops}'; echo '[]' > '{listing}'; exit 0; }}; "

    def run(session=None, cwd="alpha", up=True, **extra):
        stage_cli(stop + "exec sleep 300", agents=lists)
        fields = {"session": session, **extra} if session else extra
        pty = spawn_agent(away.client, tmp_path / cwd, **fields)["pty"]
        assert pump(5, lambda: away.core.ptys.get(pty).has_running_command())
        away.core.sessions[pty].refresh_process_facts()
        return pty

    def job(kind, session=sid):
        """The job's last event."""
        started = away.client.request({"t": "job.start", "kind": kind, "args": {"session": session}})["job"]

        def over():
            return [e for e in away.ends.of("job") if e["job"] == started and e["state"] != "running"]

        assert pump(15, lambda: bool(over()))
        return over()[-1]

    stage_cli(stop + "exit 0", agents=lists)
    away.core.start_activity()
    away.core.start_background(fetch_busy=set, watch_dirs=lambda: [])
    assert pump(5, lambda: away.core.background.background_ids == {sid})
    return SimpleNamespace(
        sid=sid, tree=tree, run=run, job=job,
        stops=lambda: stops.read_text().split("\n")[:-1] if stops.exists() else [],
    )


def test_a_bare_archive_leaves_the_agent_and_ends_what_is_attached(away, agent):
    pty = agent.run(agent.sid)
    away.archive(agent.sid)
    assert away.gone(pty)
    away.client.request({"t": "store.archive-project", "project": "alpha", "archived": True})
    pump(0.5)
    assert away.state.is_archived(agent.sid) and agent.stops() == []
    assert away.core.background.background_ids == {agent.sid}


def test_a_trash_and_a_delete_leave_an_agents_transcript(away, agent):
    said = {agent.sid: "The session runs as a background agent"}
    assert away.trash(agent.sid, away.ids["alpha2"]) == said
    assert away.path(agent.sid) is not None and away.path(away.ids["alpha2"]) is None
    reply = away.client.request({"t": "store.delete", "session": agent.sid})
    assert reply["error"] == said[agent.sid] and away.path(agent.sid) is not None
    assert agent.stops() == []


def test_a_bg_on_its_way_keeps_its_transcript_too(away, agent):
    away.core.background.mark_backgrounding(away.ids["alpha2"])
    assert away.trash(away.ids["alpha2"]) == {away.ids["alpha2"]: "The session runs as a background agent"}


def test_a_later_rows_agent_does_not_hold_an_earlier_row(away, agent):
    """The mark is the conversation's; the file is the row's."""
    away.state.forward_session(away.ids["alpha2"], agent.sid)
    assert away.trash(away.ids["alpha2"]) == {}


def test_the_stop_is_a_job_and_the_trash_goes_through_after_it(away, agent):
    said = agent.job("agent.check")
    assert said["state"] == "done"
    assert said["result"] == {
        "job": "job1", "cwd": str(agent.tree), "worktree": str(agent.tree),
        "dirty": False, "shared": False, "finished": False, "can_stop": True,
    }
    assert agent.stops() == []
    assert agent.job("agent.stop")["result"] == {"worktree_removed": False}
    assert agent.stops() == ["stop job1"]
    assert away.trash(agent.sid) == {} and away.path(agent.sid) is None


def test_a_client_names_the_session_and_nothing_else(away, agent):
    """What a request says of the agent is not read."""
    args = {"session": away.ids["beta1"], "job": "job1", "inputs": {"own": [agent.sid], "session": agent.sid}}
    started = away.client.request({"t": "job.start", "kind": "agent.stop", "args": args})["job"]

    def over():
        return [e for e in away.ends.of("job") if e["job"] == started and e["state"] != "running"]

    assert pump(10, lambda: bool(over()))
    assert over()[-1]["result"] == {"worktree_removed": False} and agent.stops() == []
    assert agent.job("agent.stop", session="nobody")["state"] == "refused"


@pytest.mark.parametrize("who", ["another session", "one with no id", "a shell left behind"])
def test_an_agent_pty_in_the_worktree_holds_the_stop(away, agent, who):
    where = "alpha/.claude/worktrees/oasis"
    if who == "another session":
        pty = agent.run(away.ids["beta1"], cwd=where)
    else:
        pty = agent.run(cwd=where)
    if who == "a shell left behind":
        os.killpg(os.tcgetpgrp(away.core.ptys.get(pty).master), signal.SIGKILL)
        assert pump(5, lambda: not away.core.ptys.get(pty).has_running_command())
    assert agent.job("agent.check")["result"]["shared"] is True
    told = agent.job("agent.stop")
    assert told["state"] == "refused" and told["args"] == {"path": str(agent.tree)}
    assert agent.stops() == [] and pty in away.core.ptys.ptys


def test_the_agents_own_attached_tab_does_not_hold_the_stop(away, agent):
    agent.run(agent.sid, cwd="alpha/.claude/worktrees/oasis")
    assert agent.job("agent.check")["result"]["shared"] is False
    assert agent.job("agent.stop")["state"] == "done" and agent.stops() == ["stop job1"]


def test_an_unread_keeper_may_hold_a_session_in_the_worktree(away, agent):
    away.core.mark_keeper_unread("a test")
    assert agent.job("agent.check")["result"]["can_stop"] is False
    assert agent.job("agent.stop")["state"] == "failed" and agent.stops() == []


# -- a fork launched with an id of its own ------------------------------------------------


@pytest.fixture
def forking(away, monkeypatch):
    """`away`, with a CLI that takes `--session-id` at a fork, and writes the
    transcript of that name at its first line of input: a copy of its origin's."""
    from collins.service import session as session_mod

    monkeypatch.setattr(session_mod, "RESOLVER_POLL_MS", 20)

    def fork(origin, up=True, **extra):
        stage_cli(
            'for word; do case "$last" in --session-id) sid=$word;; --resume) from=$word;; esac\n'
            "last=$word; done\n"
            f'cd {shlex.quote(str(away.path(origin).parent))}\n'
            'read line; sed "s/$from/$sid/g" "$from.jsonl" > "$sid.new"; mv "$sid.new" "$sid.jsonl"; '
            "exec sleep 300",
            lists="--session-id <uuid>",
        )
        message = {"session": origin, "fork": True, "jsonl_path": str(away.path(origin)), **extra}
        pty = spawn_agent(away.client, away.tmp / "alpha", **message)["pty"]
        if up:
            assert pump(5, lambda: away.core.ptys.get(pty).has_running_command())
            away.core.sessions[pty].refresh_process_facts()
        return pty

    def prompt(pty):
        """Its first prompt; the id it has from there."""
        session = away.core.sessions[pty].session
        away.client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        away.client.send_input(pty, b"hello\r")
        assert pump(5, lambda: session.session_id is not None)
        away.scan()
        return session.session_id

    def session(pty):
        return away.core.sessions[pty].session

    return SimpleNamespace(fork=fork, prompt=prompt, session=session)


def test_a_fork_is_a_session_of_its_own_from_its_first_prompt(away, forking):
    origin = away.write(away.tmp / "alpha")
    on_origin = away.run(origin)
    before = away.path(origin).read_bytes()
    pty = forking.fork(origin)
    minted = forking.session(pty).minted_id
    assert away.core.agent_pty_sessions()[pty] is None  # no transcript yet, so no id
    assert str(forking.session(pty).transcript.path) == str(away.path(origin))
    assert forking.prompt(pty) == minted
    told = [e["session"] for e in away.ends.of("session") if e["pty"] == pty and "session" in e]
    assert told == [None, minted]
    assert away.core.agent_pty_sessions() == {on_origin: origin, pty: minted}
    assert away.state.get_ptys(away.core.app_id)[pty]["session"] == minted
    assert str(forking.session(pty).transcript.path) == str(away.path(minted))
    assert away.path(origin).read_bytes() == before
    with pytest.raises(loopback.RequestRefused) as told:
        away.client.request({
            "t": "spawn", "kind": "agent", "session": minted, "cwd": str(away.tmp / "alpha"),
            "jsonl_path": str(away.path(minted)), "cols": 80, "rows": 24,
        })
    assert told.value.msgid == protocol.ALREADY_RUNNING_MSGID


def test_a_forks_start_is_held_for_no_work_as_a_new_sessions_is(away, forking):
    activity = away.core.start_activity()
    session = forking.session(forking.fork(away.write(away.tmp / "alpha")))
    assert activity.startup_held(session)  # what its CLI draws on its way up is no turn


def test_the_archive_of_a_forks_row_ends_it_and_its_origins_does_not(away, forking):
    origin = away.write(away.tmp / "alpha")
    pty = forking.fork(origin)
    away.archive(origin)
    assert _stays(away, pty)
    sid = forking.prompt(pty)
    away.archive(origin, archived=False)
    away.archive(origin)
    assert _stays(away, pty)
    away.archive(sid)
    assert away.gone(pty)
    assert away.path(origin) is not None and away.path(sid) is not None


def test_a_fork_is_ended_by_the_id_it_was_launched_with_before_it_is_bound(away, forking):
    """The list can have its transcript a tick before the service binds it."""
    pty = forking.fork(away.write(away.tmp / "alpha"))
    away.archive(forking.session(pty).minted_id)
    assert away.gone(pty)


def test_a_forks_transcript_is_trashed_with_it(away, forking, monkeypatch):
    """No nameless session holds it: it is that session's, which is ended."""
    monkeypatch.setattr(core_mod, "UNNAMED_YOUNG_S", 0.0)
    origin = away.write(away.tmp / "alpha")
    pty = forking.fork(origin)
    sid = forking.prompt(pty)
    assert away.trash(sid) == {}
    assert away.gone(pty) and away.path(sid) is None and away.path(origin) is not None


def test_two_forks_of_one_session_each_get_their_own_transcript(away, forking):
    origin = away.write(away.tmp / "alpha")
    ptys = [forking.fork(origin), forking.fork(origin)]
    minted = [forking.session(pty).minted_id for pty in ptys]
    assert len({origin, *minted}) == 3
    assert forking.prompt(ptys[1]) == minted[1]
    pump(0.2)
    assert forking.session(ptys[0]).session_id is None
    assert forking.prompt(ptys[0]) == minted[0]


def test_a_forks_bind_leaves_its_origins_records_alone(away, forking):
    """The box, the reach choice and the pull requests: its origin has what it
    had. The fork records how it launched itself, and is lent nothing by it."""
    origin = away.write(away.tmp / "alpha")
    pull = {"number": 7, "url": "https://github.com/o/r/pull/7", "repository": "o/r"}
    away.state.set_session_prs(origin, [pull])
    away.state.set_reach_session(origin, False)

    def records(sid):
        return (
            away.state.is_sandboxed(sid), away.state.sandbox_box(sid),
            away.state.get_session_prs(sid), away.state.reach_session(sid),
        )

    before = records(origin)
    pty = forking.fork(origin)
    session = forking.session(pty)
    session.reach_asked = True
    assert away.state.reach_session(session.minted_id) is None
    sid = forking.prompt(pty)
    assert records(origin) == before
    assert away.state.reach_session(sid) is True
    assert not any(e.get("net") or e.get("exec") for e in away.ends.of("reach"))


def test_a_sandboxed_forks_box_is_recorded_against_its_id(away, forking, monkeypatch):
    """`session` says its id; there is no `forked` fact, which is an older CLI's."""
    settled = []

    def settle(sid, box, cwd, owed):
        settled.append((sid, box))
        away.state.set_sandboxed(sid, True, box=box)

    monkeypatch.setattr(away.core.sandbox_host, "settle_box", settle, raising=False)
    origin, box, own = away.write(away.tmp / "alpha"), "a" * 32, "b" * 32
    away.state.set_sandboxed(origin, True, box=box)
    pty = forking.fork(origin, fork_resolve=True)
    session = forking.session(pty)
    assert not session.fork_resolve
    monkeypatch.setattr(type(session), "sandboxed", property(lambda self: True))
    session.sandbox_box = own
    sid = forking.prompt(pty)
    assert settled == [(sid, own)]
    assert away.state.sandbox_box(sid) == own and away.state.sandbox_box(origin) == box
    assert away.core.sessions[pty].forked is None
    assert not any(e.get("forked") for e in away.ends.of("session"))


HELD = "A background agent in this worktree is being stopped"


@pytest.fixture
def held(away, agent, tmp_path):
    """alpha1's agent on its way out: the CLI's `stop` runs until `let_go`."""
    go, parent = tmp_path / "go", agent.run(away.ids["beta1"], cwd="beta")
    listing = tmp_path / "agents.json"
    stop = f"while [ ! -e '{go}' ]; do sleep 0.05; done; echo '[]' > '{listing}'; exit 0"
    stage_cli(f"[ \"$1\" = stop ] && {{ {stop}; }}; exec sleep 300", agents=f"cat '{listing}'")
    started = away.client.request(
        {"t": "job.start", "kind": "agent.stop", "args": {"session": agent.sid}}
    )["job"]
    assert pump(5, lambda: away.core.background.holding)

    def let_go():
        go.touch()
        assert pump(10, lambda: any(
            e["job"] == started and e["state"] == "done" for e in away.ends.of("job")
        ))
        assert not away.core.background.holding

    yield SimpleNamespace(tree=agent.tree, let_go=let_go, parent=parent)
    go.touch()


def _refused(away, message, why=HELD):
    before = set(away.core.ptys.ptys)
    with pytest.raises(loopback.RequestRefused) as told:
        away.client.request(message)
    assert (told.value.error, told.value.msgid) == ("refused", why)
    assert set(away.core.ptys.ptys) == before


@pytest.mark.parametrize("kind", ["agent", "shell"])
def test_nothing_is_spawned_in_a_worktree_whose_agent_is_being_stopped(away, held, kind):
    (held.tree / "src").mkdir()
    at = {"t": "spawn", "kind": kind, "cols": 80, "rows": 24}
    for cwd in (held.tree, held.tree / "src"):
        _refused(away, {**at, "cwd": str(cwd)})
    beside = away.client.request({**at, "cwd": str(away.tmp / "alpha")})["pty"]
    assert beside in away.core.ptys.ptys
    held.let_go()
    assert away.client.request({**at, "cwd": str(held.tree)})["cwd"] == str(held.tree)


REPOSITORY_HELD = "A background agent of this repository is being stopped; try again in a moment"


def test_no_worktree_is_asked_for_in_that_repository(away, held, monkeypatch):
    """`claude -w` may take the very worktree the agent leaves."""
    from collins.service import session as session_mod

    monkeypatch.setattr(session_mod, "freshen", lambda cwd: ("fetched", "origin/main"))
    alpha = away.tmp / "alpha"
    (alpha / "src").mkdir()
    plain = {"t": "spawn", "kind": "agent", "cwd": str(alpha), "cols": 80, "rows": 24}
    cut = {**plain, "worktree": True}
    for cwd in (alpha, alpha / "src", alpha / ".claude" / "worktrees" / "other"):
        cwd.mkdir(exist_ok=True)
        with monkeypatch.context() as nothing_made:  # no session, so no box and no directory either
            nothing_made.setattr(core_mod.hosting, "SessionRecord", None)
            _refused(away, {**cut, "cwd": str(cwd)}, REPOSITORY_HELD)
    assert away.client.request(plain)["pty"]
    assert away.client.request({**cut, "cwd": str(away.tmp / "beta")})["pty"]
    # A resume cuts none, whatever it is asked with.
    sid = away.ids["alpha2"]
    assert away.client.request({**cut, "session": sid, "jsonl_path": str(away.path(sid))})["pty"]
    held.let_go()
    assert away.client.request(cut)["pty"]


def test_a_spawn_that_settles_there_is_refused_by_the_fork_itself(away, held):
    before = set(away.core.ptys.ptys)
    with pytest.raises(OSError, match=REPOSITORY_HELD):
        away.core._spawn_pty("agent", ["/bin/sh"], str(away.tmp / "alpha"), worktree=True)
    assert set(away.core.ptys.ptys) == before


def test_a_session_that_goes_back_into_that_worktree_is_not_resumed(away, held, monkeypatch):
    """The CLI enters the worktree its transcript records, wherever it starts."""
    monkeypatch.setattr(core_mod.sessions, "last_worktree_state", None)  # too long a read for the loop
    record = {"worktreePath": str(held.tree), "worktreeBranch": "worktree-oasis"}
    sid = away.write(away.tmp / "alpha", {"type": "worktree-state", "worktreeSession": record})
    resume = {
        "t": "spawn", "kind": "agent", "session": sid, "jsonl_path": str(away.path(sid)),
        "cwd": str(away.tmp / "alpha"), "cols": 80, "rows": 24,
    }
    _refused(away, resume)
    plain = away.ids["alpha2"]
    assert away.client.request({**resume, "session": plain, "jsonl_path": str(away.path(plain))})["pty"]
    held.let_go()
    assert away.client.request(resume)["pty"]


def test_a_fork_of_a_session_in_that_worktree_is_held_off(away, held, monkeypatch):
    """It goes back into the worktree its origin's transcript names, and is
    asked about again when its command is typed."""
    monkeypatch.setattr(core_mod.providers.ClaudeProvider, "supports_session_id", lambda self: True)
    record = {"worktreePath": str(held.tree), "worktreeBranch": "worktree-oasis"}
    sid = away.write(away.tmp / "alpha", {"type": "worktree-state", "worktreeSession": record})
    fork = {
        "t": "spawn", "kind": "agent", "session": sid, "fork": True, "jsonl_path": str(away.path(sid)),
        "cwd": str(away.tmp / "alpha"), "cols": 80, "rows": 24,
    }
    _refused(away, fork)
    other = away.ids["alpha2"]
    pty = away.client.request({**fork, "session": other, "jsonl_path": str(away.path(other))})["pty"]
    session = away.core.sessions[pty].session
    assert session.fork_of == other and session._held_off() is False
    session.set_transcript_path(str(away.path(sid)))
    assert session._held_off() is True
    held.let_go()
    assert session._held_off() is False
    assert away.client.request(fork)["pty"]


def test_start_session_starts_none_there(away, held, monkeypatch):
    from collins import trust

    monkeypatch.setattr(trust, "is_trusted", lambda cwd: True)
    tools = away.core.start_tools()
    parent = away.core.sessions[held.parent].session
    monkeypatch.setattr(tools, "find", lambda pid: parent)
    before = set(away.core.ptys.ptys)
    call = {"prompt": "go", "cwd": str(held.tree)}
    ok, text = tools.dispatch(1, "start_session", call)
    assert not ok and HELD in text and set(away.core.ptys.ptys) == before
    held.let_go()
    answer = tools.dispatch(1, "start_session", call)
    assert pump(3, lambda: len(away.core.sessions) == 2) and not answer.resolved


def test_a_tools_shell_and_a_restart_are_held_off_too(away, held):
    record = away.core.sessions[held.parent]
    session = record.session
    session.cwd, session.current_agent_cwd = str(held.tree), lambda: str(held.tree)
    with pytest.raises(OSError, match=HELD):
        away.core._spawn_tool_shell(session, False)
    assert record.held_off(str(held.tree), None, False) == HELD
    assert record.held_off(str(away.tmp / "beta"), None, True) == ""
    held.let_go()
    assert record.held_off(str(held.tree), None, True) == ""
    assert away.core._spawn_tool_shell(session, False) in away.core.ptys.ptys


@pytest.fixture
def entering(away, agent, monkeypatch):
    """A `claude -w` typed in a repository a moment before a stop there begins:
    its CLI runs, and is in no worktree so far. `where` is what it works in."""
    from collins.service import session as session_mod

    monkeypatch.setattr(session_mod, "freshen", lambda cwd: ("fetched", "origin/main"))

    def start(cwd="alpha", **extra):
        pty = agent.run(cwd=cwd, **{"worktree": True, **extra})
        return away.core.sessions[pty]

    return start


ENTERING = "Not stopped: a session of this repository is still entering its worktree; try again in a moment"


def test_an_agent_is_not_stopped_while_a_worktree_is_asked_for_in_its_repository(away, agent, entering):
    record = entering()
    assert away.core._entering_worktrees() == [str(away.tmp / "alpha")]
    told = agent.job("agent.stop")
    assert (told["state"], told["msgid"], told["args"]) == ("refused", ENTERING, {"entering": True})
    assert agent.stops() == [] and not away.core.background.holding
    other = away.tmp / "alpha" / ".claude" / "worktrees" / "other"
    other.mkdir()
    record.session.current_agent_cwd = lambda: str(other)
    assert agent.job("agent.stop")["state"] == "done" and agent.stops() == ["stop job1"]


@pytest.mark.parametrize(
    "who", ["another repository's", "without the flag", "flag dropped", "its CLI gone", "long ago", "bound"]
)
def test_a_session_that_enters_no_worktree_there_holds_no_stop(away, agent, entering, monkeypatch, who):
    from collins.service import session as session_mod

    if who == "another repository's":
        subprocess.run(["git", "init", "-q", str(away.tmp / "beta")], check=True)
        entering(cwd="beta")
        assert away.core._entering_worktrees() == [str(away.tmp / "beta")]
    elif who == "without the flag":
        entering(worktree=False)
    else:
        record = entering()
        assert away.core._entering_worktrees()
        if who == "its CLI gone":
            record.cli_ever_ran = True
            os.killpg(os.tcgetpgrp(record.pty().master), signal.SIGKILL)
            assert pump(5, lambda: not record.pty().has_running_command())
        elif who == "flag dropped":
            record.session._drop_reserved_worktree()  # refused by the CLI, about to be typed without
        elif who == "long ago":
            monkeypatch.setattr(session_mod, "WORKTREE_ENTER_S", 0.0)
        else:
            record.session.session_id = away.ids["beta1"]
    if who != "another repository's":
        assert away.core._entering_worktrees() == []
    assert agent.job("agent.stop")["state"] == "done" and agent.stops() == ["stop job1"]


def test_a_stop_nobody_knows_the_end_of_holds_its_worktree_on(away, agent, tmp_path, monkeypatch):
    """The command ran out of time, and the agent may go yet."""
    from collins.service import bgagents as bgagents_mod

    monkeypatch.setattr(bgagents_mod, "STOP_TIMEOUT_S", 0.3)
    listing = tmp_path / "agents.json"
    stage_cli('[ "$1" = stop ] && exec sleep 5; exec sleep 300', agents=f"cat '{listing}'")
    told = agent.job("agent.stop")
    assert told["state"] == "failed" and told["args"]["unsure"] is True
    spawn = {"t": "spawn", "kind": "agent", "cwd": str(agent.tree), "cols": 80, "rows": 24}
    _refused(away, spawn)
    _refused(away, {**spawn, "cwd": str(away.tmp / "alpha"), "worktree": True}, REPOSITORY_HELD)
    again = agent.job("agent.stop")
    assert (again["state"], again["msgid"]) == ("refused", bgagents_mod.SETTLING_MSGID)
    listing.write_text("[]")
    poller = away.core.background.poller
    poller.refresh()
    assert pump(5, lambda: not poller._refresh_running) and poller.background_ids == set()
    _refused(away, spawn)  # the poller's reading knows no jobs, and lets go of nothing
    assert agent.job("agent.check")["result"]["job"] is None
    assert not away.core.background.holding
    assert away.client.request(spawn)["cwd"] == str(agent.tree)


def test_every_pty_the_service_forks_asks_whether_it_may():
    import inspect

    source = inspect.getsource(core_mod)
    assert source.count("ptys.spawn(") == 1
    assert "self.ptys.spawn(" in inspect.getsource(ServiceCore._spawn_pty)
    assert "self.held_msgid(cwd, worktree=worktree)" in inspect.getsource(ServiceCore._spawn_pty)
