# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The API server (collins.api.server, spec §3.20): a real `Soup.Server` on
a scratch socket driven by a raw libsoup client on the one GLib loop, no
subprocess, no thread. The hello window, `sequence` before hello, the
local proof right and wrong, an oversized text payload refused with the
connection kept, the ack accounting reported to the pty server, and the
sync channel's requests answered on it while the subscription's events
land on the primary."""

import json
import os
import time

import gi
import pytest

gi.require_version("Soup", "3.0")
import inproc  # noqa: E402,F401  (the harness; keeps the suite's import style)
from gi.repository import Gio, GLib, Soup  # noqa: E402

from collins.api import protocol  # noqa: E402
from collins.api import server as api_server  # noqa: E402
from collins.service.core import ServiceCore  # noqa: E402

CAT = "/bin/cat"


@pytest.fixture(autouse=True)
def a_kernel_that_pins(monkeypatch):
    """`reach-exec` listed whatever kernel the suite runs on."""
    monkeypatch.setattr("collins.service.reachserver.pins_callers", lambda: True)


def pump(seconds=0.5, until=None):
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        ctx.iteration(False)
        if until is not None and until():
            return True
        time.sleep(0.005)
    return until() if until is not None else True


class Raw:
    """A raw WebSocket client on the default context."""

    def __init__(self, path: str):
        self.ws = None
        self.error = None
        self.texts = []  # decoded text frames, in order
        self.frames = []  # (header, payload) of binary frames
        self.closed = False
        self._next = 1
        session = Soup.Session(remote_connectable=Gio.UnixSocketAddress.new(path))
        message = Soup.Message.new("GET", "ws://collins/api/ws")
        session.websocket_connect_async(message, None, None, GLib.PRIORITY_DEFAULT, None, self._connected)
        self._session = session
        assert pump(5, lambda: self.ws is not None or self.error is not None), "no connection"
        assert self.error is None, self.error

    def _connected(self, session, result):
        try:
            self.ws = session.websocket_connect_finish(result)
        except GLib.Error as err:
            self.error = err.message
            return
        self.ws.set_max_incoming_payload_size(protocol.MAX_INCOMING)
        self.ws.connect("message", self._on_message)
        self.ws.connect("closed", lambda *_: setattr(self, "closed", True))

    def _on_message(self, _ws, kind, data):
        payload = data.get_data() or b""
        if kind == Soup.WebsocketDataType.TEXT:
            self.texts.append(protocol.decode(payload))
        else:
            self.frames.append(protocol.unpack_frame(payload))

    def send(self, message: dict):
        self.ws.send_text(protocol.encode(message))

    def send_raw(self, text: str):
        self.ws.send_text(text)

    def send_binary(self, frame: bytes):
        self.ws.send_message(Soup.WebsocketDataType.BINARY, GLib.Bytes.new(frame))

    def request(self, message: dict, timeout=5.0) -> dict:
        message = dict(message)
        message["id"] = self._next
        self._next += 1
        self.send(message)
        reply = {}

        def arrived():
            for text in self.texts:
                if protocol.response_id(text) == message["id"]:
                    reply.update(text)
                    return True
            return False

        assert pump(timeout, arrived), f"no reply to {message['t']}"
        return reply

    def events(self, kind=None):
        return [t for t in self.texts if "t" in t and (kind is None or t["t"] == kind)]

    def hello(self, client_id="client-1", channel=None, **extra):
        message = {
            "t": "hello",
            "protocol": protocol.PROTOCOL,
            "min_protocol": protocol.MIN_PROTOCOL,
            "version": "0.0.0",
            "client_id": client_id,
            "device": "laptop",
            **extra,
        }
        if channel:
            message["channel"] = channel
        return self.request(message)

    def close(self):
        if self.ws is not None and self.ws.get_state() == Soup.WebsocketState.OPEN:
            self.ws.close(Soup.WebsocketCloseCode.NORMAL, None)
        pump(0.2)


@pytest.fixture
def served(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", CAT)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)
    server = api_server.ApiServer(core, "com.example.Api", debug=True)
    path = server.listen()
    yield server, path
    server.stop()
    core.shutdown()
    pump(0.3)


# -- hello ------------------------------------------------------------------------


def test_hello_answers_the_services_facts(served):
    server, path = served
    client = Raw(path)
    reply = client.hello()
    assert reply["ok"] and reply["protocol"] == protocol.PROTOCOL
    assert reply["min_protocol"] == protocol.MIN_PROTOCOL
    assert set(reply["caps"]) == protocol.CAPABILITIES - {protocol.CAP_WEB}  # no state, no web interface
    assert reply["implementation"] == "collins-service"
    assert reply["local_proof"] == {"path": server.proof_file, "length": 32}
    assert reply["service_id"] and reply["version"]
    assert "build" not in reply  # a service that knows no build names none
    assert "client-1" in server.clients and server.clients["client-1"].device == "laptop"
    client.close()
    assert pump(2, lambda: "client-1" not in server.clients)


def test_hello_names_the_build_the_service_knows(served):
    server, path = served
    server.build = "a" * 40 + ".dirty"
    client = Raw(path)
    reply = client.hello()
    assert reply["ok"] and reply["build"] == "a" * 40 + ".dirty"
    client.close()


def test_a_client_outside_the_window_is_refused_and_closed(served):
    _server, path = served
    client = Raw(path)
    reply = client.hello(protocol=99, min_protocol=99)
    assert reply["ok"] is False and reply["error"] == "protocol"
    assert reply["args"]["client"] == 99 and reply["args"]["service"] == protocol.PROTOCOL
    # The caps as the hello would list them: a client that cannot talk to this
    # server still reads what it is (the mismatch dialog's Restart Service, D5).
    assert protocol.CAP_INTERNAL in reply["args"]["caps"]  # ruling 18
    assert pump(2, lambda: client.closed)


def test_anything_before_hello_is_sequence(served):
    _server, path = served
    client = Raw(path)
    reply = client.request({"t": "service.status"})
    assert reply["ok"] is False and reply["error"] == "sequence"
    client.send({"t": "theme", "term": {"vte": 8400}})  # an event: dropped, no answer
    client.send_binary(protocol.pack_frame(protocol.TAG_INPUT, 0, 1, 0, b"x"))
    pump(0.2)
    assert reply == client.texts[-1]
    client.close()


# -- local ------------------------------------------------------------------------


def test_local_takes_the_proof_file_and_refuses_the_wrong_bytes(served):
    server, path = served
    client = Raw(path)
    client.hello()
    wrong = client.request({"t": "local", "proof": "ab" * 32})
    assert wrong["ok"] is False and wrong["error"] == "refused"
    assert server.clients["client-1"].local is False
    with open(server.proof_file, "rb") as fh:
        proof = fh.read().hex()
    right = client.request({"t": "local", "proof": proof})
    assert right["ok"] is True and server.clients["client-1"].local is True
    client.close()


# -- bounds -----------------------------------------------------------------------


def test_an_oversized_payload_is_refused_and_the_connection_kept(served):
    _server, path = served
    client = Raw(path)
    client.hello()
    pty = client.request({"t": "spawn", "kind": "shell", "cwd": "/tmp", "cols": 80, "rows": 24})["pty"]
    big = {"t": "paint", "id": 77, "pty": pty, "text": "x" * (2 * 1024 * 1024)}
    import json

    client.send_raw(json.dumps(big))  # protocol.encode would refuse it: a broken peer's frame
    assert pump(5, lambda: any(protocol.response_id(t) == 77 for t in client.texts))
    reply = [t for t in client.texts if protocol.response_id(t) == 77][0]
    assert reply["ok"] is False and reply["error"] == "invalid"
    assert not client.closed
    status = client.request({"t": "service.status"})
    assert status["ok"] and status["ptys"] == 1 and status["pid"] == os.getpid()
    client.close()


# -- flow control -----------------------------------------------------------------


def test_output_frames_carry_offsets_and_acks_reach_the_pty_server(served):
    server, path = served
    drained = []
    real = server.core.ptys.drained
    server.core.ptys.drained = lambda pty, sink, n: (drained.append((pty, n)), real(pty, sink, n))
    client = Raw(path)
    client.hello()
    pty = client.request({"t": "spawn", "kind": "shell", "cwd": "/tmp", "cols": 80, "rows": 24})["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert pump(2, lambda: any(h.flags & protocol.FLAG_REDRAW_END for h, _ in client.frames))
    client.send_binary(protocol.pack_frame(protocol.TAG_INPUT, 0, pty, 0, b"hello\r"))
    assert pump(3, lambda: b"hello" in b"".join(p for h, p in client.frames if h.flags == 0))
    live = [(h, p) for h, p in client.frames if h.flags == 0 and h.stream == pty]
    offsets = [h.offset for h, _ in live]
    assert offsets[0] == 0
    assert all(offsets[i + 1] == offsets[i] + len(live[i][1]) for i in range(len(live) - 1))
    fed = sum(len(p) for _, p in live)
    assert drained == []
    client.send({"t": "ack", "pty": pty, "offset": fed})
    assert pump(2, lambda: drained == [(pty, fed)])
    client.send({"t": "ack", "pty": pty, "offset": fed})  # a repeat covers nothing
    pump(0.2)
    assert drained == [(pty, fed)]
    client.close()


def test_the_sink_holds_output_past_the_window_until_acked(served, monkeypatch):
    server, path = served
    monkeypatch.setattr(protocol, "ACK_WINDOW", 64)
    client = Raw(path)
    client.hello()
    pty = client.request({"t": "spawn", "kind": "shell", "cwd": "/tmp", "cols": 200, "rows": 24})["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 200, "rows": 24})
    pump(0.3)
    sink = server.clients["client-1"].sink_for(pty)
    # The first chunk fills the window (it is sent whole, whatever its
    # size); the next one waits in the sink's own list.
    client.send_binary(protocol.pack_frame(protocol.TAG_INPUT, 0, pty, 0, b"0123456789" * 20 + b"\r"))
    assert pump(3, lambda: sink.sent >= 64)
    client.send_binary(protocol.pack_frame(protocol.TAG_INPUT, 0, pty, 0, b"abcdefghij" * 20 + b"\r"))
    assert pump(3, lambda: sink.pending_bytes > 0)
    sent_before = sink.sent
    client.send({"t": "ack", "pty": pty, "offset": sent_before})
    assert pump(2, lambda: sink.sent > sent_before)
    sink.drop_queued()
    assert sink.pending_bytes == 0 and not sink.pending
    client.close()


# -- the sync channel -------------------------------------------------------------


def test_a_cli_that_leaves_its_shell_leaves_the_client_its_window(served):
    """The table's word for it is a `pty-exited` that says the pty lives on
    (a restart starts the CLI there again): the client's acks count still, or
    its view would freeze a window later. An exit is an exit."""
    server, path = served
    raw = Raw(path)
    raw.hello()
    raw.request({"t": "spawn", "kind": "agent", "cwd": "/tmp", "cols": 80, "rows": 24})
    pty = next(iter(server.core.ptys.ptys))
    raw.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    (client,) = server.clients.values()
    sink = client.sink_for(pty)
    client.deliver({"t": "pty-exited", "pty": pty, "status": None, "table": True})
    assert client.sink_for(pty) is sink
    sink.send_output(b"more", 0)
    raw.send({"t": "ack", "pty": pty, "offset": sink.sent})
    assert pump(3, lambda: sink.acked == sink.sent >= 4)
    client.deliver({"t": "pty-exited", "pty": pty, "status": 0, "table": True})
    assert client.sink_for(pty) is not sink
    raw.close()


def test_the_sync_channel_answers_requests_and_its_events_land_on_the_primary(served):
    server, path = served
    primary = Raw(path)
    primary.hello(client_id="c")
    sync = Raw(path)
    sync.hello(client_id="c", channel="sync")
    client = server.clients["c"]
    assert client.primary is not None and client.sync is not None
    assert len(server.clients) == 1
    # A spawn asked on the sync channel is answered there; the attach's
    # redraw and the pty's events go down the primary.
    pty = sync.request({"t": "spawn", "kind": "shell", "cwd": "/tmp", "cols": 80, "rows": 24})["pty"]
    reply = sync.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    assert reply["ok"] is True
    assert pump(2, lambda: any(h.flags & protocol.FLAG_REDRAW_END for h, _ in primary.frames))
    assert sync.frames == []
    sync.request({"t": "close", "pty": pty, "mode": "kill"})
    assert pump(3, lambda: primary.events("pty-exited"))
    assert not sync.events("pty-exited")
    # The sync channel closing alone leaves the client; the primary closing ends it.
    sync.close()
    assert pump(2, lambda: client.sync is None)
    assert "c" in server.clients
    primary.close()
    assert pump(2, lambda: "c" not in server.clients)


def test_a_sync_hello_needs_its_primary_first(served):
    _server, path = served
    sync = Raw(path)
    reply = sync.hello(client_id="lonely", channel="sync")
    assert reply["ok"] is False and reply["error"] == "sequence"
    sync.close()


def test_the_subscription_fills_over_the_primary(app_state, projects_dir, tmp_path, monkeypatch):
    from collins.sessions import discover_sessions
    from collins.store import SessionStore

    monkeypatch.setenv("SHELL", CAT)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    _root, ids = projects_dir
    state = app_state.AppState(migrate=True, device=False)
    core = ServiceCore(state=state, state_dir=tmp_path / "pty")
    store = SessionStore(state)
    core.start_store(store)
    store._last_sessions = discover_sessions()
    store._apply()
    server = api_server.ApiServer(core, "com.example.Sub")
    path = server.listen()
    try:
        primary = Raw(path)
        assert primary.hello(client_id="c")["service_id"] == state.service_id
        sync = Raw(path)
        sync.hello(client_id="c", channel="sync")
        reply = sync.request({"t": "subscribe"})
        assert reply["ok"] is True and reply["items"] >= 2
        assert pump(2, lambda: primary.events("rows"))
        items = {e["session"] for e in primary.events("item")}
        assert ids["alpha1"] in items
        assert not sync.events("item") and not sync.events("rows")
        # A state write from the sync channel: its event comes back on the primary.
        sync.request({"t": "state.set", "key": "names", "entry": ids["alpha1"], "value": "Renamed"})
        assert pump(2, lambda: any(
            e.get("key") == "names" and e.get("value") == "Renamed" for e in primary.events("state.set")
        ))
        primary.close()
        sync.close()
    finally:
        server.stop()
        core.shutdown()
        pump(0.3)


# -- takeovers, foreign ids, bad frames, the cut-off, restart ------------------


def test_a_second_primary_takes_a_client_id_over(served):
    server, path = served
    first = Raw(path)
    first.hello(client_id="c")
    old = server.clients["c"]
    second = Raw(path)
    second.hello(client_id="c")
    assert server.clients["c"] is not old and old.gone
    assert pump(2, lambda: first.closed)
    assert second.request({"t": "service.status"})["ok"]
    second.close()


def test_a_sync_hello_on_a_foreign_id_is_sequence(served):
    _server, path = served
    primary = Raw(path)
    primary.hello(client_id="mine")
    sync = Raw(path)
    reply = sync.hello(client_id="theirs", channel="sync")
    assert reply["ok"] is False and reply["error"] == "sequence"
    primary.close()
    sync.close()


def test_bad_binary_frames_are_dropped_and_the_connection_kept(served):
    server, path = served
    client = Raw(path)
    client.send_binary(b"\x02\x00")  # input before hello, and too short for a header
    client.hello()
    client.send_binary(b"\x02\x00\x00")  # a header too short
    client.send_binary(protocol.pack_frame(protocol.TAG_OUTPUT, 0, 1, 0, b"x"))  # a service's tag
    client.send_binary(protocol.pack_frame(protocol.TAG_INPUT, 0, 999, 0, b"x"))  # no such pty
    pump(0.3)
    assert not client.closed
    assert client.request({"t": "service.status"})["ok"]
    client.close()


def test_an_event_before_hello_is_dropped(served):
    _server, path = served
    client = Raw(path)
    client.send({"t": "ack", "pty": 1, "offset": 10})
    client.send({"t": "theme", "term": {"vte": 8400}})
    pump(0.3)
    assert client.texts == [] and not client.closed
    client.close()


def test_the_cut_off_redraws_and_acks_after_a_drop_still_count(served, monkeypatch):
    from collins.service import ptyserver

    server, path = served
    monkeypatch.setattr(protocol, "ACK_WINDOW", 4096)
    monkeypatch.setattr(ptyserver, "QUEUE_BYTES", 16 * 1024)
    drained = []
    real = server.core.ptys.drained
    server.core.ptys.drained = lambda pty, sink, n: (drained.append(n), real(pty, sink, n))
    client = Raw(path)
    client.hello()
    pty = client.request({"t": "spawn", "kind": "shell", "cwd": "/tmp", "cols": 200, "rows": 24})["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 200, "rows": 24})
    assert pump(2, lambda: any(h.flags & protocol.FLAG_REDRAW_END for h, _ in client.frames))
    client.frames.clear()
    sink = server.clients["client-1"].sink_for(pty)
    dropped = []
    real_drop = api_server._Sink.drop_queued
    monkeypatch.setattr(api_server._Sink, "drop_queued", lambda s: (dropped.append(s.acked), real_drop(s)))
    # Never acked: the server counts past QUEUE_BYTES, cuts the sink off
    # (drop_queued) and redraws it.
    for _ in range(6):
        client.send_binary(protocol.pack_frame(protocol.TAG_INPUT, 0, pty, 0, b"y" * 4000 + b"\r"))
    assert pump(5, lambda: dropped and any(h.flags & protocol.FLAG_REDRAW for h, _ in client.frames))
    assert sink.acked == dropped[0]  # the drop moved no ack mark
    # An ack after the drop is still reported, and reopens the window.
    sent = sink.sent
    client.send({"t": "ack", "pty": pty, "offset": sent})
    assert pump(2, lambda: sum(drained) > 0 and sink.acked == sent)
    client.close()


def test_a_re_attach_with_pending_bytes_replays_nothing_after_its_redraw(served, monkeypatch):
    """The reviewer's probe (PR 604, should-fix 4): ACK_WINDOW lowered, more
    than a window of output through `cat` never acked, then a second
    `attach` from the same connection. The sink's pending frames survived
    the re-attach and the first ack released them as live frames after the
    redraw: stale output painted over the fresh screen. They are dropped
    with the redraw now, and an ack afterwards releases nothing."""
    server, path = served
    monkeypatch.setattr(protocol, "ACK_WINDOW", 100_000)
    client = Raw(path)
    client.hello()
    pty = client.request({"t": "spawn", "kind": "shell", "cwd": "/tmp", "cols": 200, "rows": 24})["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 200, "rows": 24})
    assert pump(2, lambda: any(h.flags & protocol.FLAG_REDRAW_END for h, _ in client.frames))
    sink = server.clients["client-1"].sink_for(pty)
    for _ in range(45):  # ~360 KB echoed back, nothing acked: the window fills, the rest pends
        client.send_binary(protocol.pack_frame(protocol.TAG_INPUT, 0, pty, 0, b"y" * 4000 + b"\r"))
    assert pump(5, lambda: sink.pending_bytes > 100_000)
    assert sink.sent >= 100_000
    # Let the echo finish: what pends afterwards is all of the old stream.
    settled = [sink.pending_bytes, time.monotonic()]

    def quiet():
        if sink.pending_bytes != settled[0]:
            settled[:] = [sink.pending_bytes, time.monotonic()]
        return time.monotonic() - settled[1] > 0.5

    assert pump(10, quiet)
    client.frames.clear()
    client.request({"t": "attach", "pty": pty, "cols": 200, "rows": 24})
    assert pump(2, lambda: any(h.flags & protocol.FLAG_REDRAW_END for h, _ in client.frames))
    assert sink.pending_bytes == 0 and not sink.pending
    client.frames.clear()
    client.send({"t": "ack", "pty": pty, "offset": sink.sent})
    assert pump(1, lambda: sink.acked == sink.sent)
    pump(0.3)
    live = [(h, p) for h, p in client.frames if not h.flags]
    assert live == [], f"{len(live)} stale live frame(s) after the redraw"
    client.close()


def test_a_reply_the_frame_cannot_carry_is_a_prompt_failed(served, monkeypatch):
    """Nit 8 of PR 604's review: `send_text` swallowed the ValueError of an
    oversized reply, so the asker waited its 10 s and heard `gone`. The
    reply is encoded first and a refusal `failed` goes in its place."""
    server, path = served
    monkeypatch.setattr(
        api_server.Connection, "_answer",
        lambda self, message: {"re": message.id, "ok": True, "pad": "x" * (protocol.MAX_FRAME + 1)},
    )
    client = Raw(path)
    started = time.monotonic()
    hello = {"t": "hello", "protocol": protocol.PROTOCOL, "min_protocol": protocol.MIN_PROTOCOL,
             "version": "0.0.0", "client_id": "c", "device": "laptop"}
    reply = client.request(hello, timeout=3)
    assert time.monotonic() - started < 3
    assert reply["error"] == protocol.ERROR_FAILED and "frame" in reply["msgid"]
    assert not client.closed  # the connection is kept
    client.close()


def test_a_libsoup_without_a_pong_timeout_still_serves(served, monkeypatch):
    """Nit 14: the AttributeError fallback for libsoup before 3.6 is taken
    only by whatever CI has; here it is forced, and the connection serves."""
    server, path = served

    def missing(self, seconds):
        raise AttributeError("'WebsocketConnection' object has no attribute 'set_keepalive_pong_timeout'")

    monkeypatch.setattr(Soup.WebsocketConnection, "set_keepalive_pong_timeout", missing)
    client = Raw(path)
    reply = client.hello()
    assert reply["ok"] is True and reply["protocol"] == protocol.PROTOCOL
    assert client.request({"t": "service.status"})["clients"] == 1
    client.close()


def test_service_restart_now_idle_and_cancel_are_served(tmp_path, monkeypatch):
    """PR-1.12c serves `idle` (the core waits for no session busy) and
    `cancel` (that wait called off) beside `now`."""
    monkeypatch.setenv("SHELL", CAT)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)

    class Busy:
        count = 1

        def busy_count(self):
            return self.count

        def stop(self):
            pass

    core.activity = Busy()
    restarts = []
    server = api_server.ApiServer(core, "com.example.Restart", on_restart=restarts.append)
    path = server.listen()
    try:
        client = Raw(path)
        client.hello()
        idle = client.request({"t": "service.restart", "when": "idle"})
        assert idle["ok"] is True and core.restart_pending
        cancel = client.request({"t": "service.restart", "when": "cancel"})
        assert cancel["ok"] is True and not core.restart_pending
        assert restarts == []
        # Idle, then now: the waiting one is called off and fires never.
        monkeypatch.setattr(core, "RESTART_POLL_MS", 20)
        assert client.request({"t": "service.restart", "when": "idle"})["ok"] is True
        now = client.request({"t": "service.restart", "when": "now"})
        assert now["ok"] is True
        assert pump(2, lambda: restarts == ["now"])
        core.activity.count = 0
        pump(0.3)
        assert restarts == ["now"] and not core.restart_pending
        client.close()
    finally:
        server.stop()
        core.shutdown()
        pump(0.3)


def test_a_connection_with_no_hello_is_closed_after_the_timeout(served, monkeypatch):
    monkeypatch.setattr(api_server, "HELLO_TIMEOUT_S", 1)
    _server, path = served
    client = Raw(path)
    assert pump(3, lambda: client.closed)


# -- git over the API (PR-2.1): the deferred reply, the chunked reply, the blob GET ---------

import shutil  # noqa: E402
import subprocess  # noqa: E402

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git isn't on PATH")


def _git_repo(root):
    repo = root / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    (repo / "a.txt").write_text("one\n")
    (repo / "big.txt").write_text("".join(f"line {i} " + "x" * 80 + "\n" for i in range(20000)))
    return repo


def _local_client(server, path):
    client = Raw(path)
    client.hello(client_id="git-client")
    proof = open(server.proof_file, "rb").read().hex()
    assert client.request({"t": "local", "proof": proof})["ok"]
    return client


@needs_git
def test_a_request_answered_off_the_main_loop_is_a_deferred_reply(served, tmp_path):
    """`git.sizes` runs on the feed's thread: the reply comes later on the
    connection that asked, as any other (the Deferred the core returned)."""
    server, path = served
    repo = _git_repo(tmp_path)
    client = _local_client(server, path)
    reply = client.request({"t": "git.sizes", "cwd": str(repo), "paths": ["a.txt", "nope"]}, timeout=10)
    assert reply["ok"] and reply["sizes"] == {"a.txt": 4, "nope": None}
    client.close()


@needs_git
def test_a_reply_over_the_frame_cap_is_chunked_and_joined(served, tmp_path):
    """A `git.run` whose stdout exceeds MAX_FRAME arrives as TAG_BLOB frames
    on the asking connection ahead of a slim reply; `join_reply` puts it
    back together (what the client's link does)."""
    server, path = served
    repo = _git_repo(tmp_path)
    client = _local_client(server, path)
    args = {"path": "big.txt"}
    message = {"t": "git.run", "cwd": str(repo), "builder": "untracked_diff_argv", "args": args}
    reply = client.request(message, timeout=20)
    assert reply["ok"] and reply["stdout_chunked"] and reply["stdout_bytes"] > protocol.MAX_FRAME
    chunks = b"".join(data for header, data in client.frames if header.tag == protocol.TAG_BLOB)
    assert len(chunks) == reply["stdout_bytes"]
    assert all(header.stream == reply["re"] & protocol.STREAM_MASK for header, _d in client.frames)
    joined = protocol.join_reply(reply, chunks)
    assert joined["stdout"].startswith("diff --git") and "line 19999" in joined["stdout"]
    assert protocol.join_reply(reply, chunks[:-1]) is None
    client.close()


def _http_get(path: str, query: str, headers: dict) -> tuple[int, dict, bytes]:
    session = Soup.Session(remote_connectable=Gio.UnixSocketAddress.new(path))
    message = Soup.Message.new("GET", "http://collins/api/blob?" + query)
    for name, value in headers.items():
        message.get_request_headers().replace(name, value)
    box = {}

    def done(sess, result):
        try:
            box["body"] = bytes(sess.send_and_read_finish(result).get_data() or b"")
        except GLib.Error as err:
            box["error"] = err.message

    session.send_and_read_async(message, GLib.PRIORITY_DEFAULT, None, done)
    assert pump(10, lambda: "body" in box or "error" in box), "no answer"
    assert "error" not in box, box
    got = {}
    for name in ("ETag", "Content-Type"):
        value = message.get_response_headers().get_one(name)
        if value is not None:
            got[name] = value
    return int(message.get_status()), got, box["body"]


@needs_git
def test_the_blob_route_answers_bytes_with_a_tag_and_304_on_it(served, tmp_path):
    server, path = served
    repo = _git_repo(tmp_path)
    client = _local_client(server, path)
    query = f"kind=git&cwd={repo}&at=worktree&path=a.txt"
    status, headers, body = _http_get(path, query, {"Collins-Client": "git-client"})
    assert status == 200 and body == b"one\n" and headers["ETag"]
    mine = {"Collins-Client": "git-client"}
    status, _h, body = _http_get(path, query, {**mine, "If-None-Match": headers["ETag"]})
    assert status == 304 and body == b""
    status, _h, _b = _http_get(path, f"kind=git&cwd={repo}&at=worktree&path=nope.txt", mine)
    assert status == 404
    # Without the client's header the request is confined like a remote
    # client's: a temp repository is outside every root.
    status, _h, _b = _http_get(path, query, {})
    assert status == 403
    # kind=file serves images only (PR-2.7): a text file is not one.
    status, _h, _b = _http_get(path, f"kind=file&path={repo}/a.txt", {"Collins-Client": "git-client"})
    assert status == 400
    client.close()


def test_the_pr_blob_is_named_by_url_and_served_by_kind_pr(served, monkeypatch):
    """`pr.blob` answers the GET's URL (never a path); `kind=pr` answers
    gh's bytes with the commit's tag, a 304 on it with no gh call, 404 for
    what gh won't hand over and 400 for what the gates refuse (PR-2.2)."""
    from collins import prstatus

    calls: list[list[str]] = []
    replies: list[bytes | None] = [b"\x89PNG-one", None]

    def gh_bytes(args, max_bytes=None):
        calls.append(list(args))
        return replies.pop(0)

    monkeypatch.setattr(prstatus, "gh_bytes", gh_bytes)
    server, path = served
    client = Raw(path)
    client.hello(client_id="pr-client")
    sha = "0123456789abcdef0123456789abcdef01234567"
    reply = client.request({"t": "pr.blob", "repository": "o/r", "ref": sha, "path": "docs/a b.png"})
    assert reply["ok"] and "file" not in reply and calls == []
    url = reply["url"]
    assert url.startswith("/api/blob?kind=pr&")
    query = url.split("?", 1)[1]
    mine = {"Collins-Client": "pr-client"}
    status, headers, body = _http_get(path, query, mine)
    assert status == 200 and body == b"\x89PNG-one" and headers["ETag"].startswith('"pr-')
    assert calls[0][1] == f"repos/o/r/contents/docs/a%20b.png?ref={sha}"
    status, _h, body = _http_get(path, query, {**mine, "If-None-Match": headers["ETag"]})
    assert status == 304 and body == b"" and len(calls) == 1  # free: gh not asked
    status, _h, _b = _http_get(path, query, mine)
    assert status == 404 and len(calls) == 2  # gh handed nothing over
    refused = client.request({"t": "pr.blob", "repository": "o/r", "ref": "main", "path": "a.png"})
    assert refused["ok"] and refused["error"].startswith("Not a commit") and "url" not in refused
    status, _h, _b = _http_get(path, f"kind=pr&repository=o/r&ref={sha}&path=../x.png", mine)
    assert status == 400 and len(calls) == 2


# -- images and uploads (PR-2.7) ------------------------------------------------------------


def _http_put(path: str, query: str, body: bytes, headers: dict) -> tuple[int, bytes]:
    session = Soup.Session(remote_connectable=Gio.UnixSocketAddress.new(path))
    message = Soup.Message.new("PUT", "http://collins/api/upload?" + query)
    for name, value in headers.items():
        message.get_request_headers().replace(name, value)
    message.set_request_body_from_bytes("application/octet-stream", GLib.Bytes.new(body))
    box = {}

    def done(sess, result):
        try:
            box["body"] = bytes(sess.send_and_read_finish(result).get_data() or b"")
        except GLib.Error as err:
            box["error"] = err.message

    session.send_and_read_async(message, GLib.PRIORITY_DEFAULT, None, done)
    assert pump(10, lambda: "body" in box or "error" in box), "no answer"
    return int(message.get_status()), box.get("body", b"")


def test_the_file_blob_is_an_image_confined_to_the_roots_or_a_local_client(served, tmp_path):
    """`kind=file`: a remote client is refused a path outside every root,
    and served one the session's agent named (the registry, D38); a
    `local` client may read any image; a 304 on the tag."""
    server, path = served
    picture = tmp_path / "shot.png"
    picture.write_bytes(b"\x89PNG-shot")
    query = f"kind=file&path={picture}&session=sid-1"
    remote = Raw(path)
    remote.hello(client_id="remote-client")
    status, _h, _b = _http_get(path, query, {"Collins-Client": "remote-client"})
    assert status == 403
    server.core.image_registry.admit(["sid-1"], str(picture))
    # The registry is read on a known session's account only (one handle
    # rule, the 2026-10-18 pass's N2): a session nobody knows is still 403.
    status, _h, _b = _http_get(path, query, {"Collins-Client": "remote-client"})
    assert status == 403

    class KnownStore:
        def all_sessions(self):
            return []

        def get_session(self, session_id):
            return object() if session_id == "sid-1" else None

    server.core.store = KnownStore()
    status, headers, body = _http_get(path, query, {"Collins-Client": "remote-client"})
    assert status == 200 and body == b"\x89PNG-shot" and headers["Content-Type"] == "image/png"
    other = f"kind=file&path={picture}&session=sid-2"
    status, _h, _b = _http_get(path, other, {"Collins-Client": "remote-client"})
    assert status == 403  # another session's agent named nothing
    local = _local_client(server, path)
    mine = {"Collins-Client": "git-client"}
    status, headers, body = _http_get(path, f"kind=file&path={picture}", mine)
    assert status == 200 and body == b"\x89PNG-shot"
    tagged = {**mine, "If-None-Match": headers["ETag"]}
    status, _h, body = _http_get(path, f"kind=file&path={picture}", tagged)
    assert status == 304 and body == b""
    status, _h, _b = _http_get(path, f"kind=file&path={tmp_path}/nope.png", mine)
    assert status == 404
    remote.close()
    local.close()


def test_the_upload_route_writes_a_pending_upload_and_refuses_past_the_cap(served, tmp_path, monkeypatch):
    from collins import uploads

    monkeypatch.setenv("COLLINS_UPLOADS_DIR", str(tmp_path / "uploads"))
    _server, path = served
    status, body = _http_put(path, "name=..%2Fdrop.png", b"png-bytes", {})
    assert status == 200
    written = json.loads(body)["path"]
    assert written == str(tmp_path / "uploads" / uploads.PENDING / "drop.png")
    with open(written, "rb") as fh:
        assert fh.read() == b"png-bytes"
    status, _b = _http_put(path, "session=sid-unknown&name=a.png", b"x", {})
    assert status == 403
    monkeypatch.setattr(uploads, "MAX_BYTES", 4)
    status, _b = _http_put(path, "name=big.png", b"12345", {})
    assert status == 413
    assert not (tmp_path / "uploads" / uploads.PENDING / "big.png").exists()


def _rss_mib() -> int:
    with open("/proc/self/status", encoding="ascii") as fh:
        for line in fh:
            if line.startswith("VmRSS"):
                return int(line.split()[1]) // 1024
    return 0


def test_a_put_past_the_cap_is_refused_without_holding_its_body(served, tmp_path, monkeypatch):
    """The real cap, a real body past it streamed over the socket (PR 612's
    review): the 413 arrives and the service's memory never grows by the
    body (the early handler turns accumulation off; libsoup drains it)."""
    import socket
    import threading

    from collins import uploads

    monkeypatch.setenv("COLLINS_UPLOADS_DIR", str(tmp_path / "uploads"))
    _server, path = served
    length = uploads.MAX_BYTES + 1
    answer = {}

    def send() -> None:
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.settimeout(30)
        conn.connect(path)
        head = f"PUT /api/upload?name=big.png HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n"
        conn.sendall(head.encode())
        piece = b"\0" * (1024 * 1024)
        sent = 0
        try:
            while sent < length:
                sent += conn.send(piece[: length - sent])
            answer["head"] = conn.recv(64)
        except OSError as err:
            answer["error"] = str(err)
        conn.close()

    before = _rss_mib()
    peak = [before]
    thread = threading.Thread(target=send, daemon=True)
    thread.start()

    def done() -> bool:
        peak[0] = max(peak[0], _rss_mib())
        return not thread.is_alive()

    assert pump(30, done), "the PUT never finished"
    assert answer.get("head", b"").startswith(b"HTTP/1.1 413"), answer
    assert peak[0] - before < 32, f"RSS grew {peak[0] - before} MiB under a refused {length >> 20} MiB body"
    assert not (tmp_path / "uploads" / uploads.PENDING / "big.png").exists()


# -- files over the API (PR-2.3): a chunked request, a chunked reply -------------------------


def test_a_request_over_the_frame_cap_arrives_in_chunks_and_is_joined(served, tmp_path):
    """A `fs.write` whose text exceeds MAX_FRAME goes as TAG_BLOB frames
    ahead of a slim request (`protocol.split_request`, what the client's
    link does); the server joins them before validating, writes the file,
    and the `fs.read` of it comes back chunked the same way."""
    server, path = served
    client = _local_client(server, path)
    target = tmp_path / "big.txt"
    text = "".join(f"line {i} " + "y" * 100 + "\n" for i in range(15000))
    message = {"t": "fs.write", "id": client._next, "path": str(target), "text": text, "expect_mtime": None}
    client._next += 1
    frames, slim = protocol.split_request(message)
    assert frames and slim["text_chunked"] and slim["text_bytes"] == len(text.encode())
    for frame in frames:
        client.send_binary(frame)
    client.send(slim)
    reply = {}

    def arrived():
        for text_frame in client.texts:
            if protocol.response_id(text_frame) == message["id"]:
                reply.update(text_frame)
                return True
        return False

    assert pump(10, arrived), "no reply to the chunked fs.write"
    assert reply["ok"] and reply["size"] == len(text.encode()) and target.read_text() == text
    read = client.request({"t": "fs.read", "path": str(target)}, timeout=10)
    assert read["ok"] and read["text_chunked"] and read["text_bytes"] == len(text.encode())
    chunks = b"".join(
        data for header, data in client.frames
        if header.tag == protocol.TAG_BLOB and header.stream == (read["re"] & protocol.STREAM_MASK)
    )
    joined = protocol.join_reply(read, chunks)
    assert joined["text"] == text and joined["mtime"] == reply["mtime"]
    client.close()


def test_a_chunked_request_short_of_its_bytes_is_invalid(served, tmp_path):
    server, path = served
    client = _local_client(server, path)
    message = {
        "t": "fs.write", "id": client._next, "path": str(tmp_path / "x.txt"), "text": "a" * 2_000_000,
        "expect_mtime": None,
    }
    client._next += 1
    frames, slim = protocol.split_request(message)
    client.send_binary(frames[0])  # the second never comes
    client.send(slim)
    assert pump(5, lambda: any(protocol.response_id(t) == message["id"] for t in client.texts))
    reply = next(t for t in client.texts if protocol.response_id(t) == message["id"])
    assert reply["ok"] is False and reply["error"] == protocol.ERROR_INVALID
    assert not (tmp_path / "x.txt").exists()
    client.close()


# -- the reach channel (client reach) -----------------------------------------------


def _reach_client(server, path, client_id="c", device="laptop"):
    """A primary and a reach channel for one client."""
    primary = Raw(path)
    primary.hello(client_id=client_id, device=device)
    channel = Raw(path)
    assert channel.hello(client_id=client_id, channel="reach")["ok"]
    return primary, channel


def _agent_pty(server) -> int:
    """An agent pty of the core's own (no CLI: the pty's kind is all that
    reach reads of it)."""
    return server.core.ptys.spawn("agent", [CAT], "/tmp", cols=80, rows=24)


def _of(raw, kind):
    return [t for t in raw.texts if t.get("t") == kind]


def test_a_reach_hello_needs_its_primary_first_and_a_second_replaces_the_first(served):
    server, path = served
    lonely = Raw(path)
    reply = lonely.hello(client_id="lonely", channel="reach")
    assert reply["ok"] is False and reply["error"] == "sequence"
    lonely.close()
    primary, first = _reach_client(server, path)
    client = server.clients["c"]
    assert client.reach is not None and client.sync is None and len(server.clients) == 1
    foreign = Raw(path)
    assert foreign.hello(client_id="theirs", channel="reach")["error"] == "sequence"
    foreign.close()
    second = Raw(path)
    assert second.hello(client_id="c", channel="reach")["ok"]
    assert pump(2, lambda: first.closed)
    assert client.reach is not None and "c" in server.clients
    # The reach channel closing alone leaves the client; the primary closing takes it along.
    second.close()
    assert pump(2, lambda: client.reach is None)
    assert "c" in server.clients
    third = Raw(path)
    assert third.hello(client_id="c", channel="reach")["ok"]
    primary.close()
    assert pump(2, lambda: "c" not in server.clients and third.closed)


def test_the_reach_channel_serves_no_request_and_only_its_own_events(served):
    server, path = served
    primary, channel = _reach_client(server, path)
    reply = channel.request({"t": "service.status"})
    assert reply["ok"] is False and reply["error"] == "sequence"
    pty = _agent_pty(server)
    assert primary.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})["ok"]
    # An offer rides the primary; one sent down the reach channel is dropped.
    offer = {"t": "reach.offer", "pty": pty, "net": True, "routes": ["10.4.0.0/16"], "exec": False}
    channel.send(offer)
    pump(0.3)
    assert server.core.reach._offers == {}
    primary.send(offer)
    assert pump(2, lambda: any(e["net"] for e in _of(primary, "reach")))
    assert _of(channel, "reach") == []  # the `reach` event is the primary's
    # An input frame down the reach channel is dropped too.
    written = []
    real = server.core.input
    server.core.input = lambda *args: written.append(args)
    try:
        channel.send_binary(protocol.pack_frame(protocol.TAG_INPUT, 0, pty, 0, b"x"))
        pump(0.3)
        primary.send_binary(protocol.pack_frame(protocol.TAG_INPUT, 0, pty, 0, b"y"))
        assert pump(2, lambda: written)
    finally:
        server.core.input = real
    assert [args[1] for args in written] == [b"y"]
    primary.close()
    channel.close()


def test_a_stream_runs_over_the_reach_channel_and_only_there(served):
    server, path = served
    primary, channel = _reach_client(server, path)
    core = server.core
    pty = _agent_pty(server)
    assert primary.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})["ok"]
    primary.send({"t": "reach.offer", "pty": pty, "net": True, "routes": ["10.4.0.0/16"], "exec": True})
    assert pump(2, lambda: any(e["net"] for e in _of(primary, "reach")))
    assert _of(primary, "reach")[-1]["device"] == "laptop"
    handle = core.debug_reach_open_tcp(pty, "10.4.0.9", 5555)
    end = core._debug_reach[handle]
    assert pump(2, lambda: _of(channel, "reach.open"))
    opened = _of(channel, "reach.open")[0]
    assert (opened["pty"], opened["kind"], opened["host"], opened["port"]) == (pty, "tcp", "10.4.0.9", 5555)
    assert _of(primary, "reach.open") == []
    stream = opened["stream"]
    # The answer counts only from the reach channel.
    primary.send({"t": "reach.result", "stream": stream, "ok": True})
    pump(0.3)
    assert end.state == "asked"
    channel.send({"t": "reach.result", "stream": stream, "ok": True})
    assert pump(2, lambda: end.state == "open")
    # Bytes toward the client: 0x05 frames with the sender's offset, on the reach channel.
    assert core.debug_reach_write(handle, b"ping".hex()) and core.debug_reach_write(handle, b"!".hex())
    assert pump(2, lambda: len(channel.frames) == 2)
    assert [(h.tag, h.stream, h.flags, h.offset, d) for h, d in channel.frames] == [
        (protocol.TAG_REACH, stream, 0, 0, b"ping"),
        (protocol.TAG_REACH, stream, 0, 4, b"!"),
    ]
    assert not [h for h, _d in primary.frames if h.tag == protocol.TAG_REACH]
    # Bytes toward the session: only from the reach channel, and stream 0 is no stream.
    primary.send_binary(protocol.pack_frame(protocol.TAG_REACH, 0, stream, 0, b"wrong road"))
    pump(0.3)
    channel.send_binary(protocol.pack_frame(protocol.TAG_REACH, 0, 0, 0, b"no stream"))
    channel.send_binary(protocol.pack_frame(protocol.TAG_REACH, 0, stream, 0, b"pong"))
    channel.send_binary(protocol.pack_frame(protocol.TAG_REACH, protocol.FLAG_REACH_EOF, stream, 4, b""))
    assert pump(2, lambda: end.eof_seen)
    assert bytes(end.out) == b"pong"
    # A close from the service reaches the client on the reach channel.
    assert core.debug_reach_close(handle)
    assert pump(2, lambda: _of(channel, "reach.close"))
    assert _of(channel, "reach.close") == [{"t": "reach.close", "stream": stream, "reason": "reset"}]
    assert core.reach.stream_count() == 0
    primary.close()
    channel.close()


def test_the_reach_channel_closing_ends_its_streams_and_keeps_the_offer(served):
    server, path = served
    primary, channel = _reach_client(server, path)
    core = server.core
    pty = _agent_pty(server)
    assert primary.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})["ok"]
    primary.send({"t": "reach.offer", "pty": pty, "net": True, "routes": ["10.4.0.0/16"], "exec": False})
    assert pump(2, lambda: core.reach._offers)

    def opened(raw):
        handle = core.debug_reach_open_tcp(pty, "10.4.0.9", 5555)
        end = core._debug_reach[handle]
        assert pump(2, lambda: _of(raw, "reach.open")), end.take()
        raw.send({"t": "reach.result", "stream": _of(raw, "reach.open")[-1]["stream"], "ok": True})
        assert pump(2, lambda: end.state == "open")
        return end

    end = opened(channel)
    channel.close()
    assert pump(2, lambda: end.state == "closed")
    assert core.reach._offers and server.clients["c"].reach is None
    # With no channel the client serves nothing, and is told so; the next
    # channel serves the offer that stood.
    assert pump(2, lambda: _of(primary, "reach")[-1]["net"] is False)
    handle = core.debug_reach_open_tcp(pty, "10.4.0.9", 5555)
    assert core._debug_reach[handle].take()["reason"] == "disabled"
    again = Raw(path)
    assert again.hello(client_id="c", channel="reach")["ok"]
    assert pump(2, lambda: _of(primary, "reach")[-1]["net"] is True)
    end = opened(again)
    # A second channel replacing this one ends the stream that ran on it.
    said = len([e for e in _of(primary, "reach") if not e["net"]])
    replacement = Raw(path)
    assert replacement.hello(client_id="c", channel="reach")["ok"]
    assert end.state == "closed"
    end = opened(replacement)
    # (Replaced, the client never stopped serving: nobody was told it had.)
    assert len([e for e in _of(primary, "reach") if not e["net"]]) == said
    # The primary closing ends everything of the client's, its offers too.
    primary.close()
    assert pump(2, lambda: "c" not in server.clients)
    assert end.state == "closed" and core.reach._offers == {} and core.reach.stream_count() == 0
    replacement.close()


def test_an_offer_is_read_only_from_the_primary(served):
    """An offer is the primary's. From the sync channel it grants nothing
    and withdraws (what it said may have been "no longer"); from the reach
    channel it is dropped like everything there that is no stream's."""
    server, path = served
    primary, channel = _reach_client(server, path)
    sync = Raw(path)
    assert sync.hello(client_id="c", channel="sync")["ok"]
    core = server.core
    pty = _agent_pty(server)
    assert sync.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})["ok"]
    offer = {"t": "reach.offer", "pty": pty, "net": True, "routes": ["10.4.0.0/16"], "exec": False}
    sync.send(offer)
    pump(0.3)
    assert core.reach._offers == {} and not any(e["net"] for e in _of(primary, "reach"))
    primary.send(offer)
    assert pump(2, lambda: any(e["net"] for e in _of(primary, "reach")))
    handle = core.debug_reach_open_tcp(pty, "10.4.0.9", 5555)
    end = core._debug_reach[handle]
    assert pump(2, lambda: _of(channel, "reach.open")), end.take()
    stream = _of(channel, "reach.open")[-1]["stream"]
    channel.send({"t": "reach.result", "stream": stream, "ok": True})
    assert pump(2, lambda: end.state == "open")
    # The reach channel carries no offer: a withdrawal sent there is dropped.
    channel.send({"t": "reach.offer", "pty": pty, "net": False, "routes": [], "exec": False})
    pump(0.3)
    assert end.state == "open" and core.reach._offers
    # A wider one on the sync channel is not read either, and takes back
    # what the primary's had said: the stream it served ends.
    sync.send({"t": "reach.offer", "pty": pty, "net": True, "routes": ["10.0.0.0/8"], "exec": True})
    assert pump(2, lambda: end.state == "closed" and _of(channel, "reach.close"))
    assert _of(channel, "reach.close") == [{"t": "reach.close", "stream": stream, "reason": "offer"}]
    assert core.reach._offers == {}
    assert pump(2, lambda: _of(primary, "reach")[-1]["net"] is False)
    assert _of(primary, "reach")[-1]["exec"] is False and _of(sync, "reach") == []
    # The primary's next offer counts as ever.
    primary.send(offer)
    assert pump(2, lambda: _of(primary, "reach")[-1]["net"] is True)
    for raw in (primary, sync, channel):
        raw.close()


def test_the_hello_lists_reach_exec_only_while_the_service_allows_commands(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", CAT)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    settings = {"reach_exec": True}
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: settings.get(key))
    server = api_server.ApiServer(core, "com.example.Api")
    path = server.listen()
    try:
        first = Raw(path)
        caps = first.hello(client_id="a")["caps"]
        assert protocol.CAP_REACH in caps and protocol.CAP_REACH_EXEC in caps
        settings["reach_exec"] = False
        second = Raw(path)
        caps = second.hello(client_id="b")["caps"]
        assert set(caps) == protocol.CAPABILITIES - {
            protocol.CAP_DEBUG,
            protocol.CAP_REACH_EXEC,
            protocol.CAP_WEB,  # a core with no state has no web interface
        }
        # A client outside the window reads the same caps in its refusal.
        third = Raw(path)
        beyond = protocol.PROTOCOL + 5
        refusal = third.hello(client_id="z", protocol=beyond, min_protocol=beyond)
        assert refusal["error"] == "protocol" and protocol.CAP_REACH_EXEC not in refusal["args"]["caps"]
        assert protocol.CAP_REACH in refusal["args"]["caps"]
        for raw in (first, second, third):
            raw.close()
    finally:
        server.stop()
        core.shutdown()
        pump(0.3)


def test_an_offer_the_table_refuses_withdraws_over_the_socket(served):
    """An unreadable `reach.offer` is not dropped like another refused
    event: the client's offer for that pty is taken as withdrawn."""
    server, path = served
    primary, channel = _reach_client(server, path)
    core = server.core
    pty = _agent_pty(server)
    assert primary.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})["ok"]
    good = {"t": "reach.offer", "pty": pty, "net": True, "routes": ["10.4.0.0/16"], "exec": True}
    primary.send(good)
    assert pump(2, lambda: _of(primary, "reach") and _of(primary, "reach")[-1]["net"])
    handle = core.debug_reach_open_tcp(pty, "10.4.0.9", 5555)
    end = core._debug_reach[handle]
    assert pump(2, lambda: _of(channel, "reach.open"))
    stream = _of(channel, "reach.open")[0]["stream"]
    channel.send({"t": "reach.result", "stream": stream, "ok": True})
    assert pump(2, lambda: end.state == "open")
    # The network switched off, with a list the table cannot take.
    unreadable = [{"cidr": "10.4.0.0/16"}]
    primary.send({"t": "reach.offer", "pty": pty, "net": False, "routes": unreadable, "exec": False})
    assert pump(2, lambda: end.state == "closed")
    assert end.reason == "offer" and core.reach._offers == {}
    assert pump(2, lambda: _of(channel, "reach.close"))
    assert _of(channel, "reach.close") == [{"t": "reach.close", "stream": stream, "reason": "offer"}]
    assert _of(primary, "reach")[-1]["net"] is False
    # A long list of good routes is no refusal: the first REACH_ROUTES_MAX serve.
    many = [f"10.{n}.0.0/16" for n in range(protocol.REACH_ROUTES_MAX + 4)]
    primary.send({**good, "routes": many})
    assert pump(2, lambda: _of(primary, "reach")[-1]["net"] is True)
    assert _of(primary, "reach")[-1]["routes"] == many[: protocol.REACH_ROUTES_MAX]
    # Down the reach channel no offer counts, read or unread.
    channel.send({"t": "reach.offer", "pty": pty, "net": False, "exec": "?"})
    pump(0.3)
    assert core.reach._offers
    # Asked as a request, it is answered and withdraws all the same.
    reply = primary.request({**good, "net": False, "exec": False})
    assert reply["ok"] is False and reply["error"] == protocol.ERROR_INVALID
    assert core.reach._offers == {}
    primary.close()
    channel.close()


def test_a_reach_event_that_fits_no_frame_is_not_sent(served):
    server, path = served
    primary, channel = _reach_client(server, path)
    client = server.clients["c"]
    assert client.has_reach()
    argv = ["x" * protocol.REACH_ARG_MAX] * (protocol.MAX_FRAME // protocol.REACH_ARG_MAX + 1)
    event = {"t": "reach.open", "stream": 1, "pty": 1, "kind": "exec", "argv": argv}
    assert isinstance(protocol.validate(dict(event), protocol.SERVICE), protocol.Message)
    assert client.send_reach(event) is False  # the relay ends the stream instead of waiting
    assert client.send_reach({**event, "argv": ["true"]}) is True
    assert pump(2, lambda: _of(channel, "reach.open"))
    assert [e["argv"] for e in _of(channel, "reach.open")] == [["true"]]
    # Through the relay: refused at once, with nothing left waiting on an answer.
    pty = _agent_pty(server)
    assert primary.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})["ok"]
    primary.send({"t": "reach.offer", "pty": pty, "net": False, "exec": True})
    assert pump(2, lambda: server.core.reach._offers)
    handle = server.core.debug_reach_open_exec(pty, argv)
    assert server.core._debug_reach[handle].take()["reason"] == "error"
    assert server.core.reach.stream_count() == 0
    channel.close()
    assert pump(2, lambda: not client.has_reach())
    primary.close()


def test_a_command_is_asked_only_of_a_client_whose_hello_listed_reach_exec(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", CAT)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    settings = {"reach_exec": False}
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: settings.get(key))
    server = api_server.ApiServer(core, "com.example.Api", debug=True)
    path = server.listen()
    try:
        early = Raw(path)
        assert protocol.CAP_REACH_EXEC not in early.hello(client_id="early", device="desk")["caps"]
        settings["reach_exec"] = True  # the owner allows commands, after that hello
        early_channel = Raw(path)
        reply = early_channel.hello(client_id="early", channel="reach")
        # One client, one answer: its later channel does not list what its primary did not.
        assert reply["ok"] and protocol.CAP_REACH_EXEC not in reply["caps"]
        assert server.clients["early"].reach_exec is False
        pty = _agent_pty(server)
        assert early.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})["ok"]
        early.send({"t": "reach.offer", "pty": pty, "net": True, "routes": ["10.4.0.0/16"], "exec": True})
        assert pump(2, lambda: _of(early, "reach") and _of(early, "reach")[-1]["net"])
        assert _of(early, "reach")[-1]["exec"] is False
        handle = core.debug_reach_open_exec(pty, ["true"])
        assert core._debug_reach[handle].take()["reason"] == "disabled"
        pump(0.3)
        assert _of(early_channel, "reach.open") == []
        # A client that says hello now is told, and is asked.
        late, late_channel = _reach_client(server, path, client_id="late", device="laptop")
        assert server.clients["late"].reach_exec is True
        assert late.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})["ok"]
        late.send({"t": "reach.offer", "pty": pty, "net": False, "exec": True})
        assert pump(2, lambda: _of(early, "reach")[-1]["exec"] is True)
        core.debug_reach_open_exec(pty, ["true"])
        assert pump(2, lambda: _of(late_channel, "reach.open"))
        assert _of(early_channel, "reach.open") == []
        for raw in (early, early_channel, late, late_channel):
            raw.close()
    finally:
        server.stop()
        core.shutdown()
        pump(0.3)
