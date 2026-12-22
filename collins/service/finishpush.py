# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""The finish push, held until the session is really idle.

With no client subscribed a counted finish runs the `notify_command`
(`notifications.ServiceNotifications.sink`: a push to a phone, say), and a
command that ran cannot be taken back. But the finish is an edge: the CLI
ends its turn while a background shell it started still runs, and a turn
often starts again by itself a moment later. So a finish is **owed** a push
here rather than sent one, and `FinishPush` looks at the session on a timer
until it has stood not working for one whole delay (the
`notify_finish_delay` setting):

- working at a check: looked at again after `max(delay, RECHECK_S)`, for as
  long as it takes;
- quiet at the first check after work was seen: one more delay, so the
  quiet has stood that long since work was last seen;
- quiet with no work seen since the last check: sent, once, however many
  finishes were counted meanwhile;
- gone busy between two checks (`touched`, the tracker's rising edge): work
  was seen, whatever the next check finds. A check only samples, and a turn
  that starts and ends inside one delay with no counted finish (a
  background task's interim wake-up) would otherwise be missed. It moves no
  timer: the next check still comes, so a push is late by a delay per
  burst and never lost;
- working for want of nothing but its open background tasks (the reason
  ``"tasks"``: agents and shells its transcript says it has not heard back
  from): looked at again like any work, but for `TASK_HOLD_CAP_S` at most.
  A task whose end the transcript never says would hold the push for ever,
  so an hour of tasks alone reads as quiet from then on;
- a client subscribed: dropped. It sees the unread row, and a push is not
  sent late once it leaves.

What "working" means is the tracker's to say (`tracking.ServiceActivity.
_working`). What is owed is in memory only: a service that stops forgets
it. The timers are injected and nothing here imports GLib.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

# The least time between two looks at a session that is still working,
# whatever the delay: each look reads /proc.
RECHECK_S = 5.0
# How long open background tasks alone hold a push.
TASK_HOLD_CAP_S = 3600.0
# The reason that cap is for (`tracking.ServiceActivity._working`).
TASKS = "tasks"


@dataclass
class _Owed:
    """One session's owed push."""

    source: int | None = None  # the timer of its next check
    dirty: bool = False  # work was seen since the last check, or at it
    logged: set[str] = field(default_factory=set)  # the reasons a hold was logged for
    tasks_since: float | None = None  # since when open tasks alone have held it


class FinishPush:
    """See the module docstring.

    *working(session_id)* names why the session is not idle (``""``: it
    is), *send(session_id)* runs the push, *has_clients()* says whether a
    client is subscribed, *delay_s()* is read at every arm, so a changed
    setting applies from the next check on."""

    def __init__(
        self,
        *,
        working: Callable[[str], str],
        send: Callable[[str], Any],
        has_clients: Callable[[], bool],
        delay_s: Callable[[], float],
        timeout_add: Callable[..., int],
        source_remove: Callable[[int], Any],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._working = working
        self._send = send
        self._has_clients = has_clients
        self._delay_s = delay_s
        self._timeout_add = timeout_add
        self._source_remove = source_remove
        self._clock = clock
        self._owed: dict[str, _Owed] = {}

    def owe(self, session_id: str) -> None:
        """A finish was counted: its push goes out once the session has
        stood idle. A second one while a push is owed restarts the wait."""
        if self._has_clients():
            return
        entry = self._owed.get(session_id)
        if entry is None:
            entry = self._owed[session_id] = _Owed()
            log.info("finish push: %s owed", session_id)
        self._disarm(entry)
        entry.dirty = False
        self._arm(session_id, entry, self._delay_s())

    def touched(self, session_id: str) -> None:
        """*session_id* went busy: the quiet since the last check did not
        stand, so the next quiet check starts one more delay. Nothing for
        a session that is owed nothing."""
        entry = self._owed.get(session_id)
        if entry is not None:
            entry.dirty = True

    def drop(self, session_id: str) -> None:
        """Forget what *session_id* is owed; nothing is sent."""
        entry = self._owed.pop(session_id, None)
        if entry is not None:
            self._disarm(entry)

    def drop_all(self) -> None:
        """A client subscribed: it sees the unread rows itself."""
        for session_id in list(self._owed):
            log.info("finish push: %s dropped for a client", session_id)
            self.drop(session_id)

    def stop(self) -> None:
        """The service is stopping: every timer goes, nothing is sent."""
        for session_id in list(self._owed):
            self.drop(session_id)

    def owed(self) -> set[str]:
        """The sessions a push is owed for (the tests' and the probe's)."""
        return set(self._owed)

    # -- the timer -------------------------------------------------------------------

    def _arm(self, session_id: str, entry: _Owed, seconds: float) -> None:
        entry.source = self._timeout_add(int(seconds * 1000), self._check, session_id)

    def _disarm(self, entry: _Owed) -> None:
        if entry.source is not None:
            self._source_remove(entry.source)
            entry.source = None

    def _check(self, session_id: str) -> bool:
        """One look at an owed session. One-shot: always False, and the
        next look is a timer of its own."""
        entry = self._owed.get(session_id)
        if entry is None:
            return False
        entry.source = None  # it just fired: GLib drops it on our False
        if self._has_clients():
            log.info("finish push: %s dropped for a client", session_id)
            self.drop(session_id)
            return False
        try:
            reason = self._working(session_id)
        except Exception:
            log.exception("finish push: %s could not be judged, taken as idle", session_id)
            reason = ""
        if reason == TASKS:
            now = self._clock()
            if entry.tasks_since is None:
                entry.tasks_since = now
            if now - entry.tasks_since >= TASK_HOLD_CAP_S:
                if "cap" not in entry.logged:
                    entry.logged.add("cap")
                    log.info("finish push: %s open tasks held it an hour, sending", session_id)
                reason = ""
        else:
            entry.tasks_since = None
        if reason:
            if reason not in entry.logged:
                entry.logged.add(reason)
                log.info("finish push: %s held (%s)", session_id, reason)
            entry.dirty = True
            self._arm(session_id, entry, max(self._delay_s(), RECHECK_S))
            return False
        if entry.dirty:
            # The quiet has to stand one whole delay after work was last seen.
            entry.dirty = False
            self._arm(session_id, entry, self._delay_s())
            return False
        self.drop(session_id)
        log.info("finish push: %s sent", session_id)
        try:
            self._send(session_id)
        except Exception:
            log.exception("finish push: %s could not be sent", session_id)
        return False
