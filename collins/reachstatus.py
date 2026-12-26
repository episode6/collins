# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The words of client reach the window shows, with no widget in them.

Four things, all GTK-free (`tests/test_reachstatus.py`):

- **the service's word on routing** (`service.status`'s `reach`): whether a
  session can be launched there able to route to a client's network. The app
  sets it as it reads the status, Preferences reads it, on `sandboxstatus`'
  pattern: None while nothing was heard, `AVAILABLE`, else why not.
- **what the footer's chip says** (`reachchip.ReachChip`) of one session: its
  Network box (`network_box`), who serves it, off the last `reach` event the
  service sent (`serving`), how many connections it has open, and the rows of
  what ran here (`ReachClient.commands`). Whether this device lends itself is
  `ReachClient.state`'s to say and never the event's; who serves is the event's
  and never the state's.
- **what a sidebar row says** of a session this device lends something, a tab
  open on it or not: the mark's colour and its tooltip.
- **whether a Network terminal can be opened** (`shell_offer`): a panel shell in
  the session's client network.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Container, Iterable, Mapping
from typing import NamedTuple

from .api import protocol
from .i18n import N_, _
from .sizerole import device_label

log = logging.getLogger(__name__)

AVAILABLE = "available"

# How many of the commands run here the chip lists, and how much of each.
ROWS_MAX = 10
ARGV_CHARS = 60

# How long after this device's offer went out the last event is not held
# against the box: the service's answer to the offer is still on its way.
SETTLE_S = 1.0

# How long a lent pty that no tab here shows may be out of the pty table, and
# so without a row, before it is lent nothing. The CLI left it, or has not
# come up yet and will: the service holds the second kind this long at most
# (`hosting.ORPHAN_HOLD_S`).
REACH_LEFT_S = 30.0

# How long after the service's yes to a restart the chip offers no other when
# it hears nothing: the service gives a CLI that does not leave 12 s
# (`service.session.RESTART_GIVE_UP_TICKS`), and says so in the terminal alone.
RESTART_WAIT_S = 15.0

# What a hello has to list before a window offers a Network terminal. Without
# `reach-shell` a service drops the field that asks for one, and starts a plain
# shell.
SHELL_CAPS = (protocol.CAP_SHELLS, protocol.CAP_REACH, protocol.CAP_REACH_SHELL)

# Why the service starts no shell in a session's network, as it says it
# (`service.reach`, REACH_SHELL_*_MSGID), here for the catalogue: a refusal is
# shown by its msgid (`terminal.PanelTerminal`). A test holds the two equal.
SHELL_REFUSALS: tuple[str, ...] = (
    N_("A network terminal needs a session — the shell was not started"),
    N_("This session is not on a client's network — the shell was not started"),
    N_("No window lends this session its network — the shell was not started"),
    N_("A sandboxed shell cannot join the client's network — the shell was not started"),
)

_word: str | None = None
_listeners: list[Callable[[str | None], None]] = []


# -- the service's word on routing ---------------------------------------------


def service_reach() -> str | None:
    """`service.status`'s `reach`: None while unknown, `AVAILABLE` when the
    service can launch a session able to route, else why it cannot."""
    return _word


def set_service_reach(word: object) -> None:
    """The word as the last status had it, told to the listeners when it
    moved. Anything but a string with something in it is no word."""
    global _word
    value = word if isinstance(word, str) and word else None
    if value == _word:
        return
    _word = value
    for listener in list(_listeners):
        try:
            listener(value)
        except Exception:
            log.exception("reach status: a listener failed")


def listen(listener: Callable[[str | None], None]) -> Callable[[], None]:
    """Call *listener* with each new word; the callable returned stops that."""
    _listeners.append(listener)

    def stop() -> None:
        if listener in _listeners:
            _listeners.remove(listener)

    return stop


def reset() -> None:
    """Forget the word and the listeners (tests)."""
    global _word
    _word = None
    _listeners.clear()


# -- what a session is lent, in the sidebar -------------------------------------

# The mark's CSS class by what is lent (`models.SessionItem.lent`).
LENT_CLASSES = {"exec": "warning", "net": "accent"}


def lent_sentences(state: Mapping, usable: bool = True) -> str:
    """What a session may do here now, off its record (`ReachClient.state`):
    a sentence for each of the two that is on, "" with neither. *usable*:
    whether the session was launched able to use a network, as far as the
    caller knows (a sidebar row does not)."""
    lines = []
    if state["net"] and not usable:
        lines.append(_("Network is on for this session, which was not launched able to use it"))
    elif state["net"]:
        lines.append(network_sentence(state["routes"]))
    if state["exec"]:
        lines.append(_("This session can run commands on this device"))
    return "\n".join(lines)


def network_sentence(routes: Iterable[str]) -> str:
    """What a session with the network on may do. *routes* is empty until its
    first offer has gone out, and while this device is on no network."""
    if networks := ", ".join(routes):
        return _("This session can reach {networks} through this device").format(networks=networks)
    return _("This session can reach this device's networks")


def put_away_ptys(
    lent: Mapping[int, str | None],
    put_away: Callable[[str], bool],
    listed: Callable[[str], bool],
    shown: Callable[[int], bool],
) -> list[int]:
    """The ptys this device has to stop lending itself to, since nothing in
    the app shows that it does any more: what is lent needs a place that says
    so and can stop it. *lent*: each lent pty and its session. *put_away*: the
    session is archived, or its project is; *listed*: a sidebar row stands for
    it; *shown*: a window has a tab for the pty. One with no session id yet is
    never among them."""
    return [
        pty
        for pty, session in lent.items()
        if session and put_away(session) and not listed(session) and not shown(pty)
    ]


def left_ptys(
    lent: Iterable[int], left: Mapping[int, float], now: float, shown: Callable[[int], bool]
) -> list[int]:
    """The *lent* ptys that left the pty table for good, as far as anyone can
    tell, with no tab here that shows them: a shell its CLI left, kept by
    another client. *left*: when each that is out of the table left it, on
    *now*'s clock."""
    return [
        pty for pty in lent if pty in left and now - left[pty] >= REACH_LEFT_S and not shown(pty)
    ]


# -- one session's network -----------------------------------------------------


def standing(event: Mapping | None) -> tuple[object, object]:
    """How a `reach` event says that its session stands: `ready`, `reason`."""
    return (event or {}).get("ready"), (event or {}).get("reason")


def restart_told(event: Mapping, before: tuple[object, object]) -> bool:
    """Whether a `reach` event says how a restart asked for here goes on;
    *before* is the `standing` at the click. The same again does not, whatever
    else of it moved, and `off` does not: that is the old agent, seen to have
    left."""
    ready, reason = standing(event)
    return (ready is True or reason not in (None, "off")) and (ready, reason) != before


def starting(event: Mapping | None) -> bool:
    """Whether the last `reach` event for a session's pty says that it was
    launched able to route and is not there yet, or not back yet: the service
    says before long that it is, or that it failed."""
    return event is not None and event.get("ready") is not True and event.get("reason") == "starting"


class NetworkBox(NamedTuple):
    """How the chip's Network box stands: whether it can be moved, the caption
    under it ("" for none), and whether *Restart to enable* is offered."""

    sensitive: bool
    caption: str
    restart: bool


def network_box(
    word: str | None,
    networks: Iterable[str] | None,
    event: Mapping | None,
    upcoming: bool = False,
    on: bool = False,
) -> NetworkBox:
    """The Network box of a session (or, *upcoming*, of the one a new-chat
    screen will start). *word* is `service_reach`, *networks* what the session
    is lent, or would be (None: not read yet), *event* the last `reach` event
    for its pty, *on* whether this device lends it the network.

    A session that was launched able to route (`ready`) does, and one that is
    being launched so (`starting`) is about to, whatever the service says of
    another: a restart would only start that one over, so none is offered. Of
    one that was not, the service's machine comes
    first: where it cannot launch one that is, there is no restart to offer.
    Last this device, which needs a network to lend. All of that is about
    switching the box **on**: a session's box that is ticked can always be
    unticked, or it would show access nobody could take back here."""
    if not upcoming and starting(event):
        return NetworkBox(on, _("This session is still starting"), False)
    ready = None if event is None else event.get("ready")
    if word != AVAILABLE and (upcoming or ready is not True):
        why = word and _("The service's machine cannot do this: {reason}").format(reason=_(word))
        return NetworkBox(on and not upcoming, why or "", False)
    if upcoming:
        ready = True  # it is launched so for the asking
    elif on and ready is False:
        return NetworkBox(True, _("Not in effect until this session is restarted"), True)
    if networks is None:
        caption = ""
    elif names := ", ".join(networks):
        routed = _("Route this session's connections to {networks} through this device")
        caption = routed.format(networks=names)
    else:
        caption = _("No networks found. Set them in Preferences.")
    movable = (ready is True and bool(networks)) or (on and not upcoming)
    return NetworkBox(movable, caption, ready is False)


def connections_open(event: Mapping | None) -> str:
    """How many connections the session has open through whoever serves its
    network, "" for none: its streams less its commands."""
    counts = [(event or {}).get(name) for name in ("streams", "commands")]
    streams, commands = (n if isinstance(n, int) else 0 for n in counts)
    count = streams - commands
    if count <= 0:
        return ""
    return _("1 connection open") if count == 1 else _("{n} connections open").format(n=count)


def shell_offer(local: bool, caps: Container[str], event: Mapping | None, net: bool) -> bool:
    """Whether this window offers a Network terminal for a session: a panel
    shell in the network the session's agent is in. *local*: the client is on
    the service's machine, and has nothing to lend. *caps*: what the hello
    lists. *event*: the last `reach` event for the session's pty, *net*:
    whether this device lends it the network. Of a terminal that runs this says
    nothing: that one is shown whatever stands here."""
    return (
        not local
        and all(cap in caps for cap in SHELL_CAPS)
        and event is not None
        and event.get("ready") is True
        and net is True
    )


def drops_gone_page(local: bool, listed: bool) -> bool:
    """Whether a saved Network terminal none of the session's shells answers to
    is dropped for good. *local*: the client is on the service's machine, and
    can never start another. *listed*: the service has said which shells there
    are; a list it refused or never answered says nothing of one that runs."""
    return local and listed


# -- who serves one session ----------------------------------------------------

# What `serving` answers.
NOBODY = "nobody"  # nothing to say: nobody serves, or this device does
OTHER = "other"  # another client serves
WAITING = "waiting"  # this device lends itself, and the service uses nobody


def serving(
    event: Mapping | None, lends: bool, device: str, since_offer: float | None = None, kind: str = "exec"
) -> tuple[str, str]:
    """Who serves a session's *kind* ("exec", its commands, or "net"):
    (`NOBODY` | `OTHER` | `WAITING`, the other client's name as it is shown, ""
    when it has none or is not known).

    *event* is the last `reach` event for its pty (None before the first),
    *lends* whether this device offers that kind, *device* what this client
    called itself in its hello, *since_offer* the seconds since the
    service was sent what this device lends (None: it still waits to go,
    behind a reach channel that opens or fails to). An event names a client by its
    device alone, so another window on a device of the same name is told from
    this one only while this one lends nothing. And it names one client for
    both kinds, the network's when there is one: who runs the commands of a
    session whose network is served as well is nowhere said, so with this
    device lending them nothing is claimed, and without it no name is."""
    settled = since_offer is not None and since_offer >= SETTLE_S
    if event is None or event.get(kind) is not True:
        return (WAITING, "") if lends and settled and event is not None else (NOBODY, "")
    if kind == "exec" and event.get("net") is True:
        return (OTHER, "") if not lends and settled else (NOBODY, "")
    name = event.get("device")
    if name == device and (lends or not settled):
        return NOBODY, ""
    return OTHER, device_label(name)


def shown_argv(argv: Iterable[object]) -> str:
    """An argv as one line of text: joined by spaces, and every character
    that does not print (a newline, an escape, a mark that turns the text
    around) replaced. The words are the session's, never this app's."""
    line = " ".join(str(word) for word in argv)
    return "".join(char if char.isprintable() else "\N{REPLACEMENT CHARACTER}" for char in line)


def command_rows(commands: Iterable[Mapping]) -> list[tuple[str, str, int | None]]:
    """The last `ROWS_MAX` of `ReachClient.commands`, oldest first: the line
    shown (`ARGV_CHARS` at most), the line whole, and the exit status (None
    while it runs)."""
    rows = []
    for row in list(commands)[-ROWS_MAX:]:
        whole = shown_argv(row["argv"])
        line = whole if len(whole) <= ARGV_CHARS else whole[: ARGV_CHARS - 1] + "\N{HORIZONTAL ELLIPSIS}"
        rows.append((line, whole, row["code"]))
    return rows
