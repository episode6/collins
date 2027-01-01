# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""`RemoteNotifications`: the client's mirror of the service's history.

Split-service spec §3.13: the service owns the notification history and
the unread set (`service.notifications.ServiceNotifications`); the client
holds this, a `notifycenter.NotificationCenter` in every way its users can
tell (the bell, the sheet, the cards, the badge, the status icon, the app's
withdraws, `updatecheck`), over a copy kept by the service's `notify`
events: the subscribe snapshot, then every row that appeared, changed or
left. A row's `body` is its msgid and args translated here (§3.14,
`i18n.translate`): the service never knows the language of whoever is
looking.

**Writes are requests.** `post` (`notify.post`: the service mints the id,
the time, coalesces a bell, replaces an update; the row handed back is the
mirror's own, filled by the event that came first), `remove`, `clear`,
`set_green` (`notify.green`), `rekey_session` (`notify.rekey`), and reads
(`mark_read`, `mark_session_read`, `mark_all_read`: `seen`). The reads
are applied here first and then told (a badge drops at the click, on any
link); the service's echo carries the same flags. Listeners hear one
`changed` per write, however many rows its events moved, as they heard one
from the center. With no link (a refused request), nothing changes.

**A row somebody else posted** (`on_posted`). A tab's own path delivers what
it posts (`MainWindow._deliver`), so a row that comes from the service is news
only when this mirror did not write it: a message or a bell of a session with
no tab, which the service answered itself, or one another client's tab posted.
`on_posted` hears each such row as it arrives, and a bell row again each time
another bell joins it (its `count` rises), as a tab's bell rings each time;
what the subscribe snapshot fills the mirror with is history and is never
told, but for the service's own words (`notifycenter.SERVICE_WORDS`): a phone
paired or a session resumed after a crash while no window was there is told by the
next one, once (`resynced`), or nobody would be. A row posted here cannot be taken
for one:

- over the socket, `post` blocks the main thread on the sync channel and puts
  the row in the mirror before it returns, while the echo comes on the
  primary and lands on the main loop, later: the reply's id is counted in
  `_own` and each echo uses one up;
- over a link that delivers inside the call (the in-process one the tests
  use), the event lands while the `post` is in flight (`_posting`), when
  nothing else can.

**The notify command's test** (`run_test`, PR-3.4, D62): the Service page's
*Send test* sends `notify.test {command}` — the text in the box — on the
primary and hears `(status, error)` back; `command_ok` and `command_runnable`
are the box's two verdicts (what may be saved, what may be sent).

GTK-free.
"""

from __future__ import annotations

import logging
import shlex
import time
from collections.abc import Callable

from . import apilink
from .api.protocol import RequestRefused
from .i18n import translate
from .notifycenter import (
    KIND_ARCHIVED_RUNNING,
    KIND_BELL,
    KIND_FINISHED,
    KIND_MESSAGE,
    KIND_UPDATE,
    SERVICE_WORDS,
    Notification,
    NotificationCenter,
    clean_args,
    green_id,
    is_client_local,
)

log = logging.getLogger(__name__)


def command_ok(text: str) -> bool:
    """Whether *text* can be kept as the notify_command: empty (off), or a
    template `shlex.split` accepts (the service splits it the same way)."""
    try:
        shlex.split(text)
    except ValueError:
        return False
    return True


def command_runnable(text: str) -> bool:
    """Whether *text* can be sent to `notify.test`: a command that splits
    into at least one word."""
    try:
        return bool(shlex.split(text))
    except ValueError:
        return False


def run_test(command: str, on_result: Callable[[int | None, str], None]) -> None:
    """Ask the service to run *command* once (`notify.test`) and call
    *on_result*(status, error) on the main loop with exactly one of them
    set: the exit status of a run that ended, or why it did not (the
    service's words for one that would not start or timed out; ours for a
    refusal or no link). Never blocks: it rides the primary like
    `remotecli.check`."""
    link = apilink.current()
    if link is None:
        on_result(None, translate("Not connected to the service"))
        return

    def replied(fields: dict) -> None:
        status = fields.get("status")
        if status is not None:
            on_result(int(status), "")
        else:
            on_result(None, str(fields.get("error") or translate("The command did not run")))

    def refused(refusal: RequestRefused) -> None:
        log.info("remotenotify: notify.test refused: %s", refusal.msgid)
        on_result(None, translate(refusal.msgid, refusal.details) or refusal.error)

    link.send({"t": "notify.test", "command": command}, replied, refused)

_FIELDS = ("session_id", "title", "project", "kind", "body", "when", "read", "count", "url", "msgid", "args")


def _title(event: dict) -> str:
    """A row's title: a session's name as it is, or Collins' own words
    translated, as the body is."""
    title = event.get("title") or ""
    return translate(title) if event.get("kind") in SERVICE_WORDS else title


class RemoteNotifications(NotificationCenter):
    """See the module docstring. *link* is an `apilink.Link`."""

    def __init__(self, link, *, clock=time.time) -> None:
        super().__init__(records=None, clock=clock)
        self._link = link
        self._holding = 0  # writes in flight: their events change, one `changed` at the end
        self._moved = False
        self._resyncing = False  # between a `reset` and the snapshot's `resynced`
        self._live = False  # the snapshot has landed: a new row is news (`on_posted`)
        self._posting = 0  # `post`s in flight: a row landing meanwhile is our own
        self._own: dict[str, int] = {}  # row id -> `post`s made here whose echo is still to come
        self._echoed: set[str] = set()  # the rows whose event landed inside the `post`
        # The service's own words `on_posted` has heard of, for as long as
        # this process runs: a reconnect's snapshot has them again.
        self._told_own: set[str] = set()
        link.on("notify", self._on_notify)
        link.on("seen", self._on_seen)
        # Who hears a counted finish (the service's verdict, D29): the app,
        # which hands it to the window holding the session's tab.
        self.on_finished: list = []
        # Who hears a message, a bell or a service's word this client did not post,
        # as it arrives (see the module docstring): the app, which announces
        # the ones no window has a tab for.
        self.on_posted: list[Callable[[Notification], None]] = []

    def reset(self) -> None:
        """The link was lost and is back (spec §3.20): the history is the
        service's; the next snapshot sends every row again. Nothing is
        announced until it has (`resynced`): announcing the emptied rows
        made the app withdraw every standing desktop notification (its
        rule: a session with no unread row left has none), which the
        snapshot's rows then never re-sent. Held, the one `changed` at the
        end sees the whole history as the service has it, and only a row
        read or removed elsewhere meanwhile comes down (PR 605's review,
        nit 7)."""
        self._live = False
        self._own.clear()
        if not self._resyncing:
            self._resyncing = True
            self._hold()
        self._moved = self._moved or bool(self._rows)  # a prior reset's emptied rows count too
        self._rows.clear()

    def resynced(self) -> None:
        """A subscribe snapshot has been applied (the app's first, `App.
        _start_service_client`, and the one after a `reset`, `App.
        _on_connected`): the rows from here on are news (`on_posted`), and
        after a `reset` one `changed` goes out for whatever moved since. Then
        the snapshot's own news is told, oldest first."""
        self._live = True
        if self._resyncing:
            self._resyncing = False
            self._release()
        for row in reversed(self.rows()):
            if row.kind in SERVICE_WORDS and self._is_news(row):
                self._tell(row)

    # -- events ---------------------------------------------------------------------

    def _on_notify(self, event: dict) -> None:
        if event.get("kind") == KIND_FINISHED and str(event.get("notification", "")).startswith("finished:"):
            # A counted finish (PR-1.12a, §3.19; ids `finished:<session>`):
            # never a row of the history (the synthetic row is set_green's,
            # `green:<session>`, off the flag); the client's delivery runs
            # on it.
            for listener in list(self.on_finished):
                listener(str(event.get("session") or ""))
            return
        row_id = event.get("notification", "")
        existing = self.get(row_id)
        own = self._take_echo(row_id)
        if event.get("removed"):
            self._own.pop(row_id, None)
            if existing is not None:
                self._rows.remove(existing)
                self._moved_now()
            return
        msgid = event.get("msgid") or ""
        args = clean_args(event.get("args"))
        row = Notification(
            id=row_id,
            session_id=event.get("session") or "",
            title=_title(event),
            project=event.get("project") or "",
            kind=event.get("kind") or "",
            body=translate(msgid, args),
            when=float(event.get("when") or 0.0),
            read=bool(event.get("read")),
            count=int(event.get("count") or 1),
            url=event.get("url") or "",
            msgid=msgid,
            args=args,
        )
        rang = existing is not None and row.kind == KIND_BELL and row.count > existing.count
        if existing is None:
            self._rows.insert(0, row)
        else:
            # The echo of a write made here (D16) says nothing new: the row
            # is already shown, and a `changed` for it would rebuild the
            # sheet under the keyboard. Only a row that moved announces.
            moved = any(getattr(existing, f) != getattr(row, f) for f in _FIELDS if f != "when")
            if existing.when != row.when:
                # A bell coalesced into it: back to the top, as the center
                # does; the service's own clock on a row minted here is
                # adopted in place when it is at the top already.
                if self._rows and self._rows[0] is not existing:
                    self._rows.remove(existing)
                    self._rows.insert(0, existing)
                    moved = True
            self._copy(row, existing)
            if not moved:
                return
        self._moved_now()
        if (existing is None or rang) and not own and self._is_news(row):
            self._tell(existing or row)

    def _tell(self, row: Notification) -> None:
        if row.kind in SERVICE_WORDS:
            self._told_own.add(row.id)
        for listener in list(self.on_posted):
            listener(row)

    def _take_echo(self, row_id: str) -> bool:
        """Whether this event about *row_id* is the echo of a `post` made
        here, which it then uses up."""
        if self._posting:
            self._echoed.add(row_id)
            return True
        if row_id not in self._own:
            return False
        self._own[row_id] -= 1
        if self._own[row_id] <= 0:
            del self._own[row_id]
        return True

    def _is_news(self, row: Notification) -> bool:
        """Whether a row somebody else posted is one to announce: unread, a
        session's message or bell, one of the service's own words or the one on
        archived sessions, and no part of a snapshot. A row under a client's own
        name for a tab (a draft, a placeholder) is about that client's tab, and
        the name means nothing here; nor does a message of no session, a tab's
        with no id yet. The service's own words never
        have one, and are news until this process has told them: `resynced`
        asks of the ones a snapshot brought."""
        if not self._live or row.read:
            return False
        if row.kind == KIND_ARCHIVED_RUNNING:
            return True
        if row.kind in SERVICE_WORDS:
            return row.id not in self._told_own
        return (
            bool(row.session_id)
            and row.kind in (KIND_MESSAGE, KIND_BELL)
            and not is_client_local(row.session_id)
        )

    @staticmethod
    def _copy(source: Notification, target: Notification) -> None:
        """Into the row object the widgets hold (a card keeps its row)."""
        for name in _FIELDS:
            setattr(target, name, getattr(source, name))

    def _on_seen(self, event: dict) -> None:
        """Another client read rows: the `notify` events that follow say so
        row by row; this applies it at once."""
        self._hold()
        try:
            if event.get("all"):
                self._read_where(lambda row: True)
            ids = set(event.get("ids") or ())
            session = event.get("session")
            self._read_where(lambda row: row.id in ids or (bool(session) and row.session_id == session))
        finally:
            self._release()

    def _read_where(self, matches) -> int:
        moved = 0
        for row in self._rows:
            if not row.read and matches(row):
                row.read = True
                moved += 1
        if moved:
            self._moved_now()
        return moved

    def _moved_now(self) -> None:
        if self._holding:
            self._moved = True
        else:
            self._changed()

    def _hold(self) -> None:
        self._holding += 1

    def _release(self) -> None:
        self._holding -= 1
        if not self._holding and self._moved:
            self._moved = False
            self._changed()

    def _request(self, message: dict) -> dict | None:
        self._hold()
        try:
            return self._link.call(message)
        except RequestRefused as refusal:
            log.warning("notifications: %s refused: %s", message.get("t"), refusal.msgid)
            return None
        finally:
            self._release()

    # -- writes (the center's API) --------------------------------------------------

    def post(self, notification: Notification) -> Notification:
        if notification.kind == KIND_FINISHED:
            raise ValueError("finished rows are set_green's to add")
        message = {
            "t": "notify.post",
            "kind": notification.kind,
            "session": notification.session_id,
            "title": notification.title,
            "project": notification.project,
            "msgid": notification.text_id or " ",
            "read": bool(notification.read),
        }
        if notification.args:
            message["args"] = dict(notification.args)
        if notification.url:
            message["url"] = notification.url
        if notification.kind == KIND_UPDATE and notification.id.startswith("update:"):
            message["key"] = notification.id
        self._posting += 1
        self._echoed.clear()
        try:
            reply = self._request(message)
        finally:
            self._posting -= 1
        if reply is None:
            return notification
        row_id = str(reply.get("notification", ""))
        if row_id not in self._echoed:
            self._own[row_id] = self._own.get(row_id, 0) + 1
        existing = self.get(row_id)
        if existing is not None:
            return existing
        # Shown at once (D16: written optimistically): the service's
        # `notify` event, which lands after this reply over the socket,
        # confirms the row's fields (its time, a coalesced bell's count).
        row = Notification(
            id=row_id,
            session_id=notification.session_id,
            title=notification.title,
            project=notification.project,
            kind=notification.kind,
            body=notification.body,
            when=self._clock(),
            read=bool(notification.read),
            count=1,
            url=notification.url,
            msgid=notification.text_id or " ",
            args=dict(notification.args or {}),
        )
        self._rows.insert(0, row)
        self._moved_now()
        return row

    def mark_read(self, notification_id: str) -> bool:
        row = self.get(notification_id)
        if row is None or row.read:
            return False
        self._hold()
        try:
            row.read = True
            self._moved_now()
            self._send_seen({"ids": [notification_id]})
        finally:
            self._release()
        return True

    def mark_session_read(self, session_id: str) -> int:
        if not session_id:
            return 0
        self._hold()
        try:
            moved = self._read_where(lambda row: row.session_id == session_id)
            if moved:
                self._send_seen({"session": session_id})
        finally:
            self._release()
        return moved

    def mark_all_read(self) -> int:
        self._hold()
        try:
            moved = self._read_where(lambda row: True)
            if moved:
                self._send_seen({"all": True})
        finally:
            self._release()
        return moved

    def _send_seen(self, fields: dict) -> None:
        self._request({"t": "seen", **fields})

    def rekey_session(self, old: str, new: str) -> int:
        if not old or not new or old == new:
            return 0
        reply = self._request({"t": "notify.rekey", "session": old, "to": new})
        if reply is None:
            return 0
        # Moved at once (D16): the window's handoff reads the rows under
        # the new key right after this returns (re-sending their desktop
        # notifications); the service's events confirm row by row.
        super().rekey_session(old, new)
        return int(reply.get("moved", 0))

    def clear(self) -> int:
        reply = self._request({"t": "notify.clear"})
        if reply is None:
            return 0
        kept = [row for row in self._rows if row.kind == KIND_FINISHED]
        if len(kept) != len(self._rows):
            self._rows[:] = kept  # gone at once; the events confirm row by row
            self._moved_now()
        return int(reply.get("removed", 0))

    def remove(self, notification_id: str) -> bool:
        row = self.get(notification_id)
        if row is None or row.kind == KIND_FINISHED:
            return False
        reply = self._request({"t": "notify.remove", "ids": [notification_id]})
        removed = bool(reply and reply.get("removed"))
        if removed and row in self._rows:
            self._rows.remove(row)  # gone at once; the event confirms it
            self._moved_now()
        return removed

    def set_green(self, session_id: str, on: bool, *, title: str = "", project: str = "") -> bool:
        if not session_id:
            return False
        # A no-op asks nothing (callers re-assert on every edge they see).
        if (self.get(green_id(session_id)) is not None) == bool(on):
            return False
        message = {"t": "notify.green", "session": session_id, "on": bool(on)}
        if on:
            message["title"] = title
            message["project"] = project
        reply = self._request(message)
        changed = bool(reply and reply.get("changed"))
        if changed:
            # The synthetic row, at once (D16); the service's event confirms.
            super().set_green(session_id, on, title=title, project=project)
        return changed
