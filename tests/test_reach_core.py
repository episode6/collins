# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""Client reach as the service core wires it (collins.service.core over
collins.service.reach), against real ptys through the loopback: the attach
that sends the `reach` event, the offers, a stream opened through the debug
API, and every edge the pty table tells the relay of: a detach, a client
going, a pty's exit, the role moving, the service stopping; and the socket a
session's programs ask on (`start_reach`), with a real caller. The relay's
own logic is `tests/test_reach_relay.py`'s, the socket's
`tests/test_reachserver.py`'s."""

import errno
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import types
from dataclasses import replace

import inproc as loopback
import pytest
from gi.repository import GLib

from collins import mcptools, reachrun, sandboxplan
from collins.api import protocol
from collins.providers import SessionOptions
from collins.service import core as core_mod
from collins.service import reach, reachserver
from collins.service.core import ServiceCore

CAT = "/bin/cat"
ROUTES = ["192.168.7.0/24"]


def pump(seconds=0.5, until=None):
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        ctx.iteration(False)
        if until is not None and until():
            return True
        time.sleep(0.005)
    return until() if until is not None else True


class Ends:
    def __init__(self):
        self.events = []

    def on_output(self, pty, data, flags):
        pass

    def on_event(self, event):
        self.events.append(event)

    def of(self, kind, pty=None):
        return [e for e in self.events if e.get("t") == kind and pty in (None, e.get("pty"))]


@pytest.fixture(autouse=True)
def fake_cli(monkeypatch):
    """A `claude` for the service's lookup, so an agent spawn assembles its
    command. It is never run: the "shell" every pty here starts is `cat`,
    which echoes the typed command and stays."""
    from collins import clisetup

    monkeypatch.setattr(clisetup, "_search_base", None)
    directory = tempfile.mkdtemp(prefix="c-")
    path = os.path.join(directory, "claude")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\nexit 0\n")
    os.chmod(path, 0o755)
    rest = [
        d for d in os.environ.get("PATH", "").split(os.pathsep)
        if d and not os.path.exists(os.path.join(d, "claude"))
    ]  # fmt: skip
    monkeypatch.setenv("PATH", os.pathsep.join([directory, *rest]))
    yield path
    shutil.rmtree(directory, ignore_errors=True)


REAL_PINS_CALLERS = reachserver.pins_callers


@pytest.fixture(autouse=True)
def a_kernel_that_pins(monkeypatch):
    """Commands allowed whatever kernel the suite runs on (D26)."""
    monkeypatch.setattr(reachserver, "pins_callers", lambda: True)


class Served:
    def __init__(self, tmp_path, settings):
        self.settings = settings
        self.core = ServiceCore(
            state_dir=tmp_path / "pty", get_setting=lambda key: self.settings.get(key, True)
        )
        self.server = loopback.LoopbackServer(self.core)
        self.tmp_path = tmp_path

    def client(self, device, reach_channel=True):
        ends = Ends()
        client = self.server.connect(ends.on_output, ends.on_event, device=device)
        client.reach_open = reach_channel
        client.ends = ends
        return client

    def agent(self, client, attach=True, **extra):
        reply = client.request(
            {"t": "spawn", "kind": "agent", "cwd": str(self.tmp_path), "cols": 80, "rows": 24, **extra}
        )
        if attach:
            client.request({"t": "attach", "pty": reply["pty"], "cols": 80, "rows": 24})
        return reply["pty"]

    def shell(self, client):
        reply = client.request(
            {"t": "spawn", "kind": "shell", "cwd": str(self.tmp_path), "cols": 80, "rows": 24}
        )
        client.request({"t": "attach", "pty": reply["pty"], "cols": 80, "rows": 24})
        return reply["pty"]


@pytest.fixture
def served(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", CAT)
    monkeypatch.delenv("COLLINS_DEBUG_API", raising=False)
    # The new-session default is off, as it ships; a test turns it on.
    srv = Served(tmp_path, {"reach_new_sessions": False})
    yield srv
    srv.server.shutdown()
    pump(0.3)


def offer(client, pty, routes=ROUTES, exec_=False):
    client.send_event(
        {"t": "reach.offer", "pty": pty, "net": bool(routes), "routes": list(routes), "exec": exec_}
    )


def opens(client):
    return [entry[1] for entry in client.reach_log if entry[0] == "event" and entry[1]["t"] == "reach.open"]


def closes(client):
    return [entry[1] for entry in client.reach_log if entry[0] == "event" and entry[1]["t"] == "reach.close"]


def frames(client, stream):
    return [entry[2:] for entry in client.reach_log if entry[0] == "frame" and entry[1] == stream]


def open_tcp(served, client, pty, host="192.168.7.20", port=8080):
    """A stream opened through the debug API and answered ok: (the handle
    of its session end, the stream id)."""
    before = len(opens(client))
    handle = served.core.debug_reach_open_tcp(pty, host, port)
    assert len(opens(client)) == before + 1, served.core.debug_reach_read(handle)
    stream = opens(client)[-1]["stream"]
    client.send_event({"t": "reach.result", "stream": stream, "ok": True})
    assert served.core.debug_reach_read(handle)["state"] == "open"
    return handle, stream


# ---- the attach ------------------------------------------------------------------


def test_an_attach_is_sent_the_reach_event_whole_once_after_the_sessions_facts(served):
    client = served.client("laptop")
    pty = served.agent(client)
    (event,) = client.ends.of("reach")
    assert event == {
        "t": "reach", "pty": pty, "ready": False, "reason": "off", "net": False, "exec": False,
        "device": "", "routes": [], "streams": 0, "commands": 0,
    }  # fmt: skip
    kinds = [e["t"] for e in client.ends.events]
    assert kinds.index("session") < kinds.index("reach")
    # A second client is sent it too, and the first is not sent it again.
    second = served.client("desk")
    second.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert len(second.ends.of("reach")) == 1 and len(client.ends.of("reach")) == 1
    # An attach said again is answered whole again.
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert len(client.ends.of("reach")) == 2


def test_a_shell_has_no_reach(served):
    client = served.client("laptop")
    pty = served.shell(client)
    assert client.ends.of("reach") == []
    offer(client, pty)
    assert client.ends.of("reach") == []
    assert served.core.reach._offers == {}
    handle = served.core.debug_reach_open_tcp(pty, "192.168.7.20", 80)
    assert served.core.debug_reach_read(handle)["reason"] == "disabled"
    client.request({"t": "detach", "pty": pty})
    assert served.core.reach._announced == {} and served.core._reach_sinks == {}


def test_an_offer_for_a_pty_that_is_not_there_is_dropped(served):
    client = served.client("laptop")
    offer(client, 4242)
    assert served.core.reach._offers == {}


# ---- how the session was asked to launch -----------------------------------------


def test_a_session_asked_to_launch_ready_launches_plainly_and_says_unavailable(served):
    client = served.client("laptop")
    asked = served.agent(client, reach=True)
    assert client.ends.of("reach", asked)[-1]["reason"] == "unavailable"
    assert client.ends.of("reach", asked)[-1]["ready"] is False
    plain = served.agent(client)
    assert client.ends.of("reach", plain)[-1]["reason"] == "off"
    # The setting is a new session's default, and the request overrides it.
    served.settings["reach_new_sessions"] = True
    by_setting = served.agent(client)
    assert client.ends.of("reach", by_setting)[-1]["reason"] == "unavailable"
    refused = served.agent(client, reach=False)
    assert client.ends.of("reach", refused)[-1]["reason"] == "off"


def test_the_status_says_reach_is_not_available_and_the_restart_is_refused(served):
    client = served.client("laptop")
    pty = served.agent(client)
    status = client.request({"t": "service.status"})
    assert status["reach"] and status["reach"] != "available"
    with pytest.raises(loopback.RequestRefused) as gone:
        client.request({"t": "reach.restart", "pty": 4242, "ready": True})
    assert gone.value.error == protocol.ERROR_GONE and gone.value.msgid == protocol.PTY_GONE_MSGID
    with pytest.raises(loopback.RequestRefused) as refused:
        client.request({"t": "reach.restart", "pty": pty, "ready": True})
    assert refused.value.error == protocol.ERROR_REFUSED
    assert refused.value.msgid == core_mod.REACH_RESTART_UNAVAILABLE_MSGID
    assert refused.value.details == {"reason": status["reach"]}
    with pytest.raises(loopback.RequestRefused) as plain:
        client.request({"t": "reach.restart", "pty": pty, "ready": False})
    assert plain.value.error == protocol.ERROR_REFUSED
    assert plain.value.msgid == core_mod.REACH_RESTART_REFUSED_MSGID


class Machine:
    """A `reach.MachineProbe` that has answered."""

    def __init__(self, verdict="available"):
        self.probed = reach.Probed(
            verdict,
            # No tool of these is there, so nothing here can start one.
            {name: f"/nowhere/{name}" for name in reach.TOOLS},
            ("--config-net", "--quiet"),
        )

    def answer(self):
        return self.probed


def test_the_status_is_the_machines_word_and_the_sockets(served, monkeypatch):
    client = served.client("laptop")

    def status():
        return client.request({"t": "service.status"})["reach"]

    # No socket for a forwarder to connect to: the machine is not asked.
    assert status() == core_mod.REACH_NO_SOCKET
    monkeypatch.setattr(reachserver, "pins_callers", lambda: False)
    assert status() == reachserver.OLD_KERNEL
    served.core.reach_server = types.SimpleNamespace(stop=lambda: None)
    assert status() == reach.NOT_ASKED
    served.core._reach_probe = Machine()
    assert status() == "available"
    served.core._reach_probe = Machine("nft is not installed")
    assert status() == "nft is not installed"


def session_of(served, pty):
    return served.core.sessions[pty].session


@pytest.fixture
def able(served, reach_socket, app_state):
    """The served core on a machine that can launch a session able to
    route, with the state such a launch is recorded in."""
    served.core.app_id = APP
    served.core._reach_probe = Machine()
    served.core.state = app_state.AppState()
    return served


def test_a_launch_able_to_route_reads_a_config_that_names_its_pty(able, reach_socket):
    client = able.client("laptop")
    pty = able.agent(client, reach=True)
    options = session_of(able, pty).options
    path = options.reach_config
    assert options.reach and os.path.dirname(path) == sandboxplan.reach_config_dir(APP)
    assert os.path.dirname(path) == os.path.join(mcptools.runtime_dir(APP), "reach")
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert os.stat(os.path.dirname(path)).st_mode & 0o777 == 0o700
    with open(path) as fh:
        assert json.load(fh) == {
            "v": 1, "pasta": "/nowhere/pasta", "nft": "/nowhere/nft", "nsenter": "/nowhere/nsenter",
            "unshare": "/nowhere/unshare", "pasta_flags": ["--config-net", "--quiet"],
            "socket": reach_socket, "pty": pty, "uid": os.getuid(), "gid": os.getgid(),
        }  # fmt: skip
    line = session_of(able, pty).initial_command
    assert line.startswith(f"{sys.executable} {reachrun.__file__} {path} -- ")
    # What a later service adopts it by.
    assert able.core.ptys.get(pty).options["reach_config"] == path
    assert client.ends.of("reach", pty)[-1]["reason"] == "starting"  # till its forwarder is there
    # Gone with the shell; and another session's is its own.
    other = session_of(able, able.agent(client, reach=True)).options.reach_config
    assert other != path
    able.core.force_close(pty)
    assert pump(10, lambda: not os.path.exists(path)) and os.path.exists(other)


def test_a_plain_launch_is_none_of_it(able):
    client = able.client("laptop")
    pty = able.agent(client)
    assert session_of(able, pty).options is None
    assert able.core.ptys.get(pty).options is None
    assert not os.path.exists(sandboxplan.reach_config_dir(APP))
    assert able.core.state.reach_sessions == {}


@pytest.mark.parametrize(
    "setting, recorded, request_, ready",
    [
        # A new session: the request, else the setting.
        (False, None, {}, False),
        (True, None, {}, True),
        (True, None, {"reach": False}, False),
        (False, None, {"reach": True}, True),
        # A resume: the request, else what it was last launched with.
        (True, None, {"session": "s"}, False),
        (False, True, {"session": "s"}, True),
        (True, False, {"session": "s"}, False),
        (False, True, {"session": "s", "reach": False}, False),
        (False, False, {"session": "s", "reach": True}, True),
        # A fork launches as the session it forks did.
        (False, True, {"session": "s", "fork": True}, True),
        (True, None, {"session": "s", "fork": True}, False),
        # Which one a --continue resumes is not known: no new session.
        (True, True, {"continue_recent": True}, False),
        (False, None, {"continue_recent": True, "reach": True}, True),
    ],
)
def test_which_sessions_launch_able_to_route(able, setting, recorded, request_, ready):
    able.settings["reach_new_sessions"] = setting
    sid = "5c0d1a52-6c5e-4a0e-9b0a-0d2f3f6f0e11"
    if recorded is not None:
        able.core.state.set_reach_session(sid, recorded)
    if "session" in request_:
        request_ = {**request_, "session": sid}
    client = able.client("laptop")
    session = session_of(able, able.agent(client, **request_))
    assert session.reach_asked is ready
    assert bool(session.options and session.options.reach) is ready
    assert ("reachrun.py" in session.initial_command) is ready
    # What a resume was launched with is what the next one follows.
    if "session" in request_ and not request_.get("fork"):
        expected = ready if ready or "reach" in request_ else recorded
        assert able.core.state.reach_session(sid) is expected
    else:
        assert able.core.state.reach_session(sid) is recorded


def test_a_sessions_launch_is_recorded_as_its_id_resolves(able):
    client = able.client("laptop")
    for asked, sid in ((True, "ready"), (False, "plain")):
        record = able.core.sessions[able.agent(client, reach=asked)]
        able.core.session_resolved(record, sid)
    assert able.core.state.reach_sessions == {"ready": True}
    # One asked for that this machine could not make is still wanted.
    able.core._reach_probe = Machine("nft is not installed")
    record = able.core.sessions[able.agent(client, reach=True)]
    assert client.ends.of("reach", record.pty_id)[-1]["reason"] == "unavailable"
    assert record.session.options is None
    able.core.session_resolved(record, "later")
    assert able.core.state.reach_session("later") is True


@pytest.mark.parametrize(
    "broken", ["_reach_wanted", "reach_status", "_write_reach_config", "reach_launch_settled"]
)
def test_nothing_of_it_can_stop_a_launch(able, monkeypatch, broken):
    def boom(*_args):
        raise RuntimeError("broken")

    monkeypatch.setattr(able.core, broken, boom)
    if broken == "_write_reach_config":  # as it fails: the file is missing
        monkeypatch.setattr(able.core, broken, lambda path, pty: False)
    client = able.client("laptop")
    session = session_of(able, able.agent(client, reach=True))
    assert session.initial_command.endswith("claude")
    if broken in ("_reach_wanted", "reach_status"):
        assert "reachrun" not in session.initial_command


def running(able, pty, up=True):
    """The service finds the CLI of *pty* running, or gone."""
    record = able.core.sessions[pty]
    record._sent["agent_running"] = up
    able.core.cli_changed(record, up)


def stood(client, pty):
    """How *pty* stood by each `reach` event *client* had of it: "ready", else
    the reason."""
    return ["ready" if event["ready"] else event["reason"] for event in client.ends.of("reach", pty)]


def forwarder():
    return types.SimpleNamespace(set_routes=lambda routes: None)


def test_a_launch_able_to_route_is_starting_until_it_can(able):
    """For whoever asks: the client that made it, one that attaches while it
    comes up, one that offers with no tab. Each step is one event."""
    client, second = able.client("laptop"), able.client("desk")
    pty = able.agent(client, reach=True)
    second.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert stood(client, pty) == stood(second, pty) == ["starting"]
    # Its forwarder registers before the CLI starts, or before it is seen up.
    able.core._reach_forwarder(pty, forwarder())
    running(able, pty)
    assert stood(client, pty) == stood(second, pty) == ["starting", "ready"]
    # Lost under a session that runs: on its way back.
    able.core._reach_forwarder(pty, None)
    assert list(able.core._reach_watch._waiting) == [pty]
    able.core._reach_forwarder(pty, forwarder())
    assert stood(client, pty) == ["starting", "ready", "starting", "ready"]
    # Lost as the CLI goes, which is seen a moment later: nothing comes back.
    able.core._reach_forwarder(pty, None)
    running(able, pty, up=False)
    assert stood(client, pty)[4:] == ["starting", "off"]
    assert able.core._reach_watch._waiting == {}


@pytest.mark.parametrize("seen_first", [True, False])
def test_a_forwarder_that_goes_after_its_cli_leaves_nothing_starting(able, seen_first):
    client = able.client("laptop")
    pty = able.agent(client, reach=True)
    if seen_first:
        running(able, pty)
    able.core._reach_forwarder(pty, forwarder())
    if not seen_first:
        running(able, pty)
    running(able, pty, up=False)
    able.core._reach_forwarder(pty, None)
    assert stood(client, pty) == ["starting", "ready", "off"]
    assert able.core._reach_watch._waiting == {}


@pytest.mark.parametrize("end", ["ready", "failed"])
def test_a_forwarder_lost_before_its_cli_was_seen_reads_off_until_it_is(able, end):
    client = able.client("laptop")
    pty = able.agent(client, reach=True)
    watch = able.core._reach_watch
    able.core._reach_forwarder(pty, forwarder())
    able.core._reach_forwarder(pty, None)
    assert stood(client, pty) == ["starting", "ready", "off"]
    assert watch._waiting == {}
    # Its first sight: a wait like any other's from here.
    running(able, pty)
    assert stood(client, pty)[3:] == ["starting"]
    assert list(watch._waiting) == [pty] and watch._waiting[pty] is not None
    if end == "ready":
        able.core._reach_forwarder(pty, forwarder())
    else:
        watch._over(pty)
    assert stood(client, pty)[3:] == ["starting", end]


def test_a_wait_from_before_its_cli_was_seen_begins_again(able):
    """A startup file's program is in the foreground of a shell whose
    forwarder comes and goes, and the wait begun by that is over."""
    client = able.client("laptop")
    pty = able.agent(client, reach=True)
    record, watch = able.core.sessions[pty], able.core._reach_watch
    able.core._reach_forwarder(pty, forwarder())
    record._sent["agent_running"] = False
    able.core.cli_changed(record, True)
    able.core._reach_forwarder(pty, None)
    before = watch._waiting[pty]
    assert stood(client, pty) == ["starting", "ready", "starting"] and before is not None
    running(able, pty)
    assert watch._waiting[pty] not in (None, before)  # pending: a whole one again
    # And one that had fired.
    record.cli_ever_ran = False
    watch._over(pty)
    assert stood(client, pty)[3:] == ["failed"] and watch._waiting[pty] is None
    running(able, pty)
    assert stood(client, pty)[3:] == ["failed", "starting"] and watch._waiting[pty] is not None
    # Seen again, it is no first sight.
    pending = watch._waiting[pty]
    running(able, pty)
    assert watch._waiting[pty] == pending
    watch._over(pty)
    running(able, pty)
    assert stood(client, pty)[3:] == ["failed", "starting", "failed"]


def test_a_session_ready_by_the_setting_alone_is_starting_too(able):
    able.settings["reach_new_sessions"] = True
    client = able.client("laptop")
    assert stood(client, able.agent(client)) == ["starting"]
    assert stood(client, able.agent(client, reach=False)) == ["off"]


def test_a_starting_session_that_ends_leaves_nothing_of_it(able):
    client = able.client("laptop")
    pty = able.agent(client, reach=True)
    # Its CLI came up, was never able to route and left.
    running(able, pty)
    running(able, pty, up=False)
    assert stood(client, pty) == ["starting", "off"]
    other = able.agent(client, reach=True)
    able.core.force_close(other)
    assert pump(10, lambda: other not in able.core.sessions)
    assert able.core.reach._reasons == {} and able.core._reach_watch._waiting == {}


def test_a_plain_session_is_never_starting(able):
    """Not as a forwarder said to be its own goes, either."""
    client = able.client("laptop")
    pty = able.agent(client)
    running(able, pty)
    able.core.debug_reach_forwarder(pty)
    able.core.debug_reach_forwarder(pty, False)
    assert stood(client, pty) == ["off", "ready", "off"]
    assert able.core._reach_watch._waiting == {}


def test_a_launch_whose_forwarder_never_comes_reads_failed(able, monkeypatch):
    monkeypatch.setattr(reach, "READY_GRACE_S", 0)
    client = able.client("laptop")
    pty, plain = able.agent(client, reach=True), able.agent(client)

    def reason(which=pty):
        return client.ends.of("reach", which)[-1]["reason"]

    pump(0.2)
    assert reason() == "starting"  # its CLI isn't up yet: nothing counts
    running(able, pty)
    running(able, plain)
    assert pump(5, lambda: reason() == "failed")
    assert client.ends.of("reach", pty)[-1]["ready"] is False
    running(able, pty)  # each poll says so again
    pump(0.1)
    assert reason() == "failed" and reason(plain) == "off"
    # Its forwarder comes after all.
    able.core._reach_forwarder(pty, types.SimpleNamespace(set_routes=lambda routes: None))
    assert client.ends.of("reach", pty)[-1]["ready"] is True and reason() == ""
    # Lost while the CLI runs (pasta died under it), and never back.
    able.core._reach_forwarder(pty, None)
    assert reason() == "starting"
    assert pump(5, lambda: reason() == "failed")
    # The CLI has gone: the shell is owed no forwarder.
    running(able, pty, up=False)
    assert reason() == "off" and able.core._reach_watch._waiting == {}


def test_a_forwarder_that_leaves_with_its_session_is_no_failure(able, monkeypatch):
    client = able.client("laptop")
    pty = able.agent(client, reach=True)
    running(able, pty)
    able.core._reach_forwarder(pty, types.SimpleNamespace(set_routes=lambda routes: None))
    assert able.core._reach_watch._waiting == {}
    able.core._reach_forwarder(pty, None)
    assert list(able.core._reach_watch._waiting) == [pty]
    running(able, pty, up=False)
    assert able.core._reach_watch._waiting == {}
    # Nor is one that goes with the pty.
    other = able.agent(client, reach=True)
    running(able, other)
    assert list(able.core._reach_watch._waiting) == [other]
    able.core.force_close(other)
    assert pump(10, lambda: other not in able.core.sessions)
    assert able.core._reach_watch._waiting == {}


def test_a_restart_is_recorded_and_typed(able):
    client = able.client("laptop")
    sid = "5c0d1a52-6c5e-4a0e-9b0a-0d2f3f6f0e11"
    pty = able.agent(client, session=sid)
    session = session_of(able, pty)
    assert "reachrun" not in session.initial_command
    assert stood(client, pty) == ["off"]
    assert client.request({"t": "reach.restart", "pty": pty, "ready": True}) == {}
    assert able.core.state.reach_session(sid) is True
    assert pump(10, lambda: "reachrun" in session.initial_command)
    assert stood(client, pty) == ["off", "starting"]
    config = session.options.reach_config
    with open(config) as fh:
        assert json.load(fh)["pty"] == pty
    assert able.core.ptys.get(pty).options["reach_config"] == config  # the row follows
    assert client.request({"t": "reach.restart", "pty": pty, "ready": False}) == {}
    assert able.core.state.reach_session(sid) is False
    # One at a time.
    with pytest.raises(loopback.RequestRefused) as twice:
        client.request({"t": "reach.restart", "pty": pty, "ready": True})
    assert twice.value.msgid == core_mod.REACH_RESTART_REFUSED_MSGID
    assert able.core.state.reach_session(sid) is False
    assert pump(10, lambda: "reachrun" not in session.initial_command)
    assert not os.path.exists(config)
    assert able.core.ptys.get(pty).options["reach"] is False
    assert stood(client, pty) == ["off", "starting", "off"]


@pytest.mark.parametrize("end", ["ready", "failed"])
def test_a_restart_is_starting_until_it_ends(able, monkeypatch, end):
    """From a session that had failed: what the launch before could not do is
    no word on this one."""
    monkeypatch.setattr(reach, "READY_GRACE_S", 0)
    client = able.client("laptop")
    pty = able.agent(client, session="5c0d1a52-6c5e-4a0e-9b0a-0d2f3f6f0e11", reach=True)
    running(able, pty)
    assert pump(5, lambda: stood(client, pty)[-1] == "failed")
    before = len(stood(client, pty))
    assert client.request({"t": "reach.restart", "pty": pty, "ready": True}) == {}
    assert pump(10, lambda: stood(client, pty)[-1] == "starting")
    if end == "ready":
        able.core._reach_forwarder(pty, forwarder())
    running(able, pty)
    assert pump(5, lambda: stood(client, pty)[-1] == end)
    pump(0.1)
    assert [word for word in stood(client, pty)[before:] if word != "off"] == ["starting", end]


def test_what_cannot_be_restarted_is_refused_and_nothing_recorded(able):
    client = able.client("laptop")
    sid = "5c0d1a52-6c5e-4a0e-9b0a-0d2f3f6f0e11"
    unnamed, fork = able.agent(client), able.agent(client, session=sid, fork=True)
    attached = able.agent(client, session="7e1d1a52-6c5e-4a0e-9b0a-0d2f3f6f0e11")
    session_of(able, attached).attached_background = True
    for pty in (unnamed, fork, attached, able.shell(client)):
        for ready in (True, False):
            with pytest.raises(loopback.RequestRefused) as refused:
                client.request({"t": "reach.restart", "pty": pty, "ready": ready})
            assert refused.value.error == protocol.ERROR_REFUSED
            assert refused.value.msgid == core_mod.REACH_RESTART_REFUSED_MSGID
    assert able.core.state.reach_sessions == {}


@pytest.fixture
def places(monkeypatch):
    """What `proctree.is_reach_holder` was asked, everything it is asked
    being one."""
    asked = []

    def is_reach_holder(*args):
        asked.append(args)
        return True

    monkeypatch.setattr(core_mod.proctree, "is_reach_holder", is_reach_holder)
    return asked


def test_only_a_pty_launched_able_to_route_has_a_holder(able, places, monkeypatch):
    """Looked for under that pty's shell and that launch's own config."""
    client = able.client("laptop")
    plain, ready = able.agent(client), able.agent(client, reach=True)
    assert able.core._reach_holder(ready, 777) is True
    config = session_of(able, ready).options.reach_config
    assert config and places == [(777, able.core.ptys.get(ready).pid, config)]
    for pty in (plain, able.shell(client), 4242):
        assert able.core._reach_holder(pty, 777) is False
    # Asked for, and launched plainly: here, or for want of its config.
    monkeypatch.setattr(able.core, "_write_reach_config", lambda path, pty: False)
    assert able.core._reach_holder(able.agent(client, reach=True), 777) is False
    able.core._reach_probe = Machine("nft is not installed")
    assert able.core._reach_holder(able.agent(client, reach=True), 777) is False
    assert len(places) == 1


def test_a_config_that_cannot_be_written_reads_unavailable_at_once(able, monkeypatch):
    """As on a restart, and never `failed` ten seconds later."""
    monkeypatch.setattr(reach, "READY_GRACE_S", 0)
    directory = sandboxplan.reach_config_dir(APP)
    os.makedirs(os.path.dirname(directory), exist_ok=True)
    with open(directory, "w"):  # a file where the directory goes
        pass
    client = able.client("laptop")
    sid = "5c0d1a52-6c5e-4a0e-9b0a-0d2f3f6f0e11"
    pty = able.agent(client, session=sid, reach=True)
    event = client.ends.of("reach", pty)[-1]
    assert (event["ready"], event["reason"]) == (False, "unavailable")
    session = session_of(able, pty)
    assert "reachrun.py" in session.initial_command  # composed before; it falls back by itself
    row = able.core.ptys.get(pty).options
    assert row["reach"] is False and not row["reach_config"]
    assert able.core.state.reach_session(sid) is True  # wanted still, for its next resume
    running(able, pty)
    pump(0.2)
    assert client.ends.of("reach", pty)[-1]["reason"] == "unavailable"
    assert able.core._reach_watch._waiting == {}


def test_the_configs_of_sessions_that_are_over_are_removed(able):
    client = able.client("laptop")
    path = session_of(able, able.agent(client, reach=True)).options.reach_config
    directory = os.path.dirname(path)
    for name in ("old.json", "old.json.err", "older.json.err", os.path.basename(path) + ".err"):
        open(os.path.join(directory, name), "w").close()
    able.core.keeper_unread = True
    able.core._sweep_reach_configs()
    assert len(os.listdir(directory)) == 5  # whose they are is not known
    able.core.keeper_unread = False
    able.core._sweep_reach_configs()
    assert sorted(os.listdir(directory)) == [os.path.basename(path), os.path.basename(path) + ".err"]


def test_an_adopted_session_has_as_long_for_its_forwarder(able, places, monkeypatch, tmp_path):
    """The next service, over the rows and the masters: a session launched
    able to route waits for its forwarder from the socket's start, one this
    machine could not launch so says so again, and their configs stay."""
    old, client = able.core, able.client("laptop")
    sids = [f"5c0d1a52-6c5e-4a0e-9b0a-0d2f3f6f0e1{n}" for n in range(3)]
    ready = able.agent(client, session=sids[0], reach=True)
    old._reach_probe = Machine("nft is not installed")
    unable, plain = able.agent(client, session=sids[1], reach=True), able.agent(client, session=sids[2])
    rows = json.loads(json.dumps(old.ptys.rows()))
    path = rows[str(ready)]["options"]["reach_config"]
    held = {pty: (os.dup(old.ptys.get(pty).master), old.ptys.get(pty).pid) for pty in old.ptys.ptys}
    old.ptys.suspend()
    old.reach_server.stop()
    old.reach_server = None
    fresh = ServiceCore(state=old.state, state_dir=tmp_path / "pty-2", app_id=APP)
    try:
        for pty, (master, pid) in held.items():
            record = fresh.adopt_session(fresh.ptys.adopt(pty, master, pid, rows[str(pty)]))
            fresh._cli_running[record.pty_id] = True
        assert fresh.reach.snapshot(unable)["reason"] == "unavailable"
        assert [fresh.sessions[pty].session.reach_asked for pty in (ready, unable, plain)] == [
            True, True, False,
        ]  # fmt: skip
        assert fresh._reach_watch._waiting == {}
        assert fresh.start_reach(APP) is True
        assert list(fresh._reach_watch._waiting) == [ready]
        # The first a client hears of each, which none has attached to yet.
        said = {pty: fresh.reach.snapshot(pty) for pty in (ready, unable, plain)}
        assert [(event["ready"], event["reason"]) for event in said.values()] == [
            (False, "starting"), (False, "unavailable"), (False, "off"),
        ]  # fmt: skip
        # Who may be a forwarder goes by the row.
        assert [fresh._reach_holder(pty, 777) for pty in (ready, unable, plain)] == [True, False, False]
        assert places == [(777, held[ready][1], path)]
        assert os.path.exists(path)
        fresh._reach_forwarder(ready, types.SimpleNamespace(set_routes=lambda routes: None))
        assert fresh._reach_watch._waiting == {} and fresh.reach.snapshot(ready)["ready"]
        fresh._reach_forwarder(ready, None)
        assert fresh.reach.snapshot(ready)["reason"] == "starting"
        fresh._reach_watch._over(ready)
        assert fresh.reach.snapshot(ready)["reason"] == "failed"
        # A shell alone, its agent gone before this service came: what such a
        # one's forwarder does is no agent's coming.
        record = fresh.sessions[ready]
        fresh._reach_watch.settle(ready)
        fresh._cli_running[ready] = record.cli_ever_ran = False
        fresh._reach_forwarder(ready, types.SimpleNamespace(set_routes=lambda routes: None))
        fresh._reach_forwarder(ready, None)
        assert fresh.reach.snapshot(ready)["reason"] == "off" and fresh._reach_watch._waiting == {}
    finally:
        if fresh.reach_server is not None:
            fresh.reach_server.stop()
        fresh.shutdown()
        for _master, pid in held.values():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        pump(0.3)


def test_an_adopted_attached_session_reads_off_as_it_did(able, monkeypatch, tmp_path):
    """One that was to launch able to route, and attached instead: nothing is
    wrong with this machine. A config its row still names (the service gone
    between the two writes) goes."""
    old, client = able.core, able.client("laptop")
    sid = "5c0d1a52-6c5e-4a0e-9b0a-0d2f3f6f0e11"
    job = types.SimpleNamespace(session_id=sid, job_id="ab12")
    monkeypatch.setattr(
        core_mod.providers.ClaudeProvider, "background_agents", lambda self, include_finished=False: [job]
    )
    pty = able.agent(client, session=sid, reach=True)
    assert session_of(able, pty).initial_command.endswith(" attach ab12")
    said = client.ends.of("reach", pty)[-1]
    assert (said["ready"], said["reason"]) == (False, "off")
    row = json.loads(json.dumps(old.ptys.rows()))[str(pty)]
    assert row["attached"] is True and row["options"]["reach"] is False
    left = tmp_path / "left.json"
    left.write_text("{}")
    row["options"] |= {"reach": True, "reach_config": str(left)}
    master, pid = os.dup(old.ptys.get(pty).master), old.ptys.get(pty).pid
    old.ptys.suspend()
    fresh = ServiceCore(state=old.state, state_dir=tmp_path / "pty-2", app_id=APP)
    try:
        session = fresh.adopt_session(fresh.ptys.adopt(pty, master, pid, row)).session
        fresh._cli_running[pty] = True
        assert session.reach_asked and not session.reach_refused and not session.can_restart()
        assert fresh.reach.snapshot(pty)["reason"] == "off"
        assert not left.exists() and fresh.ptys.rows()[pty]["options"]["reach"] is False
        assert fresh._reach_holder(pty, 777) is False
    finally:
        fresh.shutdown()
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        pump(0.3)


def test_the_machine_is_asked_with_the_environment_sessions_get(served, monkeypatch):
    asked = []
    monkeypatch.setattr(reach, "MachineProbe", asked.append)
    served.core.probe_reach()
    assert asked[0]["PATH"] == os.environ["PATH"]


# ---- an offer, and a stream ------------------------------------------------------


def test_an_offer_is_announced_to_every_attached_client(served):
    laptop, desk = served.client("laptop"), served.client("desk")
    pty = served.agent(laptop)
    desk.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    offer(desk, pty, routes=["192.168.7.0/24", "127.0.0.0/8", "10.1.2.3/8"])
    for client in (laptop, desk):
        event = client.ends.of("reach", pty)[-1]
        assert (event["net"], event["exec"], event["device"]) == (True, False, "desk")
        assert event["routes"] == ["192.168.7.0/24"]  # cleaned


def test_a_stream_from_the_ask_to_its_close(served):
    client = served.client("laptop")
    pty = served.agent(client)
    offer(client, pty)
    handle, stream = open_tcp(served, client, pty)
    assert opens(client)[-1] == {
        "t": "reach.open", "stream": stream, "pty": pty, "kind": "tcp", "host": "192.168.7.20", "port": 8080,
    }  # fmt: skip
    assert client.ends.of("reach", pty)[-1]["streams"] == 1
    # Toward the client, toward the session, and a credit when a quarter window is owed.
    assert served.core.debug_reach_write(handle, b"GET /".hex())
    assert frames(client, stream) == [(0, 0, b"GET /")]
    client.reach_frame(stream, 0, b"x" * (protocol.REACH_WINDOW // 4))
    seen = served.core.debug_reach_read(handle)
    assert bytes.fromhex(seen["out"]) == b"x" * (protocol.REACH_WINDOW // 4)
    credits = [e[1] for e in client.reach_log if e[0] == "event" and e[1]["t"] == "reach.credit"]
    assert credits == [{"t": "reach.credit", "stream": stream, "bytes": protocol.REACH_WINDOW // 4}]
    # Held by the session's end, nothing is credited; drained, it is.
    served.core.debug_reach_queued(handle, 1)
    client.reach_frame(stream, 0, b"y" * (protocol.REACH_WINDOW // 4))
    assert len([e for e in client.reach_log if e[0] == "event" and e[1]["t"] == "reach.credit"]) == 1
    served.core.debug_reach_queued(handle, 0)
    assert len([e for e in client.reach_log if e[0] == "event" and e[1]["t"] == "reach.credit"]) == 2
    client.send_event({"t": "reach.close", "stream": stream, "reason": "eof"})
    assert served.core.debug_reach_read(handle)["state"] == "closed"
    assert served.core.reach.stream_count() == 0
    assert not served.core.debug_reach_write(handle, "00")


def test_an_address_outside_the_offer_is_refused(served):
    client = served.client("laptop")
    pty = served.agent(client)
    offer(client, pty)
    handle = served.core.debug_reach_open_tcp(pty, "10.0.0.1", 80)
    assert served.core.debug_reach_read(handle) == {
        "state": "refused", "reason": "policy", "code": None,
        "out": "", "err": "", "eof": False, "paused": False,
    }  # fmt: skip
    assert served.core.reach.stream_count() == 0


def test_a_client_with_no_reach_channel_serves_nothing_and_another_does(served):
    laptop, desk = served.client("laptop", reach_channel=False), served.client("desk")
    pty = served.agent(laptop)  # the laptop is the active client
    desk.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    offer(laptop, pty)
    assert laptop.ends.of("reach", pty)[-1]["net"] is False  # an offer with no channel to serve it on
    handle = served.core.debug_reach_open_tcp(pty, "192.168.7.20", 80)
    assert served.core.debug_reach_read(handle)["reason"] == "disabled"
    offer(desk, pty, routes=["10.9.0.0/16"])
    event = laptop.ends.of("reach", pty)[-1]
    assert (event["net"], event["device"], event["routes"]) == (True, "desk", ["10.9.0.0/16"])
    open_tcp(served, desk, pty, host="10.9.0.4")
    # The active client's channel opens: the offer it made all along counts.
    laptop.open_reach()
    event = desk.ends.of("reach", pty)[-1]
    assert (event["device"], event["routes"]) == ("laptop", ROUTES)
    open_tcp(served, laptop, pty)
    assert served.core.reach.stream_count() == 2 and closes(desk) == []


def test_an_offer_takes_effect_whatever_its_routes_hold(served):
    """Rule 1 through the table: a list too long, and entries that are no
    network, cost the entries. The switches are always read."""
    client = served.client("laptop")
    pty = served.agent(client)
    many = [f"10.{n}.0.0/16" for n in range(protocol.REACH_ROUTES_MAX + 1)]
    client.send_event(
        {"t": "reach.offer", "pty": pty, "net": True, "routes": [None, 7, "x" * 200, *many], "exec": False}
    )
    assert client.ends.of("reach", pty)[-1]["routes"] == many[: protocol.REACH_ROUTES_MAX]
    handle, stream = open_tcp(served, client, pty, host="10.3.0.9")
    # The network switched off with the same list sent along: a withdrawal.
    client.send_event({"t": "reach.offer", "pty": pty, "net": False, "routes": many, "exec": False})
    assert closes(client) == [{"t": "reach.close", "stream": stream, "reason": "offer"}]
    assert served.core.debug_reach_read(handle)["state"] == "closed"
    assert served.core.reach._offers == {} and client.ends.of("reach", pty)[-1]["net"] is False


def test_an_offer_the_table_refuses_withdraws(served):
    client = served.client("laptop")
    pty, other = served.agent(client), served.agent(client)
    offer(client, pty, exec_=True)
    offer(client, other)
    handle, stream = open_tcp(served, client, pty)
    too_many = ["10.0.0.0/8"] * (protocol.REACH_OFFER_LIST_MAX + 1)
    for bad in (
        {"pty": pty, "net": False, "exec": False, "routes": [["nested"]]},
        {"pty": pty, "net": False, "exec": False, "routes": too_many},
        {"pty": pty, "net": False},  # a switch missing
        {"pty": pty, "net": "no", "exec": False},
    ):
        offer(client, pty, exec_=True)
        with pytest.raises(ValueError):
            client.send_event({"t": "reach.offer", **bad})
        assert pty not in served.core.reach._offers.get(client, {}), bad
        assert client.ends.of("reach", pty)[-1]["net"] is False
    assert closes(client) == [{"t": "reach.close", "stream": stream, "reason": "offer"}]
    assert served.core.debug_reach_read(handle)["state"] == "closed"
    assert other in served.core.reach._offers[client]  # the other session's offer stands
    # With no pty that can be read, every offer of that client goes.
    offer(client, pty)
    for bad in ({"net": False, "exec": False}, {"pty": "seven", "net": False, "exec": False}):
        with pytest.raises(ValueError):
            client.send_event({"t": "reach.offer", **bad})
    assert served.core.reach._offers == {}
    assert client.ends.of("reach", other)[-1]["net"] is False
    served.core.reach_offer_unread(True, client)  # and nothing to withdraw is nothing


def test_a_command_is_asked_only_of_a_client_whose_hello_listed_it(served):
    client = served.client("laptop")
    client.reach_exec = False  # its hello came while the setting was off
    pty = served.agent(client)
    offer(client, pty, exec_=True)
    event = client.ends.of("reach", pty)[-1]
    assert (event["net"], event["exec"]) == (True, False)
    handle = served.core.debug_reach_open_exec(pty, ["uname"])
    assert served.core.debug_reach_read(handle)["reason"] == "disabled" and opens(client) == []
    open_tcp(served, client, pty)


def test_a_sink_the_pty_server_drops_is_a_detach(served):
    """The pty server detaches a sink that failed by itself, past the
    `detach` request: the relay hears that detach too, and it ends as
    little as any other."""
    laptop, desk = served.client("laptop"), served.client("desk")
    pty = served.agent(laptop)
    desk.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    offer(desk, pty)
    handle, stream = open_tcp(served, desk, pty)

    def broken(*_args):
        raise RuntimeError("the sink is broken")

    desk._on_output = broken
    laptop.send_input(pty, b"anything\n")  # `cat` echoes it: output for every sink
    assert pump(5, lambda: [entry[1] for entry in served.core._reach_sinks[pty].values()] == [laptop])
    assert closes(desk) == [] and served.core.debug_reach_read(handle)["state"] == "open"
    assert laptop.ends.of("reach", pty)[-1]["device"] == "desk"
    desk.close()  # its primary closing is what ends it
    assert served.core.debug_reach_read(handle)["state"] == "closed"
    assert served.core.reach._offers == {} and served.core.reach.stream_count() == 0
    assert laptop.ends.of("reach", pty)[-1]["net"] is False


def test_commands_follow_the_services_switch(served):
    client = served.client("laptop")
    pty = served.agent(client)
    offer(client, pty, routes=[], exec_=True)
    assert client.ends.of("reach", pty)[-1]["exec"] is True
    handle = served.core.debug_reach_open_exec(pty, ["uname", "-a"])
    assert opens(client)[-1]["argv"] == ["uname", "-a"]
    stream = opens(client)[-1]["stream"]
    client.send_event({"t": "reach.result", "stream": stream, "ok": True})
    client.reach_frame(stream, protocol.FLAG_REACH_ERR, b"warn")
    client.send_event({"t": "reach.close", "stream": stream, "reason": "exit", "code": 3})
    seen = served.core.debug_reach_read(handle)
    assert (seen["state"], seen["code"], bytes.fromhex(seen["err"])) == ("closed", 3, b"warn")
    assert seen["reason"] == "exit"  # the end is told why: a clean end, its output written on
    served.settings["reach_exec"] = False
    assert served.core.reach_exec_allowed() is False
    handle = served.core.debug_reach_open_exec(pty, ["uname"])
    assert served.core.debug_reach_read(handle)["reason"] == "disabled"
    served.core.reach.exec_switched()
    assert client.ends.of("reach", pty)[-1]["exec"] is False


def test_the_recording_forwarder_makes_a_pty_ready_and_hears_the_routes(served):
    client = served.client("laptop")
    pty = served.agent(client)
    served.core.debug_reach_forwarder(pty)
    assert client.ends.of("reach", pty)[-1]["ready"] is True
    assert client.ends.of("reach", pty)[-1]["reason"] == ""
    offer(client, pty)
    offer(client, pty, routes=[])
    assert served.core.debug_reach_routes(pty) == [[], ROUTES, []]
    assert served.core.debug_reach_snapshot(pty)["ready"] is True
    served.core.debug_reach_forwarder(pty, False)
    assert client.ends.of("reach", pty)[-1]["ready"] is False
    with pytest.raises(KeyError):
        served.core.debug_reach_forwarder(4242)


def test_the_debug_calls_are_served_only_with_the_flag(tmp_path, monkeypatch, served):
    client = served.client("laptop")
    pty = served.agent(client)
    call = {"t": "debug.sandbox", "target": "core", "name": "debug_reach_open_tcp"}
    call["args"] = [pty, "10.0.0.1", 80]
    with pytest.raises(loopback.RequestRefused) as refused:
        client.request(call)
    assert refused.value.error == protocol.ERROR_UNKNOWN
    served.core.debug = True
    handle = client.request(call)["value"]
    read = {"t": "debug.sandbox", "target": "core", "name": "debug_reach_read", "args": [handle]}
    assert client.request(read)["value"]["reason"] == "disabled"


# ---- the edges the pty table tells the relay of ----------------------------------


def test_a_detach_ends_no_stream_and_keeps_the_offer(served):
    laptop, desk = served.client("laptop"), served.client("desk")
    pty = served.agent(laptop)
    desk.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    offer(laptop, pty)
    handle, stream = open_tcp(served, laptop, pty)
    laptop.request({"t": "detach", "pty": pty})
    assert closes(laptop) == [] and served.core.debug_reach_read(handle)["state"] == "open"
    assert list(served.core._reach_sinks[pty].values())[0][1] is desk
    assert desk.ends.of("reach", pty)[-1]["device"] == "laptop"
    # The last tab gone too: the stream goes on, and a new one is asked of it.
    desk.request({"t": "detach", "pty": pty})
    laptop.reach_frame(stream, 0, b"still here")
    assert bytes.fromhex(served.core.debug_reach_read(handle)["out"]) == b"still here"
    second, second_stream = open_tcp(served, laptop, pty)
    # The other one attached and offering takes the later streams, by role.
    desk.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    offer(desk, pty)
    assert desk.ends.of("reach", pty)[-1]["device"] == "desk"
    # Taken back from a client with no tab, it is over at once.
    offer(laptop, pty, routes=[])
    assert {close["stream"] for close in closes(laptop)} == {stream, second_stream}
    assert {close["reason"] for close in closes(laptop)} == {"offer"}
    assert served.core.debug_reach_read(second)["state"] == "closed"
    assert laptop not in served.core.reach._offers


def test_a_client_that_never_attached_serves_and_hears_the_event(served):
    laptop, desk = served.client("laptop"), served.client("desk")
    pty = served.agent(laptop)
    offer(desk, pty)
    assert desk.ends.of("reach", pty) == [laptop.ends.of("reach", pty)[-1]]
    assert desk.ends.of("reach", pty)[0]["device"] == "desk"
    handle, _stream = open_tcp(served, desk, pty)
    laptop.request({"t": "close", "pty": pty, "mode": "kill"})
    assert pump(5, lambda: served.core.debug_reach_read(handle)["state"] == "closed")
    assert closes(desk)[-1]["reason"] == "pty" and served.core.reach._offers == {}


def test_a_child_is_told_of_to_who_lends_its_parent_and_lent_nothing(served):
    laptop, desk = served.client("laptop"), served.client("desk")
    parent, child = served.agent(laptop), served.agent(laptop, attach=False)
    offer(laptop, parent, exec_=True)
    session = served.core._session_of_pty(parent)
    served.core.reach_child(session, child)
    (event,) = laptop.ends.of("reach", child)
    assert event["parent"] == parent and event["net"] is event["exec"] is False
    assert desk.ends.of("reach", child) == []
    assert child not in served.core.reach._offers[laptop]
    # A parent with no pty any more names nobody, and nothing fails.
    laptop.request({"t": "close", "pty": parent, "mode": "kill"})
    assert pump(5, lambda: parent not in served.core.sessions)
    served.core.reach_child(session, child)
    assert len(laptop.ends.of("reach", child)) == 1


def test_a_client_going_ends_its_streams_and_the_next_one_serves(served):
    laptop, desk = served.client("laptop"), served.client("desk")
    pty = served.agent(laptop)
    desk.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    offer(laptop, pty)
    offer(desk, pty, routes=["10.9.0.0/16"])
    handle, _stream = open_tcp(served, laptop, pty)  # the laptop is active: it serves
    sent = len(laptop.reach_log)
    laptop.close()
    assert len(laptop.reach_log) == sent  # nothing down a connection that is gone
    assert served.core.debug_reach_read(handle)["state"] == "closed"
    event = desk.ends.of("reach", pty)[-1]
    assert (event["device"], event["routes"], event["streams"]) == ("desk", ["10.9.0.0/16"], 0)
    assert list(served.core.reach._offers) == [desk]
    assert [entry[1] for entry in served.core._reach_sinks[pty].values()] == [desk]
    open_tcp(served, desk, pty, host="10.9.0.4")


def test_the_reach_channel_closing_alone_ends_streams_and_keeps_the_offer(served):
    client = served.client("laptop")
    pty = served.agent(client)
    offer(client, pty)
    handle, _stream = open_tcp(served, client, pty)
    client.close_reach()
    seen = served.core.debug_reach_read(handle)
    assert (seen["state"], seen["reason"]) == ("closed", "gone")
    assert client.ends.of("reach", pty)[-1]["net"] is False  # nobody serves meanwhile
    assert served.core.reach._offers[client][pty].routes == ROUTES
    client.open_reach()
    assert client.ends.of("reach", pty)[-1]["net"] is True
    open_tcp(served, client, pty)


def test_a_pty_exit_ends_its_streams_and_forgets_the_pty(served):
    client = served.client("laptop")
    pty = served.agent(client)
    offer(client, pty)
    handle, stream = open_tcp(served, client, pty)
    client.request({"t": "close", "pty": pty, "mode": "kill"})
    assert pump(5, lambda: client.ends.of("pty-exited", pty))
    assert closes(client) == [{"t": "reach.close", "stream": stream, "reason": "pty"}]
    assert served.core.debug_reach_read(handle)["state"] == "closed"
    relay = served.core.reach
    assert relay._offers == {} and pty not in relay._announced and relay.stream_count() == 0
    assert pty not in served.core._reach_sinks
    assert relay._hold == {}


def test_the_role_moving_moves_who_serves_later_streams(served):
    laptop, desk = served.client("laptop"), served.client("desk")
    pty = served.agent(laptop)
    desk.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    offer(laptop, pty)
    offer(desk, pty, routes=["10.9.0.0/16"])
    assert desk.ends.of("reach", pty)[-1]["device"] == "laptop"  # the active client's offer wins
    first, first_stream = open_tcp(served, laptop, pty)
    desk.send_event({"t": "focus", "pty": pty, "focused": True})  # the desk takes the role
    for client in (laptop, desk):
        event = client.ends.of("reach", pty)[-1]
        assert (event["device"], event["routes"]) == ("desk", ["10.9.0.0/16"])
    assert closes(laptop) == [] and served.core.debug_reach_read(first)["state"] == "open"
    open_tcp(served, desk, pty, host="10.9.0.4")
    refused = served.core.debug_reach_open_tcp(pty, "192.168.7.20", 80)  # the laptop's subnet: not served now
    assert served.core.debug_reach_read(refused)["reason"] == "policy"
    # The first stream is still the laptop's.
    laptop.reach_frame(first_stream, 0, b"still here")
    assert bytes.fromhex(served.core.debug_reach_read(first)["out"]) == b"still here"


def test_a_stream_event_from_another_client_is_not_the_streams(served):
    laptop, desk = served.client("laptop"), served.client("desk")
    pty = served.agent(laptop)
    desk.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    offer(laptop, pty)
    handle, stream = open_tcp(served, laptop, pty)
    desk.send_event({"t": "reach.close", "stream": stream, "reason": "reset"})
    desk.reach_frame(stream, 0, b"not mine")
    seen = served.core.debug_reach_read(handle)
    assert (seen["state"], seen["out"]) == ("open", "")


def test_stopping_and_suspending_end_every_stream(served):
    client = served.client("laptop")
    pty = served.agent(client)
    offer(client, pty)
    handle, _stream = open_tcp(served, client, pty)
    end = served.core._debug_reach[handle]
    sent = len(client.reach_log)
    served.core._stop_services()
    assert end.state == "closed" and served.core.reach.stream_count() == 0
    assert len(client.reach_log) == sent  # "gone": no event
    assert served.core.reach._offers == {} and served.core._reach_sinks == {}


def test_the_relay_is_built_on_the_main_loops_timers(served):
    """The dial timer is a GLib source: an unanswered ask is refused when it
    fires."""
    client = served.client("laptop")
    pty = served.agent(client)
    offer(client, pty)
    original = protocol.REACH_DIAL_S
    try:
        reach.protocol.REACH_DIAL_S = -reach.DIAL_GRACE_S  # fires at once
        handle = served.core.debug_reach_open_tcp(pty, "192.168.7.20", 80)
    finally:
        reach.protocol.REACH_DIAL_S = original
    end = served.core._debug_reach[handle]
    assert pump(2, lambda: end.state == "refused")
    assert end.reason == "timeout"
    assert closes(client)[-1]["reason"] == "timeout"


def test_a_relay_that_fails_never_stops_the_pty_tables_own_roads(served, monkeypatch):
    """Rule 4: the relay is told of each edge from a road that is the pty
    table's own, and a failure in it is logged there, never raised into
    the attach, the detach, the exit or the client's going."""
    relay = served.core.reach

    def broken(*_args, **_kwargs):
        raise RuntimeError("the relay broke")

    for edge in (
        "client_attached", "client_detached", "client_gone", "pty_exited", "role_changed", "set_reason",
        "session_changed", "frame", "stop_all",
    ):  # fmt: skip
        monkeypatch.setattr(relay, edge, broken)
    laptop, desk = served.client("laptop"), served.client("desk")
    pty = served.agent(laptop, reach=True)
    desk.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert laptop.ends.of("session", pty) and desk.ends.of("session", pty)
    desk.request({"t": "detach", "pty": pty})
    assert list(served.core.ptys.get(pty).attachments) == [id(laptop.sink_for(pty))]
    laptop.reach_frame(1, 0, b"x")
    other = served.agent(desk)
    desk.close()
    assert served.core.ptys.get(other).attachments == {}
    laptop.request({"t": "close", "pty": pty, "mode": "kill"})
    assert pump(5, lambda: laptop.ends.of("pty-exited", pty))
    assert pty not in served.core.sessions and pty not in served.core._reach_sinks


# ---- what the review of the relay's wiring found ---------------------------------


def _break_once(monkeypatch, owner, name):
    """*owner*.*name* raises the next time it is called, and is itself
    again after."""
    real = getattr(owner, name)
    state = {"armed": True}

    def broken(*args, **kwargs):
        if state["armed"]:
            state["armed"] = False
            raise RuntimeError(f"{name} failed")
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, broken)


def test_an_attach_said_again_that_fails_leaves_its_client_attached(served, monkeypatch):
    """A sink that was attached before an attach failed is attached after
    it, and its client's detach is still heard."""
    laptop, desk = served.client("laptop"), served.client("desk")
    pty = served.agent(laptop)
    desk.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    offer(laptop, pty)
    handle, stream = open_tcp(served, laptop, pty)
    _break_once(monkeypatch, served.core.ptys, "_redraw")
    with pytest.raises(loopback.RequestRefused) as failed:
        laptop.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert failed.value.error == protocol.ERROR_FAILED
    sink = laptop.sink_for(pty)
    assert id(sink) in served.core.ptys.get(pty).attachments  # the pty table still has it
    assert served.core._reach_sinks[pty][id(sink)] == (sink, laptop)
    assert served.core._reach_attaching is None
    assert served.core.debug_reach_read(handle)["state"] == "open" and closes(laptop) == []
    assert desk.ends.of("reach", pty)[-1]["device"] == "laptop"  # and it serves as it did
    laptop.request({"t": "detach", "pty": pty})
    assert closes(laptop) == [] and stream
    assert served.core.debug_reach_read(handle)["state"] == "open"
    assert [entry[1] for entry in served.core._reach_sinks[pty].values()] == [desk]


def test_a_first_attach_that_fails_is_remembered_only_if_the_pty_table_took_it(served, monkeypatch):
    laptop, desk, third = served.client("laptop"), served.client("desk"), served.client("third")
    pty = served.agent(laptop)
    held = served.core._reach_sinks[pty]
    # The pty server never took the sink: nothing of it is kept.
    _break_once(monkeypatch, served.core.ptys, "attach")
    with pytest.raises(loopback.RequestRefused):
        desk.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert [entry[1] for entry in held.values()] == [laptop]
    assert id(desk.sink_for(pty)) not in served.core.ptys.get(pty).attachments
    # It took the sink and then failed: attached, by the pty table, so its
    # detach is told to the relay like any other.
    offer(third, pty)  # made before the attach, which it does not need
    _break_once(monkeypatch, served.core.ptys, "_redraw")
    with pytest.raises(loopback.RequestRefused):
        third.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert id(third.sink_for(pty)) in served.core.ptys.get(pty).attachments
    assert [entry[1] for entry in held.values()] == [laptop, third]
    assert laptop.ends.of("reach", pty)[-1]["device"] == "third"
    heard = []
    monkeypatch.setattr(served.core.reach, "client_detached", lambda client, pty: heard.append((client, pty)))
    third.request({"t": "detach", "pty": pty})
    assert heard == [(third, pty)]
    assert [entry[1] for entry in held.values()] == [laptop]


def test_nothing_of_reach_stops_a_launch(served, monkeypatch, caplog):
    """Reading how the session was to launch fails: the session launched
    all the same, and its `reach` event says what a plain launch's does."""
    real = served.core._get_setting

    def broken(key):
        if key == "reach_new_sessions":
            raise RuntimeError("the setting could not be read")
        return real(key)

    monkeypatch.setattr(served.core, "_get_setting", broken)
    client = served.client("laptop")
    with caplog.at_level("ERROR", logger="collins.service.core"):
        pty = served.agent(client)
    assert any("how the session was to launch" in record.message for record in caplog.records)
    assert pty in served.core.sessions and served.core.ptys.ptys.get(pty) is not None
    event = client.ends.of("reach", pty)[-1]
    assert (event["ready"], event["reason"]) == (False, "off")
    # The same from the record of a resumed session.
    monkeypatch.setattr(served.core, "_reach_launched", lambda *_args: 1 / 0)
    again = served.agent(client)
    assert again in served.core.sessions and client.ends.of("session", again)


def test_the_switch_written_by_a_client_ends_the_commands_that_run(app_state, projects_dir, tmp_path):
    """`reach_exec` written off through `state.set`, as Preferences writes
    it: the commands running on clients end at once, a connection is left
    alone, and switched back on nothing comes back by itself."""
    from collins.store import SessionStore

    state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=state, state_dir=tmp_path / "pty")
    core.start_store(SessionStore(state))
    server = loopback.LoopbackServer(core)
    ends = Ends()
    client = server.connect(ends.on_output, ends.on_event, device="laptop")
    client.reach_open = True

    def switch(value):
        client.request({"t": "state.set", "key": "settings", "entry": "reach_exec", "value": value})

    try:
        pty = core.ptys.spawn("agent", [CAT], str(tmp_path), cols=80, rows=24)
        client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
        offer(client, pty, exec_=True)
        command = core.debug_reach_open_exec(pty, ["sleep", "600"])
        stream = opens(client)[-1]["stream"]
        client.send_event({"t": "reach.result", "stream": stream, "ok": True})
        asked = core.debug_reach_open_exec(pty, ["sleep", "601"])
        unanswered = opens(client)[-1]["stream"]
        connection = core.debug_reach_open_tcp(pty, "192.168.7.20", 22)
        client.send_event({"t": "reach.result", "stream": opens(client)[-1]["stream"], "ok": True})
        assert ends.of("reach", pty)[-1]["exec"] is True
        switch(False)
        assert closes(client) == [
            {"t": "reach.close", "stream": stream, "reason": "offer"},
            {"t": "reach.close", "stream": unanswered, "reason": "offer"},
        ]
        seen = core.debug_reach_read(command)
        assert (seen["state"], seen["reason"]) == ("closed", "offer")
        assert core.debug_reach_read(asked)["state"] == "refused"
        assert core.debug_reach_read(connection)["state"] == "open"
        event = ends.of("reach", pty)[-1]
        assert (event["exec"], event["net"], event["streams"], event["commands"]) == (False, True, 1, 0)
        refused = core.debug_reach_open_exec(pty, ["true"])
        assert core.debug_reach_read(refused)["reason"] == "disabled"
        switch(True)
        assert ends.of("reach", pty)[-1]["exec"] is True
        assert core.reach.stream_count() == 1 and len(closes(client)) == 2
    finally:
        server.shutdown()
        pump(0.3)


# ---- the reach socket (start_reach) ------------------------------------------------

APP = "com.example.Reach"
# A program under the session's shell: it asks once *go* is there (what is
# written in it, else to run a command), keeps its input open, and leaves
# what the socket said in *said*, a line at a time beside it.
ASKER = """
import json, os, socket, sys, time
path, go, said = sys.argv[1:4]
while not os.path.exists(go):
    time.sleep(0.01)
s = socket.socket(socket.AF_UNIX)
s.connect(path)
default = json.dumps({"v": 1, "op": "exec", "argv": ["uname", "-a"]})
s.sendall((open(go).read() or default).encode() + b"\\n")
got = b""
while True:
    try:
        data = s.recv(65536)
    except ConnectionResetError:
        data = b""
    if not data:
        break
    got += data
    with open(said + ".sofar", "wb") as fh:
        fh.write(got)
with open(said + ".new", "wb") as fh:
    fh.write(got)
os.rename(said + ".new", said)
"""


@pytest.fixture
def reach_socket(served, monkeypatch):
    """The served core with its tools and its socket up, on a runtime
    directory short enough for one."""
    runtime = tempfile.mkdtemp(prefix="r-")
    monkeypatch.setenv("XDG_RUNTIME_DIR", runtime)
    served.core.start_tools()
    assert served.core.start_reach(APP) is True
    path = mcptools.reach_socket_path(APP)
    assert os.path.exists(path)
    assert os.stat(os.path.dirname(path)).st_mode & 0o777 == 0o700
    if not REAL_PINS_CALLERS():  # an older kernel's callers here are alive: pin them by number

        def peer(connection):
            pid = reachserver.mcpserver.peer_pid(connection)
            return pid, os.pidfd_open(pid)

        served.core.reach_server._peer_of = peer
    yield path
    if served.core.reach_server is not None:
        served.core.reach_server.stop()
    shutil.rmtree(runtime, ignore_errors=True)


@pytest.fixture
def asking(served, reach_socket, monkeypatch, tmp_path):
    """A session with an `ASKER` two processes under its pty, its client
    serving commands: (client, pty, let it ask, what it was told)."""
    (tmp_path / "asker.py").write_text(ASKER)
    go, said = tmp_path / "go", tmp_path / "said"
    shell = tmp_path / "shell"
    asker = f"{sys.executable} {tmp_path}/asker.py {reach_socket} {go} {said}"
    shell.write_text(f"#!/bin/sh\nsh -c '{asker}; true'\nexec cat\n")
    shell.chmod(0o755)
    monkeypatch.setenv("SHELL", str(shell))
    client = served.client("laptop")
    pty = served.agent(client)
    offer(client, pty, routes=[], exec_=True)
    return client, pty, go.touch, said


def test_a_program_of_the_session_runs_a_command_on_its_client(served, asking):
    client, pty, ask, said = asking
    ask()
    assert pump(10, lambda: opens(client))
    assert opens(client) == [
        {"t": "reach.open", "stream": 1, "pty": pty, "kind": "exec", "argv": ["uname", "-a"]}
    ]
    client.send_event({"t": "reach.result", "stream": 1, "ok": True})
    client.reach_frame(1, 0, b"Linux")
    client.reach_frame(1, protocol.FLAG_REACH_ERR, b"hm")
    client.send_event({"t": "reach.close", "stream": 1, "reason": "exit", "code": 5})
    assert pump(10, said.exists)
    assert said.read_bytes() == b'{"ok":true}\n\x01\0\0\0\x05Linux\x02\0\0\0\x02hm\x04\0\0\0\x01\x05'


def ask_for(go, **request):
    new = go.with_name("go.new")
    new.write_text(json.dumps({"v": 1, **request}))
    new.rename(go)


# A stand-in for `reachrun.py <config> -- <command>`: beside the command, the
# process in pasta's place (a session of its own with no terminal, which lives
# by a pipe) with the asker under it, or the asker in the command's.
SUPERVISOR = """
import subprocess, sys
at, asker = sys.argv[3:5]
if at == "holder":
    keep = "exec 3<&0; " + asker + " 3<&- & a=$!; read _ <&3; kill $a"
    subprocess.Popen(["sh", "-c", keep], start_new_session=True, stdin=subprocess.PIPE,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    asker = ":"
subprocess.run(["sh", "-c", asker + "; exec cat"])
"""
CONFIG = "/run/reach/a config.json"


@pytest.fixture
def launched(served, reach_socket, monkeypatch, tmp_path):
    """`launched(at)`: a session launched able to route, as far as its
    processes go, with an `ASKER` in the *at* place: "holder", or the
    session's own ("command"). (client, pty, what it was told)"""
    from collins import providers

    (tmp_path / "asker.py").write_text(ASKER)
    launcher = tmp_path / "reachrun.py"
    launcher.write_text(SUPERVISOR)
    monkeypatch.setattr(providers, "reachrun_path", lambda: str(launcher))
    said = tmp_path / "said"
    asker = f"{sys.executable} {tmp_path}/asker.py {reach_socket} {tmp_path}/go {said}"

    def launch(at):
        shell = tmp_path / "shell"
        shell.write_text(f"#!/bin/sh\n{sys.executable} {launcher} '{CONFIG}' -- {at} '{asker}'\nexec cat\n")
        shell.chmod(0o755)
        monkeypatch.setenv("SHELL", str(shell))
        client = served.client("laptop")
        pty = served.agent(client)
        session_of(served, pty).options = SessionOptions(reach=True, reach_config=CONFIG)
        return client, pty, said

    return launch


def test_the_holder_of_the_sessions_namespace_makes_it_ready(served, launched, tmp_path):
    client, pty, _said = launched("holder")
    offer(client, pty, routes=ROUTES)
    ask_for(tmp_path / "go", op="forwarder", pty=pty)
    sofar = tmp_path / "said.sofar"

    def lines():
        return sofar.read_bytes().splitlines() if sofar.exists() else []

    assert pump(10, lambda: len(lines()) == 2)
    assert lines() == [b'{"ok":true}', b'{"routes":["192.168.7.0/24"]}']
    ready = client.ends.of("reach", pty)[-1]
    assert ready["ready"] is True and ready["reason"] == ""
    offer(client, pty, routes=[])
    assert pump(10, lambda: len(lines()) == 3) and lines()[-1] == b'{"routes":[]}'
    served.core.force_close(pty)
    assert pump(10, lambda: not served.core.reach_server._forwarders)
    assert served.core.reach._forwarders == {}


@pytest.mark.parametrize("op", ["forwarder", "tcp"])
@pytest.mark.parametrize("why", ["the session's", "another launch's", "launched plainly"])
def test_no_other_program_of_a_ready_session_is_its_forwarder(served, launched, tmp_path, why, op):
    client, pty, said = launched("command" if why == "the session's" else "holder")
    session = session_of(served, pty)
    if why == "another launch's":
        session.options = SessionOptions(reach=True, reach_config="/run/reach/another.json")
    elif why == "launched plainly":
        session.options = SessionOptions()
    offer(client, pty)
    ask_for(tmp_path / "go", op=op, pty=pty, host="192.168.7.20", port=80)
    assert pump(10, said.exists)
    assert said.read_bytes() == b'{"ok":false,"reason":"error"}\n'
    assert client.ends.of("reach", pty)[-1]["ready"] is False and opens(client) == []


@pytest.mark.parametrize("op", ["forwarder", "tcp"])
def test_a_program_of_a_plain_session_is_no_forwarder_of_it(served, asking, tmp_path, op):
    client, pty, _ask, said = asking
    offer(client, pty)
    ask_for(tmp_path / "go", op=op, pty=pty, host="192.168.7.20", port=80)
    assert pump(10, said.exists)
    assert said.read_bytes() == b'{"ok":false,"reason":"error"}\n'
    assert client.ends.of("reach", pty)[-1]["ready"] is False and opens(client) == []


@pytest.mark.parametrize("op", ["forwarder", "tcp"])
def test_the_holder_of_one_session_is_no_forwarder_of_another(served, launched, tmp_path, monkeypatch, op):
    client, _pty, said = launched("holder")
    monkeypatch.setenv("SHELL", CAT)
    other = served.agent(client)
    session_of(served, other).options = SessionOptions(reach=True, reach_config=CONFIG)
    offer(client, other)
    ask_for(tmp_path / "go", op=op, pty=other, host="192.168.7.20", port=80)
    assert pump(10, said.exists)
    assert said.read_bytes() == b'{"ok":false,"reason":"error"}\n'
    assert client.ends.of("reach", other)[-1]["ready"] is False and opens(client) == []


def test_a_connection_of_the_session_is_dialled_by_its_client(served, launched, tmp_path):
    client, pty, said = launched("holder")
    offer(client, pty)
    ask_for(tmp_path / "go", op="tcp", pty=pty, host="192.168.7.20", port=8080)
    assert pump(10, lambda: opens(client))
    assert opens(client) == [
        {"t": "reach.open", "stream": 1, "pty": pty, "kind": "tcp", "host": "192.168.7.20", "port": 8080}
    ]
    client.send_event({"t": "reach.result", "stream": 1, "ok": True})
    client.reach_frame(1, 0, b"hello")
    client.send_event({"t": "reach.close", "stream": 1, "reason": "eof"})
    assert pump(10, said.exists)
    assert said.read_bytes() == b'{"ok":true}\nhello'


def test_a_panel_shell_has_no_forwarder(served, asking, tmp_path):
    client, _pty, _ask, said = asking
    ask_for(tmp_path / "go", op="forwarder", pty=served.shell(client))
    assert pump(10, said.exists)
    assert said.read_bytes() == b'{"ok":false,"reason":"error"}\n'


def test_the_session_is_told_what_is_lent_to_it(served, reach_socket):
    """The client_access tool, asked by a program under the session's pty:
    the relay's word for that pty, and nobody else's."""
    served.settings["mcp_tool_client_access"] = True
    client = served.client("laptop")
    pty, other = served.agent(client), served.agent(client)
    pids = {name: served.core.ptys.get(one).child_pid() for name, one in (("mine", pty), ("other", other))}

    def access(name="mine"):
        ok, text = served.core.tools.dispatch(pids[name], "client_access", {})
        assert ok, text
        return json.loads(text)

    nothing = {"network": False, "ready": False, "routes": [], "commands": False, "device": ""}
    assert access() == access("other") == nothing
    offer(client, pty, routes=[], exec_=True)
    assert access() == {**nothing, "commands": True, "device": "laptop"}
    assert access("other") == nothing
    served.settings["reach_exec"] = False
    assert access() == nothing


def test_a_program_of_no_session_is_refused(served, reach_socket):
    """This process: not under any pty of the service's, though a session
    of its own user has a client serving commands."""
    client = served.client("laptop")
    pty = served.agent(client)
    offer(client, pty, routes=[], exec_=True)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(reach_socket)
        sock.sendall(json.dumps({"v": 1, "op": "exec", "argv": ["true"], "pty": pty}).encode() + b"\n")
        sock.setblocking(False)
        got = []

        def answered():
            try:
                got.append(sock.recv(4096))
            except BlockingIOError:
                return False
            return True

        assert pump(5, answered)
    assert got == [b'{"ok":false,"reason":"session"}\n'] and opens(client) == []


@pytest.mark.parametrize("stop", ["shutdown", "suspend"])
def test_the_streams_end_before_the_socket_goes(served, asking, reach_socket, monkeypatch, stop):
    client, _pty, ask, _said = asking
    ask()
    assert pump(10, lambda: opens(client))
    client.send_event({"t": "reach.result", "stream": 1, "ok": True})
    assert served.core.reach.stream_count() == 1
    seen = []
    server = served.core.reach_server
    real = server.stop
    monkeypatch.setattr(
        server, "stop",
        lambda: seen.append((served.core.reach.stream_count(), os.path.exists(reach_socket))) or real(),
    )  # fmt: skip
    getattr(served.core, stop)()
    assert seen == [(0, True)]
    assert not os.path.exists(reach_socket) and served.core.reach_server is None
    served.core._stop_services()  # and a second stop finds nothing to do


def test_a_socket_that_cannot_be_bound_costs_nothing_else(served, monkeypatch, tmp_path, caplog):
    blocked = tmp_path / "file"
    blocked.write_text("not a directory")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(blocked))
    served.core.start_tools()
    with caplog.at_level("ERROR", logger="collins.service.core"):
        assert served.core.start_reach(APP) is False
    assert "client reach socket unavailable" in caplog.text
    assert served.core.reach_server is None
    client = served.client("laptop")
    pty = served.agent(client)
    assert client.ends.of("reach", pty)
    served.core._stop_services()


def test_a_kernel_that_cannot_pin_serves_no_commands(served, monkeypatch, tmp_path, caplog):
    """D26: no hello lists `reach-exec`, no socket is bound, and a command
    asked for all the same is refused, whatever the setting says."""
    from collins.api.server import ApiServer

    core = served.core
    api = ApiServer(core, str(tmp_path / "api.sock"))
    assert core.reach_exec_allowed() is True and protocol.CAP_REACH_EXEC in api._caps()
    monkeypatch.setattr(reachserver, "pins_callers", lambda: False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    core.start_tools()
    assert core.reach_exec_allowed() is False and served.settings.get("reach_exec", True) is True
    with caplog.at_level("WARNING", logger="collins.service.core"):
        assert core.start_reach(APP) is False
    assert [entry.levelname for entry in caplog.records] == ["WARNING"] and "Linux 6.5" in caplog.text
    assert core.reach_server is None and not os.path.exists(mcptools.reach_socket_path(APP))
    caps = api._caps()
    assert protocol.CAP_REACH in caps and protocol.CAP_REACH_EXEC not in caps
    client = served.client("laptop")
    pty = served.agent(client)
    offer(client, pty, routes=[], exec_=True)
    end = reach.BufferEnd()
    core.reach.open_exec(pty, ["true"], end)
    assert end.reason == "disabled" and opens(client) == []


# ---- whose program it is (client-reach §3.5.4, "The caller") -------------------------

SID = "1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"


def panel(served, client, handle=None, history=None):
    """What a tab's panel shell asks for (terminal.PanelTerminal): a shell
    naming its session by *handle* and its scrollback's file by *history*."""
    request = {"t": "spawn", "kind": "shell", "cwd": str(served.tmp_path), "cols": 80, "rows": 24}
    if handle:
        request["handle"] = handle
    if history:
        request["history"] = history
    return client.request(request)["pty"]


def handle_of(served, agent):
    return served.core.sessions[agent].handle


def caller(core, pty):
    """The agent pty a program in *pty* is found to act for."""
    return core._reach_caller(core.ptys.get(pty).child_pid())


def asked(core, pty):
    """What a command asked for from *pty*'s program comes to: its end."""
    end = reach.BufferEnd()
    core.reach.open_exec(caller(core, pty), ["id"], end)
    return end


def test_an_origins_shell_is_the_origins_with_its_fork_running(served):
    """A fork runs beside its origin under the origin's id until it has one
    of its own: each one's shells are its own, and a command goes where the
    caller's own session was lent one."""
    core = served.core
    core.start_tools()
    a, b = served.client("laptop-A"), served.client("laptop-B")
    fork = served.agent(a, session=SID, fork=True)  # opened first
    origin = served.agent(b, session=SID)
    assert core.sessions[fork].session.session_id == core.sessions[origin].session.session_id == SID
    origins = panel(served, b, handle_of(served, origin), SID)
    forks = panel(served, a, handle_of(served, fork))
    assert caller(core, origins) == origin and caller(core, forks) == fork
    offer(a, fork, routes=[], exec_=True)
    assert asked(core, origins).reason == "disabled"
    assert opens(a) == [] and opens(b) == []
    asked(core, forks)
    assert [event["pty"] for event in opens(a)] == [fork] and opens(b) == []
    # And the other way round.
    offer(a, fork, routes=[], exec_=False)
    offer(b, origin, routes=[], exec_=True)
    assert asked(core, forks).reason == "disabled"
    assert len(opens(a)) == 1 and opens(b) == []
    asked(core, origins)
    assert [event["pty"] for event in opens(b)] == [origin] and len(opens(a)) == 1


def test_a_forks_tool_shell_is_the_forks(served):
    core = served.core
    core.start_tools()
    client = served.client("laptop")
    origin = served.agent(client, session=SID)
    fork = served.agent(client, session=SID, fork=True)
    for agent in (fork, origin):
        shell = core._spawn_tool_shell(core.sessions[agent].session, False)
        assert caller(core, shell) == agent
        assert core.ptys.get(shell).handle == handle_of(served, agent)


def test_a_forks_and_an_unresolved_sessions_shells_are_owned(served):
    core = served.core
    core.start_tools()
    client = served.client("laptop")
    fork = served.agent(client, session=SID, fork=True)
    fresh = served.agent(client)
    assert core.sessions[fresh].session.session_id is None
    for agent in (fork, fresh):
        assert caller(core, panel(served, client, handle_of(served, agent))) == agent
        assert caller(core, agent) == agent


def test_a_shell_with_no_handle_has_no_owner(served):
    core = served.core
    core.start_tools()
    client = served.client("laptop")
    served.agent(client, session=SID)
    for shell in (panel(served, client, history=SID), panel(served, client, "s-00000000-1", SID)):
        assert "owner" not in core.ptys.get(shell).row()
        assert caller(core, shell) is None


def test_panel_key_names_and_renames_the_owner(served, monkeypatch):
    core = served.core
    core.start_tools()
    rows = {}
    monkeypatch.setattr(core.ptys, "_record", rows.__setitem__)
    client = served.client("laptop")
    one, two = served.agent(client, session=SID), served.agent(client)
    shell = panel(served, client)
    assert "owner" not in rows[shell]

    def key(**fields):
        client.request({"t": "panel.key", "pty": shell, "history": SID, **fields})
        assert rows[shell].get("owner") == core.ptys.get(shell).owner
        return caller(core, shell)

    assert key(handle=handle_of(served, one)) == one and rows[shell]["owner"] == one
    assert key(handle=handle_of(served, two)) == two and rows[shell]["owner"] == two
    assert key() == two  # no handle: it stays
    assert key(handle="s-00000000-1") is None and "owner" not in rows[shell]
    # A page of the first's dragged into the dock of a tab whose session is
    # not known here: nobody's, and not still the first's, which is live.
    assert key(handle=handle_of(served, one)) == one
    assert key(handle="s-ffffffff-9") is None
    assert core._session_of_pty(one) is not None


def test_a_shell_whose_agent_pty_is_gone_is_nobodys(served):
    core = served.core
    core.start_tools()
    client = served.client("laptop")
    agent = served.agent(client, session=SID)
    handle = handle_of(served, agent)
    shell = panel(served, client, handle, SID)
    client.request({"t": "close", "pty": agent, "mode": "kill"})
    assert pump(5, lambda: agent not in core.ptys.ptys)
    assert caller(core, shell) is None
    # The tab goes on in a new pty, and names its shell to it.
    again = served.agent(client, session=SID)
    assert caller(core, shell) is None
    client.request({"t": "panel.key", "pty": shell, "history": SID, "handle": handle})
    assert caller(core, shell) is None  # the old session's handle
    client.request({"t": "panel.key", "pty": shell, "history": SID, "handle": handle_of(served, again)})
    assert caller(core, shell) == again


def test_an_adopted_shell_keeps_its_owner(served, tmp_path):
    """The service restarts under a fork, its origin and a shell of each:
    the rows and the masters go to a fresh core, which has no `fork` flag to
    go by."""
    old = served.core
    client = served.client("laptop")
    fork = served.agent(client, session=SID, fork=True)
    origin = served.agent(client, session=SID)
    forks = panel(served, client, handle_of(served, fork))
    origins = panel(served, client, handle_of(served, origin), SID)
    odd = {panel(served, client, history=SID): owner for owner in (None, True, "1", 0, -1, 1.0)}
    rows = json.loads(json.dumps(old.ptys.rows()))  # as state.json gives them back
    for pty, owner in odd.items():
        rows[str(pty)]["owner"] = owner
    assert rows[str(forks)]["owner"] == fork and rows[str(origins)]["owner"] == origin
    del rows[str(next(iter(odd)))]["owner"]  # an older build's
    held = {pty: (os.dup(old.ptys.get(pty).master), old.ptys.get(pty).pid) for pty in old.ptys.ptys}
    handles = {record.handle for record in old.sessions.values()}
    old.ptys.suspend()
    fresh = ServiceCore(state_dir=tmp_path / "pty-2", get_setting=lambda key: False)
    try:
        fresh.start_tools()
        for pty, (master, pid) in held.items():
            adopted = fresh.ptys.adopt(pty, master, pid, rows[str(pty)])
            if adopted.kind == "agent":
                fresh.adopt_session(adopted)
        assert not fresh.sessions[fork].session.fork
        assert caller(fresh, forks) == fork and caller(fresh, origins) == origin
        for pty in odd:
            assert fresh.ptys.get(pty).owner is None and caller(fresh, pty) is None
        # A handle a window kept from the last service names nobody here.
        assert not handles & {record.handle for record in fresh.sessions.values()}
        assert [fresh._owner_of(handle) for handle in handles] == [None, None]
    finally:
        fresh.shutdown()
        for _master, pid in held.values():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        pump(0.3)


# ---- a panel shell in its session's network (client-network-terminals) ----------------


@pytest.fixture
def sleeper():
    """Makes processes to stand in a holder's place; they end with the test."""
    children = []

    def start():
        children.append(subprocess.Popen(["sleep", "60"]))
        return children[-1]

    yield start
    for child in children:
        child.kill()
        child.wait()


def began(pid):
    return core_mod.proctree.process_start_time(pid)


def registered(process):
    """A forwarder that registered from *process*."""
    return types.SimpleNamespace(set_routes=lambda routes: None, pid=process.pid)


@pytest.fixture
def lent(able, places, sleeper, monkeypatch):
    """`able`, with a session on a client's network and lent it. Nothing here
    has a namespace: the line a joined shell is started with is kept, and a
    `cat` started in its place."""
    able.settings.update({"session_env": ["OWN=yes"], "reach_session_env": ["NET=lent"]})
    able.window = able.client("laptop")
    able.holder = sleeper()
    able.session = able.agent(able.window, reach=True)
    able.core._reach_forwarder(able.session, registered(able.holder))
    offer(able.window, able.session)
    assert able.core.reach.snapshot(able.session)["ready"]
    able.lines, able.forks = [], []
    spawn = able.core.ptys.spawn

    def spawned(kind, argv, cwd, env, *args, **kwargs):
        able.forks.append((list(argv), dict(env)))
        if "--join" in argv:
            argv = [CAT]
        return spawn(kind, argv, cwd, env, *args, **kwargs)

    monkeypatch.setattr(able.core.ptys, "spawn", spawned)
    return able


def network_shell(served, client=None, agent=None, **fields):
    """The reply to a shell asked for in the network of *agent*'s session."""
    request = {"t": "spawn", "kind": "shell", "cwd": str(served.tmp_path), "cols": 80, "rows": 24}
    handle = handle_of(served, served.session if agent is None else agent)
    return (client or served.window).request({**request, "reach": True, "handle": handle, **fields})


def refused_shell(served, **fields):
    with pytest.raises(loopback.RequestRefused) as refused:
        network_shell(served, **fields)
    assert refused.value.error == protocol.ERROR_REFUSED
    return refused.value.msgid, refused.value.details


def test_a_shell_is_started_in_its_sessions_network(lent):
    """The launcher's line on the agent's own config and holder, the session's
    variables with a client's network's among them, a row that says which
    launch, and a reply that says what it is."""
    reply = network_shell(lent)
    shell = lent.core.ptys.get(reply["pty"])
    config = session_of(lent, lent.session).options.reach_config
    pid, start = lent.holder.pid, began(lent.holder.pid)
    argv, env = lent.forks[-1]
    assert argv == [sys.executable, reachrun.__file__, "--join", config, str(pid), str(start), "--", CAT]
    assert (env["OWN"], env["NET"]) == ("yes", "lent")
    assert reply["reach"] == "joined" and shell.reach_fact == "joined"
    assert shell.reach == {"pty": lent.session, "pid": pid, "start": start} and shell.owner == lent.session
    row = lent.core.ptys.rows()[shell.id]
    assert row["reach"] == shell.reach and row["owner"] == lent.session
    # And wherever a client reads of it.
    attached = lent.window.request({"t": "attach", "pty": shell.id, "cols": 80, "rows": 24})
    assert attached["reach"] == "joined"
    assert {event["reach"] for event in lent.window.ends.of("pty", shell.id)} == {"joined"}
    assert lent.window.request({"t": "pty.info", "pty": shell.id})["reach"] == "joined"
    entries = lent.window.request({"t": "panel.list", "pty": lent.session})["shells"]
    assert [(entry["pty"], entry["reach"]) for entry in entries] == [(shell.id, "joined")]


def test_its_variables_are_a_client_networks_whatever_the_session_stands_at(lent, monkeypatch):
    """`_env_ready` goes by the moment, and this shell by what it is."""
    monkeypatch.setattr(lent.core, "_env_ready", lambda _record: False)
    panel(lent, lent.window, handle_of(lent, lent.session))
    assert "NET" not in lent.forks[-1][1]
    network_shell(lent)
    assert lent.forks[-1][1]["NET"] == "lent"


def test_an_ordinary_shell_is_what_it_was(lent):
    """R-e: its argv and its environment are byte for byte an ordinary spawn's,
    in a session that has a network, with one joined beside it or none, and
    whether it leaves the field out or says no."""
    spawn = lent.core.ptys.spawn
    handle = handle_of(lent, lent.session)
    env = lent.core._spawn_env(
        sandboxed=False, extra=lent.core._session_env(lent.core.sessions[lent.session])
    )
    request = {"t": "spawn", "kind": "shell", "cwd": str(lent.tmp_path), "cols": 80, "rows": 24}
    alone = lent.window.request({**request, "handle": handle})
    network_shell(lent)
    beside = lent.window.request({**request, "handle": handle, "reach": False})
    after = lent.window.request({**request, "handle": handle})
    assert lent.core.ptys.spawn is spawn
    plain = [lent.forks[n] for n in (0, 2, 3)]
    assert plain == [([CAT], env)] * 3
    nobodys = lent.window.request(request)
    assert lent.forks[4] == ([CAT], lent.core._spawn_env(sandboxed=False, extra=lent.core._session_env(None)))
    for reply in (alone, beside, after, nobodys):
        assert "reach" not in reply
        shell = lent.core.ptys.get(reply["pty"])
        assert shell.reach is None and shell.reach_fact is None and "reach" not in shell.row()
        assert "reach" not in lent.window.request({"t": "attach", "pty": shell.id, "cols": 80, "rows": 24})
        assert all("reach" not in event for event in lent.window.ends.of("pty", shell.id))
        assert "reach" not in lent.window.request({"t": "pty.info", "pty": shell.id})
    entries = lent.window.request({"t": "panel.list", "pty": lent.session})["shells"]
    assert ["reach" in entry for entry in entries] == [False, True, False, False]


NOT_READY = reach.REACH_SHELL_NOT_READY_MSGID


def it_has_gone(served):
    served.holder.kill()
    served.holder.wait()


def it_is_a_zombie(served):
    """Over, and not reaped: pasta's to do, which may be stopped or hung."""
    pid = served.holder.pid
    served.holder.kill()
    assert pump(5, lambda: began(pid) is None) and os.path.exists(f"/proc/{pid}/stat")


def not_to_be_told(served):
    """The process that registered is not seen in the holder's place, neither
    then nor when a shell is asked for."""
    served.core._reach_holder = lambda *_args: False
    served.core._reach_forwarder(served.session, registered(served.holder))
    assert served.core._reach_holders == {} and served.core.reach.has_forwarder(served.session)


REFUSED = {
    "in a sandbox": (lambda s: None, {"sandbox": True}, reach.REACH_SHELL_SANDBOX_MSGID, {}),
    "of a session that is not there": (
        lambda s: None, {"handle": "nobody"}, reach.REACH_SHELL_SESSION_MSGID, {},
    ),
    "with its forwarder gone": (
        lambda s: s.core._reach_forwarder(s.session, None), {}, NOT_READY, {"reason": "off"},
    ),
    # (`ready` still, as the event says: there is no reason to give.)
    "with its holder gone": (it_has_gone, {}, NOT_READY, {}),
    "with its holder a zombie": (it_is_a_zombie, {}, NOT_READY, {}),
    "with its holder not to be told": (not_to_be_told, {}, NOT_READY, {}),
    "with no config": (
        lambda s: setattr(
            session_of(s, s.session), "options", replace(session_of(s, s.session).options, reach_config="")
        ),
        {}, NOT_READY, {},
    ),
    "with nobody lending it one": (
        lambda s: offer(s.window, s.session, []), {}, reach.REACH_SHELL_NOT_LENT_MSGID, {},
    ),
    "lent by a client that can't serve": (
        lambda s: s.window.close_reach(), {}, reach.REACH_SHELL_NOT_LENT_MSGID, {},
    ),
}  # fmt: skip


@pytest.mark.parametrize("why", REFUSED)
def test_a_shell_that_cannot_be_in_the_network_is_refused(lent, why):
    """R-a, before anything of it is made: no process, no row, no number of a
    pty and no history file's number taken."""
    happens, fields, msgid, args = REFUSED[why]
    happens(lent)
    rows, following = lent.core.ptys.rows(), lent.core.ptys._next_id
    assert refused_shell(lent, **fields) == (msgid, args)
    assert lent.forks == []
    assert (lent.core.ptys.rows(), lent.core.ptys._next_id) == (rows, following)
    assert lent.core._reach_shells_poll == 0


@pytest.mark.parametrize("why", ["not in its place", "not read", "its number another's"])
def test_a_holder_that_could_not_be_told_is_asked_for_again(lent, monkeypatch, why):
    """The forwarder is there and registers no second time, so the next shell
    asks who it is: once the look works, the shell joins and it is known."""
    core, session, holder = lent.core, lent.session, lent.holder
    held = (holder.pid, began(holder.pid))
    if why == "its number another's":
        core._reach_holders[session] = (holder.pid, held[1] - 1)
    else:
        with monkeypatch.context() as patched:
            if why == "not read":
                patched.setattr(core_mod.proctree, "process_start_time", lambda _pid: None)
            else:
                patched.setattr(core, "_reach_holder", lambda *_args: False)
            core._reach_forwarder(session, registered(holder))
            assert core._reach_holders == {} and core.reach.snapshot(session)["ready"]
            assert refused_shell(lent) == (NOT_READY, {}) and lent.forks == []
            assert core._reach_holders == {}
    reply = network_shell(lent)
    assert reply["reach"] == "joined" and core._reach_holders == {session: held}
    assert core.ptys.get(reply["pty"]).reach == {"pty": session, "pid": held[0], "start": held[1]}


def test_asking_again_goes_by_the_forwarder_that_is_there(lent, sleeper):
    """The one before it is not found again, nor is the debug API's stand-in,
    which is no process, asked: a holder named beside it stays."""
    core, session, late = lent.core, lent.session, sleeper()
    core._reach_forwarder(session, registered(late))
    core._reach_holders[session] = (lent.holder.pid, began(lent.holder.pid) - 1)
    network_shell(lent)
    assert core._reach_holders == {session: (late.pid, began(late.pid))}
    core.debug_reach_forwarder(session)
    core.debug_reach_holder(session, lent.holder.pid)
    network_shell(lent)
    assert core._reach_holders == {session: (lent.holder.pid, began(lent.holder.pid))}
    kept = dict(core._reach_holders)
    it_has_gone(lent)
    assert refused_shell(lent) == (NOT_READY, {}) and core._reach_holders == kept


def test_a_shell_asked_for_with_no_handle_at_all_is_refused(lent):
    request = {"t": "spawn", "kind": "shell", "cwd": str(lent.tmp_path), "reach": True}
    with pytest.raises(loopback.RequestRefused) as refused:
        lent.window.request(request)
    assert refused.value.msgid == reach.REACH_SHELL_SESSION_MSGID and lent.forks == []


def test_a_session_on_its_way_says_so_in_the_refusal(able, places, sleeper):
    window = able.client("laptop")
    able.session = able.agent(window, reach=True)
    able.window = window
    offer(window, able.session)
    assert refused_shell(able) == (NOT_READY, {"reason": "starting"})
    running(able, able.session)
    able.core._reach_forwarder(able.session, registered(sleeper()))
    able.core._reach_forwarder(able.session, None)  # as its *Restart* begins
    assert refused_shell(able) == (NOT_READY, {"reason": "starting"})
    plain = able.agent(window)
    offer(window, plain)
    assert refused_shell(able, agent=plain) == (NOT_READY, {"reason": "off"})


def test_what_fails_between_the_ask_and_the_fork_starts_nothing(lent, monkeypatch):
    """The holder forgotten, the line not made: an error, never a shell."""
    monkeypatch.setattr(lent.core, "_reach_shell_refused", lambda _message, _owner: None)
    lent.core._reach_holders.clear()
    with pytest.raises(Exception):  # noqa: B017 - whatever it is
        network_shell(lent)
    assert lent.forks == []


def test_the_holder_is_the_forwarder_found_in_its_place_after_its_start_was_read(
    able, places, sleeper, monkeypatch
):
    client = able.client("laptop")
    pty = able.agent(client, reach=True)
    order, read = [], core_mod.proctree.process_start_time

    def process_start_time(pid):
        order.append("start")
        return read(pid)

    held = able.core._reach_holder
    monkeypatch.setattr(core_mod.proctree, "process_start_time", process_start_time)
    monkeypatch.setattr(able.core, "_reach_holder", lambda *args: order.append("place") or held(*args))
    first, second = sleeper(), sleeper()
    able.core._reach_forwarder(pty, registered(first))
    assert order == ["start", "place"]
    assert able.core._reach_holders == {pty: (first.pid, read(first.pid))}
    assert able.core._reach_holder_alive(pty) == (first.pid, read(first.pid))
    # Its connection gone, the process is still what it was: a service that
    # restarts, or a control connection that dropped, ends no namespace.
    able.core._reach_forwarder(pty, None)
    assert able.core._reach_holder_alive(pty) == (first.pid, read(first.pid))
    # The next launch's.
    able.core._reach_forwarder(pty, registered(second))
    assert able.core._reach_holder_alive(pty) == (second.pid, read(second.pid))
    second.kill()
    second.wait()
    assert able.core._reach_holder_alive(pty) is None
    able.core.force_close(pty)
    assert pump(10, lambda: pty not in able.core.ptys.ptys) and able.core._reach_holders == {}


@pytest.mark.parametrize("why", ["it is not in the place", "it has gone"])
def test_a_forwarder_that_is_not_the_holder_is_not_joined_nor_the_one_before(
    able, places, sleeper, monkeypatch, why
):
    client = able.client("laptop")
    pty = able.agent(client, reach=True)
    able.core._reach_forwarder(pty, registered(sleeper()))
    assert able.core._reach_holder_alive(pty)
    late = sleeper()
    if why == "it has gone":
        late.kill()
        late.wait()
    else:
        monkeypatch.setattr(core_mod.proctree, "is_reach_holder", lambda *_args: False)
    able.core._reach_forwarder(pty, registered(late))
    assert able.core._reach_holders == {} and able.core._reach_holder_alive(pty) is None


def ended(client, pty):
    """The `reach` of each `pty` event *client* had of *pty*, as it moved."""
    said = []
    for event in client.ends.of("pty", pty):
        if event.get("reach") != (said[-1] if said else None):
            said.append(event.get("reach"))
    return said


@pytest.mark.parametrize("told_by", ["forwarder", "look again", "poll", "exit"])
def test_a_shells_network_is_over_when_its_holder_is_gone(lent, sleeper, monkeypatch, told_by):
    """Told at once when the forwarder's connection goes or the agent's pty
    does, and otherwise by the poll: once, to who shows it, in its row and for
    good."""
    monkeypatch.setattr(core_mod, "PROCESS_POLL_MS", 60 if told_by == "poll" else 60_000)
    monkeypatch.setattr(core_mod, "REACH_SHELLS_AGAIN_MS", 60 if told_by == "look again" else 60_000)
    shell, untold = network_shell(lent)["pty"], network_shell(lent)["pty"]
    start = began(lent.holder.pid)
    plain = panel(lent, lent.window, handle_of(lent, lent.session))
    for pty in (shell, plain):
        lent.window.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    core, written = lent.core, []
    monkeypatch.setattr(core.ptys, "_record", lambda pty, row: written.append((pty, row.get("reach"))))
    if told_by == "forwarder":
        core._reach_forwarder(lent.session, None)  # the connection alone ends nothing
        assert core.ptys.get(shell).reach_fact == "joined"
        core._reach_forwarder(lent.session, registered(lent.holder))
    if told_by == "look again":
        core._reach_forwarder(lent.session, None)  # before its process has gone
    it_has_gone(lent)
    assert core.ptys.get(shell).reach_fact == "joined"
    if told_by == "forwarder":
        core._reach_forwarder(lent.session, None)
    elif told_by == "exit":
        core.force_close(lent.session)
    assert pump(5, lambda: core.ptys.get(shell).reach_fact == "ended")
    assert ended(lent.window, shell) == ["joined", "ended"]
    launch = {"pty": lent.session, "pid": lent.holder.pid, "start": start}
    assert core.ptys.get(shell).reach == core.ptys.get(untold).reach == launch
    assert {(pty, row["ended"]) for pty, row in written if row} == {(shell, True), (untold, True)}
    assert all(row == {**launch, "ended": True} for pty, row in written if row)
    assert ended(lent.window, plain) == []
    # The shells go on; and what comes next moves nothing about them.
    for pty in (shell, untold, plain):
        assert core.ptys.get(pty).child_pid() and not core.ptys.get(pty)._finished
    told = len(lent.window.ends.of("pty", shell))
    if told_by != "exit":
        core._reach_forwarder(lent.session, registered(sleeper()))  # the next launch's
        core._reach_shells_look()
    core.ptys.set_reach_ended(core.ptys.get(shell))
    assert core.ptys.get(shell).reach_fact == "ended"
    assert len(lent.window.ends.of("pty", shell)) == told
    assert lent.window.request({"t": "attach", "pty": untold, "cols": 80, "rows": 24})["reach"] == "ended"
    if told_by == "poll":
        assert pump(5, lambda: core._reach_shells_poll == 0)  # with none left to look at


@pytest.mark.parametrize("failure", [OSError(errno.EMFILE, "no descriptor left"), None])
def test_a_look_that_cannot_read_the_holder_ends_nothing(lent, monkeypatch, failure):
    """`ended` is never taken back, so it takes a holder seen to be gone: a
    shell whose holder could not be read is `joined` still, and looked at
    again."""
    monkeypatch.setattr(core_mod, "PROCESS_POLL_MS", 60)
    core, stat = lent.core, f"/proc/{lent.holder.pid}/stat"
    shell = core.ptys.get(network_shell(lent)["pty"])
    lent.window.request({"t": "attach", "pty": shell.id, "cols": 80, "rows": 24})
    row, looked = dict(core.ptys.rows()[shell.id]), []

    def opened(path, *args, _open=open, **kwargs):
        if path != stat:
            return _open(path, *args, **kwargs)
        looked.append(path)
        if failure is not None:
            raise failure
        return io.BytesIO(b"what no kernel writes")

    with monkeypatch.context() as patched:
        patched.setattr("builtins.open", opened)
        core._reach_shells_soon()
        assert pump(5, lambda: len(looked) > 3)  # now, and by the timer
        assert core._reach_holder_alive(lent.session) is None  # in doubt, none is started
    assert shell.reach_fact == "joined" and core._reach_shells_poll
    assert core.ptys.rows()[shell.id] == row and ended(lent.window, shell.id) == ["joined"]
    it_has_gone(lent)
    assert pump(5, lambda: shell.reach_fact == "ended")
    assert ended(lent.window, shell.id) == ["joined", "ended"]


def test_a_holder_that_only_waits_to_be_reaped_ends_the_shells(lent):
    shell = lent.core.ptys.get(network_shell(lent)["pty"])
    lent.core._reach_shells_look()
    assert shell.reach_fact == "joined"
    it_is_a_zombie(lent)
    lent.core._reach_shells_look()
    assert shell.reach_fact == "ended" and os.path.exists(f"/proc/{lent.holder.pid}/stat")


def test_nothing_is_looked_at_with_no_shell_in_a_network(lent):
    panel(lent, lent.window, handle_of(lent, lent.session))
    lent.core._reach_forwarder(lent.session, None)
    assert (lent.core._reach_shells_poll, lent.core._reach_shells_again) == (0, 0)
    lent.core._reach_forwarder(lent.session, registered(lent.holder))
    network_shell(lent)
    lent.core._reach_forwarder(lent.session, None)
    assert lent.core._reach_shells_poll and lent.core._reach_shells_again
    lent.core._stop_services()
    assert (lent.core._reach_shells_poll, lent.core._reach_shells_again) == (0, 0)


def test_the_debug_api_names_a_holder(lent, sleeper):
    other = sleeper()
    lent.core.debug_reach_holder(lent.session, other.pid)
    assert lent.core._reach_holder_alive(lent.session) == (other.pid, began(other.pid))
    lent.core.debug_reach_forwarder(lent.session)  # no process: the holder stays
    assert lent.core._reach_holder_alive(lent.session) == (other.pid, began(other.pid))
    other.kill()
    other.wait()
    for pty, pid in ((lent.session, other.pid), (4242, lent.holder.pid)):
        with pytest.raises(KeyError):
            lent.core.debug_reach_holder(pty, pid)


def test_an_adopted_shell_is_in_the_network_it_was_in(lent, sleeper, tmp_path):
    """The next service, by the row: joined while its holder lives, ended when
    that went while no service ran, and ended where the row can't say."""
    old, client = lent.core, lent.window
    other = sleeper()
    dead = {"pid": other.pid, "start": began(other.pid)}
    other.kill()
    other.wait()
    named = {"pty": lent.session, "pid": lent.holder.pid, "start": began(lent.holder.pid)}
    values = {
        "good": named,
        "over": {**named, "ended": True},
        "dead": {**named, **dead},
        "recycled": {**named, "start": named["start"] + 1},
        "none": None, "no dict": "joined", "short": {"pty": 1, "pid": 2},
        "zero": {**named, "pid": 0}, "true": {**named, "start": True},
        "text": {**named, "pid": str(named["pid"])},
        "ended how": {**named, "ended": "yes"}, "not ended": {**named, "ended": False},
    }  # fmt: skip
    shells = {name: network_shell(lent)["pty"] for name in values}
    plain = panel(lent, client, handle_of(lent, lent.session))
    rows = json.loads(json.dumps(old.ptys.rows()))
    for name, value in values.items():
        rows[str(shells[name])]["reach"] = value
    held = {pty: (os.dup(old.ptys.get(pty).master), old.ptys.get(pty).pid) for pty in old.ptys.ptys}
    old.ptys.suspend()
    fresh = ServiceCore(state=old.state, state_dir=tmp_path / "pty-2", app_id=APP)
    try:
        for pty, (master, pid) in held.items():
            adopted = fresh.ptys.adopt(pty, master, pid, rows[str(pty)])
            if adopted.kind == "agent":
                fresh.adopt_session(adopted)
        fresh._reach_shells_watch()  # as `adopt_ptys` ends
        facts = {name: fresh.ptys.get(pty).reach_fact for name, pty in shells.items()}
        assert facts == {name: "joined" if name == "good" else "ended" for name in values}
        for name in ("good", "over", "dead", "recycled"):
            kept = {key: value for key, value in values[name].items() if key != "ended"}
            assert fresh.ptys.get(shells[name]).reach == kept
        assert fresh.ptys.get(shells["none"]).reach == {}
        assert fresh.ptys.get(plain).reach is None and fresh.ptys.get(plain).reach_fact is None
        # A row that can't say comes back as one that can't, in the next service too.
        for name, pty in shells.items():
            row = json.loads(json.dumps(fresh.ptys.get(pty).row()))["reach"]
            assert core_mod.ptyserver._reach_of_row(row)[1] is (name != "good")
        # The one that is in it is looked at from here on, its holder being
        # known by the row: the service has not heard from a forwarder yet.
        assert fresh._reach_shells_poll and fresh._reach_holders == {}
        it_has_gone(lent)
        fresh._reach_shells_soon()
        assert fresh.ptys.get(shells["good"]).reach_fact == "ended"
    finally:
        fresh.shutdown()
        for _master, pid in held.values():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        pump(0.3)


# Connects, and once its input closes is gone, a child of its own keeping the
# connection: that one asks when *go* is there, and leaves the answer in *said*.
LEAVER = """
import os, socket, sys, time
path, go, said = sys.argv[1:4]
s = socket.socket(socket.AF_UNIX)
s.connect(path)
sys.stdin.read()
if os.fork():
    os._exit(0)
while not os.path.exists(go):
    time.sleep(0.01)
s.sendall(b'{"v":1,"op":"exec","argv":["true"]}\\n')
got = s.recv(4096)
with open(said + ".new", "wb") as fh:
    fh.write(got)
os.rename(said + ".new", said)
"""


@pytest.mark.skipif(not REAL_PINS_CALLERS(), reason="this kernel has no SO_PEERPIDFD")
def test_a_real_caller_is_pinned(served, asking, reach_socket, monkeypatch, tmp_path):
    client, pty, ask, said = asking
    server = served.core.reach_server
    peers, looked_up = [], []
    peer_of = server._peer_of
    monkeypatch.setattr(server, "_peer_of", lambda connection: peers.append(peer_of(connection)) or peers[-1])
    ask()
    assert pump(10, lambda: opens(client))  # alive: found, and asked for
    assert peers[0][0] > 0 and peers[0][1] is not None
    # One that has left by its first line: were its pid another program's
    # of the session by then, it still is not that program.
    monkeypatch.setattr(server, "_find_pty", lambda pid: looked_up.append(pid) or pty)
    go, answer = tmp_path / "go-2", tmp_path / "said-2"
    child = subprocess.Popen(
        [sys.executable, "-c", LEAVER, reach_socket, str(go), str(answer)], stdin=subprocess.PIPE
    )
    assert pump(10, lambda: len(peers) == 2)
    child.stdin.close()
    child.wait(10)
    go.touch()
    assert pump(10, answer.exists)
    assert answer.read_bytes() == b'{"ok":false,"reason":"session"}\n'
    assert looked_up == [child.pid] == [peers[1][0]] and len(opens(client)) == 1
