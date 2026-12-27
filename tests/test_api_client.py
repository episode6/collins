# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`api.client.SocketLink` against a real service in a subprocess (spec
§3.20, D26): a blocking `call` on the main thread, the timeout as
``gone``, a call while disconnected, the subscribe drain filling the
mirrors inside the call, a server close counting as lost while a replaced
connection's late close does not, the 64 KiB / 100 ms ack cadence, and
the local proof read from this side only."""

import gc
import os
import shutil
import time
import weakref

import pytest
from gi.repository import GLib
from liveservice import LiveService

from collins import uistate
from collins.api import protocol
from collins.api import server as api_server
from collins.api.client import ProtocolMismatch, SocketLink
from collins.api.protocol import RequestRefused
from collins.remotestate import RemoteState


def pump(seconds=0.5, until=None):
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        ctx.iteration(False)
        if until is not None and until():
            return True
        time.sleep(0.005)
    return until() if until is not None else True


@pytest.fixture
def service(tmp_path):
    live = LiveService(tmp_path)
    live.start()
    yield live
    live.stop()
    shutil.rmtree(live.runtime, ignore_errors=True)


@pytest.fixture
def link(service):
    lost = []
    link = SocketLink(service.socket, app_id=service.app_id, device="test", on_lost=lost.append)
    link.lost_reasons = lost
    yield link
    link.shutdown()


def test_only_the_subscribe_drains_and_only_on_the_main_thread(monkeypatch):
    """A call can come from inside a landing, and a drain there would run other
    landings inside it: the store's lookups answer with their records instead
    (spec D6, ruling 25). Off the main thread even a subscribe takes the sync
    channel."""
    import threading

    link = SocketLink("")
    link.connected = True
    asked = []

    def on_primary(message, _wait):
        asked.append(("primary", message["t"]))
        return {}

    def on_sync(_channel, message, _wait):
        asked.append(("sync", message["t"]))
        return {}

    monkeypatch.setattr(link, "_primary_blocking", on_primary)
    monkeypatch.setattr(link, "_blocking", on_sync)
    for kind in ("store.lookup", "store.page-archived", "subscribe", "service.status"):
        link._request({"t": kind})
    assert asked == [
        ("sync", "store.lookup"),
        ("sync", "store.page-archived"),
        ("primary", "subscribe"),
        ("sync", "service.status"),
    ]
    asked.clear()
    worker = threading.Thread(target=lambda: link._request({"t": "subscribe"}))
    worker.start()
    worker.join()
    assert asked == [("sync", "subscribe")]


def test_a_mismatch_carries_what_the_server_listed():
    assert ProtocolMismatch("x", 0, 1).caps is None  # it named none: a pre-family service (ruling 18)
    assert ProtocolMismatch("x", 0, 1, []).caps == frozenset()
    assert ProtocolMismatch("x", 0, 1, ["internal"]).caps == frozenset({"internal"})


def test_a_refusal_that_names_caps_that_are_no_list_offers_nothing(monkeypatch):
    """Only a refusal that names none is read as a pre-family service."""
    link = SocketLink("")

    def refused(_channel, _message, _wait):
        raise RequestRefused(protocol.ERROR_PROTOCOL, "no", {"service": 0, "caps": "internal"})

    monkeypatch.setattr(link, "_blocking", refused)
    with pytest.raises(ProtocolMismatch) as mismatch:
        link._hello(link._primary, time.monotonic() + 1)
    assert mismatch.value.caps == frozenset()


def test_a_blocking_call_on_the_main_thread_is_answered(link):
    hello = link.connect()
    assert hello["protocol"] == protocol.PROTOCOL and "debug" in hello["caps"]
    status = link.call({"t": "service.status"})
    assert status["clients"] == 1 and status["pid"] > 0


def test_a_call_while_disconnected_is_gone(link):
    with pytest.raises(RequestRefused) as refused:
        link.call({"t": "service.status"})
    assert refused.value.error == "gone"


def test_a_refused_call_leaves_no_cycle_behind(link):
    """A refusal names the frames it was raised through. One of those naming it
    would keep what they hold (the widget that asked) for the collector."""

    class Asker:
        def ask(self, message):
            try:
                link.call(message)
            except RequestRefused:
                return True
            return False

    link.connect()
    asker = Asker()
    gone = weakref.ref(asker)
    gc.disable()
    try:
        assert asker.ask({"t": "pty.info", "pty": 424242})
        del asker
        assert gone() is None
    finally:
        gc.enable()


def test_an_unanswered_call_times_out_as_gone(link, monkeypatch):
    link.connect()
    monkeypatch.setattr("collins.api.client.CALL_TIMEOUT_S", 0.3)
    monkeypatch.setattr(link, "_send_text", lambda channel, message, text=None: None)  # never leaves
    started = time.monotonic()
    with pytest.raises(RequestRefused) as refused:
        link.call({"t": "service.status"})
    assert refused.value.error == "gone" and time.monotonic() - started < 2


def test_subscribe_fills_the_mirror_inside_the_call(link, tmp_path):
    link.connect()
    ui = uistate.UiState(tmp_path / "ui.json", {})
    state = RemoteState(link, ui=ui)
    reply = link.call({"t": "subscribe"})
    assert "items" in reply
    # The snapshot's state.set events landed before the reply came back.
    assert state.service_id


def test_the_local_proof_is_read_from_this_side_only(link, service, monkeypatch):
    link.connect()
    sent = []
    real_call = link.call

    def spy(message):
        sent.append(message["t"])
        return real_call(message)

    monkeypatch.setattr(link, "call", spy)
    # The hello names another file: no `local` goes out at all.
    link.hello = {"local_proof": {"path": "/etc/passwd", "length": 32}}
    link.app_id = "com.example.NoSuchService"
    assert link.prove_local() is False and sent == []
    # A length other than the protocol's: nothing either.
    link.app_id = service.app_id
    link.hello = {"local_proof": {"path": api_server.proof_path(service.app_id), "length": 4096}}
    assert link.prove_local() is False and sent == []
    # This side's own proof file for the app id, as the service wrote it.
    link.hello = {"local_proof": {"path": "/etc/passwd", "length": 32}}
    assert link.prove_local() is True and sent == ["local"] and link.local


def test_the_local_flag_is_the_last_hellos_proof(link, service):
    """Review of PR 615 (S3): `local` is a connection's. A link that
    proved it, reconnects and then cannot prove it (the proof no longer
    readable from this side: another machine's service behind the same
    link) reads False, as the service already holds it."""
    link.connect()
    assert link.local is False  # connected, nothing proved yet
    assert link.prove_local() is True and link.local is True
    link.connect()  # a reconnect: the proof is not carried over
    assert link.local is False
    link.app_id = "com.example.NoSuchService"  # this side cannot read a proof now
    assert link.prove_local() is False and link.local is False
    link.app_id = service.app_id
    assert link.prove_local() is True and link.local is True


def test_a_symlinked_or_wrong_mode_proof_is_refused(service, tmp_path):
    from collins.api.client import read_local_proof

    real = api_server.proof_path(service.app_id)
    assert read_local_proof(service.app_id) is not None
    os.chmod(real, 0o644)
    assert read_local_proof(service.app_id) is None
    os.chmod(real, 0o600)
    other = "com.example.Linked"
    directory = api_server.runtime_dir(other)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    os.symlink(real, api_server.proof_path(other))
    assert read_local_proof(other) is None


def test_the_service_closing_is_lost_and_a_replaced_close_is_not(link, service):
    link.connect()
    first_ws = link._primary.ws
    link.connect()  # the old connections are replaced: their late closes are nobody's
    assert link._primary.ws is not first_ws
    pump(0.5)
    assert link.lost_reasons == []
    service.stop()
    assert pump(5, lambda: bool(link.lost_reasons))
    assert link.connected is False
    with pytest.raises(RequestRefused):
        link.call({"t": "service.status"})


def test_acks_go_every_64k_or_100ms(link, tmp_path):
    link.connect()
    acks = []
    real = link.send_event

    def spy(message):
        if message.get("t") == "ack":
            acks.append((message["pty"], message["offset"], time.monotonic()))
        real(message)

    link.send_event = spy
    client = link.pty_client(lambda *a: None, lambda e: None)
    spawn = {"t": "spawn", "kind": "shell", "cwd": str(tmp_path), "cols": 200, "rows": 50}
    pty = client.request(spawn)["pty"]
    client.request({"t": "attach", "pty": pty, "cols": 200, "rows": 50})
    pump(0.5)
    acks.clear()
    # A few bytes: one ack, on the timer, about ACK_MS later.
    started = time.monotonic()
    link.send_input(pty, b"hi\r")
    assert pump(3, lambda: any(p == pty for p, _o, _t in acks))
    first = next(t for p, _o, t in acks if p == pty)
    assert first - started < 1.0
    acks.clear()
    # Past ACK_BYTES fed: an ack at once. The bytes counted on are cat's own
    # output, in lines the tty hands it whole (under 4096 each), not the
    # tty's echo: the kernel drops echo whenever the service writes the
    # master faster than it reads it (an 8 KiB pty buffer behind a 4 KiB
    # echo buffer), so one 65 KiB line came back as anything from 24 KiB up.
    line = b"x" * 1023 + b"\r"
    link.send_input(pty, line * (protocol.ACK_BYTES // len(line) + 2))
    assert pump(5, lambda: any(o >= protocol.ACK_BYTES for _p, o, _t in acks))
    offsets = [o for _p, o, _t in acks]
    assert offsets == sorted(offsets)


def test_a_request_the_frame_cannot_carry_is_refused_and_leaves_no_pending(link):
    """The review of PR 604, should-fix 1 and nit 12: `_blocking` and `send`
    registered the pending entry before the encode, so an oversized request
    raised ValueError out of `call` (or out of `send`, with `on_refused`
    never called) and the entry stayed in the channel's map for good. The
    encode comes first now, and the refusal is `invalid`."""
    link.connect()
    too_big = {
        "t": "panel.history", "key": "s", "partial": True,
        "shells": [{"ordinal": 0, "text": "y\n" * 500_000}],  # TEXT_MAX chars, 1.5 MB escaped
    }
    with pytest.raises(RequestRefused) as refused:
        link.call(too_big)
    assert refused.value.error == "invalid" and "frame" in refused.value.msgid
    assert link._sync.pending == {} and link._primary.pending == {}
    outcomes = []
    link.send(too_big, lambda fields: outcomes.append(("ok", fields)), lambda r: outcomes.append(("err", r.error)))  # noqa: E501
    assert outcomes == [("err", "invalid")]
    assert link._primary.pending == {}
    # The link is still good for a request that fits.
    assert link.call({"t": "service.status"})["clients"] == 1


def test_an_event_the_frame_cannot_carry_is_dropped_not_raised(link, caplog):
    """NEW-2 of the 604 fix pass's verification: `send_event` encoded with
    no guard, so an oversized event raised ValueError into its caller (a
    resize, an ack). It is logged and dropped; the link keeps serving."""
    link.connect()
    # TEXT_MAX characters, 1.5 MB once escaped.
    too_big = {"t": "tool-reply", "call": "call-1", "ok": True, "text": "y\n" * 500_000}
    assert isinstance(protocol.validate(dict(too_big), protocol.CLIENT), protocol.Message)
    with caplog.at_level("ERROR", logger="collins.api.client"):
        link.send_event(too_big)  # nothing raises
    assert any("tool-reply event not sent" in r.message for r in caplog.records)
    assert link.call({"t": "service.status"})["clients"] == 1


def test_an_event_of_a_type_unknown_here_is_dropped_quietly(caplog, monkeypatch):
    """A service may send an event this build has never heard of (a newer
    family's, sent to every client a session concerns): it is dropped, and
    said at debug, since nothing is wrong and it can come many times a
    minute. An event the table knows and refuses still warns."""
    link = SocketLink("")
    landed = []
    monkeypatch.setattr(link, "_land", landed.append)
    with caplog.at_level("DEBUG", logger="collins.api.client"):
        link._on_text(link._primary, protocol.encode({"t": "from.the.future", "pty": 3}))
        link._on_text(link._primary, protocol.encode({"t": "reach", "pty": "seven"}))
    unknown = [r for r in caplog.records if "from.the.future" in r.getMessage()]
    assert [r.levelname for r in unknown] == ["DEBUG"]
    refused = [r for r in caplog.records if "the protocol refuses" in r.getMessage()]
    assert [r.levelname for r in refused] == ["WARNING"]
    assert landed == []
    # One the table takes lands as ever.
    link._on_text(link._primary, protocol.encode({"t": "pty-exited", "pty": 3, "status": 0}))
    assert len(landed) == 1


# ---- the reach channel (client-reach spec §3.4.4, D23) ---------------------------------


class FakeServer:
    """A server of this process, on a thread and GLib context of its own:
    says yes to a primary and a sync hello, and does *reach* (`refuse`,
    `hold` or `accept`) with a reach channel's."""

    def __init__(self, directory, reach="accept"):
        import threading

        self.path = os.path.join(directory, "fake.sock")
        self.reach = reach
        self.hellos = []  # the channel each hello named ("" for the primary)
        self.behind_reach = []  # sent right behind a reach hello's answer: str or bytes
        self.on_reach = []  # what arrived on a reach channel after its hello, encoded
        self.held = threading.Event()  # a reach hello is waiting for `release`
        self.reach_closed = threading.Event()
        self._waiting = []
        self._connections = []
        self._reach_connections = []
        self._context = GLib.MainContext()
        self._loop = GLib.MainLoop(self._context)
        ready = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(ready,), daemon=True)
        self._thread.start()
        assert ready.wait(5)

    def _run(self, ready):
        from gi.repository import Gio, Soup

        self._context.push_thread_default()
        server = Soup.Server()
        server.add_websocket_handler(api_server.WS_PATH, None, None, self._on_websocket)
        server.listen(Gio.UnixSocketAddress.new(self.path), Soup.ServerListenOptions(0))
        ready.set()
        self._loop.run()
        server.disconnect()

    def _on_websocket(self, _server, _msg, _path, connection, *_rest):
        self._connections.append(connection)
        connection.connect("message", self._on_message)

    def _on_message(self, connection, _kind, payload):
        if connection in self._reach_connections:
            self.on_reach.append(payload.get_data())
            return
        message = protocol.decode(payload.get_data())
        channel = message.get("channel") or ""
        if message["t"] == "hello":
            self.hellos.append(channel)
        if message["t"] == "hello" and channel == protocol.CHANNEL_REACH:
            connection.connect("closed", lambda _c: self.reach_closed.set())
            if self.reach == "hold":
                self._waiting.append((connection, message["id"]))
                self.held.set()
                return
            if self.reach == "refuse":
                refusal = protocol.refuse(message["id"], protocol.ERROR_INVALID, "no such channel", {})
                connection.send_text(protocol.encode(refusal))
                return
        self._accept(connection, message["id"])
        if channel == protocol.CHANNEL_REACH:
            self._reach_connections.append(connection)
            for data in self.behind_reach:
                if isinstance(data, str):
                    connection.send_text(data)
                else:
                    connection.send_binary(data)

    @staticmethod
    def _accept(connection, re_id):
        reply = protocol.reply(
            re_id, protocol=protocol.PROTOCOL, min_protocol=protocol.MIN_PROTOCOL, version="0",
            service_id="fake", host="fake", caps=[protocol.CAP_REACH],
        )  # fmt: skip
        connection.send_text(protocol.encode(reply))

    def release(self):
        """Answer the reach hellos held so far."""

        def answer():
            from gi.repository import Soup

            for connection, re_id in self._waiting:
                if connection.get_state() == Soup.WebsocketState.OPEN:
                    self._accept(connection, re_id)
            self._waiting.clear()

        self._context.invoke_full(GLib.PRIORITY_DEFAULT, answer)

    def stop(self):
        self._loop.quit()
        self._thread.join(5)


@pytest.fixture
def fake_server(tmp_path):
    made = []

    def make(reach):
        import tempfile

        directory = tempfile.mkdtemp(prefix="cr-")  # short: a socket's path is bounded
        server = FakeServer(directory, reach)
        made.append((server, directory))
        link = SocketLink(server.path, device="test")
        link.lost_reasons = []
        link.on_lost = link.lost_reasons.append
        made.append((link, None))
        link.connect()
        return server, link

    yield make
    for thing, directory in reversed(made):
        if directory is None:
            thing.shutdown()
        else:
            thing.stop()
            shutil.rmtree(directory, ignore_errors=True)


def in_thread(call):
    """*call* on a thread: (the thread, the list its result lands in)."""
    import threading

    results = []
    thread = threading.Thread(target=lambda: results.append(call()), daemon=True)
    thread.start()
    return thread, results


def reach_events(link):
    """What `on_reach_closed` and `on_down` hear, in order."""
    import threading

    heard = []
    link.on_reach_closed = lambda: heard.append(("closed", threading.current_thread()))
    link.on_down = lambda: heard.append(("down", threading.current_thread()))
    return heard


def test_whether_a_channel_is_open_survives_a_close_from_another_thread():
    """`open` is asked on `ReachClient`'s thread while the I/O thread's close
    clears the socket: one read of it, so it answers and never raises."""
    from gi.repository import Soup

    from collins.api.client import _Channel

    class Socket:
        def get_state(self):
            return Soup.WebsocketState.OPEN

    class Closing(_Channel):
        """Another thread clears `ws` right after every read of it."""

        reads = 0

        @property
        def ws(self):
            self.reads += 1
            return Socket() if self.reads == 1 else None

        @ws.setter
        def ws(self, _ws):
            pass

    channel = Closing(protocol.CHANNEL_REACH)
    assert channel.open is True and channel.reads == 1
    assert channel.open is False


def test_open_reach_opens_one_channel_that_says_its_name(fake_server):
    server, link = fake_server("accept")
    heard = reach_events(link)
    first, one = in_thread(link.open_reach)
    second, two = in_thread(link.open_reach)
    first.join(10), second.join(10)
    assert one == two == [True] and link.open_reach() is True and link.reach_open
    assert server.hellos == ["", protocol.CHANNEL_SYNC, protocol.CHANNEL_REACH]
    assert heard == []


def test_the_reach_channel_closes_with_the_link(link, service):
    link.connect()
    assert link.open_reach() is True
    heard = reach_events(link)
    channel = link._reach
    link.close()
    assert channel.ws is None and not link._reach.open
    link.connect()
    assert not link._reach.open  # a new connection starts without one
    assert link.open_reach() is True
    channel = link._reach
    service.stop()
    assert pump(5, lambda: bool(link.lost_reasons))
    assert channel.ws is None and not link._reach.open
    # A close the link asked for is no `on_reach_closed`. (The service ends
    # every socket as it stops: the reach channel can be the first to go.)
    assert [what for what, _t in heard[:2]] == ["down", "down"]  # close(), and connect()'s own


@pytest.mark.parametrize("reach", ["refuse", "hold"])
def test_a_reach_channel_that_does_not_open_leaves_the_link_up(fake_server, caplog, reach):
    server, link = fake_server(reach)
    heard = reach_events(link)
    with caplog.at_level("WARNING", logger="collins.api.client"):
        assert link.open_reach(timeout=0.4) is False
    assert any("reach channel did not open" in r.getMessage() for r in caplog.records)
    assert link.connected and link._primary.open and link._sync.open and not link._reach.open
    assert link.send_reach_event({"t": "reach.credit", "stream": 1, "bytes": 1}) is False
    assert server.reach_closed.wait(5)
    pump(0.1)
    assert link.lost_reasons == [] and heard == []
    server.reach = "accept"  # and it can be tried again
    assert link.open_reach() is True


def test_a_failed_reach_open_leaves_calls_answered(link, monkeypatch):
    link.connect()
    real = link._blocking

    def refused(channel, message, timeout):
        if channel.name == protocol.CHANNEL_REACH:
            raise RequestRefused(protocol.ERROR_INVALID, "no", {})
        return real(channel, message, timeout)

    monkeypatch.setattr(link, "_blocking", refused)
    assert link.open_reach() is False
    assert link.call({"t": "service.status"})["clients"] == 1
    pump(0.2)
    assert link.lost_reasons == []


def test_open_reach_needs_a_connection_and_another_thread(link):
    assert link.open_reach() is False
    assert not link._reach.open
    link.connect()
    raised = []

    def on_io():
        try:
            link.open_reach()
        except RuntimeError as exc:
            raised.append(exc)

    link._post(on_io)
    assert pump(5, lambda: bool(raised))
    assert not link._reach.open


def test_the_service_closing_the_reach_channel_alone_is_no_loss(link):
    """D23. A second reach hello of the same client replaces the first,
    which is the service closing that socket and nothing else."""
    link.connect()
    assert link.open_reach() is True
    heard = reach_events(link)
    other = SocketLink(link.path, device="test")
    other.client_id = link.client_id
    try:
        from collins.api.client import _Channel

        other._session_reset()
        channel = _Channel(protocol.CHANNEL_REACH)
        channel.generation = other._generation
        other._open(channel, time.monotonic() + 5)
        other._hello(channel, time.monotonic() + 5)
        assert pump(5, lambda: bool(heard))
        pump(0.2)
        assert heard == [("closed", link._thread)] and not link.reach_open
        assert link.connected and link._primary.open and link._sync.open and link.lost_reasons == []
        assert link.call({"t": "service.status"})["clients"] == 1
        assert link.send_reach_event({"t": "reach.credit", "stream": 1, "bytes": 1}) is False
        assert link.send_reach_frame(1, 0, 0, b"x") is False
        assert link.open_reach() is True
    finally:
        other.shutdown()


def test_the_reach_channel_reads_closed_before_anyone_is_told(link):
    """What `ReachClient`'s stamp rests on: a channel it is told is gone, or
    whose link is, never reads open."""
    link.connect()
    assert link.open_reach() is True and link.reach_open
    read = []
    link.on_down = link.on_reach_closed = lambda: read.append(link.reach_open)
    link._post(lambda: link._reach_closed(link._reach, "a test"))
    assert pump(5, lambda: read == [False])
    assert link.open_reach() is True and link.reach_open
    link.close()
    assert read == [False, False]


def test_a_channel_that_goes_while_the_link_closes_is_no_news(link):
    """The service ends a client's other channels as its primary goes, and
    the word of that can come before `close` has got to them (seen once in a
    run of repeats): it is a close the link asked for all the same."""
    link.connect()
    assert link.open_reach() is True
    heard = []
    link.on_reach_closed = lambda: heard.append("closed")
    channels = [(c.ws, c) for c in (link._reach, link._sync, link._primary)]

    def meanwhile():
        for ws, channel in channels:
            link._on_closed(ws, channel)
        heard.append("down")

    link.on_down = meanwhile
    link.close()
    link.on_down = None
    pump(0.2)
    assert heard == ["down"] and link.lost_reasons == []


def test_on_down_is_called_by_every_close_on_its_thread(link):
    import threading

    heard = []
    link.on_down = lambda: heard.append(threading.current_thread())
    link.connect()  # its leading close
    link.close()
    thread, _ = in_thread(link.close)
    thread.join(5)
    assert heard == [threading.main_thread(), threading.main_thread(), thread]


def test_a_loss_calls_on_down_before_the_main_loop_hears_of_it(link, service):
    link.connect()
    heard = reach_events(link)
    service.stop()
    deadline = time.monotonic() + 5
    while not heard and time.monotonic() < deadline:
        time.sleep(0.005)  # the main loop does not run
    assert heard[0] == ("down", link._thread)
    assert link.lost_reasons == []
    assert pump(5, lambda: bool(link.lost_reasons))


def test_an_on_down_that_raises_does_not_stop_the_close(link, caplog):
    link.connect()

    def fails():
        raise RuntimeError("no")

    link.on_down = fails
    with caplog.at_level("ERROR", logger="collins.api.client"):
        link.close()
    assert any("on_down failed" in r.getMessage() for r in caplog.records)
    assert not link.connected and not link._primary.open and not link._sync.open
    link.on_down = None


@pytest.mark.parametrize("reconnect", [False, True])
def test_an_open_that_outlives_its_link_is_nobodys(fake_server, reconnect):
    server, link = fake_server("hold")
    thread, answers = in_thread(link.open_reach)
    assert server.held.wait(5)
    link.close()
    if reconnect:
        link.connect()
    server.release()
    thread.join(10)
    assert answers == [False]
    assert server.reach_closed.wait(5)
    assert link._reach.ws is None and link.connected is reconnect
    if reconnect:
        server.reach = "accept"
        assert link.open_reach() is True


def test_streams_reach_the_client_off_the_main_loop(fake_server):
    """A stream opened right behind the reach hello's answer is not missed,
    and neither its events nor its frames wait for a main loop."""
    import threading

    server, link = fake_server("accept")
    events, frames = [], []
    link.on_reach_event = lambda event: events.append((event, threading.current_thread()))
    link.on_reach_frame = lambda *args: frames.append((args, threading.current_thread()))
    open_ = {"t": "reach.open", "stream": 4, "pty": 1, "kind": "exec", "argv": ["true"]}
    credit = {"t": "reach.credit", "stream": 4, "bytes": 9}
    server.behind_reach = [
        protocol.encode(open_),
        protocol.pack_frame(protocol.TAG_REACH, protocol.FLAG_REACH_EOF, 4, 0, b"abc"),
        protocol.encode({"t": "pty-exited", "pty": 1, "status": 0}),  # not a stream's: dropped
        protocol.encode({"t": "reach.open", "stream": "four"}),  # not one the table takes
        protocol.pack_frame(protocol.TAG_OUTPUT, 0, 4, 0, b"not a stream's"),
        protocol.encode(credit),
    ]
    assert link.open_reach() is True
    deadline = time.monotonic() + 5
    while len(events) < 2 and time.monotonic() < deadline:
        time.sleep(0.005)  # the main loop does not run
    assert events == [(open_, link._thread), (credit, link._thread)]
    assert frames == [((4, protocol.FLAG_REACH_EOF, b"abc"), link._thread)]


def test_what_is_sent_on_the_reach_channel_arrives_on_it(fake_server):
    server, link = fake_server("accept")
    assert link.open_reach() is True
    assert link.send_reach_event({"t": "reach.result", "stream": 4, "ok": True, "reason": ""}) is True
    assert link.send_reach_frame(4, protocol.FLAG_REACH_ERR, 7, b"oops") is True
    assert pump(5, lambda: len(server.on_reach) >= 2)
    result, frame = server.on_reach
    assert protocol.decode(result) == {"t": "reach.result", "stream": 4, "ok": True, "reason": ""}
    header, data = protocol.unpack_frame(frame)
    assert (header.tag, header.flags, header.stream, header.offset) == (
        protocol.TAG_REACH, protocol.FLAG_REACH_ERR, 4, 7,
    )  # fmt: skip
    assert data == b"oops"


def test_a_reach_event_on_the_primary_reaches_the_ptys_client(monkeypatch):
    link = SocketLink("")
    monkeypatch.setattr(link, "_land", lambda landing: landing())
    heard = []
    link.on_reach_event = lambda event: heard.append("wrong")
    mine, other = (link.pty_client(lambda *a: None, events.append) for events in (heard, []))
    mine.ptys.add(3)
    other.ptys.add(4)
    event = {
        "t": "reach", "pty": 3, "net": False, "routes": [], "exec": True,
        "device": "laptop", "ready": False, "reason": "",
    }  # fmt: skip
    link._on_text(link._primary, protocol.encode(event))
    assert heard == [event]
