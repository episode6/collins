# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""Which sessions an interruption took: the record, the classifier, the plan.

When the machine goes down, or the processes that hold the sessions are
killed, the next service finds rows in the pty table that the keeper has no
pty for. This module says from those rows, and from what the last service
wrote of its own run, whether that was an interruption, of which kind, and
which sessions it took (``~/specs/collins/resume-after-crash.md``). Pure: no
GTK, no GLib, nothing of Collins imported; `ServiceCore.adopt_ptys` feeds it,
`AppState` keeps what it makes and `service/resumer.py` works through the plan,
in the order `transcript_facts` gives it.

Three keys of ``state.json``, all the service's alone:

- ``service_runs``: ``{<app id>: run}``, the last service run of each app id:
  ``boot`` (the machine's boot id), ``started``, ``stopped`` (0 until its stop
  sequence begins), ``keeper`` (``[pid, start ticks]``, None with none) and
  ``ended``, the sessions its own stop ended because no keeper held them.
- ``interruptions``: ``{<app id>: plan}`` (`new_plan`), written before the
  dead rows go, so that a service that dies in between loses nothing.
- ``auto_resumed``: ``{<session id>: when}``, the loop guard's stamps.

The kinds, and what each means: ``reboot``, the machine was shut down or
restarted; ``crash``, the machine went down without warning (a crash, a reset
or a power loss); ``killed``, the processes that ran the sessions were killed.

A service that crashes or restarts by itself is no interruption: the keeper
holds the ptys and the next service adopts them. Known and accepted
misreadings of the rest:

- Both units stopped by hand, or a logout without lingering, within one boot:
  no interruption, so nothing is resumed.
- The service stopped, the keeper then stopped by hand, the machine then
  rebooted before any service ran: ``reboot``, so sessions the person had
  ended come back, idle. Nothing on disk tells this from a reboot.
- The same of a service with no keeper (``COLLINS_KEEPER=none``) that was
  stopped by hand, the machine then rebooted before any service ran: the
  sessions that stop ended come back.
- ``systemctl --user restart collins-keeper.service`` with no service
  running: ``killed``.
- A shutdown with no systemd unit: the service and the keeper are signalled
  together, and the rows of the sessions whose exit the service saw first are
  gone, so those sessions are not resumed.
- A fork that wears its origin's id (a CLI with no ``--session-id``), started by
  a service from before the row said ``fork`` and adopted by this one: its row
  gains ``cli`` under the origin's id, and an interruption resumes the origin.

Everything read back from ``state.json`` is foreign content (`clean_plan`,
`clean_service_run`, `clean_auto_resumed`), and what cannot be read makes the
feature inert, never wrong.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone

log = logging.getLogger(__name__)

BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"

# The kinds of an interruption (`classify`).
REBOOT = "reboot"
CRASH = "crash"
KILLED = "killed"
KINDS = (REBOOT, CRASH, KILLED)

# What the start found of the keeper (`keeper_word`).
KEEPER_SAME = "same"  # the one the last run recorded
KEEPER_REPLACED = "replaced"  # one was already answering, and it is another
KEEPER_STARTED_STALE = "started-stale"  # started here; the last one left its pid file, so was killed
KEEPER_STARTED_CLEAN = "started-clean"  # started here; the last one ended in order, or never was
KEEPER_NONE = "none"  # none is attached

# The setting, and what a start does with the sessions an interruption took:
# nothing, resume them, or resume them and tell those that were working, or waiting
# on background work, to go on (`message`).
SETTING = "resume_interrupted_sessions"
OFF = "off"
REOPEN = "reopen"
CONTINUE = "continue"
MODES = (OFF, REOPEN, CONTINUE)

# A session resumed by itself less than this ago is left stopped when it goes
# down again: it may be what takes the machine down.
LOOP_WINDOW_S = 3 * 3600
# How many sessions a plan holds, and how many stamps the loop guard keeps.
PLAN_MAX = 64
AUTO_RESUMED_MAX = 256
# How old a plan left unfinished may be for anything of it to be started or sent.
PLAN_STALE_S = 3600
# A session whose transcript ends longer ago than this is resumed and told nothing.
CONTINUE_MAX_AGE_S = 24 * 3600

# A plan's entries: their states, and why one is in the two that say so.
PENDING = "pending"
RESUMED = "resumed"
RUNNING = "running"  # it already ran when its turn came
HELD = "held"  # the loop guard
SKIPPED = "skipped"
FAILED = "failed"
STATES = (PENDING, RESUMED, RUNNING, HELD, SKIPPED, FAILED)
WHYS: Mapping[str, tuple[str, ...]] = {
    # "opened": somebody has resumed it since and ended it.
    SKIPPED: ("off", "archived", "gone", "agent", "cap", "stale", "opened"),
    # "unsaved": its loop guard stamp could not be written, so it was not started.
    FAILED: ("refused", "no-cli", "no-box", "exited", "unsaved"),
}
# An entry's message, once it is owed one. `SENT` is on the disk before a word is
# typed, so it says that the message may have been: it is never typed again.
DUE = "due"
SENT = "sent"
UNSENT = "unsent"
MESSAGES = (DUE, SENT, UNSENT)
# And why one was not sent. "not-taken": it was typed, and no turn began. "unsaved":
# `SENT` could not be written. "restarted": owed by an earlier start. "setting": no
# longer `continue`. "held": the loop guard's, for one that somebody else started.
MESSAGE_WHYS = (
    "ended", "no-box", "somebody", "not-ready", "not-taken", "unsaved", "restarted", "setting", "held",
)

_UUID_RE = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
_BOOT_MAX = 64


def boot_id() -> str:
    """This boot of the machine: a UUID that is new at every boot and the
    same across a suspend. ``COLLINS_BOOT_ID`` in its place for a test or a
    check; "" where it can't be read, which makes `classify` answer None."""
    override = os.environ.get("COLLINS_BOOT_ID")
    if override:
        return override
    try:
        with open(BOOT_ID_FILE, encoding="ascii") as fh:
            return fh.read().strip()
    except (OSError, ValueError):
        return ""


# ---- the classifier -------------------------------------------------------------------


def keeper_word(before: list[int] | None, attached: list[int] | None, found: bool, stale: bool) -> str:
    """What a start that is connected to a keeper found of it (one with none
    says `KEEPER_NONE`). *before* is the keeper the last run recorded and
    *attached* this one, each ``[pid, start ticks]``, None where that could not
    be read; *found*: it was already answering, so was not started here;
    *stale*: before one was looked for, a pid file was there that named no live
    keeper."""
    if not found:
        return KEEPER_STARTED_STALE if stale else KEEPER_STARTED_CLEAN
    if attached is None or attached == before:
        return KEEPER_SAME  # one that can't be named is not called another
    return KEEPER_REPLACED


def classify(prev: Mapping | None, boot: str, keeper: str) -> str | None:
    """The kind of interruption between the last run *prev* (its cleaned
    `service_runs` entry, None with none) and this start, on boot *boot* with
    *keeper* found (`keeper_word`'s); None when there was none, or when it
    can't be told. The first rule that matches."""
    if prev is None or not prev.get("boot") or not boot:
        return None
    if prev["boot"] != boot:
        return REBOOT if prev.get("stopped") else CRASH
    if keeper in (KEEPER_REPLACED, KEEPER_STARTED_STALE):
        return KILLED
    if keeper == KEEPER_NONE:
        return None if prev.get("stopped") else KILLED
    return None


# ---- the plan -------------------------------------------------------------------------


def _is_uuid(value: object) -> bool:
    return isinstance(value, str) and _UUID_RE.fullmatch(value) is not None


def _is_time(value: object) -> bool:
    return (
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and math.isfinite(value) and value >= 0
    )


def _is_whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _uuids(value: object) -> list[str]:
    """The ids of a list, each once and `PLAN_MAX` at most; none of anything
    else."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(item for item in value if _is_uuid(item)))[:PLAN_MAX]


def _capped(entries: list[dict]) -> list[dict]:
    if len(entries) > PLAN_MAX:
        over = len(entries) - PLAN_MAX
        log.warning("an interruption took %d sessions; the last %d are left out", len(entries), over)
    return entries[:PLAN_MAX]


def candidates(
    lost_rows: Mapping[int, Mapping],
    resume_ids: Iterable[str],
    size_of: Callable[[str, str], int | None],
) -> list[dict]:
    """The plan's entries, one per session: those of *lost_rows* (pty id ->
    the pty table's row) whose CLI ran, in pty id order, then those of
    *resume_ids* (the run's ``ended``). *size_of* is asked for the length in
    bytes of a session's transcript, by its id and the folder it ran in ("" when
    that is not known), None for no file: whatever is written past it came after
    the interruption."""
    entries: list[dict] = []
    known: set[str] = set()

    def add(session: str, cwd: str, **more) -> None:
        if session in known:
            return
        known.add(session)
        entry = {"session": session, "state": PENDING, **more}
        if entry["state"] == PENDING:
            size = size_of(session, cwd)
            if size is not None:
                entry["size"] = size
        entries.append(entry)

    for pty_id in sorted(lost_rows):
        row = lost_rows[pty_id]
        if row.get("kind") == "shell" or row.get("cli") is not True:
            continue
        if row.get("unrecorded") or row.get("fork"):
            continue  # what ran is not known, or the id is the origin's and not its own
        cwd = row.get("cwd") if isinstance(row.get("cwd"), str) else ""
        if _is_uuid(row.get("session")):
            if row.get("attached") is True:
                # The CLI's own daemon ran it: not this feature's to resume.
                add(row["session"], cwd, state=SKIPPED, why="agent")
            else:
                add(row["session"], cwd)
        elif _is_uuid(row.get("minted")):
            # Launched under this id and not bound yet: it may have no
            # transcript, and then nothing was ever sent to it.
            add(row["minted"], cwd, unbound=True)
    for session in resume_ids:
        if _is_uuid(session):
            add(session, "")
    return _capped(entries)


def new_plan(kind: str, entries: list[dict], prev: Mapping, now: float, left: Mapping | None = None) -> dict:
    """The plan of the interruption found at *now*, after the run *prev*.
    *left* is one the last start did not finish: its sessions that were never
    launched and are not among *entries* go on in this one."""
    known = {entry["session"] for entry in entries}
    waiting = [
        dict(entry) for entry in (left or {}).get("entries", ())
        if entry["state"] == PENDING and entry["session"] not in known
    ]
    return {
        "kind": kind,
        "found": now,
        "down": prev.get("stopped") or 0,
        "last_up": prev.get("started") or 0,
        "entries": _capped([*entries, *waiting]),
        "told": False,
        "told_messages": False,
    }


def too_soon(stamp: float | None, now: float) -> bool:
    """Whether Collins acted on the session by itself so recently (*stamp*, None
    for never) that it does not again."""
    return stamp is not None and abs(now - stamp) < LOOP_WINDOW_S


def guard(entries: Iterable[Mapping], auto_resumed: Mapping[str, float], now: float) -> list[dict]:
    """The loop guard: *entries* with each `pending` one that was resumed by
    itself less than `LOOP_WINDOW_S` from *now* made `held`. The stamps are
    left as they are, so a session stays held until the window has passed since
    its one automatic resume."""
    out = []
    for entry in entries:
        entry = dict(entry)
        if entry["state"] == PENDING and too_soon(auto_resumed.get(entry["session"]), now):
            entry["state"] = HELD
        out.append(entry)
    return out


# ---- the cleaners ---------------------------------------------------------------------


def _clean_entry(raw: object) -> dict | None:
    if not isinstance(raw, dict) or not _is_uuid(raw.get("session")) or raw.get("state") not in STATES:
        return None
    entry: dict = {"session": raw["session"], "state": raw["state"]}
    if entry["state"] in WHYS:
        if raw.get("why") not in WHYS[entry["state"]]:
            return None
        entry["why"] = raw["why"]
    if raw.get("unbound") is True:
        entry["unbound"] = True
    if _is_whole(raw.get("size")):  # none: resumed all the same, and never sent a message
        entry["size"] = raw["size"]
    if raw.get("message") is not None:
        if raw["message"] not in MESSAGES:
            return None
        entry["message"] = raw["message"]
        if raw["message"] == "unsent" and raw.get("message_why") in MESSAGE_WHYS:
            entry["message_why"] = raw["message_why"]
    return entry


def clean_plan(raw: object) -> dict | None:
    """A plan as the file gave it, None for one that is no plan (or whose
    entries are none); an entry that does not fit is dropped alone."""
    if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
        return None
    if not all(_is_time(raw.get(key)) for key in ("found", "down", "last_up")):
        return None
    listed = raw.get("entries")
    if not isinstance(listed, list) or len(listed) > PLAN_MAX:
        return None
    entries: dict[str, dict] = {}
    for item in listed:
        entry = _clean_entry(item)
        if entry is not None:
            entries.setdefault(entry["session"], entry)
    if not entries:
        return None
    return {
        "kind": raw["kind"],
        "found": raw["found"],
        "down": raw["down"],
        "last_up": raw["last_up"],
        "entries": list(entries.values()),
        "told": raw.get("told") is True,
        "told_messages": raw.get("told_messages") is True,
    }


def clean_service_run(raw: object) -> dict | None:
    """One app id's `service_runs` entry as the file gave it, None for one
    that does not fit: `classify` then finds no interruption."""
    if not isinstance(raw, dict):
        return None
    boot, keeper = raw.get("boot"), raw.get("keeper")
    if not isinstance(boot, str) or len(boot) > _BOOT_MAX or not boot.isprintable():
        return None
    if not _is_time(raw.get("started")) or not _is_time(raw.get("stopped")):
        return None
    if keeper is not None and not (
        isinstance(keeper, list) and len(keeper) == 2 and all(_is_whole(n) for n in keeper)
    ):
        return None
    return {
        "boot": boot,
        "started": raw["started"],
        "stopped": raw["stopped"],
        "keeper": list(keeper) if keeper is not None else None,
        "ended": _uuids(raw.get("ended")),
    }


def clean_auto_resumed(raw: object, now: float | None = None) -> dict[str, float]:
    """The loop guard's stamps as the file gave them, the newest
    `AUTO_RESUMED_MAX`; with *now*, without those the guard no longer asks
    for."""
    if not isinstance(raw, dict):
        return {}
    stamps = {k: v for k, v in raw.items() if _is_uuid(k) and _is_time(v)}
    if now is not None:
        stamps = {k: v for k, v in stamps.items() if abs(now - v) < LOOP_WINDOW_S}
    newest = set(sorted(stamps, key=stamps.__getitem__, reverse=True)[:AUTO_RESUMED_MAX])
    return {k: v for k, v in stamps.items() if k in newest}


# ---- the transcript, as the interruption left it --------------------------------------


# A line longer than this is passed over, so that a reading takes constant memory.
_LINE_MAX = 16 * 1024 * 1024
# What the CLI writes for the person who interrupts a turn, which ends it with no
# `turn_duration`; and the "model" of what it writes in the agent's place.
_INTERRUPTED = "[Request interrupted by user"
_SYNTHETIC = "<synthetic>"
_TURN_ORIGINS = ("human", "task_notification")
# How much a transcript may have grown for what was added to be read.
TAIL_MAX = 256 * 1024
# The background tasks a transcript speaks of: how many open ones are counted, and
# how a notification names the one it is about.
_TASKS_MAX = 4096
_TASK_ID_MAX = 64
_TASK_ID_RE = re.compile(rf"<task-id>([^<]{{1,{_TASK_ID_MAX}}})</task-id>")
_STATUS_RE = re.compile(r"<status>([^<]*)</status>")
# How the summary ends of a subagent that is still there, and of a task that died with
# the CLI ("was stopped by the user" and the like are a task that was over before).
_STILL_WAITING = "is waiting on its own background work"
_DIED = " was stopped"


@dataclass(frozen=True)
class TranscriptFacts:
    """What a transcript said when its session went down."""

    working: bool  # a turn was open: started by somebody, or written in by the agent
    waiting: int = 0  # background tasks that had not reported back (`_Tasks`)
    last_at: float | None = None  # when its last record was written


def transcript_facts(path: str | os.PathLike | None, size: int | None) -> TranscriptFacts | None:
    """What the first *size* bytes of the transcript at *path* say of the
    session (`TranscriptFacts`): the length it had at the start that found the
    interruption, so that nothing the resumed CLI or a person writes counts.
    None with no *size*, for a file that can't be read, and for one that is
    shorter now. Every way `working` can be wrong is toward False."""
    if path is None or size is None:
        return None
    working = False
    last_at = None
    tasks = _Tasks()
    try:
        with open(path, "rb") as fh:
            if os.fstat(fh.fileno()).st_size < size:
                return None
            for record in _records(fh, size):
                if record.get("isSidechain"):
                    continue
                working = _working_after(record, working)
                tasks.read(record)
                stamp = _epoch(record.get("timestamp"))
                last_at = last_at if stamp is None else stamp
    except OSError:
        return None
    return TranscriptFacts(working=working, waiting=len(tasks.open), last_at=last_at)


class _Tasks:
    """The background commands and subagents that a transcript started and that had
    not reported back, by the shapes Claude Code 2.1.358 writes (spec §2.6, §3.8.2). A
    record of another shape counts nothing. A miss among the starts is one message
    fewer; one among the ends sends a message to a session that had lost nothing, so
    every way a task ends is read, and a notification in words that are not known ends
    its task."""

    def __init__(self) -> None:
        self.open: dict[str, None] = {}  # their ids, the oldest first

    def read(self, record: Mapping) -> None:
        kind = record.get("type")
        if kind == "user":
            result = record.get("toolUseResult")
            if isinstance(result, dict):
                if (started := self._started(result)) is not None:
                    self.open.pop(started, None)
                    self.open[started] = None
                    if len(self.open) > _TASKS_MAX:
                        del self.open[next(iter(self.open))]
                stopped = result.get("task_id")  # by the agent, with TaskStop
                if isinstance(stopped, str) and "task_type" in result:
                    self.open.pop(stopped, None)
            message = record.get("message")
            if isinstance(message, dict) and (
                _is_task_notification(record) or record.get("turnOrigin") == "task_notification"
            ):
                self._notified(_text(message.get("content")))
        elif kind == "attachment":  # it came during a turn
            attachment = record.get("attachment")
            if (
                isinstance(attachment, dict) and attachment.get("type") == "queued_command"
                and attachment.get("commandMode") == "task-notification"
            ):
                self._notified(_text(attachment.get("prompt")))
        elif kind == "queue-operation" and record.get("operation") == "enqueue":
            content = record.get("content")
            if isinstance(content, str):
                self._notified(content)

    @staticmethod
    def _started(result: Mapping) -> str | None:
        task = result.get("backgroundTaskId")  # a command
        if not task and result.get("status") == "async_launched":
            task = result.get("agentId")  # a subagent
        return task if isinstance(task, str) and 0 < len(task) <= _TASK_ID_MAX else None

    def _notified(self, text: str) -> None:
        if self._ends(text):
            for task in _TASK_ID_RE.findall(text):
                self.open.pop(task, None)

    @staticmethod
    def _ends(text: str) -> bool:
        """Whether the notification says that its task is over. The status is read
        before the summary and the summary by its end: it quotes the command, which
        may hold any words."""
        head, _, rest = text.partition("<summary>")
        status = _STATUS_RE.search(head)
        if status is None:
            return False  # an event of a Monitor's, which runs on
        summary = rest.partition("</summary>")[0]
        if summary.endswith(_STILL_WAITING):
            return False
        # The CLI writes this for a task as both go down: the very one that was lost.
        return not (status[1] == "killed" and summary.endswith(_DIED))


@dataclass(frozen=True)
class Added:
    """What a transcript gained since the interruption."""

    length: int  # how long it was when it was read
    somebodys: bool  # somebody had the session: no message goes behind that
    resumed: bool  # a CLI resumed it, whoever did and whatever for


def added(path: str | os.PathLike | None, size: int | None) -> Added | None:
    """What was written to the transcript past its first *size* bytes; None with
    no *size* and for a file that can't be read.

    Not all of it is somebody's. A CLI that is hung up on writes for half a second
    more, a result for the call it cut and a `queue-operation` for each background
    task, and a service that is started again at once has *size* from before that:
    those lines say nothing. One that resumes the session with nothing said to it
    writes no word of a conversation but the note on a task it lost: that says
    `resumed` alone. Any other word is somebody's, and so is more than `TAIL_MAX`."""
    if path is None or size is None:
        return None
    try:
        with open(path, "rb") as fh:
            length = os.fstat(fh.fileno()).st_size
            if length - size > TAIL_MAX:
                return Added(length, True, True)
            fh.seek(size)
            said = [record for record in _records(fh, length - size) if _is_said(record)]
    except OSError:
        return None
    return Added(length, not all(map(_is_lost_task_note, said)), bool(said))


def _is_said(record: Mapping) -> bool:
    """Whether the line is a word of the conversation that no dying CLI writes."""
    if record.get("isSidechain") is True:
        return False
    if record.get("type") != "user":
        return record.get("type") == "assistant"
    message = record.get("message")
    return not (isinstance(message, dict) and _has_tool_result(message.get("content")))


def _is_lost_task_note(record: Mapping) -> bool:
    return record["type"] == "user" and _is_task_notification(record) and "turnOrigin" not in record


def _is_task_notification(record: Mapping) -> bool:
    origin = record.get("origin")
    return isinstance(origin, dict) and origin.get("kind") == "task-notification"


def _records(fh, size: int) -> Iterable[dict]:
    """The JSON objects on the lines of the first *size* bytes of *fh*; what is
    none is passed over, the last line cut short by a crash among it."""
    left = size
    whole = True  # the line is read from its start
    while left > 0:
        piece = fh.readline(min(left, _LINE_MAX))
        if not piece:
            return
        left -= len(piece)
        ends = piece.endswith(b"\n") or left <= 0
        if whole and ends:
            try:
                record = json.loads(piece)
            except (ValueError, RecursionError):
                record = None
            if isinstance(record, dict):
                yield record
        whole = ends


def _working_after(record: Mapping, working: bool) -> bool:
    """Whether the session is at work after *record*, when it was *working*
    before it. A note the CLI writes by itself starts nothing."""
    kind = record.get("type")
    message = record.get("message")
    message = message if isinstance(message, dict) else {}
    if kind == "system":
        return False if record.get("subtype") == "turn_duration" else working
    if kind == "assistant":
        return message.get("model") != _SYNTHETIC
    if kind != "user" or record.get("isMeta"):
        return working
    content = message.get("content")
    if not isinstance(content, (str, list)) or _has_tool_result(content):
        return working
    if _text(content).startswith(_INTERRUPTED):
        return False
    if record.get("isCompactSummary"):
        return working
    return True if record.get("turnOrigin") in _TURN_ORIGINS else working


def _has_tool_result(content: object) -> bool:
    return isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") == "tool_result" for block in content
    )


def _text(content: object) -> str:
    """What a message's content says: a string, or the text blocks of a list."""
    if isinstance(content, str):
        return content
    blocks = content if isinstance(content, list) else []
    return " ".join(
        block["text"] for block in blocks if isinstance(block, dict) and isinstance(block.get("text"), str)
    )


def _epoch(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        # A trailing "Z" is not read before Python 3.11.
        when = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


# ---- the message ----------------------------------------------------------------------

_WHAT = {
    REBOOT: "the machine was shut down or restarted",
    CRASH: "the machine went down without warning (a crash, a reset or a power loss)",
    KILLED: "the processes that ran it were killed",
}
_MESSAGE = """\
[Collins] This session was interrupted: {what}. Collins restarted it by itself, and this \
message was typed by Collins, not by a person. The last thing recorded in this conversation \
is from {last}; it is now {now}.

What that means:
- Everything this session had running was stopped: commands and watchers started in the \
background, dev servers, emulators, and anything it was waiting for. If Claude Code noted \
above that a background task did not finish, that is one of them; a background agent among \
them can be resumed the way its note says. Files under /tmp may be gone too.
- The last moments before the interruption may be missing from this conversation. A command \
may have finished, or a tool call may have been made, without being recorded here.
- So look at the real state first (git status and log, the pull request and its checks, \
anything that was deployed, published or sent), and do not repeat an action that already \
happened.
- A login may need the person: if gh or another tool says it is not logged in, stop and say \
so; do not work around it.

{go_on}"""
_GO_ON = "Then pick up where you left off."
_GO_ON_WAITING = """\
You had finished your turn and were waiting for background work that had not reported back \
({n}, by Collins' count). It was stopped with everything else and will not report. Check \
whether each had finished, start again what is still needed, and then pick up where you left \
off."""


def message(kind: str, facts: TranscriptFacts, now: float) -> str:
    """What a session that was at work, or had ended its turn to wait on background
    work, is told once it runs again. Read by the model, so in English and never
    translated. It says what happened and what to look at first, and puts no limit
    on what the agent does next."""
    waited = not facts.working and facts.waiting > 0
    go_on = _GO_ON_WAITING.format(n=facts.waiting) if waited else _GO_ON
    return _MESSAGE.format(what=_WHAT[kind], last=_when(facts.last_at), now=_when(now), go_on=go_on)


def _when(moment: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(moment))
