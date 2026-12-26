# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The reach relay (`collins/service/reach.py`) on fakes: who serves a pty,
what may be asked of that client, a stream from the ask to each of its
ends, the window in both directions, and the `reach` event. Every effect
the relay has is injected, so there is no socket, no loop and no clock
here but the fakes'."""

import ast
import logging
from pathlib import Path

import pytest

from collins.api import protocol as p
from collins.service import reach
from collins.service.reach import ReachRelay

PTY = 7
WINDOW = p.REACH_WINDOW
FRAME = p.REACH_FRAME_MAX


class Client:
    def __init__(self, device: str, has_reach: bool = True, exec_told: bool = True) -> None:
        self.device = device
        self.has_reach = has_reach  # its reach channel is open
        self.exec_told = exec_told  # its hello listed `reach-exec`
        self.broken = False  # a send down its reach channel fails all the same

    def __repr__(self) -> str:
        return f"<{self.device}>"


class End:
    """A `LocalEnd` that records what the relay tells it."""

    def __init__(self) -> None:
        self.queued = 0
        self.on_data = self.on_eof = self.on_closed = self.on_drained = None
        self.calls: list[tuple] = []
        self.out = bytearray()
        self.err = bytearray()
        self.paused = False

    def accept(self) -> None:
        self.calls.append(("accept",))

    def refuse(self, reason: str) -> None:
        self.calls.append(("refuse", reason))

    def write(self, data: bytes, err: bool = False) -> None:
        assert isinstance(data, bytes)
        (self.err if err else self.out).extend(data)

    def eof(self) -> None:
        self.calls.append(("eof",))

    def close(self, reason, code=None) -> None:
        self.calls.append(("close", reason, code))

    def pause(self) -> None:
        assert not self.paused
        self.paused = True

    def resume(self) -> None:
        assert self.paused
        self.paused = False

    @property
    def detached(self) -> bool:
        return self.on_data is None and self.on_eof is None and self.on_closed is None

    def said(self, name: str) -> list[tuple]:
        return [call for call in self.calls if call[0] == name]


class Forwarder:
    def __init__(self) -> None:
        self.pushes: list[list[str]] = []

    def set_routes(self, routes: list[str]) -> None:
        self.pushes.append(routes)


class World:
    """Everything the relay is handed: the pty table's two questions, the
    three sends, the timers and the clock."""

    def __init__(self) -> None:
        self.attached: dict[int, list[Client]] = {}
        self.active: dict[int, Client | None] = {}
        self.primary: list[tuple[Client, dict]] = []
        self.reach: list[tuple[Client, dict]] = []
        self.frames: list[tuple[Client, int, int, int, bytes]] = []
        self.exec_allowed = True
        self.now = 1000.0
        self.timers: dict[int, tuple[float, object]] = {}
        self._delays: dict[int, int] = {}
        self._timer_id = 0
        self.sessions: dict[int, str] = {}
        self.relay = ReachRelay(
            attached_clients=lambda pty: list(self.attached.get(pty, [])),
            active_client=lambda pty: self.active.get(pty),
            send_primary=self._send_primary,
            send_reach=self._send_reach,
            send_frame=self._send_frame,
            exec_allowed=lambda: self.exec_allowed,
            timeout_add=self._timeout_add,
            source_remove=self._source_remove,
            clock=lambda: self.now,
            session_id=lambda pty: self.sessions.get(pty),
            has_reach=lambda client: client.has_reach,
            exec_told=lambda client: client.exec_told,
        )

    # -- the sends, each held to the table -----------------------------------

    def _send_primary(self, client, event) -> None:
        message = p.validate(event, p.SERVICE)
        assert isinstance(message, p.Message), message
        assert event["t"] == "reach"
        self.primary.append((client, event))

    def _send_reach(self, client, event) -> bool:
        if not client.has_reach or client.broken:
            return False
        message = p.validate(event, p.SERVICE)
        assert isinstance(message, p.Message), message
        assert event["t"] in ("reach.open", "reach.credit", "reach.close")
        self.reach.append((client, event))
        return True

    def _send_frame(self, client, stream, flags, offset, data) -> bool:
        if not client.has_reach or client.broken:
            return False
        assert p.check_frame(p.Header(p.TAG_REACH, flags, stream, offset), p.SERVICE) is None
        assert len(data) <= FRAME
        self.frames.append((client, stream, flags, offset, bytes(data)))
        return True

    # -- timers and the clock ------------------------------------------------

    def _timeout_add(self, ms, callback):
        self._timer_id += 1
        self.timers[self._timer_id] = (self.now + ms / 1000, callback)
        self._delays[self._timer_id] = ms
        return self._timer_id

    def dials(self) -> list[int]:
        """The timers waiting on a client's answer (the others hold a count back)."""
        return [key for key in self.timers if self._delays[key] > reach.COUNTS_HOLD_MS]

    def _source_remove(self, timer) -> None:
        assert timer in self.timers, "a timer removed twice, or after it fired"
        del self.timers[timer]

    def advance(self, seconds: float) -> None:
        end = self.now + seconds
        while True:
            due = sorted((when, key) for key, (when, _cb) in self.timers.items() if when <= end)
            if not due:
                break
            when, key = due[0]
            _when, callback = self.timers.pop(key)
            self.now = max(self.now, when)
            assert callback() is False  # one shot
        self.now = end

    # -- the pty table -------------------------------------------------------

    def attach(self, client: Client, pty: int = PTY, active: bool | None = None) -> None:
        self.attached.setdefault(pty, []).append(client)
        if active or (active is None and self.active.get(pty) is None):
            self.active[pty] = client
        self.relay.client_attached(client, pty)

    def detach(self, client: Client, pty: int = PTY) -> None:
        self.attached[pty].remove(client)
        if self.active.get(pty) is client:
            self.active[pty] = self.attached[pty][0] if self.attached[pty] else None
        self.relay.client_detached(client, pty)

    def make_active(self, client: Client, pty: int = PTY) -> None:
        self.active[pty] = client
        self.relay.role_changed(pty)

    # -- reading what was sent -----------------------------------------------

    def opens(self) -> list[tuple[Client, dict]]:
        return [(c, e) for c, e in self.reach if e["t"] == "reach.open"]

    def closes(self, stream: int | None = None) -> list[dict]:
        return [
            e for _c, e in self.reach if e["t"] == "reach.close" and stream in (None, e["stream"])
        ]

    def credits(self, stream: int) -> list[int]:
        return [e["bytes"] for _c, e in self.reach if e["t"] == "reach.credit" and e["stream"] == stream]

    def last_reach_event(self, client: Client, pty: int = PTY) -> dict:
        return [e for c, e in self.primary if c is client and e["pty"] == pty][-1]

    def payload(self, stream: int) -> bytes:
        return b"".join(data for _c, s, _f, _o, data in self.frames if s == stream)


@pytest.fixture
def world() -> World:
    return World()


def serving(world: World, routes=("192.168.1.0/24",), exec_: bool = True, device: str = "laptop") -> Client:
    """A client attached to PTY, active, offering its network and machine."""
    client = Client(device)
    world.attach(client)
    world.relay.offer(client, PTY, bool(routes), list(routes), exec_)
    return client


def open_tcp(world: World, host: str = "192.168.1.50", port: int = 8080, pty: int = PTY):
    """Ask for a connection and answer it ok: (stream id, client, end)."""
    end = End()
    before = len(world.opens())
    world.relay.open_tcp(pty, host, port, end)
    assert len(world.opens()) == before + 1, end.calls
    client, event = world.opens()[-1]
    world.relay.result(client, event["stream"], True)
    assert end.calls == [("accept",)]
    return event["stream"], client, end


def open_exec(world: World, argv=("git", "status"), pty: int = PTY):
    end = End()
    before = len(world.opens())
    world.relay.open_exec(pty, list(argv), end)
    assert len(world.opens()) == before + 1, end.calls
    client, event = world.opens()[-1]
    world.relay.result(client, event["stream"], True)
    return event["stream"], client, end


# ---- the module ------------------------------------------------------------


def test_the_relay_imports_no_gi_and_only_the_protocol_of_collins():
    tree = ast.parse(Path(reach.__file__).read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add("." * node.level + (node.module or ""))
    assert imported == {
        "__future__", "ipaddress", "logging", "re", "time", "collections", "collections.abc", "typing",
        "..api",
        # The question to the machine and a launch's config, beside the relay.
        "os", "shutil", "subprocess", "sys", "threading", "dataclasses", "json", "..",
    }  # fmt: skip


def test_the_relays_words_are_the_contracts():
    assert reach.REFUSALS == {"disabled", "policy", "refused", "unreachable", "timeout", "limit", "error"}
    assert reach.CLOSE_REASONS == {
        "eof", "reset", "exit", "offer", "detach", "gone", "pty", "limit", "window", "timeout", "error",
    }  # fmt: skip
    assert reach.READY_REASONS == {"off", "starting", "unavailable", "failed"}
    assert reach.COUNTS_HOLD_MS == 500
    assert all(len(word) <= p.SHORT_MAX for word in reach.REFUSALS | reach.CLOSE_REASONS)


# ---- an offer's routes -----------------------------------------------------


def test_cleaning_keeps_networks_and_drops_everything_else():
    assert reach.clean_routes(["192.168.1.0/24", "10.0.0.0/8", "172.16.5.4/32"]) == [
        "192.168.1.0/24", "10.0.0.0/8", "172.16.5.4/32",
    ]  # fmt: skip
    dropped = [
        "192.168.1.1/24",  # host bits set
        "192.168.1.0",  # no prefix
        "192.168.1.0/255.255.255.0",  # a netmask is not a prefix length
        "192.168.1.0/33",
        "192.168.1/24",
        "192.168.01.0/24",  # a leading zero
        "256.0.0.0/8",
        "nas.local/24",
        " 10.0.0.0/8",
        "10.0.0.0/8 ",
        "10.0.0.0/08",
        "fe80::/10",
        "",
        "0.0.0.0/0",  # overlaps all three forbidden ranges
        "0.0.0.0/8",
        "0.1.2.0/24",
        "127.0.0.0/8",
        "127.0.0.1/32",  # a client's loopback
        "126.0.0.0/7",  # reaches into the loopback
        "224.0.0.0/4",
        "239.1.2.3/32",
        "240.0.0.0/4",
        "255.255.255.255/32",
        "128.0.0.0/1",  # holds 224.0.0.0/3
        7,
        None,
        ["10.0.0.0/8"],
    ]
    assert reach.clean_routes(dropped) == []
    assert reach.clean_routes([*dropped, "10.1.0.0/16"]) == ["10.1.0.0/16"]
    assert reach.clean_routes(["10.0.0.0/8", "10.0.0.0/8"]) == ["10.0.0.0/8"]
    assert reach.clean_routes("10.0.0.0/8") == []
    assert reach.clean_routes(None) == []
    many = [f"10.{n}.0.0/16" for n in range(p.REACH_ROUTES_MAX + 5)]
    assert reach.clean_routes(many) == many[: p.REACH_ROUTES_MAX]


def test_an_address_is_inside_a_route_only_as_a_literal():
    routes = ["192.168.1.0/24", "10.0.0.0/8"]
    assert reach.host_in_routes("192.168.1.50", routes)
    assert reach.host_in_routes("10.255.255.255", routes)
    for host in ("192.168.2.1", "nas.local", "localhost", "192.168.1.050", "192.168.1.5 ", "", None, 5):
        assert not reach.host_in_routes(host, routes), host
    assert not reach.host_in_routes("192.168.1.50", [])


def test_an_offer_is_cleaned_before_it_is_used(world):
    client = Client("laptop")
    world.attach(client)
    world.relay.offer(client, PTY, True, ["192.168.1.0/24", "127.0.0.0/8", "192.168.9.9/24", "bogus"], False)
    assert world.relay.snapshot(PTY)["routes"] == ["192.168.1.0/24"]
    end = End()
    world.relay.open_tcp(PTY, "127.0.0.1", 22, end)
    assert end.calls == [("refuse", "policy")]
    assert world.opens() == []


# ---- who serves ------------------------------------------------------------


def test_nobody_serves_until_a_client_offers(world):
    client = Client("laptop")
    world.attach(client)
    assert world.last_reach_event(client) == {
        "t": "reach", "pty": PTY, "ready": False, "reason": "off", "net": False, "exec": False,
        "device": "", "routes": [], "streams": 0, "commands": 0,
    }  # fmt: skip
    for ask in (
        lambda end: world.relay.open_tcp(PTY, "192.168.1.50", 80, end),
        lambda end: world.relay.open_exec(PTY, ["true"], end),
    ):
        end = End()
        ask(end)
        assert end.calls == [("refuse", "disabled")]
    assert world.reach == [] and world.frames == [] and world.timers == {}


def test_the_active_client_serves_when_its_offer_says_the_kind(world):
    desk, laptop = Client("desk"), Client("laptop")
    world.attach(desk, active=True)
    world.attach(laptop)
    world.relay.offer(desk, PTY, True, ["10.0.0.0/8"], False)
    world.now += 1
    world.relay.offer(laptop, PTY, True, ["10.0.0.0/8"], True)  # more recent, not active
    stream, client, _end = open_tcp(world, "10.0.0.5")
    assert client is desk
    snapshot = world.relay.snapshot(PTY)
    assert snapshot["net"] and snapshot["exec"] and snapshot["device"] == "desk"
    # The kinds are picked apart: only the laptop offers its machine.
    _stream, client, _end = open_exec(world)
    assert client is laptop


def test_another_attached_client_serves_when_the_active_one_does_not_offer(world):
    desk, laptop = Client("desk"), Client("laptop")
    world.attach(desk, active=True)
    world.attach(laptop)
    world.relay.offer(laptop, PTY, True, ["10.0.0.0/8"], False)
    _stream, client, _end = open_tcp(world, "10.0.0.5")
    assert client is laptop
    assert world.relay.snapshot(PTY)["device"] == "laptop"
    # An offer of the other kind alone does not make the active client serve this one.
    world.relay.offer(desk, PTY, False, [], True)
    _stream, client, _end = open_tcp(world, "10.0.0.6")
    assert client is laptop
    assert world.relay.snapshot(PTY)["device"] == "laptop"  # the network's serving client names it


def test_the_most_recent_offer_wins_among_the_others(world):
    active, first, second = Client("active"), Client("first"), Client("second")
    world.attach(active, active=True)
    world.attach(first)
    world.attach(second)
    world.relay.offer(first, PTY, True, ["10.0.0.0/8"], False)
    world.relay.offer(second, PTY, True, ["10.0.0.0/8"], False)  # the same clock tick: still later
    assert open_tcp(world, "10.0.0.5")[1] is second
    world.now += 5
    world.relay.offer(first, PTY, True, ["10.0.0.0/8"], False)  # said again: now the most recent
    assert open_tcp(world, "10.0.0.5")[1] is first


def test_an_offer_serves_with_no_attach_at_all(world):
    away = Client("away")
    world.relay.offer(away, PTY, True, ["10.0.0.0/8"], True)
    assert open_tcp(world, "10.0.0.5")[1] is away
    assert open_exec(world)[1] is away
    # Attaching gives it nothing it had not, and moves nothing.
    world.attach(away)
    assert world.last_reach_event(away)["net"] is True and world.closes() == []
    assert open_tcp(world, "10.0.0.6")[1] is away


def test_an_unattached_offer_is_ranked_like_any_other(world):
    desk, away = Client("desk"), Client("away")
    world.attach(desk, active=True)
    world.relay.offer(desk, PTY, False, [], True)
    world.relay.offer(away, PTY, False, [], True)  # the most recent
    assert open_exec(world)[1] is desk  # the active client's still wins
    world.active[PTY] = None
    world.relay.role_changed(PTY)
    assert open_exec(world)[1] is away  # else the most recent, attached or not
    away.has_reach = False
    assert open_exec(world)[1] is desk  # with its channel down it serves nothing
    away.has_reach, away.exec_told = True, False
    assert open_exec(world)[1] is desk  # nor a command its hello said nothing of


def test_an_offer_is_per_pty(world):
    client = Client("laptop")
    world.attach(client, pty=PTY)
    world.attach(client, pty=8)
    world.relay.offer(client, PTY, True, ["10.0.0.0/8"], True)
    end = End()
    world.relay.open_tcp(8, "10.0.0.5", 80, end)
    assert end.calls == [("refuse", "disabled")]
    assert world.relay.snapshot(8)["net"] is False


def test_one_client_cannot_fill_the_offer_table(world, monkeypatch):
    monkeypatch.setattr(reach, "OFFERS_PER_CLIENT", 3)
    client = Client("noisy")
    for pty in range(1, 6):
        world.relay.offer(client, pty, True, ["10.0.0.0/8"], False)
    assert sorted(world.relay._offers[client]) == [1, 2, 3]
    world.relay.offer(client, 2, False, [], True)  # one it holds is still replaced
    assert world.relay._offers[client][2].exec is True
    world.relay.offer(client, 1, False, [], False)  # and withdrawn
    assert sorted(world.relay._offers[client]) == [2, 3]


# ---- what may be asked -----------------------------------------------------


def test_an_address_outside_the_offered_routes_is_refused(world):
    serving(world, routes=("192.168.1.0/24",))
    for host, port, reason in (
        ("192.168.2.50", 80, "policy"),
        ("8.8.8.8", 53, "policy"),
        ("nas.local", 80, "policy"),
        ("192.168.1.50", 0, "error"),
        ("192.168.1.50", 70000, "error"),
        ("192.168.1.50", "80", "error"),
    ):
        end = End()
        world.relay.open_tcp(PTY, host, port, end)
        assert end.calls == [("refuse", reason)], (host, port)
    assert world.opens() == []
    assert world.relay.stream_count() == 0


def test_a_network_offer_with_no_usable_route_reaches_nothing(world):
    client = Client("laptop")
    world.attach(client)
    world.relay.offer(client, PTY, True, ["127.0.0.0/8"], False)
    assert world.relay.snapshot(PTY)["net"] is True and world.relay.snapshot(PTY)["routes"] == []
    end = End()
    world.relay.open_tcp(PTY, "127.0.0.1", 80, end)
    assert end.calls == [("refuse", "policy")]


def test_the_stream_limit_per_pty(world):
    serving(world)
    for _ in range(p.REACH_STREAMS_MAX):
        open_tcp(world)
    end = End()
    world.relay.open_tcp(PTY, "192.168.1.50", 80, end)
    assert end.calls == [("refuse", "limit")]
    end = End()
    world.relay.open_exec(PTY, ["true"], end)
    assert end.calls == [("refuse", "limit")]
    # Another pty has a count of its own.
    client = world.attached[PTY][0]
    world.attach(client, pty=8)
    world.relay.offer(client, 8, True, ["192.168.1.0/24"], False)
    open_tcp(world, pty=8)


def test_the_command_limit_per_pty(world):
    serving(world)
    for _ in range(p.REACH_EXEC_MAX):
        open_exec(world)
    end = End()
    world.relay.open_exec(PTY, ["true"], end)
    assert end.calls == [("refuse", "limit")]
    open_tcp(world)  # a connection still fits
    assert world.relay.snapshot(PTY)["commands"] == p.REACH_EXEC_MAX


def test_a_command_the_wire_cannot_carry_is_refused(world):
    serving(world)
    for argv in (
        [],
        [""],
        ["x"] * (p.REACH_ARGV_MAX + 1),
        ["echo", "a" * (p.REACH_ARG_MAX + 1)],
        ["echo", "é" * (p.REACH_ARG_MAX // 2 + 1)],  # counted in bytes of UTF-8
        ["echo", "nul\0inside"],
        ["echo", 5],
        "echo hi",
        None,
    ):
        end = End()
        world.relay.open_exec(PTY, argv, end)
        assert end.calls == [("refuse", "error")], argv
    assert world.opens() == []
    _stream, _client, _end = open_exec(world, ["x"] * p.REACH_ARGV_MAX)


def test_commands_are_refused_while_the_service_has_them_off(world):
    client = serving(world)
    world.exec_allowed = False
    end = End()
    world.relay.open_exec(PTY, ["true"], end)
    assert end.calls == [("refuse", "disabled")]
    assert world.opens() == []
    snapshot = world.relay.snapshot(PTY)
    assert snapshot["exec"] is False and snapshot["net"] is True
    open_tcp(world)  # the network is another switch
    world.exec_allowed = True
    assert open_exec(world)[1] is client


def test_a_client_with_no_reach_channel_serves_nothing(world):
    client = Client("laptop", has_reach=False)
    world.attach(client)
    world.relay.offer(client, PTY, True, ["192.168.1.0/24"], True)
    snapshot = world.relay.snapshot(PTY)
    assert not snapshot["net"] and not snapshot["exec"] and snapshot["routes"] == []
    for ask in (
        lambda end: world.relay.open_tcp(PTY, "192.168.1.50", 80, end),
        lambda end: world.relay.open_exec(PTY, ["true"], end),
    ):
        end = End()
        ask(end)
        assert end.calls == [("refuse", "disabled")]
    assert world.relay.stream_count() == 0 and world.dials() == []
    # Its offer was kept all the while: the channel opening is all it takes.
    client.has_reach = True
    world.relay.channel_opened(client)
    assert world.last_reach_event(client)["net"] is True
    assert world.last_reach_event(client)["routes"] == ["192.168.1.0/24"]
    assert open_tcp(world)[1] is client


def test_another_client_serves_while_the_active_one_has_no_reach_channel(world):
    desk, laptop = Client("desk", has_reach=False), Client("laptop")
    forwarder = Forwarder()
    world.relay.register_forwarder(PTY, forwarder)
    world.attach(desk, active=True)
    world.attach(laptop)
    world.relay.offer(desk, PTY, True, ["10.0.0.0/8"], True)
    world.relay.offer(laptop, PTY, True, ["192.168.1.0/24"], True)
    assert world.last_reach_event(desk)["device"] == "laptop"
    assert forwarder.pushes[-1] == ["192.168.1.0/24"]
    assert open_tcp(world)[1] is laptop and open_exec(world)[1] is laptop
    # The active client's channel opens: it serves the later streams, as the rule has it.
    desk.has_reach = True
    world.relay.channel_opened(desk)
    assert world.last_reach_event(laptop)["device"] == "desk"
    assert forwarder.pushes[-1] == ["10.0.0.0/8"]
    assert open_tcp(world, "10.1.2.3")[1] is desk
    assert world.relay.stream_count() == 3 and world.closes() == []  # the laptop's streams stay its own
    # ... and closes again, alone: its streams end, and the laptop serves once more.
    desk.has_reach = False
    world.relay.client_gone(desk, offers=False)
    assert world.relay.stream_count() == 2
    assert world.last_reach_event(laptop)["device"] == "laptop"
    assert forwarder.pushes[-1] == ["192.168.1.0/24"]
    assert desk in world.relay._offers


def test_a_send_that_fails_ends_the_ask_at_once(world):
    """The channel is there by every account and the send still fails (it
    closed this instant): the stream is refused now, not at the dial's
    timeout."""
    client = serving(world)
    client.broken = True
    end = End()
    world.relay.open_tcp(PTY, "192.168.1.50", 80, end)
    assert end.calls == [("refuse", "error")]
    assert world.relay.stream_count() == 0 and world.dials() == []


def test_a_command_that_fits_no_frame_is_refused_at_once(world):
    """Every argument inside its bound and the whole `reach.open` past the
    frame: it is never asked, so nothing waits twelve seconds on an event
    that was never sent."""
    serving(world)
    argv = ["x" * p.REACH_ARG_MAX] * (p.MAX_FRAME // p.REACH_ARG_MAX + 1)
    assert len(argv) <= p.REACH_ARGV_MAX and reach.argv_fits(argv)
    end = End()
    world.relay.open_exec(PTY, argv, end)
    assert end.calls == [("refuse", "error")]
    assert world.opens() == [] and world.relay.stream_count() == 0 and world.timers == {}
    assert end.detached
    # One that fits the frame with room to spare is asked.
    assert open_exec(world, ["x" * p.REACH_ARG_MAX] * 8)[2].calls == [("accept",)]


def test_a_command_is_asked_only_of_a_client_whose_hello_listed_it(world):
    """The setting went on after this client's hello said the server opens
    no command: it is asked for none until it says hello again."""
    untold = Client("desk", exec_told=False)
    world.attach(untold, active=True)
    world.relay.offer(untold, PTY, True, ["192.168.1.0/24"], True)
    snapshot = world.relay.snapshot(PTY)
    assert snapshot["net"] is True and snapshot["exec"] is False
    end = End()
    world.relay.open_exec(PTY, ["true"], end)
    assert end.calls == [("refuse", "disabled")] and world.opens() == []
    assert open_tcp(world)[1] is untold  # its network is another matter
    # A client that was told serves the commands, active or not.
    told = Client("laptop")
    world.attach(told)
    world.relay.offer(told, PTY, False, [], True)
    assert world.last_reach_event(untold)["exec"] is True
    assert open_exec(world)[1] is told


# ---- ask, result, open -----------------------------------------------------


def test_ask_result_open(world):
    client = serving(world)
    end = End()
    world.relay.open_tcp(PTY, "192.168.1.50", 8080, end)
    assert world.opens() == [
        (
            client,
            {"t": "reach.open", "stream": 1, "pty": PTY, "kind": "tcp", "host": "192.168.1.50", "port": 8080},
        )
    ]
    assert end.calls == []  # nothing until the client answers
    (dial,) = world.dials()
    assert world.timers[dial][0] - world.now == p.REACH_DIAL_S + reach.DIAL_GRACE_S
    assert world.relay.snapshot(PTY)["streams"] == 1
    world.relay.result(client, 1, True)
    assert end.calls == [("accept",)]
    assert world.dials() == []
    world.relay.result(client, 1, True)  # a second answer is dropped
    world.relay.result(client, 1, False, "refused")
    assert end.calls == [("accept",)] and world.relay.stream_count() == 1


def test_a_command_is_asked_with_its_argv(world):
    client = serving(world)
    end = End()
    world.relay.open_exec(PTY, ["git", "log", "--oneline"], end)
    assert world.opens() == [
        (
            client,
            {"t": "reach.open", "stream": 1, "pty": PTY, "kind": "exec", "argv": ["git", "log", "--oneline"]},
        )
    ]
    snapshot = world.relay.snapshot(PTY)
    assert (snapshot["streams"], snapshot["commands"]) == (1, 1)


def test_stream_ids_count_up_wrap_and_skip_the_live(world):
    serving(world)
    first, _c, _e = open_tcp(world)
    second, _c, _e = open_tcp(world)
    assert (first, second) == (1, 2)
    world.relay._next_stream = p.U32_MAX
    third, _c, _e = open_tcp(world)
    fourth, _c, _e = open_tcp(world)  # wraps to 1 and 2, both live: 3
    assert (third, fourth) == (p.U32_MAX, 3)


@pytest.mark.parametrize("reason", sorted(reach.REFUSALS))
def test_a_refusal_reaches_the_session_with_its_reason(world, reason):
    client = serving(world)
    end = End()
    world.relay.open_tcp(PTY, "192.168.1.50", 8080, end)
    world.relay.result(client, 1, False, reason)
    assert end.calls == [("refuse", reason)]
    assert end.detached
    assert world.relay.stream_count() == 0 and world.dials() == []
    assert world.closes() == []  # the client refused: it is told nothing back
    world.relay.result(client, 1, True)  # too late
    assert end.calls == [("refuse", reason)]


def test_a_refusal_with_a_word_of_its_own_is_an_error(world):
    client = serving(world)
    for reason in ("nope", "", None, "exit"):
        end = End()
        world.relay.open_tcp(PTY, "192.168.1.50", 8080, end)
        world.relay.result(client, world.opens()[-1][1]["stream"], False, reason)
        assert end.calls == [("refuse", "error")], reason


def test_only_the_streams_own_client_answers_for_it(world):
    client = serving(world)
    other = Client("other")
    world.attach(other, active=False)
    end = End()
    world.relay.open_tcp(PTY, "192.168.1.50", 8080, end)
    world.relay.result(other, 1, True)
    world.relay.close(other, 1, "error")
    world.relay.credit(other, 1, 10)
    world.relay.frame(other, 1, 0, b"x")
    assert end.calls == [] and world.relay.stream_count() == 1
    world.relay.result(client, 1, True)
    world.relay.frame(other, 1, 0, b"x")
    world.relay.close(other, 1, "eof")
    assert bytes(end.out) == b"" and world.relay.stream_count() == 1


def test_no_answer_in_time_is_a_refusal_and_the_client_is_told(world):
    client = serving(world)
    end = End()
    world.relay.open_tcp(PTY, "192.168.1.50", 8080, end)
    world.advance(p.REACH_DIAL_S + reach.DIAL_GRACE_S - 0.01)
    assert end.calls == []
    world.advance(0.02)
    assert end.calls == [("refuse", "timeout")]
    assert world.closes() == [{"t": "reach.close", "stream": 1, "reason": "timeout"}]
    assert world.relay.stream_count() == 0 and world.dials() == []
    world.relay.result(client, 1, True)  # the answer that came too late
    assert end.calls == [("refuse", "timeout")]


def test_an_answered_stream_never_times_out(world):
    stream, _client, end = open_tcp(serving(world) and world)
    world.advance(3600)
    assert world.relay.stream_count() == 1 and end.calls == [("accept",)] and world.closes(stream) == []


# ---- data, toward the client -----------------------------------------------


def test_bytes_from_the_session_go_out_in_frames_with_offsets(world):
    stream, client, end = open_tcp(serving(world) and world)
    end.on_data(b"hello")
    end.on_data(b" world")
    assert world.frames == [(client, stream, 0, 0, b"hello"), (client, stream, 0, 5, b" world")]
    big = bytes(range(256)) * 600  # 153,600 bytes: three frames
    end.on_data(big)
    sizes = [len(data) for _c, _s, _f, _o, data in world.frames[2:]]
    assert sizes == [FRAME, FRAME, len(big) - 2 * FRAME]
    assert [offset for _c, _s, _f, offset, _d in world.frames[2:]] == [11, 11 + FRAME, 11 + 2 * FRAME]
    assert world.payload(stream) == b"hello world" + big
    assert not end.paused


def test_the_sender_stops_at_the_window_and_resumes_on_credit(world):
    stream, client, end = open_tcp(serving(world) and world)
    data = bytes(i % 251 for i in range(WINDOW + 100_000))
    end.on_data(data[: WINDOW - 10])
    assert not end.paused
    end.on_data(data[WINDOW - 10 :])
    assert len(world.payload(stream)) == WINDOW  # exactly the window, not a byte over
    assert end.paused
    world.relay.credit(client, stream, 40_000)
    assert len(world.payload(stream)) == WINDOW + 40_000
    assert end.paused  # still something waiting
    world.relay.credit(client, stream, WINDOW)  # more than is owed: capped at the window
    assert world.payload(stream) == data
    assert not end.paused
    # Capped: after the rest went out, at most a window can be outstanding again.
    end.on_data(bytes(WINDOW + 5))
    assert len(world.payload(stream)) == len(data) + WINDOW - (len(data) - WINDOW - 40_000)
    assert end.paused


def test_a_credit_is_only_ever_a_positive_count_from_the_streams_client(world):
    stream, client, end = open_tcp(serving(world) and world)
    end.on_data(bytes(WINDOW + 10))
    for bad in (0, -5, True, None, "10", 1.5):
        world.relay.credit(client, stream, bad)
    assert len(world.payload(stream)) == WINDOW and end.paused
    world.relay.credit(client, 999, 10)  # an unknown stream
    world.relay.credit(client, stream, 10)
    assert len(world.payload(stream)) == WINDOW + 10 and not end.paused


def test_an_end_that_ignores_pause_is_cut_off(world):
    stream, client, end = open_tcp(serving(world) and world)
    end.on_data(bytes(WINDOW))
    feed = end.on_data
    for _ in range(reach.PENDING_MAX // FRAME):
        feed(bytes(FRAME))
    assert world.relay.stream_count() == 1
    feed(b"x")
    assert world.relay.stream_count() == 0
    assert world.closes(stream) == [{"t": "reach.close", "stream": stream, "reason": "error"}]
    assert end.said("close") == [("close", "error", None)]


# ---- data, toward the session ----------------------------------------------


def test_bytes_from_the_client_reach_the_session_and_are_credited_by_the_quarter(world):
    stream, client, end = open_tcp(serving(world) and world)
    quarter = WINDOW // 4
    world.relay.frame(client, stream, 0, b"a" * (quarter - 1))
    assert bytes(end.out) == b"a" * (quarter - 1)
    assert world.credits(stream) == []  # under a quarter: nothing owed yet
    world.relay.frame(client, stream, 0, b"b")
    assert world.credits(stream) == [quarter]
    world.relay.frame(client, stream, 0, b"c" * FRAME)
    assert world.credits(stream) == [quarter, FRAME]
    assert len(end.out) == quarter + FRAME


def test_credit_waits_for_the_session_end_to_write_on(world):
    stream, client, end = open_tcp(serving(world) and world)
    end.queued = 1  # its socket is full
    for _ in range(4):
        world.relay.frame(client, stream, 0, bytes(FRAME))
    assert world.credits(stream) == []  # a whole window owed, none passed on
    assert world.relay.stream_count() == 1
    end.queued = 0
    end.on_drained()
    assert world.credits(stream) == [WINDOW]
    for _ in range(4):
        world.relay.frame(client, stream, 0, bytes(FRAME))
    assert world.relay.stream_count() == 1


def test_a_frame_over_the_window_ends_the_stream(world):
    stream, client, end = open_tcp(serving(world) and world)
    end.queued = 1  # nothing is credited back
    for _ in range(4):
        world.relay.frame(client, stream, 0, bytes(FRAME))
    assert len(end.out) == WINDOW
    world.relay.frame(client, stream, 0, b"x")
    assert world.closes(stream) == [{"t": "reach.close", "stream": stream, "reason": "window"}]
    assert end.said("close") == [("close", "window", None)]
    assert len(end.out) == WINDOW  # the byte over was never passed on
    assert world.relay.stream_count() == 0


def test_a_frame_over_the_frame_bound_ends_the_stream(world):
    stream, client, end = open_tcp(serving(world) and world)
    world.relay.frame(client, stream, 0, bytes(FRAME + 1))
    assert world.closes(stream) == [{"t": "reach.close", "stream": stream, "reason": "error"}]
    assert bytes(end.out) == b""


def test_frames_for_no_stream_are_dropped(world):
    client = serving(world)
    world.relay.frame(client, 5, 0, b"x")  # never opened
    end = End()
    world.relay.open_tcp(PTY, "192.168.1.50", 80, end)
    world.relay.frame(client, 1, 0, b"x")  # asked, not opened yet
    assert bytes(end.out) == b"" and end.calls == []
    world.relay.result(client, 1, True)
    world.relay.close(client, 1, "eof")
    world.relay.frame(client, 1, 0, b"x")  # ended
    assert bytes(end.out) == b""
    assert world.closes() == []


# ---- EOF, and stderr -------------------------------------------------------


def test_eof_from_the_session_half_closes_toward_the_client(world):
    stream, client, end = open_tcp(serving(world) and world)
    end.on_data(b"request")
    end.on_eof()
    assert world.frames[-1] == (client, stream, p.FLAG_REACH_EOF, 7, b"")
    assert world.relay.stream_count() == 1  # only half closed
    world.relay.frame(client, stream, 0, b"response")
    assert bytes(end.out) == b"response"
    end.on_data(b"more")  # after its own EOF: nothing goes out
    assert world.payload(stream) == b"request"


def test_eof_from_the_session_waits_behind_a_full_window(world):
    stream, client, end = open_tcp(serving(world) and world)
    end.on_data(bytes(WINDOW + 3))
    end.on_eof()
    assert all(flags == 0 for _c, _s, flags, _o, _d in world.frames)
    world.relay.credit(client, stream, 3)
    assert world.frames[-1] == (client, stream, p.FLAG_REACH_EOF, WINDOW + 3, b"")
    assert [f for _c, _s, f, _o, _d in world.frames].count(p.FLAG_REACH_EOF) == 1


def test_eof_from_the_client_half_closes_toward_the_session(world):
    stream, client, end = open_tcp(serving(world) and world)
    world.relay.frame(client, stream, p.FLAG_REACH_EOF, b"last")
    assert bytes(end.out) == b"last" and end.said("eof") == [("eof",)]
    assert world.relay.stream_count() == 1
    end.on_data(b"still flowing")
    assert world.payload(stream) == b"still flowing"
    # A frame after its sender's EOF breaks the stream.
    world.relay.frame(client, stream, 0, b"x")
    assert world.closes(stream) == [{"t": "reach.close", "stream": stream, "reason": "error"}]


def test_a_connection_is_over_when_both_halves_said_eof(world):
    stream, client, end = open_tcp(serving(world) and world)
    end.on_eof()
    world.relay.frame(client, stream, p.FLAG_REACH_EOF, b"")
    assert world.closes(stream) == [{"t": "reach.close", "stream": stream, "reason": "eof"}]
    assert end.calls == [("accept",), ("eof",), ("close", "eof", None)]
    assert world.relay.stream_count() == 0
    # The other order, with the session's end still writing what it was given.
    stream, client, end = open_tcp(world)
    end.queued = 9
    world.relay.frame(client, stream, p.FLAG_REACH_EOF, b"tail")
    end.on_eof()
    assert world.closes(stream) == []  # not before the tail is written on
    end.queued = 0
    end.on_drained()
    assert world.closes(stream) == [{"t": "reach.close", "stream": stream, "reason": "eof"}]


def test_a_command_outlives_both_eofs_until_its_exit(world):
    stream, client, end = open_exec(serving(world) and world)
    end.on_eof()  # stdin closed
    world.relay.frame(client, stream, p.FLAG_REACH_EOF, b"out")
    assert world.relay.stream_count() == 1 and world.closes(stream) == []
    world.relay.close(client, stream, "exit", 3)
    assert end.calls[-1] == ("close", "exit", 3)


def test_the_stderr_flag_marks_a_commands_stderr_only(world):
    stream, client, end = open_exec(serving(world) and world)
    world.relay.frame(client, stream, 0, b"out")
    world.relay.frame(client, stream, p.FLAG_REACH_ERR, b"oops")
    assert (bytes(end.out), bytes(end.err)) == (b"out", b"oops")
    # On a connection the flag is invalid: the frame is dropped, the stream stays.
    tcp, client, tcp_end = open_tcp(world)
    world.relay.frame(client, tcp, p.FLAG_REACH_ERR, b"nope")
    assert (bytes(tcp_end.out), bytes(tcp_end.err)) == (b"", b"")
    assert world.relay.stream_count() == 2 and world.closes() == []
    world.relay.frame(client, tcp, 0, b"fine")
    assert bytes(tcp_end.out) == b"fine"


# ---- close, from each side, twice ------------------------------------------


def test_a_close_from_the_client_ends_the_stream_and_a_second_is_dropped(world):
    stream, client, end = open_tcp(serving(world) and world)
    world.relay.close(client, stream, "reset")
    assert end.calls == [("accept",), ("close", "reset", None)]
    assert end.detached
    assert world.closes() == []  # the client closed: nothing is echoed
    assert world.relay.stream_count() == 0
    world.relay.close(client, stream, "reset")
    world.relay.close(client, stream, "eof")
    assert end.calls == [("accept",), ("close", "reset", None)]


def test_a_commands_exit_carries_its_code(world):
    stream, client, end = open_exec(serving(world) and world)
    world.relay.frame(client, stream, 0, b"done\n")
    world.relay.close(client, stream, "exit", 137)
    assert end.calls == [("accept",), ("close", "exit", 137)]
    # A code means nothing on a connection, and a word of its own is an error.
    tcp, client, tcp_end = open_tcp(world)
    world.relay.close(client, tcp, "something", 4)
    assert tcp_end.calls == [("accept",), ("close", "error", None)]
    for code in (True, "1", None):
        stream, client, end = open_exec(world)
        world.relay.close(client, stream, "exit", code)
        assert end.calls[-1] == ("close", "exit", None), code


def test_a_command_from_the_ask_to_its_exit(world):
    """What the reach socket's end sees of a command, whole and in order."""
    client = serving(world)
    end = End()
    world.relay.open_exec(PTY, ["sh", "-c", "cat; exit 3"], end)
    stream = world.opens()[-1][1]["stream"]
    assert end.calls == [] and not end.detached
    world.relay.result(client, stream, True)
    end.on_data(b"typed")
    end.on_eof()
    assert world.payload(stream) == b"typed"
    world.relay.frame(client, stream, 0, b"typed")
    world.relay.frame(client, stream, p.FLAG_REACH_ERR, b"oops")
    assert end.calls == [("accept",)]  # both of its inputs' ends said, and still open
    world.relay.close(client, stream, "exit", 3)
    assert end.calls == [("accept",), ("close", "exit", 3)] and end.detached
    assert (bytes(end.out), bytes(end.err)) == (b"typed", b"oops")
    assert world.relay.stream_count() == 0


def test_a_close_before_the_answer_is_a_refusal(world):
    client = serving(world)
    for reason, told in (("unreachable", "unreachable"), ("exit", "error"), (None, "error")):
        end = End()
        world.relay.open_tcp(PTY, "192.168.1.50", 80, end)
        world.relay.close(client, world.opens()[-1][1]["stream"], reason)
        assert end.calls == [("refuse", told)]
    assert world.dials() == [] and world.relay.stream_count() == 0


def test_the_session_end_going_away_closes_the_stream_once(world):
    stream, client, end = open_tcp(serving(world) and world)
    gone = end.on_closed
    gone()
    assert world.closes(stream) == [{"t": "reach.close", "stream": stream, "reason": "reset"}]
    assert end.calls == [("accept",)]  # it closed itself: it is told nothing
    assert end.detached
    gone()  # idempotent
    world.relay.close(client, stream, "eof")
    assert len(world.closes(stream)) == 1 and world.relay.stream_count() == 0


def test_an_end_that_raises_does_not_break_the_books(world, caplog):
    client = serving(world)

    class Broken(End):
        def accept(self):
            raise RuntimeError("boom")

        def close(self, code=None):
            raise RuntimeError("boom")

    end = Broken()
    world.relay.open_tcp(PTY, "192.168.1.50", 80, end)
    with caplog.at_level(logging.ERROR, logger="collins.service.reach"):
        world.relay.result(client, 1, True)
        world.relay.close(client, 1, "eof")
    assert world.relay.stream_count() == 0
    assert "raised" in caplog.text
    open_tcp(world)  # and the relay goes on


# ---- the ends the service makes --------------------------------------------


def test_withdrawing_a_kind_ends_that_kinds_streams(world):
    client = serving(world)
    tcp, _c, tcp_end = open_tcp(world)
    cmd, _c, cmd_end = open_exec(world)
    asked = End()
    world.relay.open_tcp(PTY, "192.168.1.51", 80, asked)
    world.relay.offer(client, PTY, False, [], True)  # the network goes, the machine stays
    assert world.closes(tcp) == [{"t": "reach.close", "stream": tcp, "reason": "offer"}]
    assert tcp_end.calls == [("accept",), ("close", "offer", None)]
    assert asked.calls == [("refuse", "disabled")]  # one still unanswered is refused
    assert world.closes(cmd) == [] and cmd_end.calls == [("accept",)]
    assert world.dials() == []
    world.relay.offer(client, PTY, False, [], False)
    assert world.closes(cmd) == [{"t": "reach.close", "stream": cmd, "reason": "offer"}]
    assert world.relay.stream_count() == 0
    snapshot = world.relay.snapshot(PTY)
    assert not snapshot["net"] and not snapshot["exec"] and snapshot["device"] == ""


def test_offering_again_keeps_the_streams_the_new_offer_still_covers(world):
    client = serving(world, routes=("192.168.1.0/24",))
    tcp, _c, end = open_tcp(world)
    cmd, _c, cmd_end = open_exec(world)
    # The same offer again, a wider one, and a narrower one that still holds the address.
    for routes in (["192.168.1.0/24"], ["192.168.0.0/16", "10.0.0.0/8"], ["192.168.1.48/29"]):
        world.relay.offer(client, PTY, True, routes, True)
        assert world.relay.stream_count() == 2 and world.closes() == []
    assert end.calls == [("accept",)] and cmd_end.calls == [("accept",)]


def test_a_connection_ends_when_its_address_leaves_the_offered_routes(world):
    client = serving(world, routes=("192.168.1.0/24", "10.0.0.0/8"))
    near, _c, near_end = open_tcp(world, host="192.168.1.50")
    far, _c, far_end = open_tcp(world, host="10.1.2.3")
    cmd, _c, cmd_end = open_exec(world)
    asked = End()
    world.relay.open_tcp(PTY, "192.168.1.51", 80, asked)  # not answered yet
    world.relay.offer(client, PTY, True, ["10.0.0.0/8"], True)  # one subnet taken back, the kind still said
    assert world.closes(near) == [{"t": "reach.close", "stream": near, "reason": "offer"}]
    assert near_end.calls == [("accept",), ("close", "offer", None)]
    assert asked.calls == [("refuse", "disabled")]
    assert world.closes(far) == [] and far_end.calls == [("accept",)]
    assert world.closes(cmd) == [] and cmd_end.calls == [("accept",)]  # a command has no address
    again = End()
    world.relay.open_tcp(PTY, "192.168.1.50", 80, again)  # and a new one is held to the new routes
    assert again.calls == [("refuse", "policy")]
    # Routes that no longer parse cover nothing.
    world.relay.offer(client, PTY, True, ["10.0.0.0/33"], True)
    assert world.closes(far) == [{"t": "reach.close", "stream": far, "reason": "offer"}]
    assert world.relay.stream_count() == 1


def test_another_clients_offer_ends_nothing(world):
    serving(world)
    stream, _c, end = open_tcp(world)
    other = Client("other")
    world.attach(other, active=False)
    world.relay.offer(other, PTY, False, [], False)
    assert world.relay.stream_count() == 1 and world.closes() == []


def test_detaching_ends_no_stream_and_keeps_the_offer(world):
    client = serving(world)
    stream, _c, end = open_tcp(world)
    cmd, _c, cmd_end = open_exec(world)
    world.detach(client)
    assert world.closes() == [] and end.calls == cmd_end.calls == [("accept",)]
    # Both ways, and to the command's own end.
    world.relay.frame(client, cmd, 0, b"still here")
    cmd_end.on_data(b"and in")
    assert bytes(cmd_end.out) == b"still here" and world.payload(cmd) == b"and in"
    world.relay.close(client, cmd, "exit", 0)
    assert cmd_end.calls[-1] == ("close", "exit", 0)
    # New streams are asked of it too, and it still hears what is open.
    world.advance(1)
    later, asked, _end = open_exec(world)
    assert asked is client and world.last_reach_event(client)["commands"] == 1
    # Attached again, nothing moved and nothing had to be said again.
    world.attach(client)
    assert world.last_reach_event(client)["net"] is True and world.closes(stream) == []
    assert world.relay.stream_count() == 2 and later


def test_an_offer_taken_back_with_no_attach_ends_its_streams_at_once(world):
    client = serving(world)
    stream, _c, end = open_tcp(world)
    _cmd, _c, cmd_end = open_exec(world)
    world.detach(client)
    world.relay.offer(client, PTY, False, [], True)
    assert end.calls[-1] == ("close", "offer", None) and cmd_end.calls == [("accept",)]
    world.relay.offer(client, PTY, False, [], False)
    assert cmd_end.calls[-1] == ("close", "offer", None)
    assert world.relay.stream_count() == 0 and world.relay._offers == {}
    refused = End()
    world.relay.open_exec(PTY, ["true"], refused)
    assert refused.calls == [("refuse", "disabled")]
    assert world.closes(stream)[0]["reason"] == "offer"


@pytest.mark.parametrize("way", ["gone", "exited", "unread"])
def test_an_offer_with_no_attach_ends_as_any_other(world, way):
    client = serving(world)
    _stream, _c, end = open_tcp(world)
    world.detach(client)
    if way == "gone":
        world.relay.client_gone(client)
    elif way == "exited":
        world.relay.pty_exited(PTY)
    else:
        world.relay.offer_unread(client, PTY)
    assert end.calls[-1] == ("close", {"gone": "gone", "exited": "pty", "unread": "offer"}[way], None)
    assert world.relay._offers == {} and world.relay.stream_count() == 0


def test_a_client_gone_ends_its_streams_with_no_event(world):
    client = serving(world)
    other = Client("other")
    world.attach(other, active=False)
    world.relay.offer(other, PTY, True, ["192.168.1.0/24"], False)
    stream, _c, end = open_tcp(world)
    asked = End()
    world.relay.open_exec(PTY, ["true"], asked)
    sent = len(world.reach)
    world.attached[PTY].remove(client)
    world.active[PTY] = other
    world.relay.client_gone(client)
    assert len(world.reach) == sent  # nothing down a connection that is gone
    assert end.calls == [("accept",), ("close", "gone", None)]
    assert asked.calls == [("refuse", "disabled")]
    assert world.relay.stream_count() == 0 and world.dials() == []
    assert client not in world.relay._offers
    # The other client serves from here, and is told so.
    assert world.last_reach_event(other)["device"] == "other"
    assert open_tcp(world)[1] is other


def test_a_reach_channel_closing_alone_ends_streams_and_keeps_the_offer(world):
    client = serving(world)
    forwarder = Forwarder()
    world.relay.register_forwarder(PTY, forwarder)
    stream, _c, end = open_tcp(world)
    sent = len(world.reach)
    client.has_reach = False
    world.relay.client_gone(client, offers=False)
    assert len(world.reach) == sent
    assert end.calls == [("accept",), ("close", "gone", None)]
    # Nobody serves meanwhile, and everybody is told (the forwarder too).
    assert world.last_reach_event(client)["net"] is False and forwarder.pushes[-1] == []
    refused = End()
    world.relay.open_tcp(PTY, "192.168.1.50", 80, refused)
    assert refused.calls == [("refuse", "disabled")]
    assert world.relay._offers[client][PTY].routes == ["192.168.1.0/24"]
    # Its next channel serves the same offer.
    client.has_reach = True
    world.relay.channel_opened(client)
    assert world.last_reach_event(client)["net"] is True
    assert forwarder.pushes[-1] == ["192.168.1.0/24"]
    assert open_tcp(world)[1] is client
    # A second channel replacing a live one: the streams end, who serves does not move.
    world.advance(1)
    announced = len(world.primary)
    world.relay.client_gone(client, offers=False)
    world.relay.channel_opened(client)
    assert world.relay.stream_count() == 0
    moved = [(e["net"], e["streams"]) for _c, e in world.primary[announced:]]
    assert moved == [(True, 0)]  # only the count moved


def test_a_pty_exit_ends_its_streams_and_forgets_it(world):
    client = serving(world)
    stream, _c, end = open_tcp(world)
    cmd, _c, cmd_end = open_exec(world)
    forwarder = Forwarder()
    world.relay.register_forwarder(PTY, forwarder)
    world.attach(client, pty=8)
    world.relay.offer(client, 8, True, ["192.168.1.0/24"], False)
    other, _c, other_end = open_tcp(world, pty=8)
    announced = len(world.primary)
    world.relay.pty_exited(PTY)
    assert world.closes(stream) == [{"t": "reach.close", "stream": stream, "reason": "pty"}]
    assert world.closes(cmd) == [{"t": "reach.close", "stream": cmd, "reason": "pty"}]
    assert end.calls[-1] == ("close", "pty", None) and cmd_end.calls[-1] == ("close", "pty", None)
    assert world.closes(other) == [] and other_end.calls == [("accept",)]
    assert len(world.primary) == announced  # no `reach` for a pty that is gone
    assert PTY not in world.relay._offers[client] and 8 in world.relay._offers[client]
    assert PTY not in world.relay._forwarders and world.timers == {}
    world.relay.pty_exited(PTY)  # twice is nothing


def test_stopping_ends_everything_with_no_event(world):
    client = serving(world)
    _stream, _c, end = open_tcp(world)
    asked = End()
    world.relay.open_exec(PTY, ["true"], asked)
    world.relay.open_tcp(PTY, "192.168.1.50", 80, End())
    world.advance(0.6)
    sent, announced = len(world.reach), len(world.primary)
    world.relay.stop_all("gone")
    assert (len(world.reach), len(world.primary)) == (sent, announced)
    assert end.calls == [("accept",), ("close", "gone", None)]
    assert asked.calls == [("refuse", "disabled")]
    assert world.relay.stream_count() == 0 and world.timers == {}
    assert world.relay._offers == {}
    late = End()
    world.relay.open_tcp(PTY, "192.168.1.50", 80, late)
    assert late.calls == [("refuse", "disabled")]
    assert client is not None


# ---- a change of role ------------------------------------------------------


def test_a_role_change_moves_only_later_streams(world):
    desk, laptop = Client("desk"), Client("laptop")
    world.attach(desk, active=True)
    world.attach(laptop)
    for client in (desk, laptop):
        world.relay.offer(client, PTY, True, ["10.0.0.0/8"], False)
    first, client, first_end = open_tcp(world, "10.0.0.5")
    assert client is desk
    world.make_active(laptop)
    assert world.closes() == [] and first_end.calls == [("accept",)]  # the live stream stays with the desk
    assert world.last_reach_event(desk)["device"] == "laptop"
    assert world.last_reach_event(laptop)["device"] == "laptop"
    second, client, _end = open_tcp(world, "10.0.0.6")
    assert client is laptop
    # The first is still the desk's to feed, credit and close.
    world.relay.frame(desk, first, 0, b"old")
    world.relay.frame(laptop, first, 0, b"not yours")
    assert bytes(first_end.out) == b"old"
    world.relay.close(desk, first, "eof")
    assert first_end.calls[-1] == ("close", "eof", None)


def test_a_role_change_pushes_the_new_serving_clients_routes(world):
    desk, laptop = Client("desk"), Client("laptop")
    world.attach(desk, active=True)
    world.attach(laptop)
    forwarder = Forwarder()
    world.relay.register_forwarder(PTY, forwarder)
    assert forwarder.pushes == [[]]  # registered with nobody serving
    world.relay.offer(desk, PTY, True, ["10.0.0.0/8"], False)
    world.relay.offer(laptop, PTY, True, ["192.168.1.0/24"], False)
    assert forwarder.pushes == [[], ["10.0.0.0/8"]]  # the laptop's offer changed nothing: the desk serves
    world.make_active(laptop)
    assert forwarder.pushes[-1] == ["192.168.1.0/24"]
    world.make_active(laptop)  # nothing moved: nothing pushed
    assert len(forwarder.pushes) == 3
    world.relay.offer(laptop, PTY, False, [], False)
    assert forwarder.pushes[-1] == ["10.0.0.0/8"]
    world.detach(desk)
    assert forwarder.pushes[-1] == ["10.0.0.0/8"]  # a detach takes no route away
    world.relay.offer(desk, PTY, False, [], False)
    assert forwarder.pushes[-1] == []


# ---- the `reach` event -----------------------------------------------------


def test_the_event_is_sent_whole_on_attach(world):
    world.sessions[PTY] = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    first = serving(world, routes=("192.168.1.0/24", "10.0.0.0/8"))
    second = Client("second")
    before = len(world.primary)
    world.attach(second, active=False)
    assert world.primary[before:] == [
        (
            second,
            {
                "t": "reach", "pty": PTY, "session": "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0",
                "ready": False, "reason": "off", "net": True, "exec": True, "device": "laptop",
                "routes": ["192.168.1.0/24", "10.0.0.0/8"], "streams": 0, "commands": 0,
            },
        )
    ]  # fmt: skip
    assert first is not second


def test_a_change_is_sent_to_every_attached_client_and_only_a_change(world):
    first, second = Client("first"), Client("second")
    world.attach(first, active=True)
    world.attach(second)
    before = len(world.primary)
    world.relay.offer(second, PTY, True, ["10.0.0.0/8"], False)
    sent = world.primary[before:]
    assert [client for client, _e in sent] == [first, second]
    assert all(e["net"] and e["device"] == "second" and e["routes"] == ["10.0.0.0/8"] for _c, e in sent)
    world.relay.offer(second, PTY, True, ["10.0.0.0/8"], False)  # the same again: nothing to say
    world.relay.role_changed(PTY)
    assert len(world.primary) == before + 2


def test_a_client_with_an_offer_hears_the_event_attached_or_not(world):
    desk, away, idle = Client("desk"), Client("away"), Client("idle")
    world.attach(desk, active=True)
    world.attach(idle, pty=8)
    before = len(world.primary)
    world.relay.offer(away, PTY, False, [], True)
    sent = world.primary[before:]
    assert [client for client, _e in sent] == [desk, away]  # each once, and nobody else
    assert all(e["exec"] and e["device"] == "away" for _c, e in sent)
    # An offer that moves nothing for the others is still answered whole, once.
    world.relay.offer(desk, PTY, False, [], True)
    late = Client("late")
    before = len(world.primary)
    world.relay.offer(late, PTY, False, [], True)
    assert [client for client, _e in world.primary[before:]] == [late]
    assert world.primary[-1][1] == world.relay.snapshot(PTY)
    world.relay.offer(late, PTY, False, [], True)  # said again: nothing to say
    assert len(world.primary) == before + 1
    # An attached one was told at its attach, and is not told twice.
    world.attach(idle, active=False)
    before = len(world.primary)
    world.relay.offer(idle, PTY, False, [], True)
    assert len(world.primary) == before
    # It goes on hearing after a detach, and stops with its offer.
    world.detach(idle)
    world.relay.offer(idle, PTY, False, [], False)
    before = len(world.primary)
    world.relay.set_reason(PTY, "unavailable")
    assert [client for client, _e in world.primary[before:]] == [desk, away, late]


def test_a_childs_first_event_names_its_parent_to_who_lends_the_parent(world):
    parent, child = PTY, 8
    lends, watches, elsewhere = Client("lends"), Client("watches"), Client("elsewhere")
    world.relay.offer(lends, parent, False, [], True)
    world.attach(watches, pty=parent, active=True)  # attached to the parent and offering nothing
    world.relay.offer(elsewhere, 9, False, [], True)
    world.relay.set_reason(child, "unavailable")  # the launch's own word, with nobody to hear it
    before = len(world.primary)
    world.relay.child_started(child, parent)
    assert world.primary[before:] == [(lends, {**world.relay.snapshot(child), "parent": parent})]
    # The relay made no offer of it: the child is served by nobody.
    assert world.primary[-1][1]["exec"] is False
    assert child not in world.relay._offers[lends]
    refused = End()
    world.relay.open_exec(child, ["true"], refused)
    assert refused.calls == [("refuse", "disabled")]
    # The client's own offer is what serves it, and no later event says `parent`.
    world.relay.offer(lends, child, False, [], True)
    assert world.last_reach_event(lends, child)["exec"] is True
    assert "parent" not in world.last_reach_event(lends, child)
    # Taking the parent's back takes nothing from the child.
    world.relay.offer(lends, parent, False, [], False)
    assert open_exec(world, pty=child)[1] is lends


def test_a_child_nobody_lends_the_parent_for_is_announced_to_its_own_audience(world):
    client = Client("laptop")
    world.attach(client, pty=PTY)
    world.relay.child_started(8, PTY)
    assert [e for _c, e in world.primary if e["pty"] == 8] == []
    # One that is attached to the child by then hears it like any first event.
    world.attached[9] = [client]
    world.relay.child_started(9, PTY)
    assert world.primary[-1] == (client, {**world.relay.snapshot(9), "parent": PTY})


def test_ready_follows_the_forwarder_and_the_reason_what_was_said(world):
    client = Client("laptop")
    world.attach(client)
    said = world.last_reach_event(client)
    assert (said["ready"], said["reason"]) == (False, "off")
    world.relay.set_reason(PTY, "unavailable")
    assert world.last_reach_event(client)["reason"] == "unavailable"
    world.relay.register_forwarder(PTY, Forwarder())
    assert (world.last_reach_event(client)["ready"], world.last_reach_event(client)["reason"]) == (True, "")
    world.relay.set_reason(PTY, "failed")
    world.relay.register_forwarder(PTY, None)
    said = world.last_reach_event(client)
    assert (said["ready"], said["reason"]) == (False, "failed")
    world.relay.set_reason(PTY, "starting")
    assert world.last_reach_event(client)["reason"] == "starting"
    world.relay.set_reason(PTY, "anything else")
    assert world.last_reach_event(client)["reason"] == "off"


def test_counts_are_held_to_one_event_per_half_second(world):
    client = serving(world)
    before = len(world.primary)
    open_tcp(world)  # the first count goes at once
    assert [e["streams"] for _c, e in world.primary[before:]] == [1]
    for _ in range(5):
        open_tcp(world)
    open_exec(world)
    assert len(world.primary) == before + 1  # held
    world.advance(0.499)
    assert len(world.primary) == before + 1
    world.advance(0.002)
    assert [(e["streams"], e["commands"]) for _c, e in world.primary[before + 1 :]] == [(7, 1)]
    # Quiet for longer than the hold: the next change goes at once again.
    world.advance(2)
    open_tcp(world)
    assert world.primary[-1][1]["streams"] == 8
    assert world.timers == {}
    assert client is not None


def test_a_held_count_that_came_back_is_not_sent(world):
    client = serving(world)
    stream, _c, _e = open_tcp(world)
    before = len(world.primary)
    second, _c, _e = open_tcp(world)
    world.relay.close(client, second, "eof")  # back to one within the hold
    world.advance(1)
    assert len(world.primary) == before
    world.relay.close(client, stream, "eof")
    assert world.primary[-1][1]["streams"] == 0


def test_another_field_is_never_held_and_carries_the_counts(world):
    client = serving(world)
    open_tcp(world)
    open_tcp(world)  # held
    before = len(world.primary)
    world.relay.offer(client, PTY, True, ["192.168.1.0/24", "10.0.0.0/8"], True)
    assert len(world.primary) == before + 1
    assert world.primary[-1][1]["streams"] == 2 and len(world.primary[-1][1]["routes"]) == 2
    assert world.timers == {}  # the held count went with it
    world.advance(1)
    assert len(world.primary) == before + 1


def test_a_client_attaching_during_a_hold_gets_the_counts_of_the_moment(world):
    serving(world)
    open_tcp(world)
    open_tcp(world)  # held: the others still read 1
    late = Client("late")
    world.attach(late, active=False)
    assert world.last_reach_event(late)["streams"] == 2


# ---- what the log may say --------------------------------------------------


def test_the_log_names_a_destination_and_never_a_byte_or_a_later_argument(world, caplog):
    client = serving(world)
    with caplog.at_level(logging.INFO, logger="collins.service.reach"):
        stream, _c, end = open_tcp(world, "192.168.1.50", 5432)
        end.on_data(b"SECRET-OUT")
        world.relay.frame(client, stream, 0, b"SECRET-IN")
        world.relay.close(client, stream, "eof")
        cmd, _c, cmd_end = open_exec(world, ["deploy", "--token", "SECRET-ARG"])
        world.relay.close(client, cmd, "exit", 0)
        refused = End()
        world.relay.open_exec(PTY, ["deploy", "SECRET-ARG" * 4000], refused)
        world.relay.open_tcp(PTY, "8.8.8.8", 53, End())
    text = caplog.text
    assert "192.168.1.50:5432" in text and "'deploy'" in text and "laptop" in text
    assert "10 bytes out, 9 in" in text and "eof" in text and "policy" in text
    assert "SECRET" not in text and "--token" not in text


def test_the_event_names_the_session_once_it_has_an_id(world):
    client = Client("laptop")
    world.attach(client)
    assert "session" not in world.last_reach_event(client)
    world.sessions[PTY] = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    world.relay.session_changed(PTY)
    assert world.last_reach_event(client)["session"] == "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    before = len(world.primary)
    world.relay.session_changed(PTY)  # nothing moved: nothing sent
    assert len(world.primary) == before


def test_the_services_switch_for_commands_ends_the_commands_that_run(world):
    """Off takes effect at once: every command stream ends (`offer`, the
    close that ends the command on its client), one still unanswered is
    refused, connections are left alone, and one event per pty says it."""
    client = serving(world)
    cmd, _c, end = open_exec(world)
    tcp, _c, tcp_end = open_tcp(world)
    asked = End()
    world.relay.open_exec(PTY, ["sleep", "9"], asked)
    unanswered = world.opens()[-1][1]["stream"]
    other = Client("other")
    world.attach(other, pty=8)  # a pty nobody serves: its event does not move
    before = len(world.primary)
    world.exec_allowed = False
    world.relay.exec_switched()
    sent = world.primary[before:]
    assert [(c, e["pty"], e["exec"], e["net"], e["streams"], e["commands"]) for c, e in sent] == [
        (client, PTY, False, True, 1, 0)
    ]
    assert world.closes(cmd) == [{"t": "reach.close", "stream": cmd, "reason": "offer"}]
    assert end.calls == [("accept",), ("close", "offer", None)] and end.detached
    assert world.closes(unanswered) == [{"t": "reach.close", "stream": unanswered, "reason": "offer"}]
    assert asked.calls == [("refuse", "disabled")]
    assert world.closes(tcp) == [] and tcp_end.calls == [("accept",)]  # a connection is not a command
    assert list(world.relay._streams) == [tcp] and world.dials() == []
    # A late answer, and a late exit, for a stream that is over: dropped.
    world.relay.result(client, unanswered, True)
    world.relay.close(client, cmd, "exit", 0)
    assert world.relay.stream_count() == 1 and end.calls[-1] == ("close", "offer", None)
    refused = End()
    world.relay.open_exec(PTY, ["true"], refused)
    assert refused.calls == [("refuse", "disabled")]
    # Said again while it is off: nothing more to end, nothing more to say.
    before = len(world.primary)
    world.relay.exec_switched()
    assert len(world.primary) == before
    # On again: commands are served again, and nothing that ended comes back.
    world.exec_allowed = True
    world.relay.exec_switched()
    assert world.last_reach_event(client)["exec"] is True
    assert world.relay.stream_count() == 1
    open_exec(world)


def test_switching_commands_on_ends_nothing(world):
    client = serving(world)
    cmd, _c, end = open_exec(world)
    before = len(world.primary)
    world.relay.exec_switched()  # the switch is on: a write that moved nothing the relay reads
    assert len(world.primary) == before
    assert cmd in world.relay._streams and end.calls == [("accept",)]
    assert world.closes() == [] and world.last_reach_event(client)["exec"] is True


# ---- what a close tells the session's end ------------------------------------


def test_the_session_end_is_told_why_it_closes(world):
    """`LocalEnd.close` carries the reason, which is the end's rule for the
    bytes it still holds: written on after a clean end, dropped after any
    other."""
    assert reach.CLEAN_CLOSES == {"eof", "exit"} and reach.CLEAN_CLOSES <= reach.CLOSE_REASONS
    client = serving(world)
    # A command's last output is still queued at its end when the exit arrives.
    stream, _c, end = open_exec(world)
    end.queued = 5
    world.relay.frame(client, stream, 0, b"done\n")
    world.relay.close(client, stream, "exit", 0)
    assert end.calls[-1] == ("close", "exit", 0) and end.calls[-1][1] in reach.CLEAN_CLOSES
    assert bytes(end.out) == b"done\n" and end.detached
    # A connection the client closed cleanly, and one it reset.
    stream, _c, end = open_tcp(world)
    end.queued = 3
    world.relay.frame(client, stream, 0, b"bye")
    world.relay.close(client, stream, "eof")
    assert end.calls[-1] == ("close", "eof", None)
    stream, _c, end = open_tcp(world)
    world.relay.close(client, stream, "reset")
    assert end.calls[-1][1] == "reset" and "reset" not in reach.CLEAN_CLOSES
    # Every end the service makes itself is an abort.
    for make, reason in (
        (lambda: world.relay.offer(client, PTY, False, [], True), "offer"),
        (lambda: world.relay.client_gone(client, offers=False), "gone"),
        (lambda: world.relay.pty_exited(PTY), "pty"),
    ):
        stream, _c, end = open_tcp(world)
        end.queued = 7
        make()
        assert end.calls[-1] == ("close", reason, None) and reason not in reach.CLEAN_CLOSES
        if reason == "offer":
            world.relay.offer(client, PTY, True, ["192.168.1.0/24"], True)


def test_the_buffer_end_keeps_the_reason_of_its_close():
    end = reach.BufferEnd()
    end.accept()
    end.close("exit", 3)
    assert end.take() == {
        "state": "closed", "reason": "exit", "code": 3, "out": "", "err": "", "eof": False, "paused": False,
    }  # fmt: skip


# ---- an offer nobody can read ------------------------------------------------


def test_an_offer_keeps_its_switches_whatever_its_routes_hold(world):
    """The routes are cleaned, never judged whole: too many of them, or
    entries that are no network, cost the entries and nothing else."""
    client = Client("laptop")
    world.attach(client)
    junk = [None, 5, True, "x" * 4000, "fe80::/64", "10.0.0.0/8"]
    world.relay.offer(client, PTY, True, junk + ["192.168.1.0/24"], True)
    assert world.relay._offers[client][PTY].routes == ["10.0.0.0/8", "192.168.1.0/24"]
    many = [f"10.{n}.0.0/16" for n in range(p.REACH_ROUTES_MAX + 8)]
    world.relay.offer(client, PTY, True, many, True)
    assert world.relay._offers[client][PTY].routes == many[: p.REACH_ROUTES_MAX]
    stream, _c, end = open_tcp(world, "10.3.0.9")
    # ... and a withdrawal that drags the list along is a withdrawal.
    world.relay.offer(client, PTY, False, many + junk, False)
    assert end.calls[-1] == ("close", "offer", None)
    assert client not in world.relay._offers and world.relay.stream_count() == 0


def test_an_offer_that_cannot_be_read_withdraws(world):
    client = serving(world)
    other = Client("other")
    world.attach(other, active=False)
    world.relay.offer(other, PTY, True, ["192.168.1.0/24"], True)
    world.attach(client, pty=8)
    world.relay.offer(client, 8, True, ["192.168.1.0/24"], False)
    tcp, _c, tcp_end = open_tcp(world)
    cmd, _c, cmd_end = open_exec(world)
    far, _c, far_end = open_tcp(world, pty=8)
    world.relay.offer_unread(client, PTY)
    assert world.closes(tcp) == [{"t": "reach.close", "stream": tcp, "reason": "offer"}]
    assert world.closes(cmd) == [{"t": "reach.close", "stream": cmd, "reason": "offer"}]
    assert tcp_end.calls[-1] == ("close", "offer", None) and cmd_end.calls[-1] == ("close", "offer", None)
    assert PTY not in world.relay._offers[client] and 8 in world.relay._offers[client]
    assert world.closes(far) == [] and far_end.calls == [("accept",)]
    assert world.last_reach_event(client)["device"] == "other"  # the other client's offer stands
    # With no pty that can be read, everything that client offered goes.
    world.relay.offer(client, PTY, True, ["192.168.1.0/24"], True)
    world.relay.offer_unread(client, None)
    assert client not in world.relay._offers
    assert world.closes(far) == [{"t": "reach.close", "stream": far, "reason": "offer"}]
    assert other in world.relay._offers
    # A client that offered nothing loses nothing, twice.
    world.relay.offer_unread(client, PTY)
    world.relay.offer_unread(Client("stranger"), None)
    assert world.relay.snapshot(PTY)["device"] == "other"


# ---- a launch without its forwarder ----------------------------------------


def test_a_forwarder_is_waited_for_once_and_missed_once():
    timers, failed = {}, []

    def timeout_add(ms, callback):
        assert ms == reach.READY_GRACE_S * 1000 == 10_000
        timers[len(timers) + 1] = callback
        return len(timers)

    watch = reach.ReadyWatch(failed.append, timeout_add, timers.__delitem__)
    assert watch.settle(7) is False
    watch.expect(7)
    watch.expect(7)
    watch.expect(8)
    assert list(timers) == [1, 2]
    assert timers.pop(1)() is False and failed == [7]
    watch.expect(7)  # said again: it has failed
    assert list(timers) == [2]
    assert watch.settle(7) is True and watch.settle(8) is True and timers == {}
    watch.expect(7)
    assert len(timers) == 1 and failed == [7]
