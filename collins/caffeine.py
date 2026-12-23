"""Caffeine Mode's shut-off timer and what it promises to keep awake.

The button's context menu, the launch setting and the header countdown all read
their options from here, so the three can never drift apart on what "3 hours"
means or which durations exist. The button's wording lives here too, so it can
never promise a screen that the current setting lets go dark.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from .i18n import _

INDEFINITE = "indefinite"  # stays on until it's turned off by hand
WHILE_ACTIVE = "active"  # holds while any session works (plus a grace), dozes in between

# How long Caffeine Mode goes on holding the machine awake after the last
# session stops working — the default: the caffeine_idle_grace_minutes
# setting lets the user stretch or shrink it (see `grace_seconds`). Long
# enough to cover an agent that pauses to think between turns or a run picked
# back up right away, short enough that a finished night's work isn't kept
# awake for nothing. Any session going busy again drops it: the grace only
# ever starts from the last moment of work. Running out doesn't end the mode
# — it dozes, ready to hold again the next time a session works (see
# `follow_poll`).
ACTIVE_GRACE_S = 300
DEFAULT_GRACE_MIN = ACTIVE_GRACE_S // 60  # the same default, as the setting's unit

# The timed options. Their keys ("1h", "2h"…) are persisted in state.json and
# used as menu action targets, so they must stay stable; the labels are
# translated at call time instead of being stored.
_HOURS = (1, 2, 3, 6, 12)

# Menu and dropdown order: the default (Until idle) leads, then the clock.
DURATION_KEYS: tuple[str, ...] = (WHILE_ACTIVE, *(f"{h}h" for h in _HOURS), INDEFINITE)


def duration_seconds(key: str) -> int | None:
    """How long a timer of *key* runs for, or None when it has no fixed length.

    None covers both open-ended options — `INDEFINITE`, and `WHILE_ACTIVE`
    (whose deadline comes from the sessions rather than the clock, see
    `follows_activity`) — and anything unrecognised: a hand-edited setting, a
    key from a newer version. A bad value leaving Caffeine Mode on too long is
    something the user can see and undo; cutting it short on its own is not.
    """
    for hours in _HOURS:
        if key == f"{hours}h":
            return hours * 3600
    return None


def grace_seconds(minutes: object) -> int:
    """The Until-idle grace in seconds, from the minutes setting.

    Anything that doesn't read as a whole minute or more — a hand-edited
    setting, a fractional value, a stale type from an older state.json —
    falls back to the five-minute default rather than becoming a zero-length
    (or silently rounded-down) grace that lets the machine sleep sooner than
    anything asked for. Kept next to the rule it feeds (`follow_poll`) so the
    sanitizing can be tested without a display.
    """
    try:
        value = int(minutes)  # type: ignore[call-overload]
        if value != float(minutes):  # type: ignore[arg-type]
            return ACTIVE_GRACE_S  # fractional: whole minutes only, no truncating
    except (TypeError, ValueError):
        return ACTIVE_GRACE_S
    if value < 1:
        return ACTIVE_GRACE_S
    return value * 60


def follows_activity(key: str) -> bool:
    """Whether *key* asks Caffeine Mode to track the sessions instead of the
    clock. Only the exact key does: an unknown one falls through to indefinite
    above, which keeps the machine awake rather than second-guessing it."""
    return key == WHILE_ACTIVE


def link_counts(state: str | None) -> bool:
    """Whether what the client last heard of the sessions still counts, by its
    connection's *state* (`ConnectionManager.state`; None with no manager).
    While the link is down a busy flag is only the last word before the loss,
    and could hold the machine for the whole outage."""
    return state is None or state == "connected"


def any_working(items: Iterable, archived: Callable[[str], bool] = lambda _id: False) -> bool:
    """Whether any of *items* (the store's rows, `models.SessionItem`) is a
    session at work.

    A tab is not asked for: a session running with none holds the machine as
    one with a tab does. A busy row need not be `running`: a fork's work marks
    the row it was forked from, which nothing of the service's runs. What does not
    count is a row only a /bg agent runs (`background` set, no pty), and an
    *archived* one: with the archive out of sight the client has no row to see
    it by, and a view switch must not decide what keeps the machine awake.
    """
    return any(
        item.busy and (item.running or not item.background) and not archived(item.session_id)
        for item in items
    )


def follow_poll(
    *,
    working: bool,
    holding: bool,
    deadline: float | None,
    now: float,
    grace: float = ACTIVE_GRACE_S,
) -> tuple[float | None, str | None]:
    """One poll of a sessions-following Caffeine Mode: the grace deadline to
    keep, and what to do with the inhibitor — ``"take"``, ``"release"`` or
    None.

    The whole rule of `WHILE_ACTIVE`, kept here so it can be tested without a
    display — the app polls it once a second and acts on what comes back (see
    App._follow_activity). *holding* is whether the inhibitor is held right
    now; the mode itself never ends here — only the user turns it off — it
    swings between holding the machine awake and dozing:

    - **working**: no deadline — there is nothing to count down to while the
      machine is still being used — and ``"take"`` if the inhibitor isn't
      held: a session picked work back up under a dozing mode, so the machine
      is claimed again, however long it was resting.
    - **idle, dozing**: nothing. The machine is free to blank and sleep until
      a session gives it a reason to be held again.
    - **idle, holding, no deadline**: a fresh one, *grace* from now. This is
      what makes any burst of work reset the wait — the work cleared the old
      deadline on its way in, so the next quiet moment starts the grace
      over.
    - **idle, holding, deadline still ahead**: that same deadline, untouched,
      so it runs down smoothly instead of restarting on every poll.
    - **idle, holding, deadline reached**: ``"release"``, and the deadline
      goes with it — the countdown gave way to a doze, not to the mode
      turning off.

    *now* and *grace* only have to share a unit: the app polls in monotonic
    microseconds, while the default is `ACTIVE_GRACE_S` in seconds.
    """
    if working:
        return None, (None if holding else "take")
    if not holding:
        return None, None
    if deadline is None:
        return now + grace, None
    if now >= deadline:
        return None, "release"
    return deadline, None


def duration_label(key: str) -> str:
    """The menu/settings label for *key*."""
    if follows_activity(key):
        # Short on purpose: it shares a menu with "12 hours", and Preferences
        # ellipsizes a value much longer than this. What it means is spelled
        # out in the button's tooltip and the setting's subtitle.
        return _("Until idle")
    seconds = duration_seconds(key)
    if seconds is None:
        return _("Indefinitely")
    hours = seconds // 3600
    return _("1 hour") if hours == 1 else _("{n} hours").format(n=hours)


def toggle_tooltip(
    *, on: bool, keep_screen_on: bool, while_active: bool = False, dozing: bool = False
) -> str:
    """The Caffeine button's tooltip.

    Whole sentences per case rather than a stitched-together one: translators
    get the sentence, and the wording never claims the screen stays on when
    the setting only holds off suspend.

    *while_active* is the sessions-following mode with something still working:
    there is no countdown to show, so the tooltip is where "it's on because a
    session is busy" gets said. Once they all stop, the grace period counts
    down like any other timer and `countdown_tooltip` takes over.

    *dozing* is that same mode after the grace ran out: nothing is inhibited
    right now, and saying so is what keeps the cup honest — the machine may
    sleep until a session picks work back up.
    """
    if on:
        if dozing:
            if keep_screen_on:
                return _(
                    "Caffeine Mode is dozing until a session works again — "
                    "then the computer and screen will stay awake"
                )
            return _(
                "Caffeine Mode is dozing until a session works again — "
                "then the computer will stay awake, the screen may turn off"
            )
        if while_active:
            if keep_screen_on:
                return _(
                    "Caffeine Mode is on while sessions are working — "
                    "the computer and screen will stay awake"
                )
            return _(
                "Caffeine Mode is on while sessions are working — "
                "the computer will stay awake, the screen may turn off"
            )
        if keep_screen_on:
            return _("Caffeine Mode is on — the computer and screen will stay awake")
        return _("Caffeine Mode is on — the computer will stay awake, the screen may turn off")
    if keep_screen_on:
        return _("Caffeine Mode: keep the computer awake and the screen on")
    return _("Caffeine Mode: keep the computer awake, letting the screen turn off")


def countdown_tooltip(seconds: float, *, keep_screen_on: bool) -> str:
    """The Caffeine button's tooltip while a shut-off timer is running: when it
    ends, and — as everywhere else — what stays awake until it does."""
    time = format_remaining(seconds)
    if keep_screen_on:
        return _("Caffeine Mode turns off in {time} — computer and screen stay awake").format(
            time=time
        )
    return _("Caffeine Mode turns off in {time} — computer stays awake, screen may turn off").format(
        time=time
    )


def format_remaining(seconds: float) -> str:
    """A countdown as m:ss, growing to h:mm:ss while an hour or more is left."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"
