# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The words of client reach the window shows, with no widget in them.

Three things, all GTK-free (`tests/test_reachstatus.py`):

- **the service's word on routing** (`service.status`'s `reach`): whether a
  session can be launched there able to route to a client's network. The app
  sets it as it reads the status, Preferences reads it, on `sandboxstatus`'
  pattern: None while nothing was heard, `AVAILABLE`, else why not.
- **what the footer's chip says** (`reachchip.ReachChip`) of one session's
  commands: who serves them, off the last `reach` event the service sent,
  and the rows of what ran here (`ReachClient.commands`). Whether this device
  lends itself is `ReachClient.state`'s to say and never the event's; who
  serves is the event's and never the state's.
- **what a sidebar row says** of a session this device lends something, a tab
  open on it or not: the mark's colour and its tooltip.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping

from .i18n import _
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


def lent_sentences(state: Mapping) -> str:
    """What a session may do here now, off its record (`ReachClient.state`):
    a sentence for each of the two that is on, "" with neither."""
    lines = []
    if state["net"]:
        networks = ", ".join(state["routes"])
        lines.append(_("This session can reach {networks} through this device").format(networks=networks))
    if state["exec"]:
        lines.append(_("This session can run commands on this device"))
    return "\n".join(lines)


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


# -- one session's commands ----------------------------------------------------

# What `serving` answers.
NOBODY = "nobody"  # nothing to say: nobody serves, or this device does
OTHER = "other"  # another client serves
WAITING = "waiting"  # this device lends itself, and the service uses nobody


def serving(
    event: Mapping | None, lends: bool, device: str, since_offer: float | None = None
) -> tuple[str, str]:
    """Who runs a session's commands: (`NOBODY` | `OTHER` | `WAITING`, the
    other client's name as it is shown, "" when it has none).

    *event* is the last `reach` event for its pty (None before the first),
    *lends* whether this device offers to run them, *device* what this client
    called itself in its hello, *since_offer* the seconds since the
    service was sent what this device lends (None: it still waits to go,
    behind a reach channel that opens or fails to). An event names a client by its
    device alone, so another window on a device of the same name is told from
    this one only while this one lends nothing."""
    settled = since_offer is not None and since_offer >= SETTLE_S
    if event is None or event.get("exec") is not True:
        return (WAITING, "") if lends and settled and event is not None else (NOBODY, "")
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
