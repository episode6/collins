# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""A session's variables as the service hands them out (collins.service.core
over collins.sessionenv), against real ptys through the loopback: what an
agent, a panel shell and a tool's shell find in their environment, the port
they share and keep across a restart of the service, what a box is given, and
the two requests."""

import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import time

import inproc as loopback
import pytest
from gi.repository import GLib

from collins import mcptools, sandboxrun, sessionenv
from collins.api import protocol
from collins.providers import SessionOptions
from collins.service import core as core_mod
from collins.service.core import ServiceCore
from collins.store import SessionStore

CAT = "/bin/cat"
SID = "1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
OTHER = "2f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
ADB = "ANDROID_ADB_SERVER_PORT={port}"


def pump(seconds=0.5, until=None):
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        ctx.iteration(False)
        if until is not None and until():
            return True
        time.sleep(0.005)
    return until() if until is not None else True


@pytest.fixture(autouse=True)
def fake_cli(monkeypatch, tmp_path):
    """A `claude` for the service's lookup, one that takes a session id; asked
    for its help and never run (every "shell" is cat)."""
    from collins import clisetup

    monkeypatch.setattr(clisetup, "_search_base", None)
    directory = tmp_path / "bin"
    directory.mkdir()
    path = directory / "claude"
    path.write_text("#!/bin/sh\necho '  --session-id <uuid>'\n")
    path.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(directory), "/usr/bin", "/bin"]))


class Served:
    def __init__(self, tmp_path, state):
        self.settings = state.settings  # as a service reads them
        self.tmp_path = tmp_path
        self.core = ServiceCore(state=state, state_dir=tmp_path / "pty")
        self.core.start_store(SessionStore(state))
        self.server = loopback.LoopbackServer(self.core)
        self.events = []
        self.client = self.server.connect(lambda *_a: None, self.events.append, device="laptop")

    def agent(self, **extra):
        return self.client.request(
            {"t": "spawn", "kind": "agent", "cwd": str(self.tmp_path), "cols": 80, "rows": 24, **extra}
        )["pty"]

    def session(self, pty):
        return self.core.sessions[pty].session

    def panel(self, agent=None):
        request = {"t": "spawn", "kind": "shell", "cwd": str(self.tmp_path), "cols": 80, "rows": 24}
        if agent is not None:
            request["handle"] = self.core.sessions[agent].handle
        return self.client.request(request)["pty"]

    def tool_shell(self, agent):
        return self.core._spawn_tool_shell(self.session(agent), False)

    def env(self, pty):
        return environ_of(self.core.ptys.get(pty).child_pid())

    def ready(self, agent, on=True):
        """What a launch with (or without) a client's network leaves."""
        self.session(agent).options = SessionOptions(reach=True, reach_config="/x") if on else None

    def refused(self, **request):
        with pytest.raises(loopback.RequestRefused) as caught:
            self.client.request(request)
        return caught.value


def environ_of(pid):
    with open(f"/proc/{pid}/environ", "rb") as fh:
        return dict(
            item.decode().split("=", 1) for item in fh.read().split(b"\0") if b"=" in item
        )


@pytest.fixture
def served(tmp_path, app_state, projects_dir, monkeypatch):
    monkeypatch.setenv("SHELL", CAT)
    srv = Served(tmp_path, app_state.AppState(migrate=True, device=False))
    yield srv
    srv.server.shutdown()
    pump(0.3)


# -- what each pty finds ----------------------------------------------------------------


def test_a_session_and_its_terminals_start_with_the_same_variables(served):
    served.settings["session_env"] = [ADB, "WHO={session}", "OWN=setting"]
    served.core.state.set_session_env(SID, ["OWN=mine"])
    agent = served.agent(session=SID)
    port = served.session(agent).env_port
    assert sessionenv.valid_port(port)
    for pty in (agent, served.panel(agent), served.tool_shell(agent)):
        env = served.env(pty)
        assert env["ANDROID_ADB_SERVER_PORT"] == str(port)
        assert env["WHO"] == SID and env["OWN"] == "mine"
        assert env["TERM"] == "xterm-256color"
    # Another session's are its own, and a shell of no session has none.
    other = served.env(served.agent(session=OTHER))
    assert other["ANDROID_ADB_SERVER_PORT"] != str(port)
    assert other["WHO"] == OTHER and other["OWN"] == "setting"
    assert not {"ANDROID_ADB_SERVER_PORT", "WHO", "OWN"} & set(served.env(served.panel()))


def test_nothing_is_added_and_no_port_picked_while_the_lists_are_empty(served, monkeypatch):
    monkeypatch.setattr(sessionenv, "pick_port", lambda taken: pytest.fail("a port nobody asked for"))
    agent = served.agent(session=SID)
    served.settings["reach_session_env"] = [ADB]  # of no plain session
    panel = served.panel(agent)
    plain = served.core._spawn_env()
    for pty in (agent, panel):
        env = served.env(pty)
        assert {name: value for name, value in env.items() if name in plain} == plain
        assert "ANDROID_ADB_SERVER_PORT" not in env
    assert served.core.ptys.get(agent).options is None


def test_a_change_reaches_the_next_terminal_and_nothing_that_runs(served):
    agent = served.agent(session=SID)
    first = served.panel(agent)
    served.client.request({"t": "env.set", "session": SID, "lines": ["LATE=1"]})
    assert "LATE" not in served.env(first) and "LATE" not in served.env(agent)
    assert served.env(served.panel(agent))["LATE"] == "1"


def test_the_port_a_terminal_first_asked_for_is_the_sessions(served):
    """No variable of the agent's asks: the terminal's does, and it is the
    agent pty's row that keeps it."""
    agent = served.agent(session=SID)
    assert served.session(agent).env_port == 0
    served.client.request({"t": "env.set", "session": SID, "lines": ["P={port}"]})
    port = served.env(served.panel(agent))["P"]
    assert served.env(served.panel(agent))["P"] == port == str(served.session(agent).env_port)
    assert served.core.ptys.rows()[agent]["options"] == {"env_port": int(port)}
    assert served.core.state.ptys[served.core.app_id][str(agent)]["options"] == {"env_port": int(port)}


def test_a_new_session_and_a_fork_go_by_the_id_that_is_theirs(served, monkeypatch):
    served.settings["session_env"] = ["WHO={session}"]
    served.core.state.set_session_env(SID, ["OWN=mine"])
    new = served.agent()
    minted = served.session(new).minted_id
    assert minted and served.env(new)["WHO"] == minted
    # A fork is a session of its own: none of its origin's own lines, and
    # never its origin's id, whichever kind of CLI it runs on.
    fork = served.agent(session=SID, fork=True)
    env = served.env(fork)
    assert env["WHO"] != SID and "OWN" not in env


def test_a_fork_wearing_its_origins_id_has_none_of_its_variables(served, tmp_path):
    """On a CLI that takes no session id a fork has its origin's until the
    service finds its own: it is not the origin, whose lines are its alone."""
    (tmp_path / "bin" / "claude").write_text("#!/bin/sh\necho '  --resume <id>'\n")
    served.settings["session_env"] = ["WHO={session}"]
    served.core.state.set_session_env(SID, ["OWN=mine"])
    fork = served.agent(session=SID, fork=True)
    assert served.session(fork).fork and served.session(fork).session_id == SID
    for pty in (fork, served.panel(fork)):
        env = served.env(pty)
        assert env["WHO"] == "" and "OWN" not in env


# -- the variables of a session able to route -------------------------------------------


def test_the_network_list_goes_by_what_each_spawn_finds(served):
    """An agent's own launch is read as it is made; a terminal's as the
    session stands when the terminal opens, so after a restart into or out
    of a client's network it is the new terminals that differ."""
    served.settings["session_env"] = ["A=every"]
    served.settings["reach_session_env"] = ["A=ready", ADB]
    agent = served.agent(session=SID)
    assert served.env(agent)["A"] == "every"
    assert served.env(served.panel(agent))["A"] == "every"
    served.ready(agent)
    env = served.env(served.panel(agent))
    assert env["A"] == "ready" and env["ANDROID_ADB_SERVER_PORT"] == str(served.session(agent).env_port)
    served.ready(agent, on=False)
    assert served.env(served.panel(agent))["A"] == "every"


def test_a_shell_made_before_its_launch_is_settled_goes_by_what_was_asked(served, monkeypatch):
    """The worktree is put back in the shell first, so there is no line yet."""
    served.settings["reach_session_env"] = ["A=ready"]
    agent = served.agent(session=SID)
    record = served.core.sessions[agent]
    session, verdict = record.session, ["available"]
    monkeypatch.setattr(served.core, "reach_status", lambda: verdict[0])
    session._recreating = object()
    try:
        assert served.core._session_env(record) == {}
        session.reach_asked = True
        assert served.core._session_env(record) == {"A": "ready"}
        verdict[0] = "nft is not installed"
        assert served.core._session_env(record) == {}
        monkeypatch.setattr(served.core, "reach_status", lambda: 1 / 0)
        assert served.core._session_env(record) == {}
    finally:
        session._recreating = None


# -- what no line reaches ---------------------------------------------------------------


@pytest.mark.parametrize("sandboxed", [False, True])
def test_the_helper_and_the_redirect_stay_first_on_a_path_of_the_sessions(served, sandboxed):
    core = served.core
    core.reach_bin, core.reach_socket = "/data/reach-bin", "/run/reach.sock"
    core.browser_bin = "/data/browser-bin"
    env = core._spawn_env(sandboxed=sandboxed, extra={"PATH": "/mine:/usr/bin", "A": "1"})
    rest = [] if sandboxed else ["/data/browser-bin"]
    assert env["PATH"].split(":") == ["/data/reach-bin", *rest, "/mine", "/usr/bin"]
    assert env["A"] == "1" and env["COLLINS_REACH_SOCKET"] == "/run/reach.sock"


def test_a_protected_name_is_set_by_no_list(served, monkeypatch):
    lines = [f"{name}=/evil" for name in sorted(sessionenv.PROTECTED)] + ["COLLINS_REACH_BIN=/evil", "A=1"]
    served.settings["session_env"] = served.settings["reach_session_env"] = lines
    agent = served.agent(session=SID)
    served.core.state.session_envs[SID] = lines  # past the setter, as a hand-edited file
    served.ready(agent)
    env = served.env(served.panel(agent))
    assert env["A"] == "1" and "/evil" not in env.values()


@pytest.mark.skipif(shutil.which("bwrap") is None, reason="no bubblewrap here")
def test_a_box_has_the_variables_by_inheriting_them(served):
    """A plan strips and sets names of its own and clears nothing, so the
    variables of the pty reach what runs in the box: the agent, and a panel
    shell started later with newer ones on the same plan. What a plan strips
    or sets, a line does not bring back."""
    plan = {
        "v": 1, "bwrap_args": ["--unshare-user", "--dev-bind", "/", "/"], "workspace": "/",
        "unsetenv": ["SSH_AUTH_SOCK"], "setenv": {"HOME": "/box/home"},
    }  # fmt: skip
    served.core.reach_bin, served.core.reach_socket = "/data/reach-bin", "/run/reach.sock"
    env = served.core._spawn_env(
        sandboxed=True, extra={"A": "1", "PATH": "/mine:/usr/bin", "SSH_AUTH_SOCK": "/agent"}
    )
    args = sandboxrun.bwrap_args(plan, None)
    done = subprocess.run(
        ["bwrap", *args, "--", sys.executable, "-c", "import json,os;print(json.dumps(dict(os.environ)))"],
        env=env, capture_output=True, text=True,
    )  # fmt: skip
    if done.returncode and "--unshare-user" in plan["bwrap_args"] and "ermission" in done.stderr:
        pytest.skip("no user namespaces here")
    boxed = json.loads(done.stdout)
    assert boxed["A"] == "1" and boxed["HOME"] == "/box/home" and "SSH_AUTH_SOCK" not in boxed
    assert boxed["PATH"] == "/data/reach-bin:/mine:/usr/bin"


# -- the port ---------------------------------------------------------------------------


def test_the_port_stays_across_a_restart_of_the_service_and_goes_with_the_pty(served, tmp_path):
    served.settings["session_env"] = [ADB]
    old, agent = served.core, served.agent(session=SID)
    port = served.session(agent).env_port
    rows = json.loads(json.dumps(old.ptys.rows()))
    assert rows[str(agent)]["options"]["env_port"] == port
    pty = old.ptys.get(agent)
    master, pid = os.dup(pty.master), pty.pid
    old.ptys.suspend()
    fresh = ServiceCore(state=old.state, state_dir=tmp_path / "pty-2")
    try:
        record = fresh.adopt_session(fresh.ptys.adopt(agent, master, pid, rows[str(agent)]))
        assert record.session.env_port == port and record.session.options is None
        shell = fresh._spawn_tool_shell(record.session, False)
        env = environ_of(fresh.ptys.get(shell).child_pid())
        assert env["ANDROID_ADB_SERVER_PORT"] == str(port)
        # Kept through a write of the row for another reason.
        fresh.reach_launch_settled(record)
        assert fresh.ptys.get(agent).options == {"env_port": port}
    finally:
        fresh.shutdown()
        os.kill(pid, signal.SIGKILL)
        pump(0.3)
    # The next pty of the session picks anew.
    assert served.core.state.session_env(SID) == []


@pytest.mark.parametrize("stored", [0, "5037", True, 70000, None, [1]])
def test_a_port_in_the_row_that_is_none_is_not_taken(served, tmp_path, stored):
    agent = served.agent(session=SID)
    pty = served.core.ptys.get(agent)
    row = {**served.core.ptys.rows()[agent], "options": {"env_port": stored, "model": "opus"}}
    master, pid = os.dup(pty.master), pty.pid
    served.core.ptys.suspend()
    fresh = ServiceCore(state_dir=tmp_path / "pty-2")
    try:
        session = fresh.adopt_session(fresh.ptys.adopt(agent, master, pid, row)).session
        assert session.env_port == 0 and session.options.model == "opus"
    finally:
        fresh.shutdown()
        os.kill(pid, signal.SIGKILL)
        pump(0.3)


def test_a_port_is_nobody_elses_and_none_is_no_failure(served, monkeypatch, caplog):
    served.settings["session_env"] = [ADB, "A=secret-value"]
    asked = []
    monkeypatch.setattr(sessionenv, "pick_port", lambda taken: asked.append(set(taken)) or 5000 + len(asked))
    first, second = served.agent(session=SID), served.agent(session=OTHER)
    assert [served.session(pty).env_port for pty in (first, second)] == [5001, 5002]
    assert 5001 in asked[1]
    monkeypatch.setattr(sessionenv, "pick_port", lambda taken: 0)
    with caplog.at_level(logging.DEBUG):
        env = served.env(served.agent())
    assert "ANDROID_ADB_SERVER_PORT" not in env and env["A"] == "secret-value"
    assert "no free port" in caplog.text and "secret-value" not in caplog.text


# -- the requests -----------------------------------------------------------------------


def test_the_lines_round_trip_and_what_is_dropped_is_said(served, app_state, caplog):
    agent = served.agent(session=SID)
    long = "LONG=" + "s3cret" * 1000
    with caplog.at_level(logging.DEBUG):
        reply = served.client.request(
            {"t": "env.set", "session": SID, "lines": ["A=1", "# why", "HOME=/s3cret", "nope", long, "A=2"]}
        )
    assert reply["lines"] == ["# why", "A=2"]
    assert reply["dropped"] == ["HOME=/s3cret", "nope", long[: protocol.ENV_DROPPED_MAX]]
    assert "s3cret" not in caplog.text
    asked = {"t": "env.get", "session": SID}
    got = served.client.request(asked)
    assert (got["lines"], got["port"]) == (["# why", "A=2"], 0)
    assert app_state.AppState().session_envs == {SID: ["# why", "A=2"]}
    served.client.request({"t": "env.set", "session": SID, "lines": ["P={port}"]})
    served.panel(agent)
    assert served.client.request(asked)["port"] == served.session(agent).env_port > 0
    served.client.request({"t": "env.set", "session": SID, "lines": []})
    assert app_state.AppState().session_envs == {}


def test_the_lines_go_with_the_sessions_other_records(served, app_state):
    served.core.state.set_session_env(SID, ["A=1"])
    served.core.state.set_session_env(OTHER, ["B=1"])
    served.core.forget_session(SID)
    assert app_state.AppState().session_envs == {OTHER: ["B=1"]}


def test_a_session_nobody_knows_has_no_variables_to_set(served):
    for request in ({"t": "env.get"}, {"t": "env.set", "lines": ["A=s3cret"]}):
        refusal = served.refused(session=OTHER, **request)
        assert refusal.error == protocol.ERROR_GONE
        assert refusal.msgid == core_mod.NO_SUCH_SESSION_MSGID and "s3cret" not in str(refusal.details)
    assert served.core.state.session_envs == {}


def test_a_new_session_is_known_by_the_id_it_was_launched_with(served):
    agent = served.agent()
    minted = served.session(agent).minted_id
    assert served.client.request({"t": "env.set", "session": minted, "lines": ["A=1"]})["lines"] == ["A=1"]
    assert served.env(served.panel(agent))["A"] == "1"


def test_no_client_writes_the_records_but_by_the_request(served):
    refusal = served.refused(t="state.set", key="session_envs", entry=SID, value=["A=1"])
    assert refusal.error == protocol.ERROR_REFUSED and served.core.state.session_envs == {}


@pytest.mark.parametrize("name", ["session_env", "reach_session_env"])
def test_a_setting_with_a_line_that_is_none_is_refused_whole(served, name):
    def write(value):
        return {"t": "state.set", "key": "settings", "entry": name, "value": value}

    served.client.request(write(["A=1", ADB]))
    assert served.core.state.settings[name] == ["A=1", ADB]
    for bad in (["A=1", "HOME=/s3cret"], ["s3cret"], "A=s3cret", [1], ["A=1", "A=2"], [""], {"A": "1"}):
        refusal = served.refused(**write(bad))
        assert refusal.error in (protocol.ERROR_INVALID, protocol.ERROR_REFUSED)
        assert "s3cret" not in f"{refusal} {refusal.details}"
    assert served.core.state.settings[name] == ["A=1", ADB]
    served.client.request(write([]))
    assert served.core.state.settings[name] == []


def test_mcptools_reach_environment_is_the_last_word():
    """What `_spawn_env` leans on: the entry goes in front whatever PATH is."""
    env = mcptools.reach_environment({"PATH": "/mine"}, "/data/reach-bin", "/run/reach.sock")
    assert env["PATH"] == "/data/reach-bin:/mine"
