# SPDX-License-Identifier: MIT
# Copyright (c) 2026 episode6, Inc.
#
# Part of the conformance kit for the Collins service API (conformance/),
# licensed MIT like the specification it tests (see conformance/LICENSE),
# unlike the rest of Collins. Standard library only.
"""The `reach` family: docs/api/sessions.md, Client reach, held to a server.

Two clients of the kit's are attached to one fake session. They open the
reach channel, make offers and read the `reach` event: the channel's rules,
what an offer grants, replaces and withdraws, who serves, what a server
that cannot route says, and what one that can says of a session on its way.
A rule's number in a failure is the page's.

Where the server lists `reach-exec`, the streams too, on commands: the
page leaves open how a program of a session asks for one, and says what
Collins offers (a program named `collins-client` on every session's
`PATH`), so the checks run that program inside the session and play the
client: the kit answers the ask, sends output and an exit status of its own
choosing and **runs nothing**. A server whose sessions have no such program
gets those checks skipped, or failed under `--collins-client`; one that
lists no `reach-exec` has them skipped, and fails the run only where
`--require-cap reach-exec` was given.

Where the server is `available`, a session launched able to route has its
connections held too: a program of the session's (the probe) connects to
addresses for documentation, and the kit, which **dials nothing**, answers the
ask. A server that cannot launch such a session has these skipped, with its own
reason.

Where the server lists `reach-shell`, a panel shell in its session's network:
refused where it cannot be, on any server, and where the server is `available`
started, connected from, held to its session and ended with the launch it was
opened beside. A server that does not list it has these skipped.

Not checked, there being nothing to see from here: the `parent` of a session
that another one started (rule 10: the page leaves open how a program starts
one), how soon an offer is in force (the page gives no bound: the kit says how
often it tried again), and the client's duty (rule 12), which is the kit's own
here.
"""

from __future__ import annotations

import contextlib
import os
import time

from .. import client as apiclient
from .. import shapes, ws
from ..probe import Connection, Probe, Program, pattern
from ..reach import ReachEnd, Stream
from ..reporter import CheckFailed, CheckSkipped
from ..runner import COLS, ROWS, TERM, Run
from .level0 import expect_refusal
from .sessions import Session, pty_ended, spawn_session
from .terminal import shell_quote

PROGRAM = "collins-client"
EVENT_S = 5.0  # for a `reach` event that must come: the page gives no figure
STILL_S = 1.0  # how long "nothing changes" is watched
NET_A = ["192.0.2.0/24", "10.20.0.0/16"]
NET_B = ["198.51.100.0/24"]
# In the first network of each. Both are for documentation (RFC 5737), so a
# connection that is nobody's to dial goes to no machine.
HOST_A, HOST_B = "192.0.2.10", "198.51.100.10"
COUNTS = ("streams", "commands")
# Rule 10's closed list of why a session is not `ready`.
REASONS = ("off", "starting", "unavailable", "failed")


class Reach:
    """The session, its two clients and what the checks share."""

    def __init__(self, run: Run, device: str = "kit-reach") -> None:
        self.run = run
        self.p = run.p
        self.exec = run.claims(self.p.CAP_REACH_EXEC)
        self.a = self._client(f"{device}-a")
        self.b = self._client(f"{device}-b")
        # Types for the kit and attaches to nothing, so that typing never
        # moves the active role (terminal.md, The active client).
        self.typist = run.client(f"{device}-typist")
        self.ends = {self.a: ReachEnd(self.a), self.b: ReachEnd(self.b)}
        self.retired: list[ReachEnd] = []  # of clients that left: `check_faults` reads them too
        self.s: Session | None = None
        self.probe: Probe | None = None
        self.program = ""  # where `collins-client` is on the session's PATH
        self.port = 20_000  # the last one a program connected to: each has its own
        self.given_up = 0  # connections that were not asked for at once (`connect`)
        self.connections: list[Stream] = []  # the `tcp` streams a program's connection asked for

    def _client(self, device: str) -> apiclient.Client:
        client = self.run.client(device)
        client.subscribe()
        client.send_event("theme", term=TERM)
        return client

    @property
    def pty(self) -> int:
        return self.s.pty

    @property
    def kinds(self) -> tuple[str, ...]:
        return ("net", "exec") if self.exec else ("net",)

    # -- the event ----------------------------------------------------------------

    def events(self, client: apiclient.Client, since: int = 0) -> list[apiclient.Event]:
        return [e for e in client.events[since:] if e.type == "reach" and e.get("pty") == self.pty]

    def facts(self, client: apiclient.Client, since: int = 0) -> dict:
        facts: dict = {}
        for event in self.events(client, since):
            facts.update(event.fields)
        return facts

    def pump(self, seconds: float) -> None:
        """Both clients' queues, in turns."""
        self.until(lambda: False, seconds)

    def until(self, predicate, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            for client in self.ends:
                client.pump(0.0)
            if predicate():
                return True
            if time.monotonic() >= deadline:
                return False
            self.a.pump(0.02)

    def expect(self, what: str, clients=None, **fields) -> None:
        """Every client in *clients* (both) is told *fields* by the event."""
        clients = clients or (self.a, self.b)

        def told() -> bool:
            return all(_matches(self.facts(c), fields) for c in clients)

        if not self.until(told, EVENT_S):
            seen = {c.device: {k: self.facts(c).get(k) for k in fields} for c in clients}
            raise CheckFailed(f"{what}: the `reach` events say {seen}, expected {fields}")

    def expect_still(self, what: str, clients=None, **fields) -> None:
        """The event says *fields* now and goes on saying it."""
        self.expect(what, clients, **fields)
        self.pump(STILL_S)
        self.expect(what, clients, **fields)

    # -- a third client, for a while ----------------------------------------------

    def join(self, device: str) -> apiclient.Client:
        client = self._client(device)
        self.ends[client] = ReachEnd(client)
        return client

    def leave(self, client: apiclient.Client, crash: bool = False) -> None:
        """Gone, its end kept for what it saw; *crash*: with no word."""
        self.retired.append(self.ends.pop(client))
        with contextlib.suppress(ws.Closed):
            client.pump(0.1)  # what had arrived by now
        (client.abort if crash else client.close)()

    @contextlib.contextmanager
    def guest(self, device: str, crash: bool = False):
        client = self.join(device)
        try:
            yield client
        finally:
            self.leave(client, crash)

    # -- the two clients ----------------------------------------------------------

    def attach(self, client: apiclient.Client) -> None:
        reply = client.attach(self.pty, COLS, ROWS)
        if not reply.ok:
            raise CheckFailed(f"attach: {reply.describe()}")

    def activate(self, client: apiclient.Client) -> None:
        """Make *client* the pty's active one."""
        client.send_event("focus", pty=self.pty, focused=True)
        self.ends[client].settle()

    def reset(self) -> None:
        """Both attached, both channels open, nothing offered, `a` active."""
        for client, end in self.ends.items():
            if client.reach is None:
                end.open()
            end.offer(self.pty)
        self.activate(self.a)
        self.expect("with no offer standing", net=False, exec=False, streams=0, commands=0)

    # -- programs of the session --------------------------------------------------

    def start_probe(self) -> None:
        """The probe in the session's fake, read from here on: what an earlier
        one said is not its."""
        since = self.a.output_len(self.pty)
        reply = self.s.prompt("probe")
        if not reply.ok:
            raise CheckFailed(f"prompt 'probe': {reply.describe()}")
        self.probe = Probe(self.a, self.pty, self.typist)
        self.probe.scanned = since
        self.probe.ready()

    @contextlib.contextmanager
    def read_by(self, client: apiclient.Client):
        """The session's probe read off *client*'s output for a while."""
        probe, before = self.probe, self.probe.client
        client.pump(0.2)
        probe.client, probe.scanned = client, client.output_len(self.pty)
        try:
            yield
        finally:
            before.pump(0.2)
            probe.client, probe.scanned = before, before.output_len(self.pty)

    def ask(self, *argv: str, probe: Probe | None = None, **options) -> Program:
        """A program of the session's asks for *argv* on the client."""
        return (probe or self.probe).start([PROGRAM, *argv], **options)

    def command(
        self, *argv: str, client: apiclient.Client | None = None, **options
    ) -> tuple[Program, Stream]:
        """Ask, wait for the `reach.open` at *client* (`a`) and accept it."""
        client = client or self.a
        end = self.ends[client]
        before = len(end.streams)
        program = self.ask(*(argv or ("kit-command",)), **options)
        stream = self.opened(client, before, program)
        end.answer(stream)
        return program, stream

    def opened(self, client: apiclient.Client, before: int, program: Program | None = None) -> Stream:
        end = self.ends[client]
        self.until(lambda: len(end.streams) > before, 10.0)
        if len(end.streams) <= before:
            said = ""
            if program is not None and not program.running():
                said = f"; the program ended {program.status}: {bytes(program.stderr)!r}"
            raise CheckFailed(f"no `reach.open` reached {client.device} within 10 s of the ask{said}")
        return end.streams[before]

    def refused(self, program: Program, what: str, timeout: float = 15.0) -> None:
        """The page: 255, with the reason on its standard error."""
        status = program.wait(timeout)
        if status != 255 or not bytes(program.stderr).strip():
            raise CheckFailed(
                f"{what}: `{PROGRAM}` exited {status} with {bytes(program.stderr)!r} on its standard error, "
                "expected 255 and the reason"
            )

    def dial(self, host: str) -> tuple[Connection, int]:
        """A program of the session's connects to *host*, on a port of its own."""
        self.port += 1
        return self.probe.connect(host, self.port), self.port

    def connect(self, host: str) -> tuple[Connection, Stream]:
        """Connect to *host* and wait for the `reach.open` at `a`, which has
        offered its network. The page gives no figure for how soon an offer
        that the event has told of is in force for a new connection, so one
        that was not asked for is given up and another made."""
        end = self.ends[self.a]
        deadline = time.monotonic() + EVENT_S
        while True:
            before = len(end.streams)
            connection, port = self.dial(host)

            def asked(before: int = before, port: int = port) -> Stream | None:
                opened = end.streams[before:]
                return next((s for s in opened if (s.kind, s.host, s.port) == ("tcp", host, port)), None)

            if self.until(asked, 2.0):
                break
            how = connection.ended()
            connection.kill()
            self.given_up += 1
            if time.monotonic() >= deadline:
                opened = [s.opened.fields for s in end.streams[before:]]
                raise CheckFailed(
                    f"no `reach.open` for a connection to {host}:{port} within {EVENT_S:.0f} s of the offer "
                    f"(opened: {opened}; the program's connection: {how})"
                )
        stream = asked()
        self.connections.append(stream)
        if stream.pty != self.pty:
            raise CheckFailed(f"the `reach.open` names pty {stream.pty}, the program runs in {self.pty}")
        return connection, stream

    def goes_unasked(self, host: str, what: str) -> None:
        """A connection to *host* is asked of no client."""
        before = {end: len(end.streams) for end in self.ends.values()}
        connection, _port = self.dial(host)
        self.pump(STILL_S)
        connection.kill()
        for end, count in before.items():
            if len(end.streams) != count:
                raise CheckFailed(f"{what}: asked of {end.client.device}: {end.streams[count].opened.fields}")

    def is_reset(self, connection: Connection, what: str) -> None:
        """Rule 8: a connection whose stream was refused, or closed with any
        reason but `eof`, is reset for a program that has not ended its own
        direction."""
        self.until(lambda: not connection.running(), EVENT_S)
        if not connection.broken():
            how = "an end of stream" if connection.eof else connection.ended()
            raise CheckFailed(f"{what}: the program's connection saw {how}, expected a reset")

    def ends_with(self, stream: Stream, client: apiclient.Client, reason: str, what: str) -> None:
        if not self.until(lambda: stream.closed is not None, EVENT_S):
            raise CheckFailed(f"{what}: no `reach.close` within {EVENT_S:.0f} s")
        if stream.reason != reason:
            raise CheckFailed(f"{what}: closed `{stream.reason}`, expected `{reason}`")


def _matches(facts: dict, fields: dict) -> bool:
    for name, value in fields.items():
        seen = facts.get(name)
        if name == "routes":
            if sorted(seen or []) != sorted(value):
                return False
        elif seen != value:
            return False
    return True


@contextlib.contextmanager
def cleaned_up(notes: list[str], *steps):
    """Every one of *steps* after the body, however it and the others ended.
    What goes wrong in one fails the check, unless the body failed first:
    that is the failure to read, and the clean-up's is a note under it."""
    first: BaseException | None = None
    try:
        yield
    except BaseException as error:  # noqa: BLE001 - raised again below
        first = error
    wrong = []
    for step in steps:
        try:
            step()
        except Exception as error:  # noqa: BLE001 - the steps after it run all the same
            wrong.append(str(error) or type(error).__name__)
    if wrong and (first is None or isinstance(first, CheckSkipped)):
        raise CheckFailed("cleaning up: " + "; ".join(wrong)) from first
    notes.extend(f"cleaning up failed too: {what}" for what in wrong)
    if first is not None:
        raise first


# -- the channel ----------------------------------------------------------------------


def check_status(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    said = client.call("service.status").get("reach")
    if not isinstance(said, str) or not said:
        raise CheckFailed(f"service.status's `reach` is {said!r}: `available`, or a sentence saying why not")
    notes.append(f"reach: {said!r}")


def check_channel(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    """Its hello before the primary's is `sequence`; a request on it is too;
    what is no stream's is dropped there; `reach-exec` in its hello only
    where the primary's had it (rule 3)."""
    lone = apiclient.Client(
        run.options.sock, device="kit-reach-lone", client_id="kit-lone-" + os.urandom(4).hex()
    )
    run.all_clients.append(lone)
    expect_refusal(lone.open_reach(), "sequence", "a reach channel with no primary")
    c = run.client("kit-reach-channel")
    hello = c.open_reach()
    if not hello.ok:
        raise CheckFailed(f"the reach channel's hello: {hello.describe()}")
    listed = set(hello.get("caps") or [])
    if run.p.CAP_REACH_EXEC in listed and run.p.CAP_REACH_EXEC not in c.caps:
        raise CheckFailed("the reach channel's hello lists `reach-exec`; the primary's did not")
    for message in (
        {"t": "service.status"},
        {"t": "reach.restart", "pty": shapes.IMPOSSIBLE_PTY, "ready": False},
    ):
        expect_refusal(c.call_on(c.reach, message), "sequence", f"`{message['t']}` on the reach channel")
    # Dropped without a word, the connection unharmed: an event that is no
    # stream's, one of a stream nobody opened, a frame for it, and the same
    # two on the primary, where they do not belong.
    nobody = 4_000_000_000
    frame = run.p.pack_frame(run.p.TAG_REACH, 0, nobody, 0, b"kit")
    c.reach.send({"t": "focus", "pty": shapes.IMPOSSIBLE_PTY, "focused": True})
    for connection in (c.reach, c.primary):
        connection.send({"t": "reach.credit", "stream": nobody, "bytes": 1})
        connection.send({"t": "reach.close", "stream": nobody, "reason": "exit", "code": 0})
        connection.send_binary(frame)
    c.pump(0.5)
    if any(e.connection == "reach" for e in c.events):
        raise CheckFailed("the reach channel answered what it drops: " + c.events[-1].type)
    expect_refusal(
        c.call_on(c.reach, {"t": "service.status"}), "sequence", "a request after the dropped ones"
    )
    if not c.call("service.status").ok:
        raise CheckFailed("the primary did not outlive a stream's frame sent on it")
    c.close()


# -- the event and the offers ---------------------------------------------------------


def start_session(r: Reach, notes: list[str]) -> bool:
    """The session, its id bound by a turn, both clients attached."""
    since = len(r.a.events)
    r.s = spawn_session(r.run, r.a, notes, reach=False)
    first = r.a.wait_for(lambda e: e.type == "reach" and e.get("pty") == r.pty, EVENT_S, since)
    if first is None:
        raise CheckFailed("no `reach` event within 5 s of the attach (rule 10)")
    if first.get("session"):
        notes.append("the first event names a session before the CLI wrote one")
    if not r.s.wait_fact("takes_prompt", True, 15.0):
        raise CheckFailed("the fake's box never came up")
    reply = r.s.prompt("a turn, for an id")
    if not reply.ok:
        raise CheckFailed(f"prompt: {reply.describe()}")
    if not r.a.wait_until(lambda: isinstance(r.s.facts().get("session"), str), 12.0):
        raise CheckFailed("the session was not bound to an id")
    r.s.id = r.s.facts()["session"]
    r.expect("once the session has an id", (r.a,), session=r.s.id)
    r.s.wait_marker("fake-claude turn 1 done", 10.0)
    r.s.wait_fact("takes_prompt", True, 10.0)
    return True


def check_event(r: Reach, notes: list[str]) -> None:
    """Complete when a client attaches (rule 10)."""
    since = len(r.b.events)
    r.attach(r.b)
    event = r.b.wait_for(lambda e: e.type == "reach" and e.get("pty") == r.pty, EVENT_S, since)
    if event is None:
        raise CheckFailed("no `reach` event within 5 s of the second client's attach")
    _complete(event, "the attach")
    expected = {"session": r.s.id, "ready": False, "reason": "off", "net": False, "exec": False,
                "routes": [], "streams": 0, "commands": 0}  # fmt: skip
    if not _matches(event.fields, expected):
        raise CheckFailed(f"for a session spawned `reach: false` with nobody offering: {event.fields}")
    if event.get("device"):
        raise CheckFailed(f"`device` is {event.get('device')!r} with no client serving")


def check_offers(r: Reach, notes: list[str]) -> None:
    """Rule 1: what an offer grants, the subnets discarded, the next offer in its place."""
    r.reset()
    end = r.ends[r.a]
    offered = [*NET_A, "192.0.2.1/24", "127.0.0.0/8", "127.1.0.0/16", "0.0.0.0/0", "224.0.0.0/4",
               "239.1.0.0/16", "a network", "192.0.2.0", "2001:db8::/32", 7, True, None, *NET_B]  # fmt: skip
    end.offer(r.pty, net=True, routes=offered)
    r.expect("an offer of a network", net=True, exec=False, routes=NET_A + NET_B, device=r.a.device)
    many = [f"10.{i}.0.0/16" for i in range(r.p.REACH_ROUTES_MAX + 8)]
    end.offer(r.pty, net=True, routes=["127.0.0.0/8", *many])
    r.expect("more subnets than are used", net=True, routes=many[: r.p.REACH_ROUTES_MAX])
    end.offer(r.pty, net=True, routes=NET_B)
    r.expect("an offer in the place of another", net=True, routes=NET_B)
    end.offer(r.pty, exec_=True)
    # A server that lists no `reach-exec` has nobody serving commands (rule 2).
    r.expect("commands offered and the network not", net=False, exec=r.exec, routes=[])
    if r.exec:
        r.expect("commands served", device=r.a.device)
    end.offer(r.pty)
    r.expect_still("an offer of neither", net=False, exec=False, routes=[])
    end.offer(shapes.IMPOSSIBLE_PTY, net=True, routes=NET_A, exec_=True)
    r.expect_still("an offer for a pty that does not exist", net=False, exec=False)


def check_unreadable(r: Reach, notes: list[str]) -> None:
    """Rule 1: an offer the reference's bounds refuse takes the one before back."""
    r.reset()
    end = r.ends[r.a]
    too_many = ["10.0.0.0/8"] * (r.p.REACH_OFFER_LIST_MAX + 1)
    cases = (
        ("no `exec`", {"pty": r.pty, "net": True, "routes": NET_A}),
        ("no `net`", {"pty": r.pty, "exec": True}),
        ("`net` a string", {"pty": r.pty, "net": "yes", "exec": True, "routes": NET_A}),
        ("`exec` a number", {"pty": r.pty, "net": True, "exec": 1, "routes": NET_A}),
        ("a list past the bound", {"pty": r.pty, "net": True, "exec": True, "routes": too_many}),
        ("a nested value in the list", {"pty": r.pty, "net": True, "exec": True, "routes": [NET_A]}),
        ("no pty", {"net": True, "exec": True, "routes": NET_A}),
        ("a pty that is no number", {"pty": "one", "net": True, "exec": True, "routes": NET_A}),
    )
    for what, fields in cases:
        end.offer(r.pty, net=True, routes=NET_A, exec_=True)
        r.expect(f"a good offer (before {what})", net=True, exec=r.exec, routes=NET_A)
        end.send_offer(fields)
        r.expect_still(f"an offer with {what}", net=False, exec=False, routes=[])


def check_other_connections(r: Reach, notes: list[str]) -> None:
    """An offer is read from the primary: on the sync channel it grants
    nothing and withdraws, on the reach channel it is dropped."""
    r.reset()
    end = r.ends[r.a]
    good = {"t": "reach.offer", "pty": r.pty, "net": True, "exec": True, "routes": NET_B}
    r.a.call_sync("service.status")
    r.a.sync.send(good)
    r.a.reach.send(good)
    r.expect_still("an offer that came on the sync and the reach channel", net=False, exec=False)
    end.offer(r.pty, net=True, routes=NET_A, exec_=True)
    r.expect("the offer on the primary", net=True, exec=r.exec, routes=NET_A)
    r.a.reach.send(good)
    r.a.reach.send({"t": "reach.offer", "pty": r.pty, "net": False, "exec": False})
    r.expect_still("offers on the reach channel, which are dropped", net=True, exec=r.exec, routes=NET_A)
    r.a.sync.send(good)
    r.expect_still("an offer on the sync channel, which withdraws", net=False, exec=False, routes=[])


def check_channel_down(r: Reach, notes: list[str]) -> None:
    """With its reach channel closed a client serves nothing; its offer
    stands for the channel it opens next (rules 2 and 9)."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, net=True, routes=NET_A, exec_=True)
    r.expect("the offer", net=True, exec=r.exec)
    r.a.close_reach()
    r.expect_still("the reach channel closed, the primary open", net=False, exec=False, routes=[])
    end.open()
    r.expect(
        "the reach channel open again, no new offer", net=True, exec=r.exec, routes=NET_A, device=r.a.device
    )
    # A second channel replaces the first; the client goes on serving.
    old = r.a.reach
    end.open()
    r.expect_still("a second reach channel in the first one's place", net=True, exec=r.exec, routes=NET_A)
    old.close()
    r.expect_still("the replaced channel's own end", net=True, exec=r.exec)


def _complete(event: apiclient.Event, what: str) -> None:
    missing = [n for n in ("ready", "reason", "net", "exec", "routes", *COUNTS) if n not in event.fields]
    if missing:
        raise CheckFailed(f"the event at {what} is not complete: no {', '.join(missing)}")
    if fault := reason_fault([event.fields]):
        raise CheckFailed(f"the event at {what}: {fault}")


def _stands(events: list[dict]) -> list[tuple[object, object]]:
    """`ready` and `reason` after each of a pty's events, the fields one
    leaves out being as they were."""
    facts: dict = {}
    stands = []
    for fields in events:
        facts.update(fields)
        stands.append((facts.get("ready"), facts.get("reason")))
    return stands


def reason_fault(events: list[dict]) -> str | None:
    """Rule 10: the empty reason beside `ready: true` alone, else one of the list."""
    for ready, reason in _stands(events):
        if not (reason == "" if ready is True else reason in REASONS):
            return f"ready {ready!r} with the reason {reason!r}"
    return None


def coming_up_fault(events: list[dict]) -> str | None:
    """Rule 10: what a session launched able to route said on its way there.
    It says `starting` before `ready: true`, and from then on nothing else but
    `failed`, which a routing that comes late can still follow."""
    stands = _stands(events)
    if (True, "") not in stands:
        return f"it never said `ready: true`: {stands}"
    before = [reason for _ready, reason in stands[: stands.index((True, ""))]]
    if before and "starting" not in before:
        return f"it was {before[-1]!r} until it was ready, never `starting`"
    if before and not set(before[before.index("starting") :]) <= {"starting", "failed"}:
        return f"it was `starting` and then something else before it was ready: {before}"
    return None


def coming_back_fault(events: list[dict]) -> str | None:
    """The same of a session that was launched again, from the last `off`: that
    is its old agent leaving, and what comes before it is the old launch's.
    With none, from the first event that is not ready, so that one that was
    ready before is to be `starting` too."""
    stands = _stands(events)
    last_off = max((n for n, (_ready, reason) in enumerate(stands) if reason == "off"), default=0)
    del stands[:last_off]
    while stands and stands[0][0] is True:
        stands.pop(0)
    if not stands:
        return "it was `ready: true` throughout, never `starting`"
    return coming_up_fault([{"ready": ready, "reason": reason} for ready, reason in stands])


def check_detached(r: Reach, notes: list[str]) -> None:
    """Rules 1, 2 and 10: an offer stands through a detach and needs no
    attach, its client serves, and is told by the event as long as it offers."""
    r.reset()
    a, b = r.ends[r.a], r.ends[r.b]
    a.offer(r.pty, net=True, routes=NET_A, exec_=True)
    r.expect("the offer", net=True, exec=r.exec, device=r.a.device)

    def attach_again() -> None:
        r.attach(r.a)

    with cleaned_up(notes, attach_again):
        reply = r.a.call("detach", pty=r.pty)
        if not reply.ok:
            raise CheckFailed(f"detach: {reply.describe()}")
        r.expect_still("the serving client detached", net=True, exec=r.exec, routes=NET_A, device=r.a.device)
        a.offer(r.pty, net=True, routes=NET_B)
        # Both clients are told: the one that offers though it is not attached.
        r.expect("an offer from a client not attached", net=True, exec=False, routes=NET_B)
        a.offer(r.pty)
        r.expect("its withdrawal", (r.b,), net=False, exec=False, routes=[])
        since = len(r.a.events)
        b.offer(r.pty, net=True, routes=NET_A)
        r.expect("the other client's offer", (r.b,), net=True, device=r.b.device)
        r.pump(STILL_S)
        if r.events(r.a, since):
            raise CheckFailed("a client neither attached nor offering anything was sent a `reach` event")
        b.offer(r.pty)
        with r.guest("kit-reach-c") as never:
            r.ends[never].open()
            r.ends[never].offer(r.pty, net=True, routes=NET_B)
            r.expect("a client that never attached", (r.b, never), net=True, device=never.device)
            _complete(r.events(never)[0], "a first offer with no attach")


def check_forgotten(r: Reach, notes: list[str]) -> None:
    """Rule 1: forgotten with the client's primary."""
    r.reset()
    with r.guest("kit-reach-c") as third:
        r.ends[third].open()
        r.attach(third)
        r.ends[third].offer(r.pty, net=True, routes=NET_B, exec_=True)
        r.expect("a third client's offer", net=True, exec=r.exec, device=third.device)
    r.expect_still("its primary closed", net=False, exec=False, routes=[])


def check_serving(r: Reach, notes: list[str]) -> None:
    """Rule 2, read off `device`: the active client where it can serve, else
    the latest offer."""
    a, b = r.ends[r.a], r.ends[r.b]
    for kind in r.kinds:
        r.reset()
        offer = {"net": True, "routes": NET_A} if kind == "net" else {"exec_": True}
        b.offer(r.pty, **offer)
        r.expect(f"{kind}: only the other client offers", **{kind: True}, device=r.b.device)
        a.offer(r.pty, **offer)
        r.expect(f"{kind}: the active client offers too", device=r.a.device)
        b.offer(r.pty, **offer)
        r.expect_still(f"{kind}: a later offer of a client not active", device=r.a.device)
        r.activate(r.b)
        r.expect(f"{kind}: the role moved", device=r.b.device)
        r.b.close_reach()
        r.expect(f"{kind}: the active client's channel down", **{kind: True}, device=r.a.device)
        b.open()
        r.expect(f"{kind}: and back", device=r.b.device)
        b.offer(r.pty)
        r.expect(f"{kind}: the active client withdrew", **{kind: True}, device=r.a.device)
        # Neither active: the latest offer, not the latest attach.
        with r.guest("kit-reach-idle") as idle:
            r.attach(idle)
            r.activate(idle)
            b.offer(r.pty, **offer)
            r.expect(f"{kind}: neither active, the latest offer", device=r.b.device)
            a.offer(r.pty, **offer)
            r.expect(f"{kind}: neither active, the first offers again", device=r.a.device)
    if r.exec:
        r.reset()
        a.offer(r.pty, exec_=True)
        b.offer(r.pty, net=True, routes=NET_B)
        r.expect("a serving client per kind", net=True, exec=True, routes=NET_B, device=r.b.device)


def check_shell_has_none(r: Reach, notes: list[str]) -> None:
    """A panel shell has no reach: no event for one, and an offer that names one is ignored."""
    r.run.need("shells")
    r.reset()
    reply = r.a.call("spawn", kind="shell", cwd=r.run.cwd, cols=COLS, rows=ROWS, handle=r.s.handle)
    if not reply.ok:
        raise CheckFailed(f"spawn {{kind: shell}}: {reply.describe()}")
    pty = reply["pty"]
    try:
        r.a.attach(pty, COLS, ROWS)
        r.ends[r.a].offer(pty, net=True, routes=NET_A, exec_=True)
        r.expect_still("an offer that named a shell of the session's", net=False, exec=False)
        if any(e.type == "reach" and e.get("pty") == pty for e in r.a.events):
            raise CheckFailed("a `reach` event was sent for a panel shell")
    finally:
        r.a.call("close", pty=pty, mode="kill")


def _need_network_shells(r: Reach) -> None:
    r.run.need("shells")
    if not r.run.claims(r.p.CAP_REACH_SHELL):
        raise CheckSkipped("the server lists no `reach-shell`: none of its shells is in a session's network")


def _spawn_shell(r: Reach, **fields) -> apiclient.Reply:
    return r.a.call("spawn", kind="shell", cwd=r.run.cwd, cols=COLS, rows=ROWS, **fields)


def _no_network_shell(r: Reach, what: str, **fields) -> None:
    """A shell asked for in its session's network is refused, with no pty."""
    before = r.a.call("service.status").get("ptys")
    reply = _spawn_shell(r, reach=True, **fields)
    if reply.ok:
        r.a.call("close", pty=reply["pty"], mode="kill")
        raise CheckFailed(f"{what}: a shell was started (its reply's `reach`: {reply.get('reach')!r})")
    expect_refusal(reply, "refused", what)
    after = r.a.call("service.status").get("ptys")
    if after != before:
        raise CheckFailed(f"{what}: refused, and `service.status` counts {after} ptys, {before} before it")


def check_shell_refused(r: Reach, notes: list[str]) -> None:
    """A session that cannot route has no network to start a shell in, and
    neither has a shell that names no session. Refused, never an ordinary one."""
    _need_network_shells(r)
    r.reset()
    r.ends[r.a].offer(r.pty, net=True, routes=NET_A)
    r.expect("a network offered to a session that cannot route", net=True, ready=False)
    _no_network_shell(r, "a shell in the network of a session that is not `ready`", handle=r.s.handle)
    _no_network_shell(r, "a shell in a session's network, with no handle")
    _no_network_shell(r, "a shell in a session's network, with a handle nobody has", handle="kit-no-such")


def _shell_says(client: apiclient.Client, shell: int, since: int = 0) -> list[object]:
    """The `reach` of the shell's `pty` events since the *since*th event, as it moved."""
    said: list[object] = []
    for event in client.events[since:]:
        if event.type == "pty" and event.get("pty") == shell and said[-1:] != [event.get("reach")]:
            said.append(event.get("reach"))
    return said


def _entries(r: Reach, **by) -> dict[int, dict]:
    reply = r.a.call("panel.list", **by)
    if not reply.ok:
        raise CheckFailed(f"panel.list {by}: {reply.describe()}")
    return {entry["pty"]: entry for entry in reply["shells"]}


def _listed_as(r: Reach, expected: dict[int, str | None], when: str) -> None:
    """What `panel.list` says of the session's shells, by its pty and by its id."""
    if not r.run.claims(r.p.CAP_SHELLS_KEPT):
        return
    for by in ({"pty": r.pty}, {"session": r.s.id}):
        entries = _entries(r, **by)
        said = {pty: entries[pty].get("reach") if pty in entries else "no entry" for pty in expected}
        if said != expected:
            raise CheckFailed(f"{when}: panel.list {by} says `reach` {said}, expected {expected}")


def check_shell_in_network(r: Reach, notes: list[str]) -> None:
    """A shell in the session's network (sessions.md, A terminal in the
    session's network), from its spawn to the end of that network with the
    session's restart, which it outlives."""
    _need_network_shells(r)
    need_routing(r.a)
    r.reset()
    r.expect("the session as the restart left it", ready=True)
    _no_network_shell(r, "a shell in the network of a session nobody lends one", handle=r.s.handle)
    end, shells = r.ends[r.a], []

    def shell(**fields) -> int:
        reply = _spawn_shell(r, handle=r.s.handle, **fields)
        if not reply.ok:
            raise CheckFailed(f"spawn {{kind: shell}} with {sorted(fields)}: {reply.describe()}")
        shells.append(reply["pty"])
        for what, said in (("spawn", reply), ("attach", r.a.attach(reply["pty"], COLS, ROWS))):
            if said.get("reach") != ("joined" if fields else None):
                raise CheckFailed(f"the {what}'s reply says `reach` {said.get('reach')!r}, asked {fields}")
        if not r.a.wait_quiet(reply["pty"], 0.5, 20.0):
            raise CheckFailed("the shell did not draw its prompt and go quiet within 20 s")
        return reply["pty"]

    other = spawn_session(r.run, r.a, notes)
    elsewhere = f"kit-elsewhere-{os.getpid()}"
    session_probe = r.probe
    try:
        end.offer(r.pty, net=True, routes=NET_A)
        r.expect("a network offered", net=True, routes=NET_A)
        joined, plain = shell(reach=True, history=elsewhere), shell()
        if r.run.claims(r.p.CAP_SHELLS_KEPT) and joined in _entries(r, session=elsewhere):
            raise CheckFailed("the shell is filed under the other id its spawn's `history` named")
        _listed_as(r, {joined: "joined", plain: None}, "with one shell in the network and one that is not")
        info = {pty: r.a.call("pty.info", pty=pty).get("reach") for pty in shells}
        if info != {joined: "joined", plain: None}:
            raise CheckFailed(f"pty.info says `reach` {info}")
        since = len(r.b.events)
        reply = r.b.attach(joined, COLS, ROWS)
        if reply.get("reach") != "joined":
            raise CheckFailed(f"another client's attach: `reach` {reply.get('reach')!r} in the reply")

        # A program of it is the session's: asked of the session's client, for the session's pty.
        fake = shell_quote(r.run.options.fake_claude)
        r.a.send_input(joined, f"python3 {fake} --probe\r".encode())
        r.probe = Probe(r.a, joined)
        r.probe.ready()
        connection, stream = r.connect(HOST_A)
        end.answer(stream)
        end.write(stream, b"lent\n")
        if not connection.wait_stdout(b"lent\n"):
            raise CheckFailed(f"the shell's program read {bytes(connection.stdout)!r}, sent was `lent`")
        end.close(stream, reason="reset")
        r.is_reset(connection, "the client closed the shell's connection `reset`")
        end.offer(r.pty)
        r.expect("the network taken back", net=False)
        r.goes_unasked(HOST_A, "a connection of the shell's, the network taken back from its session")
        r.probe.leave()
        if not r.a.wait_quiet(joined, 0.5, 10.0):
            raise CheckFailed("the shell did not come back to its prompt")

        # It stays its session's.
        for fields in ({"history": elsewhere, "handle": other.handle}, {"history": elsewhere}):
            reply = r.a.call("panel.key", pty=joined, **fields)
            if not reply.ok:
                raise CheckFailed(f"a panel.key that names another session: {reply.describe()}")
        if r.run.claims(r.p.CAP_SHELLS_KEPT):
            for by in ({"pty": other.pty}, {"session": elsewhere}):
                if joined in _entries(r, **by):
                    raise CheckFailed(f"a panel.key moved the shell to another session: {by} lists it")
        _listed_as(r, {joined: "joined", plain: None}, "after a panel.key that names another session")
        said = _shell_says(r.b, joined, since)
        if said not in ([], ["joined"]):
            raise CheckFailed(f"the shell's `pty` events say `reach` {said} while its network lives")

        # The launch is over, and its network with it. The session has another.
        _restart(r, True)
        for client in (r.a, r.b):
            if not r.until(lambda c=client: _shell_says(c, joined)[-1:] == ["ended"], EVENT_S):
                said = _shell_says(client, joined)
                raise CheckFailed(f"the session restarted, and {client.device} heard no `ended`: {said}")
        end.offer(r.pty, net=True, routes=NET_A)
        r.expect("the session can route again, and is lent a network", ready=True, net=True, routes=NET_A)
        r.pump(STILL_S)
        for client in (r.a, r.b):
            said = _shell_says(client, joined)
            if said[-1:] != ["ended"]:
                raise CheckFailed(f"the shell's `reach` went {said}: nothing follows `ended`")
        start = r.a.output_len(joined)
        r.a.send_input(joined, b"echo kit-$((40+2))-ran\r")
        if r.a.wait_output(joined, b"kit-42-ran", 10.0, start) < 0:
            raise CheckFailed("the shell whose network ended does not run what is typed into it")
        again = shell(reach=True)
        _listed_as(r, {joined: "ended", plain: None, again: "joined"}, "after the restart")
        r.b.call("detach", pty=joined)
        reply = r.b.attach(joined, COLS, ROWS)
        if reply.get("reach") != "ended":
            raise CheckFailed(f"an attach after its end: `reach` {reply.get('reach')!r} in the reply")
    finally:
        r.probe = session_probe
        end.offer(r.pty)
        for pty in (*shells, other.pty):
            r.a.call("close", pty=pty, mode="kill")


def check_restart_refusals(r: Reach, notes: list[str]) -> None:
    """Rule 11's refusals, on a session with no id yet and on one with."""
    s = spawn_session(r.run, r.a, notes)
    try:
        reply = r.a.call("reach.restart", pty=s.pty, ready=False)
        expect_refusal(reply, "refused", "`reach.restart` of a session with no id")
    finally:
        r.a.call("close", pty=s.pty, mode="kill")
    reply = r.a.call("reach.restart", pty=shapes.IMPOSSIBLE_PTY, ready=False)
    expect_refusal(reply, "gone", "`reach.restart` of a pty that does not exist")
    if r.a.call("service.status").get("reach") == "available":
        notes.append("the server can launch such a session: `ready: true` is not refused")
        return
    reply = r.a.call("reach.restart", pty=r.pty, ready=True)
    expect_refusal(reply, "refused", "`reach.restart {ready: true}` of a server that is not `available`")


def need_routing(client: apiclient.Client) -> None:
    """Skip the check, with the server's own reason, where it can launch no
    session able to route."""
    said = client.call("service.status").get("reach")
    if said != "available":
        raise CheckSkipped(f"the server can launch no session able to route: {said}")


def check_restart_routing(r: Reach, notes: list[str]) -> None:
    """Rule 11, `ready: true`: the same session comes back in its pty able to
    route, and its connections are the client's to dial."""
    need_routing(r.a)
    _restart(r, True)
    _connects(r, True)


def check_restart_plain(r: Reach, notes: list[str]) -> None:
    """Rule 11, `ready: false`, which needs no namespace: it comes back
    plainly, and a connection into a network on offer is nobody's to dial."""
    _restart(r, False)
    _connects(r, False)


def _restart(r: Reach, ready: bool) -> None:
    """Restart the session: the CLI exits, the same session comes back in its
    pty as it was asked to, and the server remembers which."""
    what = f"`reach.restart {{ready: {str(ready).lower()}}}`"
    # A box that is not there has no leaving to be told of.
    if not r.s.wait_fact("takes_prompt", True, 10.0):
        raise CheckFailed(f"{what}: the session had no empty box before it")
    since, printed = len(r.a.events), r.a.output_len(r.pty)
    # How it stood, and what is said from here on.
    stood = {client: (r.facts(client), len(client.events)) for client in (r.a, r.b)}
    reply = r.a.call("reach.restart", pty=r.pty, ready=ready)
    if not reply.ok:
        raise CheckFailed(f"{what}: {reply.describe()}")

    def left() -> bool:
        # The box's own word, never `agent_running` alone: the two may come in
        # an event each, and until the second the old `takes_prompt` still
        # stands, which would pass for the new CLI's box.
        return any(e.get("takes_prompt") is False for e in r.a.session_events(r.pty, since))

    if not r.until(left, 20.0):
        raise CheckFailed(f"{what}: the CLI did not leave its box within 20 s")
    if not r.s.wait_fact("takes_prompt", True, 20.0):
        raise CheckFailed(f"{what}: no box came back within 20 s")

    def faults() -> dict[str, str]:
        """What is wrong with what each was told, attached all along: every step."""
        told = {c: [before, *(e.fields for e in r.events(c, first))] for c, (before, first) in stood.items()}
        return {c.device: fault for c, events in told.items() if (fault := coming_back_fault(events))}

    if ready:
        # (One that was `ready` before says so still, till it says `starting`.)
        r.until(lambda: not faults(), EVENT_S)
    r.expect(what, ready=ready, reason="" if ready else "off", session=r.s.id)
    if ready and (wrong := faults()):
        raise CheckFailed(f"{what}: {wrong}")
    # The fake counts its own turns: the first of a new process.
    reply = r.s.prompt("a turn, after the restart")
    if not reply.ok:
        raise CheckFailed(f"{what}: prompt: {reply.describe()}")
    if r.s.wait_marker("fake-claude turn 1 done", 10.0, printed) < 0:
        raise CheckFailed(f"{what}: the turn after it is not the first of a new CLI")
    if r.s.facts().get("session") != r.s.id:
        raise CheckFailed(f"{what}: session {r.s.facts().get('session')!r}, it was {r.s.id!r}")
    if any(pty_ended(e, r.pty) for e in r.a.events[since:]):
        raise CheckFailed(f"{what}: the pty ended")
    if not r.s.wait_fact("takes_prompt", True, 10.0):
        raise CheckFailed(f"{what}: the box did not come back after the turn")
    kept = r.a.call("state.get", key="reach_sessions").get("value") or {}
    if kept.get(r.s.id) is not ready:
        raise CheckFailed(f"{what}: `reach_sessions` says {kept.get(r.s.id)!r} of the session")


def _connects(r: Reach, routed: bool) -> None:
    """Whether a program of the restarted session has its connections dialled
    by the client, with a network on offer."""
    r.start_probe()
    try:
        r.reset()
        end = r.ends[r.a]
        end.offer(r.pty, net=True, routes=NET_A)
        r.expect("a network offered", net=True, routes=NET_A)
        if routed:
            connection, stream = r.connect(HOST_A)
            end.answer(stream, ok=False, reason="refused")
            r.is_reset(connection, "a connection the client refused")
            r.expect("a refused connection is no stream", streams=0)
        else:
            # (Not at once: where it does route, an offer is in force a moment
            # after its event.)
            r.pump(2 * STILL_S)
            r.goes_unasked(HOST_A, "a connection of a session restarted `ready: false`")
        end.offer(r.pty)
    finally:
        r.probe.leave()  # the checks after this one go on in the box
    r.pump(0.5)
    if not r.s.wait_fact("takes_prompt", True, 10.0):
        raise CheckFailed("the box did not come back after the probe")


def check_spawn_asked(r: Reach, notes: list[str]) -> None:
    """A spawn that asks to route comes up, able to where the server can and
    plainly where it cannot, and the event says which."""
    able = r.a.call("service.status").get("reach") == "available"
    since = len(r.a.events)
    s = spawn_session(r.run, r.a, notes, reach=True)
    try:
        event = r.a.wait_for(lambda e: e.type == "reach" and e.get("pty") == s.pty, EVENT_S, since)
        if event is None:
            raise CheckFailed("no `reach` event within 5 s of the attach")
        if not able and (event.get("ready") is not False or event.get("reason") != "unavailable"):
            raise CheckFailed(f"ready {event.get('ready')!r}, reason {event.get('reason')!r}")
        if not s.wait_fact("takes_prompt", True, 15.0):
            raise CheckFailed("the session did not come up")
        if able:
            notes.append("the server can: `ready: true`")

            def told() -> bool:
                seen = [e for e in r.a.events[since:] if e.type == "reach" and e.get("pty") == s.pty]
                return seen[-1].get("ready") is True and seen[-1].get("reason") == ""

            if not r.until(told, 15.0):
                raise CheckFailed("a session launched able to route never said `ready: true`")
            seen = [e.fields for e in r.a.events[since:] if e.type == "reach" and e.get("pty") == s.pty]
            if fault := coming_up_fault(seen):
                raise CheckFailed(f"a session launched able to route: {fault}")
            if seen[0].get("ready") is True:
                notes.append("ready before the attach, so `starting` was not seen")
    finally:
        r.a.call("close", pty=s.pty, mode="kill")


# -- commands -------------------------------------------------------------------------


def start_probe(r: Reach, notes: list[str]) -> bool:
    """The probe in the session, and the program it asks with."""
    r.start_probe()
    r.program = r.probe.which(PROGRAM)
    if not r.program:
        text = f"no `{PROGRAM}` on the session's PATH"
        if r.run.options.collins_client:
            raise CheckFailed(text)
        raise CheckSkipped(text + ": how a program asks is this server's own, and the kit does not know it")
    notes.append(r.program)
    return True


def check_nobody_serves(r: Reach, notes: list[str]) -> None:
    """Nothing is opened to a client that has not offered it, and none of
    another connection's offers counts."""
    r.reset()
    r.ends[r.a].offer(r.pty, net=True, routes=NET_A)
    r.expect("a network and no commands", net=True, exec=False)
    before = [len(end.streams) for end in r.ends.values()]
    r.refused(r.ask("kit-command"), "a command nobody offered to run")
    if [len(end.streams) for end in r.ends.values()] != before:
        raise CheckFailed("a `reach.open` was sent to a client that offered no commands (rule 3)")


def check_command(r: Reach, notes: list[str]) -> None:
    """One command from the ask to its exit status (rules 3, 4, 5, 7, 8, 10)."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    r.expect("commands offered", exec=True)
    argv = ["kit-command", "-n", "--", "two words", "", "a'quote\"", "$HOME *", "\u00e9\u4e2d", "two\nlines"]
    before, beside = len(end.streams), len(r.ends[r.b].streams)
    program = r.ask(*argv)
    stream = r.opened(r.a, before, program)
    if stream.kind != "exec" or stream.pty != r.pty or stream.argv != argv:
        raise CheckFailed(f"the `reach.open` says {stream.opened.fields}, asked for {argv}")
    end.answer(stream)
    end.write(stream, b"out one\n")
    end.write(stream, b"err one\n", err=True)
    end.write(stream, b"out two, no newline")
    if not program.wait_stdout(b"out one\nout two, no newline"):
        raise CheckFailed(f"the command's output came out as {bytes(program.stdout)!r}")
    # The client's last frame closes one direction: the other goes on.
    end.frame(stream, eof=True)
    program.type(b"typed\x00\xff\n")
    if not r.until(lambda: bytes(stream.received) == b"typed\x00\xff\n", EVENT_S):
        raise CheckFailed(f"the program's input arrived as {bytes(stream.received)!r}")
    if stream.eof:
        raise CheckFailed("the last frame came before the program's input ended")
    program.end_input()
    if not r.until(lambda: stream.eof, EVENT_S):
        raise CheckFailed("no frame with flag 0x02 after the program's input ended (rule 7)")
    # Both last frames sent, and the stream is open until the exit (rule 8).
    r.expect("while the command runs", streams=1, commands=1)
    r.pump(STILL_S)
    if stream.closed is not None or not program.running():
        raise CheckFailed(f"the stream ended before the command did ({stream.reason!r})")
    end.close(stream, code=7)
    status = program.wait()
    if status != 7:
        raise CheckFailed(f"the program exited {status}; the command exited 7")
    if bytes(program.stderr) != b"err one\n":
        raise CheckFailed(f"the program's standard error held {bytes(program.stderr)!r}")
    r.expect("once it is over", streams=0, commands=0)
    if len(r.ends[r.b].streams) != beside:
        raise CheckFailed("the other client was sent a `reach.open` (rule 3)")


def check_exit_codes(r: Reach, notes: list[str]) -> None:
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    for code in (0, 1, 137, 255):  # 137: 128 plus SIGKILL's number
        program, stream = r.command()
        end.close(stream, code=code)
        status = program.wait()
        if status != code:
            raise CheckFailed(f"the program exited {status} for a command that exited {code}")


def check_clean_end(r: Reach, notes: list[str]) -> None:
    """Rule 8: after `exit` what is held is written out first."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    out, err = pattern(r.p.REACH_WINDOW - 5000), pattern(5000)
    program, stream = r.command(digest=True)
    for start in range(0, len(out), r.p.REACH_FRAME_MAX):
        end.frame(stream, out[start : start + r.p.REACH_FRAME_MAX])
    end.frame(stream, err, err=True)
    end.close(stream, code=3)
    if program.wait() != 3:
        raise CheckFailed(f"the program exited {program.status}, not 3")
    program.check_digest("out", out)
    program.check_digest("err", err)


def check_window_to_client(r: Reach, notes: list[str]) -> None:
    """Rule 6, server to client: it stops at the window and goes on with credit."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    size = 4 * r.p.REACH_WINDOW + 777
    before = len(end.streams)
    program = r.ask("kit-command", feed=size)
    stream = r.opened(r.a, before, program)
    stream.hold = True
    end.answer(stream)
    r.pump(1.5)
    if len(stream.received) > r.p.REACH_WINDOW:
        raise CheckFailed(f"{len(stream.received)} bytes sent with none credited (REACH_WINDOW)")
    if not stream.received:
        raise CheckFailed("none of the program's input arrived")
    notes.append(f"stopped at {len(stream.received)} bytes with no credit")
    stream.hold = False
    end.credit(stream)
    if not r.until(lambda: stream.eof, 20.0):
        raise CheckFailed(f"{len(stream.received)} of {size} bytes arrived within 20 s of the credit")
    if bytes(stream.received) != pattern(size):
        raise CheckFailed("the program's input did not arrive as it was written")
    end.close(stream, code=0)
    program.wait()


def check_window_from_client(r: Reach, notes: list[str]) -> None:
    """Rule 6, client to server: credited as it is passed on, no later than a quarter window owed."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    data = pattern(4 * r.p.REACH_WINDOW + 777)
    program, stream = r.command(digest=True)
    end.write(stream, data)
    if not r.until(lambda: stream.outstanding < r.p.REACH_WINDOW // 4, EVENT_S):
        raise CheckFailed(
            f"{stream.outstanding} bytes are owed with everything passed on: a quarter window or more"
        )
    end.close(stream, code=0)
    program.wait()
    program.check_digest("out", data)


def check_overrun(r: Reach, notes: list[str]) -> None:
    """Rule 6: a frame past the window ends the stream `window`."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    # Some 4 MiB reach the program: reported as they are, they would be more
    # than a server must hold for a client, and the reason lost among them.
    program, stream = r.command(hold=True, digest="out")
    # The program's output is not read, so the credit comes to a stop: fill
    # the window until none comes, then send one byte more. A credit that
    # comes all the same makes that byte a legal one: fill again.
    piece = pattern(r.p.REACH_FRAME_MAX)
    deadline = time.monotonic() + 30.0
    while stream.closed is None:
        if time.monotonic() > deadline:
            raise CheckFailed(
                f"no `reach.close` for a frame past the window ({stream.outstanding} bytes outstanding, "
                f"{stream.credited} credited with the program not reading)"
            )
        room = min(r.p.REACH_WINDOW - stream.outstanding, len(piece))
        if room > 0:
            end.frame(stream, piece[:room])
            r.a.pump(0.0)
        elif not r.until(lambda: stream.outstanding < r.p.REACH_WINDOW or stream.closed is not None, 1.0):
            end.frame(stream, b"!")
            r.until(lambda: stream.closed is not None, 2.0)
    if stream.outstanding <= r.p.REACH_WINDOW:
        raise CheckFailed(f"the stream ended `{stream.reason}` inside its window")
    if stream.reason != "window":
        raise CheckFailed(f"a frame past the window: closed `{stream.reason}`, expected `window`")
    notes.append(f"{stream.credited} bytes credited with the program not reading")
    program.release()
    r.refused(program, "a stream that ended on its window")


def check_refusals(r: Reach, notes: list[str]) -> None:
    """Rule 4: what the client refuses, and a close before the answer (rule 8)."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    for reason in (
        "disabled",
        "policy",
        "refused",
        "unreachable",
        "timeout",
        "limit",
        "error",
        "kit-unheard-of",
        None,
    ):
        before = len(end.streams)
        program = r.ask("kit-command")
        end.answer(r.opened(r.a, before, program), ok=False, reason=reason)
        r.refused(program, f"a command refused `{reason}`")
    before = len(end.streams)
    program = r.ask("kit-command")
    end.close(r.opened(r.a, before, program), reason="error")
    r.refused(program, "a `reach.close` before the answer")
    r.expect("after the refusals", exec=True, streams=0, commands=0)


def check_no_answer(r: Reach, notes: list[str]) -> None:
    """Rule 4: the server gives up after `REACH_DIAL_S` and says `timeout`."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    before = len(end.streams)
    program = r.ask("kit-command")
    stream = r.opened(r.a, before, program)
    r.until(lambda: stream.closed is not None, r.p.REACH_DIAL_S + 10.0)
    if stream.closed is None:
        raise CheckFailed(f"no `reach.close` {r.p.REACH_DIAL_S + 10} s after an ask with no answer")
    waited = stream.closed.when - stream.opened.when
    if stream.reason != "timeout" or waited < r.p.REACH_DIAL_S - 1.0:
        raise CheckFailed(
            f"closed `{stream.reason}` after {waited:.1f} s, expected `timeout` after REACH_DIAL_S"
        )
    notes.append(f"closed after {waited:.1f} s")
    r.refused(program, "a command nobody answered")


def check_server_ends(r: Reach, notes: list[str]) -> None:
    """Rule 9: `offer`, and with a connection's end `gone`, which no event
    says."""
    end = r.ends[r.a]
    withdrawals = (
        ("an offer without commands", lambda: end.offer(r.pty, net=True, routes=NET_A), "offer"),
        ("an offer that cannot be read", lambda: end.send_offer({"pty": r.pty, "net": True}), "offer"),
    )
    # The other client reads the program's reports: this one's channel closes.
    with r.read_by(r.b):
        for what, withdraw, reason in withdrawals:
            r.reset()
            end.offer(r.pty, exec_=True)
            program, stream = r.command()
            end.offer(r.pty, exec_=True)
            r.pump(0.5)
            if stream.closed is not None:
                raise CheckFailed(f"an offer that still says `exec` ended the command (`{stream.reason}`)")
            withdraw()
            r.ends_with(stream, r.a, reason, what)
            r.refused(program, what)
        for what, drop in (
            ("the reach channel's end", r.a.close_reach),
            ("a second reach channel", end.open),
        ):
            r.reset()
            end.offer(r.pty, exec_=True)
            program, stream = r.command()
            drop()
            r.refused(program, what)
            if r.a.reach is None:
                end.open()
            r.expect(f"after {what}", exec=True, streams=0, commands=0)
            r.pump(0.5)
            if stream.closed is not None:
                raise CheckFailed(f"{what}: the new channel carried a `reach.close` for the old one's stream")
        r.reset()
        with r.guest("kit-reach-leaves", crash=True) as third:
            r.ends[third].open()
            r.attach(third)
            r.ends[third].offer(r.pty, exec_=True)
            r.expect("a third client offers", (r.b,), exec=True, device=third.device)
            program, stream = r.command(client=third, feed=1000)
            if not r.until(lambda: stream.eof, EVENT_S) or bytes(stream.received) != pattern(1000):
                raise CheckFailed(f"{len(stream.received)} of 1000 bytes reached the third client")
        r.refused(program, "the client's own end")
        r.expect("after the client's own end", (r.b,), exec=False, streams=0, commands=0)


def check_detach_ends_none(r: Reach, notes: list[str]) -> None:
    """Rule 9: a command goes on through its client's detach, to its own end,
    and the client is asked for the next one all the same (rule 2)."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)

    def attach_again() -> None:
        r.attach(r.a)

    # The other client reads the program's reports: this one detaches.
    with r.read_by(r.b), cleaned_up(notes, attach_again):
        program, stream = r.command()
        reply = r.a.call("detach", pty=r.pty)
        if not reply.ok:
            raise CheckFailed(f"detach: {reply.describe()}")
        r.pump(STILL_S)
        if stream.closed is not None or not program.running():
            raise CheckFailed(f"the client's detach ended its command (`{stream.reason}`)")
        for ran in ((program, stream), r.command()):
            end.write(ran[1], b"to the end\n")
            end.close(ran[1], code=3)
            if ran[0].wait() != 3 or bytes(ran[0].stdout) != b"to the end\n":
                raise CheckFailed(
                    f"served with no attach, a command that wrote a line and exited 3 came out as "
                    f"{bytes(ran[0].stdout)!r} and {ran[0].status}"
                )


def check_streams_stay(r: Reach, notes: list[str]) -> None:
    """Rule 2: an open stream stays with its client; the next goes to the new one."""
    r.reset()
    a, b = r.ends[r.a], r.ends[r.b]
    a.offer(r.pty, exec_=True)
    b.offer(r.pty, exec_=True)
    r.expect("the active client serves", exec=True, device=r.a.device)
    first, first_stream = r.command("first")
    r.activate(r.b)
    r.expect("the role moved", device=r.b.device, commands=1)
    second, second_stream = r.command("second", client=r.b)
    b.close(second_stream, code=2)
    a.write(first_stream, b"still here\n")
    if not first.wait_stdout(b"still here\n") or first_stream.closed is not None:
        raise CheckFailed(
            f"the stream did not stay with the client it was opened to ({first_stream.reason!r})"
        )
    a.close(first_stream, code=1)
    if (first.wait(), second.wait()) != (1, 2):
        raise CheckFailed(f"the two commands exited {first.status} and {second.status}, not 1 and 2")
    # An active client whose channel is down does not stand in the way.
    r.b.close_reach()
    r.expect("the active client's channel down", device=r.a.device)
    third, third_stream = r.command("third")
    a.close(third_stream, code=3)
    if third.wait() != 3:
        raise CheckFailed(f"the third command exited {third.status}, not 3")


def check_ended_stream(r: Reach, notes: list[str]) -> None:
    """Rules 5 and 8: what names an ended stream is dropped, a second close included."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    program, stream = r.command()
    other, other_stream = r.command()
    end.close(stream, code=4)
    end.frame(stream, b"too late", eof=True)
    end._send(stream, {"t": "reach.credit", "stream": stream.id, "bytes": 1000})
    end.answer(stream, ok=True)
    end.close(stream, reason="error")
    end.close(stream, code=9)
    if program.wait() != 4 or program.stdout:
        raise CheckFailed(f"the program exited {program.status} with {bytes(program.stdout)!r} on its output")
    end.write(other_stream, b"unharmed\n")
    if not other.wait_stdout(b"unharmed\n"):
        raise CheckFailed("the stream beside it was harmed")
    end.close(other_stream, code=0)
    other.wait()


def check_limits(r: Reach, notes: list[str]) -> None:
    """Rule 3: at most `REACH_EXEC_MAX` commands on one pty."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    held = [r.command(f"command-{i}") for i in range(r.p.REACH_EXEC_MAX)]
    r.expect("every command running", commands=len(held), streams=len(held))
    before = len(end.streams)
    r.refused(r.ask("one-more"), "a command past REACH_EXEC_MAX")
    if len(end.streams) != before:
        raise CheckFailed(f"{r.p.REACH_EXEC_MAX + 1} commands were open on one pty")
    for index, (program, stream) in enumerate(held):
        end.close(stream, code=index)
        if program.wait() != index:
            raise CheckFailed(f"command {index} exited {program.status}")
    program, stream = r.command("after")
    end.close(stream, code=0)
    if program.wait() != 0:
        raise CheckFailed(f"the command after the refused one exited {program.status}")


def check_too_long(r: Reach, notes: list[str]) -> None:
    """Rule 3: a command whose event would not fit a frame is refused, never cut."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    before = len(end.streams)
    count = r.p.MAX_FRAME // r.p.REACH_ARG_MAX + 2
    program = r.ask("too-long", fill=[count, r.p.REACH_ARG_MAX])
    program.wait()
    if program.no_start == "E2BIG":
        # The server was never asked: its machine would not start the program.
        raise CheckSkipped(
            f"the server's machine starts no program with {count * r.p.REACH_ARG_MAX} bytes of arguments "
            f"(ARG_MAX {program.arg_max} there; Linux takes a quarter of `ulimit -s`)"
        )
    r.refused(program, "a command whose event would not fit a frame")
    if len(end.streams) != before:
        raise CheckFailed("a command longer than a frame was asked, whole or cut")
    program, stream = r.command("after")
    end.close(stream, code=0)
    if program.wait() != 0:
        raise CheckFailed(f"the command after the refused one exited {program.status}")


def check_batched(r: Reach, notes: list[str]) -> None:
    """Rule 10: moves of the counts alone come at most every 500 ms."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    r.expect("commands offered", exec=True)
    since = len(r.b.events)
    ran = 0
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        program, stream = r.command()
        end.close(stream, code=0)
        program.wait()
        ran += 1
    r.expect("once they are over", streams=0, commands=0)
    r.pump(1.0)
    moves = r.events(r.b, since)
    if len(moves) < 2:
        raise CheckFailed(f"{len(moves)} `reach` events for {ran} commands")
    span = moves[-1].when - moves[0].when
    notes.append(f"{len(moves)} events over {span:.1f} s for {ran} commands")
    # Over the whole run rather than between two: an event read late makes
    # the gap after it look short.
    if (len(moves) - 1) * 0.5 > span + 0.5:
        raise CheckFailed(f"{len(moves)} events in {span:.2f} s, more than one every 500 ms")


def check_pty_exit(r: Reach, notes: list[str]) -> None:
    """Rule 9: the pty's exit ends its streams, `pty`."""
    r.reset()
    end = r.ends[r.a]
    s = spawn_session(r.run, r.a, notes)
    since = len(r.a.events)
    try:
        if not s.wait_fact("takes_prompt", True, 15.0):
            raise CheckFailed("the fake's box never came up")
        s.prompt("probe")
        probe = Probe(r.a, s.pty, r.typist)
        probe.ready()
        end.offer(s.pty, exec_=True)
        before = len(end.streams)
        # Out of the reach of the pty's hangup, so that the program does not
        # end the stream first by leaving with its terminal.
        r.ask("kit-command", probe=probe, detached=True)
        stream = r.opened(r.a, before)
        end.answer(stream)
        if stream.pty != s.pty:
            raise CheckFailed(f"the ask names pty {stream.pty}, the program runs in {s.pty}")
    finally:
        r.a.call("close", pty=s.pty, mode="kill")
    if r.a.wait_for(lambda e: pty_ended(e, s.pty), 15.0, since) is None:
        raise CheckFailed("no `pty-exited`")
    r.ends_with(stream, r.a, "pty", "the pty exited")


def check_shell_owner(r: Reach, notes: list[str]) -> None:
    """A program in a shell asks for the session the shell belongs to, and
    one in a shell that belongs to nobody is refused (the `handle`'s
    paragraph, and How a program asks for a command)."""
    r.run.need("shells")
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    shells = []

    def shell(**fields) -> Probe:
        reply = r.a.call("spawn", kind="shell", cwd=r.run.cwd, cols=COLS, rows=ROWS, **fields)
        if not reply.ok:
            raise CheckFailed(f"spawn {{kind: shell}}: {reply.describe()}")
        shells.append(reply["pty"])
        r.a.attach(reply["pty"], COLS, ROWS)
        if not r.a.wait_quiet(reply["pty"], 0.5, 20.0):
            raise CheckFailed("the shell did not draw its prompt and go quiet within 20 s")
        r.a.send_input(reply["pty"], f"python3 {shell_quote(r.run.options.fake_claude)} --probe\r".encode())
        probe = Probe(r.a, reply["pty"])
        probe.ready()
        return probe

    def served(probe: Probe, what: str) -> None:
        before = len(end.streams)
        program = r.ask("kit-command", what, probe=probe)
        try:
            stream = r.opened(r.a, before, program)
        except CheckFailed as failure:
            raise CheckFailed(f"{what}: {failure}") from failure
        end.answer(stream)
        if stream.pty != r.pty:
            raise CheckFailed(f"{what}: the ask names pty {stream.pty}, the session's is {r.pty}")
        end.write(stream, b"ran\n")
        end.close(stream, code=5)
        if program.wait() != 5 or bytes(program.stdout) != b"ran\n":
            raise CheckFailed(f"{what}: the program exited {program.status} with {bytes(program.stdout)!r}")

    def not_served(probe: Probe, what: str) -> None:
        before = len(end.streams)
        r.refused(r.ask("kit-command", probe=probe), what)
        if len(end.streams) != before:
            raise CheckFailed(f"{what}: a `reach.open` was sent")

    def key(pty: int, **fields) -> None:
        reply = r.a.call("panel.key", pty=pty, history=None, **fields)
        if not reply.ok:
            raise CheckFailed(f"panel.key: {reply.describe()}")

    try:
        owned = shell(handle=r.s.handle)
        if not owned.which(PROGRAM):
            raise CheckFailed(f"no `{PROGRAM}` on a shell's PATH, and one on the session's")
        served(owned, "a shell spawned with the session's handle")
        stray = shell()
        not_served(stray, "a shell spawned with no handle")
        key(owned.pty)
        served(owned, "the shell after a `panel.key` with no handle, which changes nothing")
        key(owned.pty, handle="kit-no-such-handle")
        not_served(owned, "the shell after a `panel.key` with a handle nobody has")
        key(stray.pty, handle=r.s.handle)
        served(stray, "the stray shell after a `panel.key` with the session's handle")
    finally:
        for pty in shells:
            r.a.call("close", pty=pty, mode="kill")


def check_ssh_form(r: Reach, notes: list[str]) -> None:
    """`--ssh`: the options and the host dropped, the rest left to a shell on the client."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, exec_=True)
    program, stream = r.command(
        "--ssh", "-p", "2222", "-o", "BatchMode=yes", "kit-host", "kit-tool", "--flag", "x y"
    )
    joined = " ".join(stream.argv)
    if "kit-tool --flag x y" not in joined:
        raise CheckFailed(f"the command is not in what the client was asked to run: {stream.argv}")
    for dropped in ("kit-host", "BatchMode", "2222"):
        if dropped in joined:
            raise CheckFailed(f"{dropped!r} was not dropped: {stream.argv}")
    end.write(stream, b"over ssh\n")
    end.close(stream, code=6)
    if program.wait() != 6 or bytes(program.stdout) != b"over ssh\n":
        raise CheckFailed(f"the program exited {program.status} with {bytes(program.stdout)!r}")
    notes.append(f"asked as {stream.argv[:-1]} and the command")


def check_switched_off(r: Reach, notes: list[str]) -> None:
    """Rule 9: a server told to stop asking for commands ends the ones that
    run, `offer`; its next hello lists no `reach-exec`, and a client told so
    is asked nothing until it says hello again (rules 2 and 3)."""
    settings = r.a.call("state.get", key="settings")
    held = (settings.get("value") or {}).get("reach_exec") if settings.ok else None
    if held is not True:
        raise CheckSkipped(f"the server has no `reach_exec` setting that is on (it says {held!r})")

    def switch(value: bool) -> apiclient.Reply:
        return r.a.call("state.set", key="settings", entry="reach_exec", value=value)

    end = r.ends[r.a]
    late = program = None
    written = False  # `reach_exec` is off by this check's hand

    def put_back() -> None:
        nonlocal written
        if written:
            reply = switch(True)
            if not reply.ok:
                raise CheckFailed(f"`reach_exec` could not be put back on: {reply.describe()}")
            written = False

    def end_commands() -> None:
        for each in r.ends.values():
            for stream in each.streams:
                if not stream.ended:
                    each.close(stream, code=0)
        if program is not None and program.running():
            try:
                program.wait(5.0)
            except CheckFailed:
                program.kill()
                raise

    def let_go() -> None:
        if late is not None:
            r.leave(late)

    r.reset()
    with cleaned_up(notes, put_back, end_commands, let_go):
        end.offer(r.pty, exec_=True)
        r.expect("commands offered", exec=True, device=r.a.device)
        program, stream = r.command()
        written = True  # until the server says it was not
        reply = switch(False)
        if not reply.ok:
            written = False
            raise CheckSkipped(f"the server does not let a client write `reach_exec`: {reply.describe()}")
        r.ends_with(stream, r.a, "offer", "commands switched off")
        r.refused(program, "a command running as commands were switched off")
        r.expect("commands switched off, the offer standing", exec=False, commands=0)
        late = r.join("kit-reach-late")
        if r.p.CAP_REACH_EXEC in late.caps:
            raise CheckFailed("a hello after the switch still lists `reach-exec`")
        r.refused(r.ask("kit-command"), "a command asked while they are off")
        put_back()
        r.expect("switched back on", exec=True, device=r.a.device)
        r.ends[late].open()
        if r.p.CAP_REACH_EXEC in (late.reach.hello_reply.get("caps") or []):
            raise CheckFailed(
                "a later channel's hello lists `reach-exec`; the client's primary hello had none"
            )
        r.attach(late)
        r.activate(late)
        end.offer(r.pty)
        r.ends[late].offer(r.pty, exec_=True)
        r.expect_still("only a client whose own hello listed none offers", exec=False)
        r.refused(r.ask("kit-command"), "a command only that client offered to run")
        if r.ends[late].streams:
            raise CheckFailed("a client whose primary hello listed no `reach-exec` was asked for a command")


def check_faults(r: Reach, notes: list[str]) -> None:
    """What `ReachEnd` holds on every stream (rules 5, 6 and 8), and the
    reason of every `reach` event (rule 10)."""
    ends = [*r.ends.values(), *r.retired]
    streams = [s for end in ends for s in end.streams]
    faults = [fault for end in ends for fault in end.faults]
    if faults:
        raise CheckFailed("; ".join(dict.fromkeys(faults)))
    for client in r.ends:
        told: dict[object, list[dict]] = {}
        for event in client.events:
            if event.type == "reach":
                told.setdefault(event.get("pty"), []).append(event.fields)
        for pty, events in told.items():
            if fault := reason_fault(events):
                raise CheckFailed(f"{client.device}, pty {pty}: {fault}")
    strays = [s for s in streams if s.kind != "exec" and not any(s is known for known in r.connections)]
    if strays:
        raise CheckFailed(f"a connection no program made was asked for: {strays[0].opened.fields}")
    notes.append(f"{len(streams)} streams of {len(ends)} clients")
    if r.given_up:
        notes.append(f"{r.given_up} connections went elsewhere right after the offer that covers them")


# -- connections ----------------------------------------------------------------------


def start_routing(r: Reach, notes: list[str]) -> bool:
    """A session launched able to route, the probe in it, both clients attached."""
    r.s = spawn_session(r.run, r.a, notes, reach=True)
    r.attach(r.b)
    if not r.s.wait_fact("takes_prompt", True, 15.0):
        raise CheckFailed("the fake's box never came up")

    def ready() -> bool:
        return all(_matches(r.facts(c), {"ready": True, "reason": ""}) for c in (r.a, r.b))

    if not r.until(ready, 15.0):
        raise CheckFailed(f"it never said `ready: true`: {r.facts(r.a)}")
    r.start_probe()
    r.program = r.probe.which(PROGRAM)
    return True


def check_connection(r: Reach, notes: list[str]) -> None:
    """One connection (rules 3, 5, 7 and 10): asked of the serving client, by
    its address and port, for what lies inside that client's networks alone."""
    r.reset()
    end, other = r.ends[r.a], r.ends[r.b]
    end.offer(r.pty, net=True, routes=NET_A + NET_B)
    other.offer(r.pty, net=True, routes=["203.0.113.0/24"])
    r.expect("the active client's networks", net=True, routes=NET_A + NET_B, device=r.a.device)
    connection, stream = r.connect(HOST_A)
    end.answer(stream)
    r.expect("a connection is open", streams=1, commands=0)
    connection.type(b"asked\x00\xff\r\n")
    if not r.until(lambda: bytes(stream.received) == b"asked\x00\xff\r\n", EVENT_S):
        raise CheckFailed(f"what the program wrote arrived as {bytes(stream.received)!r}")
    end.write(stream, b"answered\n")
    end.frame(stream, b"marked\n", err=True)
    end.write(stream, b"to the end")
    if not connection.wait_stdout(b"answered\nto the end"):
        raise CheckFailed(
            f"the program read {bytes(connection.stdout)!r}: sent were `answered`, a frame with flag 0x01, "
            "which is discarded on a connection, and `to the end`"
        )
    r.goes_unasked("203.0.113.10", "an address in the other client's networks and not the serving one's")
    end.close(stream, reason="reset")
    r.is_reset(connection, "the client closed the stream `reset`")
    r.expect("the client closed it", streams=0)
    if other.streams:
        raise CheckFailed("the other client was sent a `reach.open` (rule 3)")


def _program_ends(r: Reach, connection: Connection, stream: Stream) -> None:
    connection.type(b"the last of it")
    connection.end_input()
    if not r.until(lambda: stream.eof, EVENT_S):
        raise CheckFailed("no frame with flag 0x02 after the program ended its direction")
    if bytes(stream.received) != b"the last of it":
        raise CheckFailed(f"the program's bytes came as {bytes(stream.received)!r}")


def _client_ends(r: Reach, connection: Connection, stream: Stream) -> None:
    r.ends[r.a].write(stream, b"and the last back")
    r.ends[r.a].frame(stream, eof=True)
    if not connection.wait_eof() or bytes(connection.stdout) != b"and the last back":
        raise CheckFailed(
            f"after the client's last frame the program had read {bytes(connection.stdout)!r} and "
            f"its connection was {connection.ended()}"
        )


def check_half_closes(r: Reach, notes: list[str]) -> None:
    """Rule 7: either side ends its own direction and the other goes on; with
    both over the stream is (rule 8)."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, net=True, routes=NET_A)
    r.expect("a network offered", net=True)
    for one, other in ((_program_ends, _client_ends), (_client_ends, _program_ends)):
        connection, stream = r.connect(HOST_A)
        end.answer(stream)
        one(r, connection, stream)
        r.pump(STILL_S)
        if stream.closed is not None or not connection.running():
            raise CheckFailed(
                f"one direction ended and the other went with it (closed: {stream.reason!r}, "
                f"the program's connection: {connection.ended()})"
            )
        other(r, connection, stream)
        if connection.wait() != 0:
            raise CheckFailed(f"both directions ended, and the program saw {connection.ended()}")
        if not r.until(lambda stream=stream: stream.closed is not None, EVENT_S):
            notes.append("the server leaves the close to the client")
            end.close(stream, reason="eof")
        elif stream.reason != "eof":
            raise CheckFailed(f"both directions ended, closed `{stream.reason}`, expected `eof`")
        r.expect("once it is over", streams=0)


def check_cut_while_reading(r: Reach, notes: list[str]) -> None:
    """Rule 8, of a program that has ended its own direction and is only
    reading: cut, it sees a reset (SHOULD) or an end (MAY), and is not left
    waiting."""
    r.reset()
    end = r.ends[r.a]
    seen = []
    for cut in ("reset", "offer"):
        end.offer(r.pty, net=True, routes=NET_A)
        r.expect("a network offered", net=True)
        connection, stream = r.connect(HOST_A)
        end.answer(stream)
        connection.end_input()
        if not r.until(lambda stream=stream: stream.eof, EVENT_S):
            raise CheckFailed("no frame with flag 0x02 after the program ended its direction")
        end.write(stream, b"part of an answer")
        if not connection.wait_stdout(b"part of an answer"):
            raise CheckFailed(f"the program read {bytes(connection.stdout)!r}, sent was `part of an answer`")
        if cut == "reset":
            end.close(stream, reason="reset")
        else:
            end.offer(r.pty)
            r.ends_with(stream, r.a, "offer", "the network taken back")
        r.until(lambda connection=connection: not connection.running() or connection.eof, EVENT_S)
        if not connection.broken() and not connection.eof:
            raise CheckFailed(
                f"cut (`{cut}`), a program that was only reading saw neither a reset nor an end within "
                f"{EVENT_S:.0f} s: {connection.ended()}"
            )
        seen.append(f"`{cut}`: {'a reset' if connection.broken() else 'an end'}")
    r.expect("both are over", streams=0)
    notes.append("a program that was only reading saw, of a cut by " + ", by ".join(seen))


def check_cut_while_writing(r: Reach, notes: list[str]) -> None:
    """Rule 8, of a program that has read the client's last byte and end and is
    still sending: the cut leaves it what it read, and its writes fail."""
    r.reset()
    end = r.ends[r.a]
    for cut in ("reset", "offer"):
        end.offer(r.pty, net=True, routes=NET_A)
        r.expect("a network offered", net=True)
        connection, stream = r.connect(HOST_A)
        end.answer(stream)
        end.write(stream, b"all of the answer")
        end.frame(stream, eof=True)
        if not connection.wait_eof() or bytes(connection.stdout) != b"all of the answer":
            raise CheckFailed(
                f"after the client's last frame the program had read {bytes(connection.stdout)!r} and "
                f"its connection was {connection.ended()}"
            )
        if cut == "reset":
            end.close(stream, reason="reset")
        else:
            end.offer(r.pty)
            r.ends_with(stream, r.a, "offer", "the network taken back")
        # A write may still be taken by the system before the reset is there.
        deadline = time.monotonic() + EVENT_S
        while connection.running() and time.monotonic() < deadline:
            connection.type(b"more")
            r.until(lambda connection=connection: not connection.running(), 0.2)
        if not connection.broken():
            raise CheckFailed(
                f"cut (`{cut}`) after the client's end, a program that was still sending wrote for "
                f"{EVENT_S:.0f} s: {connection.ended()}, expected its writes to fail"
            )
    r.expect("both are over", streams=0)


def check_routes_narrowed(r: Reach, notes: list[str]) -> None:
    """Rule 9: a new offer ends the connections its networks leave out,
    `offer`, and no other."""
    r.reset()
    end = r.ends[r.a]
    end.offer(r.pty, net=True, routes=NET_A + NET_B)
    r.expect("two networks offered", net=True, routes=NET_A + NET_B)
    opened = {host: r.connect(host) for host in (HOST_A, "192.0.2.200", HOST_B)}
    for _connection, stream in opened.values():
        end.answer(stream)
    r.expect("three connections", streams=3)
    steps = (
        ("the same networks and one more", [*NET_A, *NET_B, "203.0.113.0/24"], None),
        ("half of the first network", ["192.0.2.0/25", *NET_B], "192.0.2.200"),
        ("the second network alone", NET_B, HOST_A),
        ("no network", None, HOST_B),
    )
    for what, routes, leaves in steps:
        end.offer(r.pty, net=routes is not None, routes=routes)
        if leaves is not None:
            connection, stream = opened.pop(leaves)
            r.ends_with(stream, r.a, "offer", f"{what}: the connection to {leaves}")
            r.is_reset(connection, f"{what}: the connection to {leaves}")
        r.expect(what, net=routes is not None, routes=routes or [], streams=len(opened))
        r.pump(STILL_S)
        for host, (connection, stream) in opened.items():
            said, heard = f"{what} ".encode(), bytes(connection.stdout)
            sent = bytes(stream.received)
            connection.type(said)
            arrived = r.until(lambda s=stream, all=sent + said: bytes(s.received) == all, EVENT_S)
            if stream.closed is None:
                end.write(stream, said)
            if stream.closed is not None or not arrived or not connection.wait_stdout(heard + said):
                raise CheckFailed(
                    f"{what}: the connection to {host}, inside what is still offered, did not go on "
                    f"(closed: {stream.reason!r}, the program's connection: {connection.ended()})"
                )
        if leaves == HOST_A:
            r.goes_unasked(HOST_A, "a connection into the network taken back")


def check_all_streams(r: Reach, notes: list[str]) -> None:
    """Rule 3: at most `REACH_STREAMS_MAX` streams on one pty, commands and
    connections together. With a program to ask for them, one command fewer
    than `REACH_EXEC_MAX` is among them, so that the bound on commands does
    not speak for this one."""
    r.reset()
    end = r.ends[r.a]
    mixed = r.exec and bool(r.program)
    end.offer(r.pty, net=True, routes=NET_A, exec_=mixed)
    r.expect("a network offered", net=True, exec=mixed)
    commands = [r.command(f"command-{i}") for i in range(r.p.REACH_EXEC_MAX - 1 if mixed else 0)]
    held = []
    while len(commands) + len(held) < r.p.REACH_STREAMS_MAX:
        connection, stream = r.connect(HOST_A)
        end.answer(stream)
        held.append((connection, stream))
    r.expect("every stream open", streams=r.p.REACH_STREAMS_MAX, commands=len(commands))
    notes.append(f"{len(held)} connections and {len(commands)} commands")
    r.goes_unasked(HOST_A, "a connection past REACH_STREAMS_MAX")
    if mixed:
        before = len(end.streams)
        r.refused(r.ask("one-more"), "a command past REACH_STREAMS_MAX")
        if len(end.streams) != before:
            raise CheckFailed(f"{r.p.REACH_STREAMS_MAX + 1} streams were open on one pty")
    if ended := [s for _p, s in commands + held if s.closed is not None]:
        raise CheckFailed(f"the refused ones ended a stream that was open (`{ended[0].reason}`)")
    end.close(held.pop()[1], reason="reset")
    r.expect("one is over", streams=r.p.REACH_STREAMS_MAX - 1)
    _connection, stream = r.connect(HOST_A)
    end.answer(stream)
    end.offer(r.pty)
    for program, _stream in commands:
        program.wait()
    r.expect("everything taken back", streams=0, commands=0)


OFFER_CHECKS = (
    ("the `reach` event, complete at the attach", check_event),
    ("an offer: what it grants, what is discarded, what replaces it", check_offers),
    ("an offer that cannot be read withdraws the one before", check_unreadable),
    ("an offer on the sync or the reach channel", check_other_connections),
    ("a reach channel that closes, reopens and is replaced", check_channel_down),
    ("an offer stands with no attach", check_detached),
    ("an offer is forgotten with the primary", check_forgotten),
    ("the serving client", check_serving),
    ("a panel shell has no reach", check_shell_has_none),
    ("a shell in its session's network, refused where there is none", check_shell_refused),
    ("reach.restart's refusals", check_restart_refusals),
    ("a restart into routing goes through", check_restart_routing),
    ("a shell in its session's network, until the session restarts", check_shell_in_network),
    ("a plain restart goes through", check_restart_plain),
    ("a spawn that asks to route", check_spawn_asked),
)

COMMAND_CHECKS = (
    ("nobody offers: refused, and nothing asked", check_nobody_serves),
    ("the ask, the bytes each way, the exit status", check_command),
    ("the exit status is the command's", check_exit_codes),
    ("the last output reaches the program before the status", check_clean_end),
    ("the window, server to client", check_window_to_client),
    ("the window, client to server, and its credit", check_window_from_client),
    ("a frame past the window", check_overrun),
    ("a refusal, and a close before the answer", check_refusals),
    ("no answer", check_no_answer),
    ("an offer withdrawn, a channel's end", check_server_ends),
    ("a detach ends no command", check_detach_ends_none),
    ("a stream stays with its client", check_streams_stay),
    ("what names an ended stream is dropped", check_ended_stream),
    ("the bound on commands", check_limits),
    ("a command longer than a frame", check_too_long),
    ("the counts' events are batched", check_batched),
    ("the pty's exit", check_pty_exit),
    ("a shell asks for the session it belongs to, or is refused", check_shell_owner),
    ("the `--ssh` form", check_ssh_form),
    ("commands switched off by the server's owner", check_switched_off),
)


CONNECTION_CHECKS = (
    ("a connection: whom it is asked of, and the bytes each way", check_connection),
    ("either side ends its own direction of a connection", check_half_closes),
    ("a cut under a program that is only reading", check_cut_while_reading),
    ("a cut under a program that is still sending, after the client's end", check_cut_while_writing),
    ("the networks narrowed under open connections", check_routes_narrowed),
    ("the bound on all streams", check_all_streams),
)


def run_reach(run: Run) -> None:
    r = run.reporter
    r.group("client reach")
    if not run.claims(run.p.CAP_REACH):
        r.skip("reach", "the server does not list `reach`")
        return
    if not run.wants_family(run.p.CAP_REACH):
        r.skip("reach", "`reach` left out by the options")
        return
    client = run.client("kit-reach-status")
    r.run("service.status says whether a session can be launched able to route", check_status, run, client)
    r.run("the reach channel: its hello, a request, what it drops", check_channel, run, client)
    if not os.path.isfile(run.options.fake_claude):
        r.skip("the offers and the streams", "no fake claude")
        return
    run_offers_and_commands(run)
    run_connections(run, client)
    client.close()


def run_offers_and_commands(run: Run) -> None:
    """On a session launched plainly."""
    r = run.reporter
    reach = Reach(run)
    try:
        if not r.run("a session, and the event names it once it has an id", start_session, reach):
            return
        for name, check in OFFER_CHECKS:
            r.run(name, check, reach)
        if not reach.exec:
            r.skip("commands", "the server does not list `reach-exec`")
            return
        if not r.run(f"a program of the session's can ask: `{PROGRAM}` is on its PATH", start_probe, reach):
            r.skip("commands", "nothing in the session to ask with")
            return
        for name, check in COMMAND_CHECKS:
            r.run(name, check, reach)
        r.run("every stream kept the page's framing and windows", check_faults, reach)
    finally:
        close_session(reach)


def run_connections(run: Run, client: apiclient.Client) -> None:
    """On a session launched able to route, where the server can launch one."""
    r = run.reporter
    try:
        need_routing(client)
    except CheckSkipped as reason:
        for name, _check in CONNECTION_CHECKS:
            r.skip(name, str(reason))
        return
    reach = Reach(run, "kit-net")
    try:
        if not r.run("a session launched able to route", start_routing, reach):
            for name, _check in CONNECTION_CHECKS:
                r.skip(name, "no session able to route")
            return
        for name, check in CONNECTION_CHECKS:
            r.run(name, check, reach)
        r.run("every connection kept the page's framing and windows", check_faults, reach)
    finally:
        close_session(reach)


def close_session(reach: Reach) -> None:
    if reach.s is not None:
        reach.a.call("close", pty=reach.pty, mode="kill")
    for c in (reach.a, reach.b, reach.typist):
        c.close()
