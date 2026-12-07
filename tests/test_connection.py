# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The connection manager (collins.connection, spec §3.20) with a fake
transport: start → wait → connect → lost → backoff → reconnect →
resubscribe, the systemd-or-spawn starter, the backoff ladder, and the
remote path (a transport in place of find and start, §3.24)."""

import os
import time

from collins import APP_ID, connection
from collins.api import protocol


class FakeLink:
    def __init__(self, fail_connects=0):
        self.on_lost = None
        self.connects = 0
        self.fail_connects = fail_connects
        self.proved = 0
        self.closed = 0

    def connect(self):
        self.connects += 1
        if self.fail_connects > 0:
            self.fail_connects -= 1
            raise OSError("no answer")
        return {"protocol": 1}

    def prove_local(self):
        self.proved += 1
        return True

    def close(self):
        self.closed += 1


class World:
    """A service that appears some polls after it is started, a loop whose
    timers the test fires by hand, and a clock the test moves."""

    def __init__(self, live=False, appears_after=2):
        self.live = live
        self.appears_after = appears_after
        self.started = []
        self.timers = []  # (ms, fn)
        self.clock = 0.0
        self.states = []
        self.connected = []
        self.lost = []
        self.link = FakeLink()
        self.manager = connection.ConnectionManager(
            "com.example.Test",
            self.link,
            find=self.find,
            start=self.start,
            schedule=self.schedule,
            run_async=lambda fn: fn(),  # the fake transport is synchronous: no thread to race
            sleep=self.sleep,
            now=lambda: self.clock,
            on_state=self.states.append,
            on_connected=self.connected.append,
            on_lost=self.lost.append,
        )

    def find(self, app_id):
        if not self.live and self.started and self.appears_after <= 0:
            self.live = True
        return "/tmp/x/api.sock", "live" if self.live else "none"

    def start(self, app_id):
        self.started.append(app_id)
        return "spawned"

    def schedule(self, ms, fn):
        self.timers.append((ms, fn))
        return len(self.timers)

    def sleep(self, seconds):
        self.clock += seconds
        self.appears_after -= 1

    def fire(self):
        """Run every timer due now (they re-arm themselves)."""
        due, self.timers = self.timers, []
        for ms, fn in due:
            self.clock += ms / 1000
            self.appears_after -= 1
            fn()
        return [ms for ms, _ in due]


def test_start_local_finds_a_live_service_and_connects():
    world = World(live=True)
    world.manager.start_local()
    assert world.started == []
    assert world.states == ["connecting", "connected"]
    assert world.connected == [True] and world.link.proved == 1


def test_start_local_starts_and_waits_for_the_socket():
    world = World(live=False, appears_after=3)
    world.manager.start_local()
    assert world.started == ["com.example.Test"]
    assert world.manager.started_how == "spawned"
    assert world.states == ["starting", "waiting", "connecting", "connected"]
    assert world.link.connects == 1


def test_start_local_gives_up_after_the_wait():
    from collins.api.client import ConnectionLost

    world = World(live=False, appears_after=10_000)
    try:
        world.manager.start_local(wait_s=1.0)
    except ConnectionLost as exc:
        assert "within 1 s" in str(exc)
    else:
        raise AssertionError("expected ConnectionLost")


def test_a_loss_backs_off_restarts_reconnects_and_resubscribes():
    world = World(live=True)
    world.manager.start_local()
    # The link reports the loss; the service is gone with it.
    world.live = False
    world.appears_after = 1
    world.link.on_lost("the service closed the connection")
    assert world.states[-1] == "lost" and world.lost == ["the service closed the connection"]
    assert [ms for ms, _ in world.timers] == [1000]
    # The first retry: find says none, start, then poll until the socket
    # answers, then connect: the second time around.
    world.fire()
    assert world.started == ["com.example.Test"]
    assert "starting" in world.states and "waiting" in world.states
    for _ in range(5):
        if world.manager.state == "connected":
            break
        world.fire()
    assert world.manager.state == "connected"
    assert world.connected == [True, False]
    assert world.link.connects == 2 and world.link.proved == 2


def test_the_backoff_ladder_then_every_thirty_seconds():
    world = World(live=True)
    world.manager.start_local()
    world.live = False
    world.appears_after = 10_000
    world.link.fail_connects = 10_000
    world.link.on_lost("gone")
    delays = []
    for _ in range(8):
        due = world.fire()
        delays.extend(d for d in due if d >= 1000)
        # Each attempt starts, waits out WAIT_S of polls, then backs off.
        for _ in range(200):
            if any(ms >= 1000 for ms, _ in world.timers):
                break
            world.fire()
    assert delays[:7] == [1000, 2000, 5000, 10000, 30000, 30000, 30000]


def test_a_failed_connect_counts_as_lost_and_retries():
    world = World(live=True)
    world.manager.start_local()
    world.link.fail_connects = 1
    world.link.on_lost("gone")
    world.fire()  # find: live; connect fails
    assert world.manager.state == "lost"
    assert world.manager.attempts == 2
    world.fire()  # the next connect works
    assert world.manager.state == "connected"


def test_stop_ends_the_retries():
    world = World(live=True)
    world.manager.start_local()
    world.manager.stop()
    assert world.link.closed >= 1 and world.link.on_lost is None
    world.live = False
    world.manager._on_link_lost("gone")
    assert world.timers == []


def test_backoff_table():
    world = World(live=True)
    for attempts, expected in ((0, 1), (1, 2), (2, 5), (3, 10), (4, 30), (5, 30), (50, 30)):
        world.manager.attempts = attempts
        assert world.manager.backoff_s() == expected


def test_systemctl_is_only_for_the_default_id(monkeypatch):
    calls = []
    monkeypatch.setattr(connection.shutil, "which", lambda name: "/usr/bin/systemctl")

    class Result:
        returncode = 0
        stderr = b""

    monkeypatch.setattr(connection.subprocess, "run", lambda *a, **k: calls.append(a[0]) or Result())
    assert connection.systemctl_start("com.episode6.Collins.Debug") is False
    assert calls == []
    assert connection.systemctl_start(APP_ID) is True
    assert calls == [["systemctl", "--user", "start", "--no-block", "collins-service.service"]]


class DeadUnitWorld(World):
    """systemd queues the start (`--no-block` reports success) and the unit
    dies: no socket ever appears from a systemd start, and `show` says the
    unit is `failed`. Only the spawn fallback makes a socket."""

    unit_states = ["failed"]  # what each `unit_state` ask answers, the last one repeating

    def __init__(self):
        super().__init__(live=False, appears_after=10_000)
        self.fallbacks = []
        self.asked = []
        self.notices = []
        self.manager._fallback = self.fallback
        self.manager._unit_state = self.unit_state
        self.manager.on_notice = self.notices.append

    def start(self, app_id):
        self.started.append(app_id)
        return "systemd"

    def fallback(self, app_id):
        self.fallbacks.append(app_id)
        self.appears_after = 2  # the spawned service comes up after two polls
        return "spawned"

    def unit_state(self, app_id):
        index = min(len(self.asked), len(self.unit_states) - 1)
        self.asked.append(app_id)
        return self.unit_states[index]


class SlowUnitWorld(DeadUnitWorld):
    """A healthy unit that is slow: the old service is still `deactivating`
    (a graceful stop the start job is queued behind) when the first wait
    runs out, then `activating`, and the socket appears on systemd's own
    start. The spawn fallback must never fire."""

    unit_states = ["deactivating", "activating"]

    def unit_state(self, app_id):
        word = super().unit_state(app_id)
        if word == "activating":
            self.appears_after = 2  # systemd's service comes up after two more polls
        return word


def test_a_slow_unit_is_waited_for_and_never_replaced_by_a_spawn():
    """Verification of 2edacbf: the flag was set on ANY wait timeout after a
    systemd start, so a `service.restart` or `systemctl --user stop` with
    sessions to close (socket unlinked at stop_accepting, the graceful
    stop up to 30 s, the start job queued behind it, the 10 s poll out)
    flipped the install to an unmanaged spawned service for the window's
    life. The manager asks systemd and keeps waiting on a busy unit."""
    world = SlowUnitWorld()
    world.live = True
    world.manager.start_local()
    world.live = False
    world.link.on_lost("gone")
    world.fire()  # backoff → _retry → systemd start → polling
    for _ in range(400):
        if world.manager.state == "connected":
            break
        world.fire()
    assert world.manager.state == "connected"
    assert world.asked == ["com.example.Test", "com.example.Test"]  # one ask per wait that ran out
    assert world.fallbacks == [] and world.notices == []
    assert world.manager.systemd_failed is False and world.manager.started_how == "systemd"
    assert world.started == ["com.example.Test"]  # one systemd start for the whole reconnect


def test_start_local_waits_on_a_slow_unit_too():
    world = SlowUnitWorld()
    world.manager.start_local(wait_s=1.0)
    assert world.manager.state == "connected" and world.fallbacks == []
    assert world.asked == ["com.example.Test"] * 2 and world.manager.systemd_failed is False


def _run_round(world, limit=2000):
    """Fire timers until the manager leaves WAITING for good (connected, or
    LOST with a retry scheduled); returns the number of timers fired."""
    fired = 0
    world.fire()  # the backoff timer → _retry
    while world.manager.state in ("waiting", "starting", "connecting") and fired < limit:
        world.fire()
        fired += 1
    return fired


class ActiveUnitWorld(DeadUnitWorld):
    """systemd says the unit is `active` for ever, and no socket is ever at
    the client's path (the unit runs under another XDG_RUNTIME_DIR, or its
    socket was removed after READY=1)."""

    unit_states = ["active"]


class StuckActivatingWorld(DeadUnitWorld):
    unit_states = ["activating"]


class RestartGapWorld(DeadUnitWorld):
    """A restart's gap: `inactive` when the first wait runs out, then
    `activating`, then the socket on systemd's own start."""

    unit_states = ["inactive", "activating"]

    def unit_state(self, app_id):
        word = super().unit_state(app_id)
        if word == "activating":
            self.appears_after = 2
        return word


def test_an_active_unit_with_no_socket_is_bounded_and_marked_unreachable():
    """Verification of 5c24ab3: `active` extended without bound, so a unit
    up under another runtime dir kept the reconnect in WAITING for ever
    (a `systemctl show` every 10 s) and hung `start_local` before any
    window existed. `active` extends once, then is up-but-unreachable:
    FAILED, the fallback spawns, the round ends."""
    world = ActiveUnitWorld()
    world.live = True
    world.manager.start_local()
    world.live = False
    world.link.on_lost("gone")
    _run_round(world)
    assert world.asked == ["com.example.Test"] * 2  # one extension, then the verdict
    assert world.manager.systemd_failed is True and world.notices == [connection.FALLBACK_NOTICE]
    assert world.manager.state == "lost" and world.fallbacks == []  # the fallback is the next attempt's
    _run_round(world)
    assert world.fallbacks == ["com.example.Test"] and world.manager.state == "connected"


def test_start_local_with_an_active_unreachable_unit_never_hangs():
    from collins.api.client import ConnectionLost

    world = ActiveUnitWorld()
    world.appears_after = 10_000
    world.fallback = lambda app_id: (world.fallbacks.append(app_id), "spawned")[1]  # the spawn fails too
    world.manager._fallback = world.fallback
    started = world.clock
    try:
        world.manager.start_local(wait_s=1.0)
    except ConnectionLost:
        pass
    else:
        raise AssertionError("expected ConnectionLost")
    assert world.asked == ["com.example.Test"] * 2 and world.fallbacks == ["com.example.Test"]
    assert world.clock - started < 1.0 * 4  # two waits on systemd, one on the spawn: bounded


def test_a_unit_stuck_activating_ends_the_round_after_the_bound():
    world = StuckActivatingWorld()
    world.live = True
    world.manager.start_local()
    world.live = False
    world.link.on_lost("gone")
    _run_round(world)
    # WAIT_EXTENSIONS_MAX extensions granted, then one more ask says OVER.
    assert len(world.asked) == connection.WAIT_EXTENSIONS_MAX + 1
    assert world.manager.state == "lost" and world.manager.systemd_failed is False  # systemd not blamed
    assert world.notices == [] and world.fallbacks == []
    assert world.manager._pending is not None  # the backoff retry is scheduled


def test_start_local_with_a_unit_stuck_activating_raises_within_the_bound():
    from collins.api.client import ConnectionLost

    world = StuckActivatingWorld()
    world.appears_after = 10_000
    started = world.clock
    try:
        world.manager.start_local(wait_s=1.0)
    except ConnectionLost:
        pass
    else:
        raise AssertionError("expected ConnectionLost")
    assert len(world.asked) == connection.WAIT_EXTENSIONS_MAX + 1
    assert world.fallbacks == [] and world.manager.systemd_failed is False
    assert world.clock - started < 1.0 * (connection.WAIT_EXTENSIONS_MAX + 2)


def test_an_inactive_unit_gets_one_grace_round():
    """The deactivating → inactive → activating moment of a restart: one
    grace wait, then systemd's own start brings the socket; no spawn."""
    world = RestartGapWorld()
    world.live = True
    world.manager.start_local()
    world.live = False
    world.link.on_lost("gone")
    _run_round(world)
    assert world.manager.state == "connected" and world.fallbacks == [] and world.notices == []
    assert world.asked == ["com.example.Test"] * 2 and world.manager.systemd_failed is False
    # Twice `inactive` is over: the dead-unit road.
    stuck = DeadUnitWorld()
    stuck.unit_states = ["inactive"]
    stuck.live = True
    stuck.manager.start_local()
    stuck.live = False
    stuck.link.on_lost("gone")
    _run_round(stuck)
    assert stuck.asked == ["com.example.Test"] * 2 and stuck.manager.systemd_failed is True


def test_the_fallback_tells_the_user_once_and_systemd_earns_its_trust_back():
    """The notice goes once, when the fallback first takes over; a later
    connection to a service systemd started again clears the mark, and a
    round that skips the start reads no stale `started_how`."""
    world = DeadUnitWorld()
    world.manager.start_local(wait_s=1.0)
    assert world.manager.systemd_failed is True and world.manager.started_how == "spawned"
    assert world.notices == [connection.FALLBACK_NOTICE]
    # Lost; the spawned service is still there (found live): no start at
    # all this round, and `started_how` says so rather than repeating "spawned".
    world.link.on_lost("gone")
    world.fire()
    assert world.manager.state == "connected" and world.manager.started_how == ""
    assert world.manager.systemd_failed is True  # nothing systemd started answered
    # Lost again, nothing live: the fallback spawns, no second notice.
    world.live = False
    world.appears_after = 10_000  # nothing comes up until a start says so
    world.link.on_lost("gone")
    world.fire()
    for _ in range(10):
        if world.manager.state == "connected":
            break
        world.fire()
    assert world.fallbacks == ["com.example.Test"] * 2 and world.notices == [connection.FALLBACK_NOTICE]
    # The user repairs the unit and restarts it by hand: the next reconnect
    # finds a live service this client did not start, systemd says the unit
    # is `active`, and the mark clears (asked in the handshake, off the loop).
    world.unit_states = ["active"]
    asked_before = len(world.asked)
    world.link.on_lost("gone")
    world.fire()
    assert world.manager.state == "connected" and world.manager.started_how == ""
    assert len(world.asked) == asked_before + 1 and world.manager.systemd_failed is False
    # Systemd is trusted again: the next start is systemd's.
    world.live = False
    world.link.on_lost("gone")
    world.appears_after = 2
    world.fire()
    for _ in range(10):
        if world.manager.state == "connected":
            break
        world.fire()
    assert world.manager.started_how == "systemd" and len(world.fallbacks) == 2


def test_unit_state_reads_systemctl_show(tmp_path, monkeypatch):
    import stat

    fake = tmp_path / "systemctl"
    fake.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\" > " + str(tmp_path / "argv") + "\necho deactivating\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ.get('PATH', '')}")
    assert connection.unit_state(APP_ID) == "deactivating"
    argv = (tmp_path / "argv").read_text().split()
    assert argv == ["--user", "show", "-p", "ActiveState", "--value", "collins-service.service"]
    assert connection.unit_state("com.episode6.Collins.Debug") == ""
    fake.write_text("#!/bin/sh\nexit 1\n")
    assert connection.unit_state(APP_ID) == ""


def test_a_systemd_start_with_no_socket_falls_back_to_a_spawn_on_reconnect():
    """Verification of the 604 fix pass, NEW-1: with `--no-block` a unit
    that starts and dies (a stale ExecStart, an exit 1) reports success, so
    the manager looped systemd-start → WAITING → LOST → backoff for ever
    and never spawned the service itself. A wait that runs out after a
    systemd start marks systemd failed; the next attempt spawns."""
    world = DeadUnitWorld()
    world.live = True
    world.manager.start_local()
    world.live = False
    world.link.on_lost("gone")
    # Attempt 1: systemd start, the wait polls out to WAIT_S, LOST again.
    world.fire()  # the backoff timer → _retry → systemd, then _poll
    assert world.started == ["com.example.Test"] and world.manager.started_how == "systemd"
    assert world.manager.systemd_failed is False
    polls = 0
    while world.manager.state == "waiting" and polls < 200:
        world.fire()
        polls += 1
    assert world.manager.state == "lost" and world.manager.systemd_failed is True
    assert world.fallbacks == []
    # Attempt 2: the fallback spawns, the socket appears, connected.
    world.fire()  # the backoff timer → _retry → the fallback
    assert world.fallbacks == ["com.example.Test"] and world.manager.started_how == "spawned"
    assert world.started == ["com.example.Test"]  # systemd not asked again
    for _ in range(10):
        if world.manager.state == "connected":
            break
        world.fire()
    assert world.manager.state == "connected" and world.connected == [True, False]


def test_start_local_spawns_once_when_the_systemd_start_leaves_no_socket():
    """The same at startup: the first wait runs out after a systemd start,
    the fallback spawns and a second wait finds the socket, instead of a
    ConnectionLost every launch while the stale unit stands."""
    world = DeadUnitWorld()
    world.manager.start_local(wait_s=1.0)
    assert world.started == ["com.example.Test"] and world.fallbacks == ["com.example.Test"]
    assert world.manager.systemd_failed is True and world.manager.started_how == "spawned"
    assert world.states[:4] == ["starting", "waiting", "starting", "waiting"]
    assert world.manager.state == "connected"


def test_systemctl_start_does_not_wait_for_the_start_job(tmp_path, monkeypatch):
    """The review of PR 604, should-fix 2: `systemctl start` waits for the
    start job (a `Type=notify` unit's whole startup; after a stop, the
    deactivating unit's stop sequence first), and a reconnect's `_retry`
    runs on the main loop. A fake systemctl that blocks like the real one
    unless told `--no-block` must come back at once."""
    import stat
    import time

    fake = tmp_path / "systemctl"
    fake.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > {tmp_path / 'argv'}\n"
        "for arg in \"$@\"; do [ \"$arg\" = --no-block ] && exit 0; done\n"
        "sleep 20\n"
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ.get('PATH', '')}")
    started = time.monotonic()
    assert connection.systemctl_start(APP_ID) is True
    assert time.monotonic() - started < 5
    argv = (tmp_path / "argv").read_text().split()
    assert argv == ["--user", "start", "--no-block", "collins-service.service"]


def test_the_starter_falls_back_to_a_spawn(monkeypatch):
    spawned = []
    monkeypatch.setattr(connection, "systemctl_start", lambda app_id: False)
    monkeypatch.setattr(connection, "spawn_service", lambda app_id, env=None: spawned.append(app_id) or 4242)
    assert connection.default_starter(APP_ID) == "spawned"
    assert spawned == [APP_ID]
    monkeypatch.setattr(connection, "systemctl_start", lambda app_id: True)
    assert connection.default_starter(APP_ID) == "systemd"


def test_service_argv_prefers_the_installed_command(monkeypatch):
    monkeypatch.setattr(connection.shutil, "which", lambda name: "/home/u/.local/bin/collins-service")
    assert connection.service_argv("x") == ["/home/u/.local/bin/collins-service", "--app-id", "x"]
    monkeypatch.setattr(connection.shutil, "which", lambda name: None)
    argv = connection.service_argv("x")
    assert argv[1:] == ["-m", "collins.service.main", "--app-id", "x"]


def test_a_loss_between_the_handshake_and_its_landing_wins():
    """The threaded handshake lands after the link reported a loss: the
    landing is from a dead attempt and changes nothing."""
    world = World(live=True)
    handshakes = []
    world.manager._run_async = handshakes.append  # held back, run by hand
    world.manager.start_local()
    world.link.on_lost("gone")
    world.fire()  # find: live -> the handshake is taken, not run
    assert handshakes and world.manager.state == "connecting"
    world.link.on_lost("gone again")  # the loss lands first
    assert world.manager.state == "lost"
    handshakes[-1]()  # now the handshake's own landing: ignored
    assert world.manager.state == "lost" and world.connected == [True]


def test_a_landing_on_a_link_already_dead_goes_back_to_lost():
    world = World(live=True)
    world.manager.start_local()
    world.link.connected = False  # dead under the handshake, no on_lost yet
    world.manager._try_connect()
    assert world.manager.state == "lost"
    assert [ms for ms, _ in world.timers][-1] >= 1000  # a retry is scheduled
    assert world.connected == [True]


def test_the_owner_can_declare_the_link_lost():
    world = World(live=True)
    world.manager.start_local()
    world.manager.lost("resubscribe refused gone")
    assert world.manager.state == "lost" and world.lost == ["resubscribe refused gone"]


def _refusing_world(*refusals: str, forever: bool = False) -> tuple[World, list]:
    """A world whose owner subscribes as `App._on_connected` does, against a
    stub refusing with each of *refusals* in turn and then serving (*forever*:
    never serving): what it subscribed is the list."""
    world = World(live=True)
    left, served = list(refusals), []

    def on_connected(first: bool) -> None:
        world.connected.append(first)
        if first:
            return
        if left or forever:
            code = left.pop(0) if left else protocol.ERROR_UNKNOWN
            world.manager.lost(connection.resubscribe_refused_words(code))
            return
        served.append(True)

    world.manager.on_connected = on_connected
    return world, served


def test_a_resubscribe_refused_twice_stays_lost_until_one_is_served():
    """Spec D6 and ruling 32: whatever the code, a refused resubscribe is a lost
    link, so the banner stays up and another try comes. Left connected, the
    window would sit on empty mirrors with no word and no retry."""
    world, served = _refusing_world(protocol.ERROR_UNKNOWN, protocol.ERROR_FAILED)
    world.manager.start_local()
    world.link.on_lost("the service closed the connection")
    assert world.manager.state == "lost"

    world.fire()  # the first reconnect: connected, the subscribe refused
    assert world.manager.state == "lost", "connected on a refusal: no banner and no retry"
    assert world.lost[-1] == connection.SUBSCRIPTION_REFUSED
    assert world.timers, "no retry is scheduled"
    assert not served

    world.fire()  # the second: refused again
    assert world.manager.state == "lost"
    assert world.lost[-1] == connection.SUBSCRIPTION_REFUSED
    assert world.timers, "no retry is scheduled"
    assert not served

    world.fire()  # the third is served
    assert world.manager.state == "connected"
    assert served == [True]
    assert not world.timers
    assert world.link.connects == 4
    assert world.connected == [True, False, False, False]


def test_a_service_refusing_every_time_climbs_the_ladder():
    """The ruling's words are "the backoff retry": the handshake's success must
    not start the ladder over while the same round goes on failing."""
    world, served = _refusing_world(forever=True)
    world.manager.start_local()
    world.link.on_lost("the service closed the connection")
    delays = []
    for _ in range(7):
        delays += world.fire()
        assert world.manager.state == "lost"
    assert delays == [1000, 2000, 5000, 10000, 30000, 30000, 30000]
    assert not served


def test_a_loss_after_a_subscribe_was_served_starts_the_ladder_over():
    world, served = _refusing_world(protocol.ERROR_UNKNOWN, protocol.ERROR_UNKNOWN)
    world.manager.start_local()
    world.link.on_lost("the service closed the connection")
    assert [world.fire(), world.fire(), world.fire()] == [[1000], [2000], [5000]]
    assert world.manager.state == "connected" and served == [True]
    # Outside the landing: a healthy link that drops starts at the first rung.
    world.link.on_lost("the service closed the connection")
    assert world.fire() == [1000]
    assert world.manager.state == "connected" and served == [True, True]


def test_the_landing_only_counts_inside_on_connected():
    """An owner's `lost` after `on_connected` returned (the first subscribe, a
    resubscribe's later word) is a loss like any other: the first rung."""
    world = World(live=True)
    world.manager.start_local()
    assert world.manager.attempts == 0 and world.manager._landing_attempts is None
    world.manager.lost(connection.SUBSCRIPTION_REFUSED)
    assert [ms for ms, _ in world.timers] == [1000]


def test_a_gone_resubscribe_keeps_its_own_words():
    world, served = _refusing_world(protocol.ERROR_GONE)
    world.manager.start_local()
    world.link.on_lost("the service closed the connection")
    world.fire()
    assert world.manager.state == "lost"
    assert world.lost[-1] == connection.RESUBSCRIBE_GONE
    world.fire()
    assert world.manager.state == "connected" and served == [True]


# -- PR-1.12c: the mismatch and a restart this client asked for -----------------------


def test_a_reconnect_into_a_protocol_mismatch_asks_and_stops_retrying():
    from collins.api.client import ProtocolMismatch

    world = World(live=True)
    world.manager.start_local()
    mismatches = []
    world.manager.on_mismatch = mismatches.append

    def refuse():
        raise ProtocolMismatch("the service speaks protocol 3", 3, 1)

    world.link.connect = refuse
    world.link.on_lost("closed")
    world.fire()  # the retry: found live, the hello refused
    assert world.manager.state == connection.MISMATCH
    assert len(mismatches) == 1 and mismatches[0].service == 3 and mismatches[0].client == 1
    assert world.timers == []  # no retry of its own


def test_a_restart_waits_for_the_old_service_before_starting_another():
    world = World(live=True)
    world.manager.start_local()
    alive = {"pid": True}
    world.manager._pid_alive = lambda pid: alive["pid"]
    world.manager.expect_restart(4242)
    world.live = False
    world.link.on_lost("closed")
    world.fire()  # the first retry: the old service is still ending its sessions
    assert world.started == [] and world.timers  # it waits, it starts nothing
    alive["pid"] = False
    for _ in range(5):
        world.fire()
        if world.manager.state == "connected":
            break
    assert world.started == ["com.example.Test"]
    assert world.manager.state == "connected"


def test_reconnect_now_skips_the_backoff():
    world = World(live=True)
    world.manager.start_local()
    world.link.on_lost("closed")
    assert world.timers and world.timers[0][0] == 1000
    world.manager.reconnect_now()
    assert world.manager.state == "connected"


def test_service_pid_reads_the_listeners_credentials(tmp_path):
    import os
    import socket

    path = str(tmp_path / "api.sock")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(path)
    listener.listen(1)
    try:
        assert connection.service_pid(path) == os.getpid()
    finally:
        listener.close()
    assert connection.service_pid(str(tmp_path / "none.sock")) is None
    assert connection.pid_is_alive(os.getpid())


def test_a_restart_wait_that_outlives_its_bound_proceeds():
    """An old service that will not go (a stuck close flow) holds the
    reconnect up for RESTART_WAIT_S only, then the find and start go on:
    the service's own single-instance lock (service.lock) is the real
    guard against two services, this wait only spares the race."""
    world = World(live=True)
    world.manager.start_local()
    world.manager._pid_alive = lambda pid: True  # never goes
    world.manager.expect_restart(4242)
    world.live = False
    world.link.on_lost("closed")
    for _ in range(int(connection.RESTART_WAIT_S * 1000 / (connection.POLL_MS * 5)) + 10):
        world.fire()
        if world.started:
            break
    assert world.started == ["com.example.Test"]


# ---- remote: a transport in place of find and start (spec §3.24, PR-3.1) ---------------


class FakeTransport:
    """What `sshforward.RemoteTransport` offers the manager, with the
    forward's fate in the test's hands."""

    def __init__(self, world, name="box", start_fails=0):
        self.world = world
        self.name = name
        self.path = "/run/user/1/collins/remote/aaaa.sock"
        self.forward_up = False
        self.starts = 0
        self.start_fails = start_fails
        self.failed_connects = 0
        self.restart_wanted = False
        self.stopped = 0

    def find(self, app_id):
        if not self.forward_up or self.restart_wanted:
            return self.path, "none"
        return self.path, "live"

    def start(self, app_id):
        self.starts += 1
        if self.start_fails > 0:
            self.start_fails -= 1
            raise OSError("ssh could not connect to box: Permission denied")
        self.restart_wanted = False
        self.forward_up = True
        return "forward"

    def connect_failed(self):
        self.failed_connects += 1
        self.restart_wanted = True

    def stop(self):
        self.stopped += 1
        self.forward_up = False

    def die(self, text="ssh to box ended: Connection closed by remote host"):
        """The forward child exited: what the transport lands as `lost`."""
        self.forward_up = False
        self.world.manager.lost(text)


def test_start_remote_starts_the_forward_and_connects_on_its_socket():
    world = World(live=False)
    transport = FakeTransport(world)
    world.manager.start_remote(transport)
    assert transport.starts == 1 and world.started == []  # the local starter is not touched
    assert world.manager.started_how == "forward" and world.manager.is_remote
    assert world.states == ["starting", "waiting", "connecting", "connected"]
    assert world.link.path == transport.path  # the link dials the forward's local socket
    assert world.link.proved == 0  # this device's proof never crosses a forward (D11)


def test_start_remote_raises_the_starts_word():
    world = World(live=False)
    transport = FakeTransport(world, start_fails=1)
    try:
        world.manager.start_remote(transport)
    except OSError as exc:
        assert "Permission denied" in str(exc)
        assert world.manager.last_error == str(exc)
    else:
        raise AssertionError("expected OSError")


def test_start_remote_gives_up_when_the_forwards_socket_never_answers():
    from collins.api.client import ConnectionLost

    world = World(live=False)
    transport = FakeTransport(world)
    transport.find = lambda app_id: (transport.path, "none")  # the forward never binds
    try:
        world.manager.start_remote(transport, wait_s=1.0)
    except ConnectionLost:
        pass
    else:
        raise AssertionError("expected ConnectionLost")
    # A forward start is never systemd's: no unit is asked, the round is over.
    assert transport.starts == 1


def _pumped(world):
    """A main loop for `start_remote`'s pump: what the worker lands is
    queued, and the pump runs the queue until the worker is done, as the
    app's connecting window runs its loop. Returns (land queue, pump,
    the threads the pump ran on)."""
    import threading

    queue: list = []
    lock = threading.Lock()
    pumped_on: list = []

    def land(fn):
        with lock:
            queue.append(fn)

    def drain():
        with lock:
            due, queue[:] = list(queue), []
        for fn in due:
            fn()

    def pump(done):
        pumped_on.append(threading.current_thread())
        while not done.wait(0.01):
            drain()
        drain()

    world.manager._land = land
    return queue, pump, pumped_on


def test_a_pumped_start_remote_reaches_on_a_worker_and_lands_here():
    import threading

    world = World(live=False)
    transport = FakeTransport(world)
    starts_on = []
    start = transport.start
    transport.start = lambda app_id: (starts_on.append(threading.current_thread()), start(app_id))[1]
    _queue, pump, pumped_on = _pumped(world)
    world.manager.start_remote(transport, pump=pump)
    assert pumped_on == [threading.current_thread()]
    assert starts_on and starts_on[0] is not threading.current_thread()  # print-socket off this loop
    # The worker's states land on the pump's loop; one the manager already
    # moved past by then is dropped, so the order holds and "connected" ends it.
    order = ["starting", "waiting", "connecting", "connected"]
    assert world.states[-1] == "connected"
    assert world.states == [state for state in order if state in world.states]
    assert world.connected == [True] and world.manager.state == "connected"
    assert world.link.path == transport.path and world.link.proved == 0


def test_a_pumped_start_remote_raises_the_workers_error_here():
    world = World(live=False)
    transport = FakeTransport(world, start_fails=1)
    _queue, pump, _on = _pumped(world)
    try:
        world.manager.start_remote(transport, pump=pump)
    except OSError as exc:
        assert world.manager.last_error == str(exc)
    else:
        raise AssertionError("expected OSError")
    assert world.connected == []


def test_a_loss_after_a_pumped_hello_lands_no_connect_and_schedules_no_retry():
    from collins.api.client import ConnectionLost

    world = World(live=False)
    transport = FakeTransport(world)
    connect = world.link.connect

    def connect_then_die():
        reply = connect()
        world.manager._land(lambda: world.manager.lost("ssh to box ended"))
        return reply

    world.link.connect = connect_then_die
    _queue, pump, _on = _pumped(world)
    try:
        world.manager.start_remote(transport, pump=pump)
    except ConnectionLost as exc:
        assert "ssh to box ended" in str(exc)
    else:
        raise AssertionError("expected ConnectionLost")
    assert world.connected == [] and world.lost == [] and world.timers == []
    assert world.manager.last_error == "ssh to box ended"  # the forward's word, for the question


def test_the_forwards_death_under_a_pumped_wait_ends_it_with_its_word():
    from collins.api.client import ConnectionLost

    world = World(live=False)
    transport = FakeTransport(world)
    transport.find = lambda app_id: (transport.path, "none")  # the socket never answers
    start = transport.start

    def start_then_die(app_id):
        how = start(app_id)
        world.manager._land(lambda: world.manager.lost("ssh: Connection reset by peer"))
        return how

    transport.start = start_then_die
    _queue, pump, _on = _pumped(world)
    world.sleep = lambda seconds: time.sleep(0.005)  # the clock stands still: only the loss can end the wait
    world.manager._sleep = world.sleep
    try:
        world.manager.start_remote(transport, wait_s=1.0, pump=pump)
    except ConnectionLost as exc:
        assert "Connection reset by peer" in str(exc)
    else:
        raise AssertionError("expected ConnectionLost")
    assert world.manager.last_error == "ssh: Connection reset by peer"  # not "no service answered"
    assert world.timers == [] and world.connected == []


def test_a_pump_that_gives_up_ends_the_start_and_hears_nothing_after():
    import threading

    world = World(live=False)
    transport = FakeTransport(world)
    transport.find = lambda app_id: (transport.path, "none")
    world.sleep = lambda seconds: time.sleep(0.005)
    world.manager._sleep = world.sleep
    said_on = []
    world.manager.on_state = lambda state: said_on.append(threading.current_thread())
    queue, _pump, _on = _pumped(world)

    def give_up(done):
        raise connection.StartCancelled("box")

    try:
        world.manager.start_remote(transport, wait_s=5.0, pump=give_up)
    except connection.StartCancelled:
        pass
    else:
        raise AssertionError("expected StartCancelled")
    time.sleep(0.05)  # the worker sees it was given up at its next poll
    for fn in list(queue):
        fn()
    assert world.connected == []
    assert all(thread is threading.current_thread() for thread in said_on)
    assert said_on == []  # what the given-up worker said was dropped


def test_the_forwards_death_is_lost_and_the_retry_restarts_it():
    world = World(live=False)
    transport = FakeTransport(world)
    world.manager.start_remote(transport)
    transport.die()
    assert world.manager.state == "lost"
    assert world.lost == ["ssh to box ended: Connection closed by remote host"]
    assert world.manager.last_error == world.lost[0]
    assert [ms for ms, _ in world.timers] == [1000]
    for _ in range(6):
        if world.manager.state == "connected":
            break
        world.fire()
    assert world.manager.state == "connected"
    assert transport.starts == 2 and world.link.connects == 2
    assert world.connected == [True, False]


def test_a_failed_hello_over_a_live_forward_restarts_the_remote_service():
    """The forward accepts (ssh is up) but nobody answers (the remote
    service died): the manager tells the transport, whose next find says
    none, so the start runs --print-socket again."""
    world = World(live=False)
    transport = FakeTransport(world)
    world.manager.start_remote(transport)
    world.link.fail_connects = 1
    world.link.on_lost("primary: the service closed the connection")
    world.fire()  # the retry: find says live (the forward is up), connect fails
    for _ in range(3):
        if transport.failed_connects:
            break
        world.fire()
    assert transport.failed_connects == 1 and transport.restart_wanted
    assert world.manager.state == "lost"
    for _ in range(8):
        if world.manager.state == "connected":
            break
        world.fire()
    assert transport.starts == 2 and world.manager.state == "connected"


def test_a_failed_remote_start_backs_off_with_its_word():
    world = World(live=False)
    transport = FakeTransport(world)
    world.manager.start_remote(transport)
    transport.start_fails = 1
    transport.die("ssh to box ended: exit 255")
    world.fire()  # the retry's start fails
    assert world.manager.state == "lost"
    assert "Permission denied" in world.manager.last_error
    assert [ms for ms, _ in world.timers] == [2000]  # the ladder goes on
    for _ in range(8):
        if world.manager.state == "connected":
            break
        world.fire()
    assert world.manager.state == "connected" and transport.starts == 3


def test_switch_closes_the_link_stops_the_old_transport_and_connects_the_new():
    world = World(live=True)
    world.manager.start_local()
    assert not world.manager.is_remote
    transport = FakeTransport(world)
    world.manager.switch(transport, "switching to box")
    # No loss is reported for the deliberate close; the owner hears on_lost
    # with the switch's reason, then the new round runs at once.
    assert world.link.closed >= 1
    assert world.lost == ["switching to box"]
    for _ in range(6):
        if world.manager.state == "connected":
            break
        world.fire()
    assert world.manager.state == "connected" and transport.starts == 1
    assert world.link.path == transport.path and world.manager.is_remote
    assert world.connected == [True, False]
    # And back to the local service: the transport is stopped, the local
    # find and start are in place again.
    world.manager.switch(None, "switching to this computer")
    assert transport.stopped == 1 and not world.manager.is_remote
    for _ in range(6):
        if world.manager.state == "connected":
            break
        world.fire()
    assert world.manager.state == "connected" and world.link.path == "/tmp/x/api.sock"
    assert world.started == []  # the local service was live: no start


def test_switch_cancels_a_retry_in_flight_and_a_late_landing_is_ignored():
    world = World(live=True)
    world.manager.start_local()
    world.live = False
    world.link.on_lost("closed")  # a retry is scheduled
    assert world.timers
    transport = FakeTransport(world)
    cancelled = []
    world.manager._cancel = cancelled.append
    world.manager.switch(transport)
    assert cancelled  # the pending retry was cancelled
    for _ in range(6):
        if world.manager.state == "connected":
            break
        world.fire()
    assert world.manager.state == "connected" and world.manager.is_remote


def test_stop_stops_the_transport():
    world = World(live=False)
    transport = FakeTransport(world)
    world.manager.start_remote(transport)
    world.manager.stop()
    assert transport.stopped == 1 and world.link.closed >= 1


def test_the_forwards_word_replaces_the_sockets_when_it_lands_later():
    """Over a forward the socket's close lands first ("the service closed
    the connection") and the ssh child's exit, with the line the person
    should read, a beat later: the later word is taken and the state said
    again (the banner refreshes); no second retry is scheduled."""
    world = World(live=False)
    transport = FakeTransport(world)
    world.manager.start_remote(transport)
    world.link.on_lost("sync: the service closed the connection")
    assert world.manager.last_error == "sync: the service closed the connection"
    timers = len(world.timers)
    lost_states = world.states.count("lost")
    transport.die("ssh to box ended: client_loop: send disconnect: Broken pipe")
    assert world.manager.last_error == "ssh to box ended: client_loop: send disconnect: Broken pipe"
    assert world.states.count("lost") == lost_states + 1  # said again, for the banner
    assert len(world.timers) == timers  # the retry already scheduled stands
    assert world.lost == ["sync: the service closed the connection"]  # on_lost once per loss


def test_a_local_loss_while_lost_changes_nothing():
    world = World(live=True)
    world.manager.start_local()
    world.live = False
    world.link.on_lost("closed")
    states = list(world.states)
    world.manager.lost("another word")
    assert world.states == states and world.manager.last_error == "closed"


def test_the_sockets_word_never_replaces_the_forwards():
    """The other order: the forward's exit lands first, the socket's close
    a beat later. The person reads ssh's line, not the socket's."""
    world = World(live=False)
    transport = FakeTransport(world)
    world.manager.start_remote(transport)
    transport.die("ssh to box ended: signal 9")
    states = world.states.count("lost")
    world.link.on_lost("sync: the service closed the connection")
    assert world.manager.last_error == "ssh to box ended: signal 9"
    assert world.states.count("lost") == states


def test_a_forward_death_while_waiting_leaves_one_poll_chain():
    """S1 of PR 623's review: the forward dies between its spawn and its
    bind (the round is WAITING, a poll chain runs). The loss must cancel
    that chain, or two chains find the retry's socket together and shake
    hands twice. One handshake, one on_connected."""
    world = World(live=True)
    world.manager.start_local()
    transport = FakeTransport(world)
    # The forward stays unbound for a while: find says none after the start
    # (the manager binds `transport.find` once, so the override reads a flag).
    unbound = {"on": True}
    transport.find = lambda app_id: (
        (transport.path, "none") if unbound["on"] else FakeTransport.find(transport, app_id)
    )
    world.manager.switch(transport)
    # The switch's round: find none → start → WAITING, a poll chain armed.
    assert world.manager.state == "waiting" and world.timers
    world.fire()  # one poll tick: still none, re-armed
    assert world.manager.state == "waiting"
    unbound["on"] = False  # the next forward binds
    transport.die("ssh to box ended: exit 255")
    assert world.manager.state == "lost"
    connects_before = world.link.connects
    connected_before = list(world.connected)
    for _ in range(12):
        world.fire()
    assert world.manager.state == "connected"
    assert world.link.connects == connects_before + 1
    assert world.connected == [*connected_before, False]


def test_a_mismatch_over_a_forward_reaches_on_mismatch_and_says_remote():
    """M1 of PR 623's review: the owner's mismatch dialog must know the
    service that refused is the remote one (never SIGTERM the local
    service, never *Restart Service*)."""
    from collins.api.client import ProtocolMismatch

    mismatches = []
    world = World(live=False)
    world.manager.on_mismatch = mismatches.append
    transport = FakeTransport(world)

    class MismatchLink(FakeLink):
        def connect(self):
            self.connects += 1
            raise ProtocolMismatch("the service speaks protocol 9", 9, 1)

    world.link = MismatchLink()
    world.manager.link = world.link
    world.link.on_lost = world.manager._on_link_lost
    try:
        world.manager.start_remote(transport)
    except ProtocolMismatch:
        pass  # the blocking first connect raises it to the owner
    else:
        raise AssertionError("expected ProtocolMismatch")
    assert world.manager.is_remote
    # On a reconnect it lands as the mismatch state, with no retry.
    world.manager.state = "connected"
    world.link.on_lost("closed")
    world.fire()
    for _ in range(4):
        if world.manager.state == "mismatch":
            break
        world.fire()
    assert world.manager.state == "mismatch" and len(mismatches) == 1
    assert world.manager.is_remote and transport.stopped == 0  # the owner decides; the forward stands


def test_a_blocking_start_cancels_a_scheduled_reconnect():
    """A forward's death can land inside the startup dialog's loop and
    schedule a reconnect; the blocking connect Retry makes cancels it."""
    world = World(live=False)
    cancelled = []
    world.manager._cancel = cancelled.append
    first = FakeTransport(world)
    world.manager.start_remote(first)
    first.die()
    pending = world.manager._pending
    assert pending is not None
    world.manager.start_remote(FakeTransport(world))
    assert cancelled == [pending] and world.manager._pending is None


def test_a_blocking_start_ignores_a_remote_start_left_in_flight():
    """A reconnect's remote start, off the loop when the blocking connect
    begins, lands late and must not shake hands a second time."""
    world = World(live=False)
    deferred = []
    world.manager._run_async = deferred.append
    first = FakeTransport(world)
    world.manager.start_remote(first)
    first.die()
    world.fire()  # the retry starts the forward off the loop
    assert deferred and world.manager.state == "starting"
    world.manager.start_remote(FakeTransport(world))
    connects = world.link.connects
    for work in deferred:
        work()  # the old round's start lands
    world.fire()
    assert world.manager.state == "connected"
    assert world.link.connects == connects
    assert world.connected == [True, False]
