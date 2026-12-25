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

Not checked, there being nothing to see from here: `tcp` streams, the
`parent` of a session that another one started (rule 10: the page leaves
open how a program starts one), and the client's duty (rule 12), which is
the kit's own here. What a session launched able to route says is checked
where the server is `available`, and not that it routes.
"""

from __future__ import annotations

import contextlib
import os
import time

from .. import client as apiclient
from .. import shapes, ws
from ..probe import Probe, Program, pattern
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
COUNTS = ("streams", "commands")
# Rule 10's closed list of why a session is not `ready`.
REASONS = ("off", "starting", "unavailable", "failed")


class Reach:
    """The session, its two clients and what the checks share."""

    def __init__(self, run: Run) -> None:
        self.run = run
        self.p = run.p
        self.exec = run.claims(self.p.CAP_REACH_EXEC)
        self.a = self._client("kit-reach-a")
        self.b = self._client("kit-reach-b")
        # Types for the kit and attaches to nothing, so that typing never
        # moves the active role (terminal.md, The active client).
        self.typist = run.client("kit-reach-typist")
        self.ends = {self.a: ReachEnd(self.a), self.b: ReachEnd(self.b)}
        self.retired: list[ReachEnd] = []  # of clients that left: `check_faults` reads them too
        self.s: Session | None = None
        self.probe: Probe | None = None
        self.program = ""  # where `collins-client` is on the session's PATH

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

    # -- commands -----------------------------------------------------------------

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


def check_restart(r: Reach, notes: list[str]) -> None:
    """Rule 11: the CLI exits and the same session comes back in its pty,
    plainly, and able to route where the server can, and the server
    remembers which."""
    able = r.a.call("service.status").get("reach") == "available"
    if not able:
        notes.append("plainly alone: the server is not `available`")
    for ready in (True, False) if able else (False,):
        what = f"`reach.restart {{ready: {str(ready).lower()}}}`"
        since, printed = len(r.a.events), r.a.output_len(r.pty)
        # How it stood, and what is said from here on.
        stood = {client: (r.facts(client), len(client.events)) for client in (r.a, r.b)}
        reply = r.a.call("reach.restart", pty=r.pty, ready=ready)
        if not reply.ok:
            raise CheckFailed(f"{what}: {reply.describe()}")

        def left(since: int = since) -> bool:
            seen = r.a.session_events(r.pty, since)
            return any(e.get("agent_running") is False or e.get("takes_prompt") is False for e in seen)

        if not r.until(left, 20.0):
            raise CheckFailed(f"{what}: the CLI did not leave its box within 20 s")
        if not r.s.wait_fact("takes_prompt", True, 20.0):
            raise CheckFailed(f"{what}: no box came back within 20 s")
        r.expect(what, ready=ready, reason="" if ready else "off", session=r.s.id)
        if ready:
            for client, (before, first) in stood.items():  # attached all along: told of every step
                said = [e.fields for e in r.events(client, first)]
                if fault := coming_back_fault([before, *said]):
                    raise CheckFailed(f"{what}: {client.device}: {fault}")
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
    reply = r.s.prompt("probe")
    if not reply.ok:
        raise CheckFailed(f"prompt 'probe': {reply.describe()}")
    r.probe = Probe(r.a, r.pty, r.typist)
    r.probe.ready()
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
    r.refused(r.ask("kit-command"), "a command nobody offered to run")
    if r.ends[r.a].streams or r.ends[r.b].streams:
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
    program, stream = r.command(hold=True)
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
    if any(s.kind != "exec" for s in streams):
        raise CheckFailed("a connection was asked of a client for a session that cannot route")
    notes.append(f"{len(streams)} streams of {len(ends)} clients")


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
    ("reach.restart's refusals", check_restart_refusals),
    ("a restart that goes through", check_restart),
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
    client.close()
    if not os.path.isfile(run.options.fake_claude):
        r.skip("the offers and the streams", "no fake claude")
        return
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
        if reach.s is not None:
            reach.a.call("close", pty=reach.pty, mode="kill")
        for c in (reach.a, reach.b, reach.typist):
            c.close()
