# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The sessions an interruption took, resumed one after the other.

`ServiceCore.adopt_ptys` finds which those are and leaves a plan of them in the
state (`collins/crashresume.py` has the plan and its words). Once the service is
up, `ServiceCore.start_resume` has a `Resumer` work through it
(``~/specs/collins/resume-after-crash.md`` §3.7): each session is resumed as a
person resumes it from the sidebar or a phone, by the same request down the same
road (`ServiceCore.resume_request`, `ServiceCore.ask`), and nothing is typed. With the
setting at `continue` the ones that were at work, or waiting on background work, are
then told to go on.

**It starts processes with nobody watching**, from a record that may be old, beside
clients doing the same. So:

- A session it resumed less than three hours ago is left stopped (`crashresume.
  guard`), and **no session is started before its stamp is on the disk**: a machine
  that the resumed agents take down again finds it.
  One that was not started after all has it taken back: a stamp says that Collins
  started the session by itself.
- One launch at a time, `STAGGER_S` apart at the least, `RESUME_MAX` at most.
- The setting is read again before each one: `off` stops the rest.
- A plan the last start left starts nothing once it is an hour old: the person may
  have used and ended its sessions since.
- **A session with a live pty is not asked for**, whatever runs in it. The service
  takes a pty with no CLI in front for a shell an agent left and closes it for the
  next `spawn`, and a window's launch still on its way looks the same.
- **Nor is one that somebody resumed since and ended**, by what its transcript
  gained (`crashresume.added`). Growth alone is not that: a CLI that was still
  dying when the size was taken wrote its last lines after it.
- A client may come second, and then it replaces our pty if the CLI is not up yet.
  So no `SessionRecord` is held: each look finds the session's live one again by
  its id.

**The person is told once the last entry is settled** (`_tell`): a row of the
notification history for each thing that became of the sessions, which also runs
the `notify_command` when no window is there, and always for the ones the loop guard
left stopped (`ServiceCore._interrupted_notify`). Not of a session the person has
dealt with: one opened by a client first (`running`, `opened`), or archived or gone
by the time the row is made. One that turns out to have no sandbox after that is told
of by itself.

**The message** (§3.8, `crashresume.message`) is the one prompt Collins submits with
nobody asking, and it spends the person's tokens. A session is owed one (`due`) as it
turns out to run again, whoever started it, when its transcript says that it was at
work less than a day ago, or had ended its turn with background work still out. Each
is delivered on a timer of its own beside the launches, into a box that has been free
for two seconds, or not at all (`unsent`):

- **Never twice.** `sent` is on the disk before the first key, and an entry that has
  a word on its message gets no other. A start sends nothing that an earlier one owed:
  the session has run on since, and nothing left says what was typed into it.
- **Never behind a person.** Input from anybody, a turn, a close under way, or a
  person writing in a window's composer (`SessionRecord.composing`: no key of that
  reaches the pty) ends it, and so does a transcript that says somebody had the session since it went down
  (`crashresume.added`): a pty's record knows only its own time.
- **Not into a loop.** A message is stamped as a launch is, so a session that a client
  opened is not told to go on twice in three hours.
- One that starts no turn in 30 s is said not to have been asked: it may have gone
  into a dialog. It is not typed again.

The plan stays in the state, saved after every step, until the last message is settled
too and the person told of those. A service that stops or dies meanwhile leaves it to
the next one, which goes on with what is still `pending`.

GLib's timers and the thread are injected (`tests/test_resumer.py` has fakes).
Nothing here can stop the service, a spawn or the stop sequence: what goes wrong is
logged, and costs one entry.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import Counter
from collections.abc import Callable

from .. import crashresume
from ..api.protocol import ALREADY_RUNNING_MSGID
from ..crashresume import (
    CRASH,
    DUE,
    FAILED,
    HELD,
    KILLED,
    PENDING,
    REBOOT,
    RESUMED,
    RUNNING,
    SENT,
    SKIPPED,
    UNSENT,
)
from ..i18n import N_

log = logging.getLogger(__name__)

SETTLE_S = 5.0  # from the store's first scan to the first look at the plan
FACTS_WAIT_S = 60.0  # how long the launches wait for the transcripts to be read
LAUNCH_WAIT_S = 30.0  # how long the next launch waits for this one's CLI
STAGGER_S = 3.0  # from one launch to the next, at the least
RESUME_MAX = 20  # sessions of one plan, whichever start began it
POLL_MS = 200
MESSAGE_POLL_MS = 500  # the messages' own timer
READY_POLLS = 4  # how many looks in a row find the box free before it is typed into
MESSAGE_HOLD_S = 180.0  # how long a message waits for that
TAKEN_WAIT_S = 30.0  # how long a turn may take to begin once it is typed

# What the person is told (`_tell`), by the kind of the interruption where that
# matters. No plurals: po/generate.py has none, so each counts in brackets.
RESUMED_MSGIDS = {
    REBOOT: N_("Sessions resumed after the machine restarted ({n}): {names}"),
    CRASH: N_("Sessions resumed after the machine went down unexpectedly ({n}): {names}"),
    KILLED: N_("Sessions resumed after their processes were killed ({n}): {names}"),
}
STOPPED_MSGIDS = {  # with the setting off
    REBOOT: N_("Sessions stopped when the machine restarted ({n}): {names}"),
    CRASH: N_("Sessions stopped when the machine went down unexpectedly ({n}): {names}"),
    KILLED: N_("Sessions stopped when their processes were killed ({n}): {names}"),
}
HELD_MSGID = N_(
    "Sessions stopped again soon after an automatic resume, and left stopped ({n}): {names}"
)
NOT_RESUMED_MSGID = N_("Not resumed automatically ({n}): {names}")
ASKED_MSGID = N_("Asked to go on where they left off ({n}): {names}")
NOT_ASKED_MSGID = N_("Resumed, but not asked to go on ({n}): {names}")
NOT_ASKED_AGAIN_MSGID = N_(
    "Sessions interrupted again soon after Collins acted on them, and not asked to go on ({n}): {names}"
)
# Why a session was skipped, of the reasons that `NOT_RESUMED_MSGID` is said for.
NOT_RESUMED_WHYS = ("agent", "cap", "stale")
NAMES_MAX = 3
NAME_MAX = 40


def _on_thread(work: Callable[[], object], landed: Callable[[object], None]) -> None:
    """*work* on a thread, *landed* with its result on the main loop: at the
    default priority, since the idle one may never come."""
    from gi.repository import GLib

    def run() -> None:
        result = work()

        def land() -> bool:
            landed(result)
            return False

        GLib.idle_add(land, priority=GLib.PRIORITY_DEFAULT)

    threading.Thread(target=run, name="collins-resumer", daemon=True).start()


class _Message:
    """One entry's message while it is open: `due`, or `sent` with no turn seen yet."""

    __slots__ = ("entry", "waited", "free", "pty", "reading")

    def __init__(self, entry: dict) -> None:
        self.entry = entry
        self.waited = 0  # ms, since it was owed; then since it was typed
        self.free = 0  # looks in a row that found the box free
        self.pty: int | None = None  # the pty they were at
        self.reading = False  # what its transcript gained is being read


class Resumer:
    """One plan, worked through once. *core* is the `ServiceCore`; *found_now*
    whether this start made the plan, which is then not too old however the
    clock was set since; *timeout_add* and *source_remove* are GLib's, *clock*
    the wall clock (what the loop guard's stamps are in), *on_thread* runs a work
    and lands its result."""

    def __init__(
        self,
        core,
        timeout_add: Callable[..., int] | None = None,
        source_remove: Callable[[int], object] | None = None,
        clock: Callable[[], float] = time.time,
        *,
        found_now: bool = False,
        on_thread: Callable[[Callable, Callable], object] = _on_thread,
        settle_s: float = SETTLE_S,
        stagger_s: float = STAGGER_S,
        taken_wait_s: float = TAKEN_WAIT_S,
    ) -> None:
        if timeout_add is None or source_remove is None:
            from gi.repository import GLib

            timeout_add = timeout_add or GLib.timeout_add
            source_remove = source_remove or GLib.source_remove
        self._core = core
        self._timeout_add = timeout_add
        self._source_remove = source_remove
        self._clock = clock
        self._found_now = found_now
        self._on_thread = on_thread
        self._settle_ms = int(settle_s * 1000)
        self._stagger_ms = int(stagger_s * 1000)
        self._taken_wait_ms = int(taken_wait_s * 1000)
        self._plan: dict = {}
        self._source = 0  # the launches' timer, one at a time
        self._delivery = 0  # the messages'
        self._messages: list[_Message] = []  # those still open
        self._found_running: set[str] = set()  # sessions somebody had before anything was launched
        self._launched = False  # nothing is `pending` any more, and the person was told
        self._handler = 0  # the store's `refreshed`, until its first scan is in
        self._facts: dict[str, crashresume.TranscriptFacts] | None = None
        self._added: dict[str, crashresume.Added] = {}  # what each had gained by then
        self._over = False
        self._stopped = False

    # -- its life ----------------------------------------------------------------

    def start(self) -> None:
        plan = self._core.state.get_interruption(self._core.app_id)
        if plan is None:
            self._over = True
            return
        self._plan = plan
        log.warning("interruption (%s): %d session(s) to look at", plan["kind"], len(plan["entries"]))
        store = self._core.store
        if not store.scanned:
            # Without it no session is known, and each would read as gone.
            self._handler = store.connect("refreshed", self._on_refreshed)
        else:
            self._after(self._settle_ms, self._settle)

    def stop(self) -> None:
        """The service is stopping: nothing more is started, and the plan stays
        in the state as it is."""
        self._over = self._stopped = True
        self._cancel()
        source, self._delivery = self._delivery, 0
        if source:
            self._source_remove(source)
        self._forget_store()

    @property
    def over(self) -> bool:
        """Whether there is nothing left for it to do."""
        return self._over

    def _on_refreshed(self, *_args) -> None:
        if self._over or not self._core.store.scanned:
            return  # rows drawn again before the scan is in
        self._forget_store()
        self._after(self._settle_ms, self._settle)

    def _forget_store(self) -> None:
        handler, self._handler = self._handler, 0
        if handler:
            self._core.store.disconnect(handler)

    def _after(self, ms: int, step: Callable[[], None]) -> None:
        self._cancel()

        def due() -> bool:
            self._source = 0
            self._run(step)
            return False

        self._source = self._timeout_add(ms, due)

    def _cancel(self) -> None:
        source, self._source = self._source, 0
        if source:
            self._source_remove(source)

    def _run(self, step: Callable[[], None]) -> None:
        """One step. One that fails as a whole ends the launches: what is still
        `pending` is not known to be startable. A message that is open goes on."""
        if self._over:
            return
        try:
            step()
        except Exception:
            log.exception("resuming the interrupted sessions failed")
            for entry in self._pending():
                self._set(entry, FAILED, "refused")
            self._finish()

    # -- the plan ------------------------------------------------------------------

    def _pending(self) -> list[dict]:
        return [entry for entry in self._plan["entries"] if entry["state"] == PENDING]

    def _set(self, entry: dict, state: str, why: str = "") -> None:
        entry["state"] = state
        entry.pop("why", None)
        if why:
            entry["why"] = why

    def _save(self) -> None:
        """The plan's progress. The state has it in memory whatever the disk
        says, and the next save that goes through writes it."""
        try:
            self._core.state.set_interruption(self._core.app_id, self._plan)
        except Exception as exc:
            log.error("the interruption's plan was not saved (%s)", exc)

    def _setting(self) -> str:
        return self._core._get_setting(crashresume.SETTING)

    def _finish(self) -> None:
        """Nothing is `pending` any more: the person is told. The plan goes once
        no message is open either."""
        self._launched = True
        self._cancel()
        entries = self._plan["entries"]
        for entry in entries:
            log.info("session %s: %s", entry["session"], self._said(entry))
        count = Counter(self._said(entry) for entry in entries)
        summary = ", ".join(f"{n} {said}" for said, n in count.items()) or "nothing to resume"
        log.warning("interruption (%s): done: %s", self._plan["kind"], summary)
        if not self._plan["told"]:
            try:
                self._tell()
            except Exception:
                log.exception("the person could not be told of the interrupted sessions")
            self._plan["told"] = True
            self._save()
        self._end()

    def _end(self) -> None:
        """All of it is done, if it is: the person is told of the messages, and
        the plan goes."""
        if self._over or not self._launched or self._messages:
            return
        self._over = True
        if not self._plan["told_messages"] and any(e.get("message") for e in self._plan["entries"]):
            try:
                self._tell_messages()
            except Exception:
                log.exception("the person could not be told of the messages")
            self._plan["told_messages"] = True
            self._save()
        try:
            self._core.state.set_interruption(self._core.app_id, None)
        except Exception as exc:
            log.error("the interruption's plan was not removed (%s)", exc)

    @staticmethod
    def _said(entry: dict) -> str:
        why = entry.get("why")
        return f"{entry['state']} ({why})" if why else entry["state"]

    # -- telling the person ------------------------------------------------------------

    def _tell(self) -> None:
        """A row for each thing that became of the plan's sessions, or none."""
        kind = self._plan["kind"]
        resumed, stopped, held, left_out = [], [], [], []
        for entry in self._plan["entries"]:
            state, why = entry["state"], entry.get("why")
            if state == RESUMED:
                resumed.append(entry)
            elif state == HELD:
                held.append(entry)
            elif state == SKIPPED and why == "off":
                stopped.append(entry)
            elif state == FAILED or why in NOT_RESUMED_WHYS:
                left_out.append(entry)
        self._say(RESUMED_MSGIDS[kind], resumed)
        self._say(STOPPED_MSGIDS[kind], stopped)
        self._say(HELD_MSGID, held, always=True)
        self._say(NOT_RESUMED_MSGID, left_out)

    def _tell_messages(self) -> None:
        """Who was asked to go on, and who runs again without having been: not one
        whose message the person switched off, nor one that runs no more."""
        asked, not_asked, held = [], [], []
        for entry in self._plan["entries"]:
            message, why = entry.get("message"), entry.get("message_why")
            if message == SENT:
                asked.append(entry)
            elif message == UNSENT and why == "held":
                held.append(entry)
            elif why in ("setting", "ended") or entry["state"] not in (RESUMED, RUNNING):
                continue
            elif message == UNSENT:
                not_asked.append(entry)
        self._say(ASKED_MSGID, asked)
        self._say(NOT_ASKED_MSGID, not_asked)
        self._say(NOT_ASKED_AGAIN_MSGID, held, always=True)

    def _say(self, msgid: str, entries: list[dict], always: bool = False) -> None:
        """The row, of those of *entries* that are there still, if any is."""
        try:
            entries = [entry for entry in entries if not self._none_to_resume(entry)]
            if not entries:
                return
            names = ", ".join(self._name(entry["session"]) for entry in entries[:NAMES_MAX])
            if len(entries) > NAMES_MAX:
                names += ", …"
            self._core._interrupted_notify(msgid, {"n": len(entries), "names": names}, always=always)
        except Exception:
            log.exception("the person could not be told of the interrupted sessions")

    def _name(self, session_id: str) -> str:
        """What the sidebar calls the session, on one line and cut short."""
        store = self._core.store
        name = store.display_name(store.get_session(session_id))
        return " ".join(name.split())[:NAME_MAX].rstrip() or session_id[:8]

    # -- what needs no launch --------------------------------------------------------

    def _settle(self) -> None:
        """The entries that nothing is started for, all at once; then the
        transcripts of the others are read. A session that is none to resume
        any more is that whatever else is so, and so is one that somebody has:
        neither is told of as stopped."""
        if not self._found_now:
            for entry in self._plan["entries"]:
                if entry.get("message") == DUE:
                    self._unsend(entry, "restarted")
        self._drop_those_gone()
        if self._too_old():
            self._leave(self._pending(), "stale")
        elif self._setting() == crashresume.OFF:
            self._leave(self._pending(), "off")  # before the guard: nothing is held back
        else:
            self._hold_back()
        self._save()
        if self._too_old() or self._setting() != crashresume.CONTINUE:
            self._found_running.clear()  # nothing is said to them
        if self._pending() or self._found_running:
            self._read_transcripts()
        else:
            self._finish()

    def _too_old(self) -> bool:
        """Of a plan the last start left: over an hour old, or from later than
        now, the clock having been set back."""
        if self._found_now:
            return False
        return not 0 <= self._clock() - self._plan["found"] <= crashresume.PLAN_STALE_S

    def _drop_those_gone(self) -> None:
        never_sent = []
        for entry in self._pending():
            try:
                if entry.get("unbound") and self._gone(entry):
                    never_sent.append(entry)  # launched, and nothing was ever said to it
                elif not self._put_away(entry) and self._taken(entry):
                    self._found_running.add(entry["session"])
            except Exception:
                log.exception("session %s could not be looked at", entry["session"])
                self._set(entry, FAILED, "refused")
        self._plan["entries"] = [entry for entry in self._plan["entries"] if entry not in never_sent]

    def _hold_back(self) -> None:
        """The loop guard, a machine with no CLI, and the most there may be."""
        core, plan = self._core, self._plan
        plan["entries"] = crashresume.guard(plan["entries"], core.state.get_auto_resumed(), self._clock())
        pending = self._pending()
        if pending and not core.cli_found():
            for entry in pending:
                self._set(entry, FAILED, "no-cli")
            return
        # What an earlier start got to of this plan counts.
        had = sum(self._was_started(e) or e["state"] == RUNNING for e in plan["entries"])
        self._leave(pending[max(0, RESUME_MAX - had):], "cap")

    @staticmethod
    def _was_started(entry: dict) -> bool:
        """Whether the resumer started it, whatever came of it."""
        return entry["state"] == RESUMED or entry.get("why") in ("exited", "no-box")

    def _gone(self, entry: dict) -> bool:
        session = self._core.store.get_session(entry["session"])
        return session is None or not session.has_transcript

    def _none_to_resume(self, entry: dict) -> str:
        """Why the session is none to resume any more, or "": archived, itself
        or with its project, or gone, with no transcript."""
        state = self._core.state
        session = self._core.store.get_session(entry["session"])
        if state.is_archived(entry["session"]) or (
            session is not None and state.is_project_archived(session.project_name)
        ):
            return "archived"
        return "gone" if self._gone(entry) else ""

    def _put_away(self, entry: dict) -> bool:
        """Whether the session is none to resume any more; its entry then says so."""
        why = self._none_to_resume(entry)
        if why:
            self._set(entry, SKIPPED, why)
        return entry["state"] != PENDING

    def _leave(self, entries: list[dict], why: str) -> None:
        for entry in entries:
            self._set(entry, SKIPPED, why)

    # -- the order --------------------------------------------------------------------

    def _read_transcripts(self) -> None:
        """What each session was doing, for the order they are launched in and
        for the message, and what its transcript gained since. A reading that
        takes too long is not waited for: the plan's own order, and nobody is
        told to go on."""
        asked = [
            (entry["session"], self._core.store.get_session(entry["session"]).jsonl_path, entry.get("size"))
            for entry in self._plan["entries"]
            if entry["state"] == PENDING or entry["session"] in self._found_running
        ]
        waiting = True

        def work() -> tuple[dict, dict]:
            facts, added = {}, {}
            for session_id, path, size in asked:
                if self._over or not waiting:
                    break
                try:
                    if (found := crashresume.transcript_facts(path, size)) is not None:
                        facts[session_id] = found
                    if (gained := crashresume.added(path, size)) is not None:
                        added[session_id] = gained
                except Exception:
                    log.exception("the transcript of session %s could not be read", session_id)
            return facts, added

        def landed(read) -> None:
            nonlocal waiting
            if waiting and not self._over:
                waiting = False
                self._cancel()
                self._facts, self._added = read
                self._run(self._launch_in_order)

        def late() -> None:
            nonlocal waiting
            waiting = False
            log.warning("the transcripts took over %d s to read; resuming as listed", FACTS_WAIT_S)
            self._launch_next()

        self._after(int(FACTS_WAIT_S * 1000), late)
        try:
            self._on_thread(work, landed)
        except Exception:
            log.exception("the transcripts could not be read; resuming as listed")
            landed(({}, {}))

    def _launch_in_order(self) -> None:
        """Those that were at work first, then those that waited on background work,
        then the newest; those nothing is known of last."""
        facts = self._facts or {}

        def place(entry: dict) -> tuple:
            known = facts.get(entry["session"])
            if known is None:
                return 3, 0.0
            return 0 if known.working else 1 if known.waiting else 2, -(known.last_at or 0.0)

        for entry in self._pending():
            # One that runs is somebody's still, and settled as that at its turn.
            if self._live(entry["session"]) is None and not self._gone(entry):
                self._opened(entry)
        self._plan["entries"].sort(key=place)
        stamps = self._core.state.get_auto_resumed()
        for entry in self._plan["entries"]:
            if entry["session"] in self._found_running:
                self._owe(entry, stamps)
        self._save()
        self._launch_next()

    # -- the launches -------------------------------------------------------------------

    def _launch_next(self) -> None:
        """The next session that can be started is; with none left the plan is
        done."""
        while pending := self._pending():
            if self._setting() == crashresume.OFF:
                self._leave(pending, "off")
                break
            entry = pending[0]
            stamps = self._core.state.get_auto_resumed()
            asked = False
            try:
                spoken_for = self._put_away(entry) or self._taken(entry) or self._opened(entry)
                if not spoken_for and self._stamp(entry, stamps):
                    asked = True
                    self._launch(entry)
            except Exception:
                log.exception("session %s could not be resumed", entry["session"])
                if entry["state"] == PENDING:
                    self._set(entry, FAILED, "refused")
            if asked and not self._was_started(entry):
                self._unstamp(entry, stamps)
            self._owe(entry, stamps)
            self._save()
            if asked:
                self._watch(entry)
                return
        self._save()
        self._finish()

    def _taken(self, entry: dict) -> bool:
        """Whether somebody has the session already: a window's launch on its
        way, a CLI that runs, or the shell of one they quit since. The look and
        the `ask` after it are one turn of the main loop."""
        if self._live(entry["session"]) is None:
            return False
        self._set(entry, RUNNING)
        return True

    def _opened(self, entry: dict) -> bool:
        """Whether somebody had the session since and ended it: it does not run
        (`_taken`), and a CLI has resumed it, by what its transcript had gained
        when that was read, or by its being longer now. Where it was not read,
        longer than it was at the start is all there is to go by."""
        added = self._added.get(entry["session"])
        known = entry.get("size") if added is None else added.length
        path = self._core.store.get_session(entry["session"]).jsonl_path
        try:
            opened = (added is not None and added.resumed) or (
                known is not None and os.stat(path).st_size > known
            )
        except (OSError, TypeError):
            return False
        if opened:
            self._set(entry, SKIPPED, "opened")
        return opened

    def _stamp(self, entry: dict, before: dict[str, float]) -> bool:
        """The loop guard's stamp, on the disk before anything is started: it is
        all there is between a crash and a loop of them. With none written the
        session stays stopped. *before* is the stamps without it."""
        if self._stamped(entry, before):
            return True
        self._set(entry, FAILED, "unsaved")
        return False

    def _stamped(self, entry: dict, before: dict[str, float]) -> bool:
        try:
            self._core.state.set_auto_resumed({**before, entry["session"]: self._clock()})
            return True
        except OSError as exc:
            log.error("session %s is left alone: its stamp was not saved (%s)", entry["session"], exc)
        self._unstamp(entry, before)
        return False

    def _unstamp(self, entry: dict, before: dict[str, float]) -> None:
        """Nothing was done to it, so the next interruption does not hold it. When
        that can't be written the stamp is on the disk until the next save."""
        try:
            self._core.state.set_auto_resumed(before)
        except OSError as exc:
            log.error("session %s: its stamp was not taken back (%s)", entry["session"], exc)

    def _launch(self, entry: dict) -> None:
        core, session_id = self._core, entry["session"]
        request = core.resume_request(session_id)
        if request is None:
            self._set(entry, SKIPPED, "gone")
            return
        reply = core.ask(request)
        if reply.get("ok"):
            self._set(entry, RESUMED)
            log.info("session %s: resumed on pty %s", session_id, reply.get("pty"))
            if request.get("sandbox"):
                record = core.sessions.get(reply.get("pty"))
                core._session_starter().require_box(record, lambda: self._no_box(entry, record))
        elif reply.get("msgid") == ALREADY_RUNNING_MSGID:
            self._set(entry, RUNNING)
        else:
            log.warning("session %s was not resumed: %s", session_id, reply.get("msgid"))
            self._set(entry, FAILED, "refused")

    def _no_box(self, entry: dict, record) -> None:
        """No sandbox could be made for it, and the pty of *record* was ended
        (`require_box`), perhaps long after its launch, when the person was told
        that it was resumed: then they are told again. Nothing of the session's
        when a client has replaced that pty since."""
        if self._live(entry["session"]) not in (None, record):
            return
        log.warning("session %s: no sandbox could be made, so it was ended", entry["session"])
        told = self._plan["told"] and entry["state"] == RESUMED
        self._set(entry, FAILED, "no-box")
        if entry.get("message") == DUE and not self._stopped:
            self._unsend(entry, "no-box")
            self._messages = [message for message in self._messages if message.entry is not entry]
        if not self._over:
            self._save()
        if told and not self._stopped:
            self._say(NOT_RESUMED_MSGID, [entry])
        self._end()

    def _watch(self, entry: dict) -> None:
        """Until this one's CLI is up, or it failed, or it has had its time; and
        never less than the stagger."""
        waited = 0
        seen = False

        def look() -> None:
            nonlocal waited, seen
            waited += POLL_MS
            if not seen:
                try:
                    seen = self._is_seen(entry)
                except Exception:
                    log.exception("session %s could not be looked at", entry["session"])
                    seen = True
                if not seen and waited >= LAUNCH_WAIT_S * 1000:
                    log.warning("session %s: its CLI is not up after %d s", entry["session"], LAUNCH_WAIT_S)
                    seen = True
            if seen and waited >= self._stagger_ms:
                self._launch_next()
            else:
                self._after(POLL_MS, look)

        self._after(POLL_MS, look)

    def _is_seen(self, entry: dict) -> bool:
        """Whether there is no more to wait for of a launch: its CLI has been
        seen up, inside its box if it has one, or it is over."""
        if entry["state"] != RESUMED:
            return True
        record = self._live(entry["session"])
        if record is None:
            self._set(entry, FAILED, "exited")
            self._save()
            return True
        if self._core.state.is_sandboxed(entry["session"]) and not record.session.sandboxed:
            return False  # `require_box` is about to end it
        return record.cli_ever_ran

    # -- the messages ----------------------------------------------------------------------

    def _owe(self, entry: dict, stamps: dict[str, float]) -> None:
        """The entry has just been settled. One that runs again and was at work, or
        waiting on background work, when it went down is owed the message, unless
        that was long ago. One that somebody else started had no look from the loop
        guard yet: *stamps* is what it goes by, without one of a launch that came to
        nothing. In a plan an earlier start left, one that ran before this start did
        anything gets none: no service saw what was typed into it."""
        if entry["state"] not in (RESUMED, RUNNING) or entry.get("message"):
            return
        facts = (self._facts or {}).get(entry["session"])
        if facts is None or facts.last_at is None or not (facts.working or facts.waiting > 0):
            return
        if self._clock() - facts.last_at > crashresume.CONTINUE_MAX_AGE_S:
            return
        if self._setting() != crashresume.CONTINUE:
            return
        if entry["session"] in self._found_running and not self._found_now:
            self._unsend(entry, "restarted")
            return
        if entry["state"] == RUNNING and crashresume.too_soon(stamps.get(entry["session"]), self._clock()):
            self._unsend(entry, "held")
            return
        entry["message"] = DUE
        self._messages.append(_Message(entry))
        if not self._delivery:
            self._delivery = self._timeout_add(MESSAGE_POLL_MS, self._deliver)

    def _deliver(self) -> bool:
        """One look at each message that is open."""
        for message in list(self._messages):
            message.waited += MESSAGE_POLL_MS
            due = message.entry["message"] == DUE
            self._see_to(message, self._try_to_send if due else self._look_if_taken)
        self._end()
        if self._messages and not self._over:
            return True
        self._delivery = 0
        return False

    def _see_to(self, message: _Message, step: Callable, *args) -> None:
        try:
            step(message, *args)
        except Exception:
            log.exception("session %s: its message could not be seen to", message.entry["session"])
            if message not in self._messages:
                return
            if message.entry["message"] == DUE:
                self._close(message, "not-ready")
            elif step == self._look_if_taken:
                self._messages.remove(message)

    def _try_to_send(self, message: _Message, added: crashresume.Added | None = None) -> None:
        """Type it, wait, or let it be: the first rule that holds. *added* is what
        `crashresume.added` said of the transcript, once that has been read."""
        entry = message.entry
        if self._setting() != crashresume.CONTINUE:
            self._close(message, "setting")
            return
        record = self._live(entry["session"])
        if record is None or not record.session.host.alive() or entry["state"] not in (RESUMED, RUNNING):
            self._close(message, "ended")
            return
        session = record.session
        if message.pty != record.pty_id:
            message.pty, message.free = record.pty_id, 0  # a client's, in place of ours
        if session.launch_pending:
            message.free = 0  # whether it has its box is not known before (`require_box`)
        elif self._core.state.is_sandboxed(entry["session"]) and not session.sandboxed:
            self._close(message, "no-box")
            return
        elif session.turn_seen or session.pty.had_input() or record.composing or session.closing:
            self._close(message, "somebody")
            return
        elif session.turn_pending() or not session.takes_prompt():
            message.free = 0
        elif added is None:
            message.free += 1
        if message.free >= READY_POLLS and not message.reading and self._is_untouched(message, added):
            self._send(message, session)
        elif message.entry["message"] == DUE and message.waited >= MESSAGE_HOLD_S * 1000:
            self._close(message, "not-ready")

    def _is_untouched(self, message: _Message, added: crashresume.Added | None) -> bool:
        """Whether nobody had the session since it went down, by its transcript,
        as of this turn of the main loop. One that has grown is read on a thread
        first; the answer is good for the length it was read at, and one that grew
        again is waited for anew. Somebody's closes the message, and so does one
        that can't be read."""
        entry = message.entry
        session = self._core.store.get_session(entry["session"])
        try:
            length = os.stat(session.jsonl_path).st_size
        except (AttributeError, TypeError, OSError):
            self._close(message, "somebody")
            return False
        if length <= entry["size"]:
            return True
        if added is None:
            self._read_added(message, session.jsonl_path)
            return False
        if added.somebodys:
            self._close(message, "somebody")
            return False
        if added.length != length:
            message.free = 0
        return added.length == length

    def _read_added(self, message: _Message, path) -> None:
        def landed(added) -> None:
            message.reading = False
            if self._over or message not in self._messages:
                return
            if added is None:
                added = crashresume.Added(0, True, True)  # it can't be read
            self._see_to(message, self._try_to_send, added)
            self._end()

        message.reading = True
        size = message.entry["size"]
        self._on_thread(lambda: crashresume.added(path, size), landed)

    def _send(self, message: _Message, session) -> None:
        """The loop guard's stamp, for one that no launch of ours stamped; then
        `sent`, on the disk: a service that dies in between has not typed it, and
        the next one never does. Without either nothing is typed."""
        entry, plan = message.entry, self._plan
        text = crashresume.message(plan["kind"], self._facts[entry["session"]], self._clock())
        stamps = self._core.state.get_auto_resumed() if entry["state"] == RUNNING else None
        if stamps is not None and not self._stamped(entry, stamps):
            self._close(message, "unsaved")
            return
        entry["message"] = SENT
        try:
            self._core.state.set_interruption(self._core.app_id, plan)
        except Exception as exc:
            log.error("session %s is not asked to go on: that was not saved (%s)", entry["session"], exc)
            self._close(message, "unsaved")
            if stamps is not None:
                self._unstamp(entry, stamps)
            return
        message.waited = 0
        log.info("session %s: asked to go on", entry["session"])
        session.inject_prompt_unfocused(text)

    def _look_if_taken(self, message: _Message) -> None:
        """A turn says that it was read as a prompt. With none it may have gone
        into a dialog, and the person is told that nobody was asked."""
        record = self._live(message.entry["session"])
        if record is not None and record.session.turn_seen:
            self._messages.remove(message)
        elif message.waited >= self._taken_wait_ms:
            self._close(message, "not-taken")

    def _close(self, message: _Message, why: str) -> None:
        self._messages.remove(message)
        self._unsend(message.entry, why)
        self._save()

    @staticmethod
    def _unsend(entry: dict, why: str) -> None:
        entry["message"], entry["message_why"] = UNSENT, why
        log.info("session %s: not asked to go on (%s)", entry["session"], why)

    # -- the session's record --------------------------------------------------------------

    def _live(self, session_id: str):
        """The session's `SessionRecord` as of now, whoever started it: a client
        that opened it in the meantime may have replaced the pty. The newest, a
        replaced one being there until its processes have gone."""
        core = self._core
        records = [
            record for record in core.sessions.values()
            if record.session.session_id == session_id
            and record.pty_id in core.ptys.ptys
            and not record.session.fork
        ]
        return max(records, key=lambda record: record.pty_id, default=None)
