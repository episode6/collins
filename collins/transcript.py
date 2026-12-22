# Modified from the original agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
# fork. Last modified: 2026-12-22. Full change history: git log for this file.

"""Read what a session is doing by tailing its JSONL transcript.

Five things come out of the same pass, which is what makes it cheap: the files
the agent has written (see ``_TOUCH_TOOLS``), the ``pr-link`` records Claude
Code writes when a session opens or touches a pull request (see prstatus), the
model that answered the last turn (see ``model``), the session's current
permission mode (see ``permission_mode``), and the images the conversation
named (see ``attachments``).
Every distinct PR is kept, not just the last one — a session that opens three of
them has three to show — in the order they first appear, which is the order they
were opened.

Tailing is incremental (byte offset) so it stays cheap on large, actively-written
transcripts. It is also retroactive for free: a transcript is always read from
byte 0, so a session opened today gives up every image it has ever mentioned on
the first poll and only the new ones after that.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from . import attachrecords
from .attachrecords import Attachment
from .prstatus import PullRequest, parse_pr_link

# Write-tools whose input names the file they touch, and the input key that
# carries it. This is what feeds the editor panel's "agent files" list — reads
# are deliberately absent (a session Reads far more than it changes, and the
# list is for "look at what the agent just wrote").
_TOUCH_TOOLS = {
    "Edit": "file_path",
    "MultiEdit": "file_path",
    "Write": "file_path",
    "NotebookEdit": "notebook_path",
}
_MAX_TOUCHED = 30  # most-recent-first; plenty for a list that shows a handful

# The harness tool that hands the user files directly. Its input is the only
# tool input the image pass reads — see `_deliveries`.
_SEND_FILE_TOOL = "SendUserFile"

# The CLI writes a slash command it ran locally as a user line wrapped in
# these tags, and its output as a second user line right after. Only the
# two switch commands are read: what the session answers with next.
_COMMAND_RE = re.compile(
    r"<command-name>(/model|/effort)</command-name>.*?<command-args>(.*?)</command-args>",
    re.S,
)
_COMMAND_STDOUT = "<local-command-stdout>"
_EFFORT_SET_RE = re.compile(r"Set effort level to (\S+)")
_MODEL_SET = "Set model to"

# The CLI stamps its own interjections — API errors, interrupted turns — as
# assistant messages from this "model". No model answered them, so they must
# not retire the one that did.
_SYNTHETIC_MODEL = "<synthetic>"


def _opens_turn(entry: dict) -> bool:
    """Whether a main-chain ``user`` line opens a turn: a prompt (typed,
    injected or a task notification), not a tool's result fed back
    mid-turn."""
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return True
    if isinstance(content, list):
        return not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
    return False


# What the CLI's task notification says of a background agent that stopped
# with background work of its own still running (measured 2026-12-04; an
# older CLI writes the note without `resultEndsInWaitingNote`).
_INTERIM_NOTE = "background work of its own still running"


def _text(entry: dict) -> str:
    """A ``user`` line's text: its string content, or its text blocks."""
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list):
        return " ".join(
            b.get("text", "") for b in content if isinstance(b, dict) and isinstance(b.get("text"), str)
        )
    return content if isinstance(content, str) else ""


def _interim_wake_up(entry: dict) -> bool:
    """Whether a turn-opening ``user`` line is a task notification whose
    task is still working (see `TranscriptModel.latest_turn_interim`): the
    line's origin (``origin.kind``, or ``turnOrigin`` beside it) says task
    notification, and either the CLI's flag or the note says the task is
    waiting. The note is looked for before the ``<result>`` alone: the result
    is the background agent's own words, which may quote anything."""
    origin = entry.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    if kind != "task-notification" and entry.get("turnOrigin") != "task_notification":
        return False
    if entry.get("resultEndsInWaitingNote") is True:
        return True
    return _INTERIM_NOTE in _text(entry).split("<result>", 1)[0]


# A background task's id in the CLI's task notification, and how many open
# tasks are remembered (a bound: the file is not Collins' own).
_TASK_ID = re.compile(r"<task-id>([^<]{1,64})</task-id>")
_TASK_ID_MAX = 64
_MAX_OPEN_TASKS = 256


def _launched_task(entry: dict) -> tuple[str, str] | None:
    """``(id, kind)`` of the background task a ``user`` line's tool result
    says was started: a shell, an ``Agent`` run in the background, or an
    agent a ``SendMessage`` woke again."""
    result = entry.get("toolUseResult")
    if entry.get("type") != "user" or not isinstance(result, dict):
        return None
    if isinstance(result.get("backgroundTaskId"), str):
        return result["backgroundTaskId"], "shell"
    if result.get("status") == "async_launched" and isinstance(result.get("agentId"), str):
        return result["agentId"], "agent"
    if isinstance(result.get("resumedAgentId"), str):
        return result["resumedAgentId"], "resumed"
    return None


def _ended_tasks(entry: dict) -> list[str]:
    """The ids of the background tasks a line says are over: a task
    notification, as the ``user`` line that opens a turn or as the
    ``queued_command`` attachment one arriving inside an open turn is
    recorded as, or the agent's own ``TaskStop``. An interim notification
    (the task stopped with work of its own still running, and notifies
    again) ends nothing. Only what comes before the ``<result>`` is read:
    the result is the task's own words."""
    kind = entry.get("type")
    if kind == "assistant":
        return [
            block["input"]["task_id"]
            for block in entry["message"]["content"]
            if isinstance(block, dict)
            and block.get("type") == "tool_use"
            and block.get("name") == "TaskStop"
            and isinstance(block.get("input"), dict)
            and isinstance(block["input"].get("task_id"), str)
        ]
    if kind == "attachment":
        attachment = entry["attachment"]
        if attachment.get("type") != "queued_command" or attachment.get("commandMode") != "task-notification":
            return []
        head = attachment["prompt"].split("<result>", 1)[0]
        if attachment.get("resultEndsInWaitingNote") is True or _INTERIM_NOTE in head:
            return []
    elif kind == "user":
        origin = entry.get("origin")
        origin_kind = origin.get("kind") if isinstance(origin, dict) else None
        if origin_kind != "task-notification" and entry.get("turnOrigin") != "task_notification":
            return []
        if _interim_wake_up(entry):
            return []
        head = _text(entry).split("<result>", 1)[0]
    else:
        return []
    found = _TASK_ID.search(head)
    return [found.group(1)] if found else []


# The line the CLI writes when the person interrupts a turn, which ends it
# without a `turn_duration`.
_INTERRUPTED = "[Request interrupted by user"


class TranscriptModel:
    def __init__(self, jsonl_path: str | Path | None) -> None:
        self.path = Path(jsonl_path) if jsonl_path else None
        self._prs: dict[str, PullRequest] = {}  # url -> PR, first-seen order
        self._touched: list[str] = []  # files written by the agent, newest first
        self._model: str | None = None  # model id of the most recent reply
        self._effort: str | None = None  # effort level of the most recent reply
        # A /model or /effort the CLI has echoed but not yet confirmed:
        # (command, args). See _record_switch.
        self._pending_switch: tuple[str, str] | None = None
        self._permission_mode: str | None = None  # last mode the CLI recorded
        self._images: dict[str, Attachment] = {}  # images named in the messages
        # The finish witnesses (see `stamp`): main-chain turn ends and replies.
        self._turns_ended = 0
        self._replies = 0
        # Whether a turn is open (an opener seen, its end not yet), and
        # whether the latest turn is a background task's interim wake-up
        # (see `latest_turn_interim`).
        self._turn_open = False
        self._turn_interim = False
        # Background tasks started and not heard back from, id -> kind,
        # oldest first (see `open_background_tasks`).
        self._open_tasks: dict[str, str] = {}
        self._loaded = False  # the file has been read at least once
        self._offset = 0
        self._buf = b""

    def set_path(self, jsonl_path: str | Path | None) -> None:
        """(Re)point at a transcript — used once a new session's file appears."""
        self.path = Path(jsonl_path) if jsonl_path else None
        self._prs = {}
        self._touched = []
        self._model = None
        self._effort = None
        self._pending_switch = None
        self._permission_mode = None
        self._images = {}
        self._turns_ended = 0
        self._replies = 0
        self._turn_open = False
        self._turn_interim = False
        self._open_tasks = {}
        self._loaded = False
        self._offset = 0
        self._buf = b""

    def relocate(self, jsonl_path: str | Path) -> None:
        """Follow the *same* transcript to a new path, keeping what's parsed.

        The CLI re-keys a session's transcript under a project directory named
        for its working directory, so entering a git worktree moves the file
        out from under whoever is reading it. It is the same file with the same
        contents, so everything already ingested still stands and the read
        offset still points at the same place — unlike `set_path`, which starts
        a different session from scratch.

        A file that turns out to be shorter than the offset is picked up by
        `update`'s truncation path on the next read.
        """
        self.path = Path(jsonl_path)

    def update(self) -> bool:
        """Read newly-appended bytes and ingest them. Returns True if changed."""
        if not self.path or not self.path.exists():
            return False
        try:
            size = self.path.stat().st_size
        except OSError:
            return False
        if size < self._offset:  # rewritten/truncated → start over
            self._prs = {}
            self._touched = []
            self._model = None
            self._effort = None
            self._pending_switch = None
            self._permission_mode = None
            self._images = {}
            # Zeroed rather than kept: a stamp that goes backwards reads as
            # "changed" to the finish ledger, the safe direction.
            self._turns_ended = 0
            self._replies = 0
            self._turn_open = False
            self._turn_interim = False
            self._open_tasks = {}
            self._offset, self._buf = 0, b""
        if size <= self._offset:
            return False
        try:
            with self.path.open("rb") as fh:
                fh.seek(self._offset)
                data = fh.read()
                self._offset = fh.tell()
        except OSError:
            return False
        self._loaded = True

        self._buf += data
        parts = self._buf.split(b"\n")
        self._buf = parts.pop()  # trailing partial line
        changed = False
        for raw in parts:
            if not raw.strip():
                continue
            try:
                entry = json.loads(raw.decode("utf-8", "replace"))
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(entry, dict) and self._ingest(entry):
                changed = True
        return changed

    def _ingest(self, entry: dict) -> bool:
        # The CLI stamps the session's permission mode onto every user turn
        # and writes a bare `permission-mode` record each time it changes
        # (shift+tab), so the last one seen is the mode right now. Sidechain
        # lines never carry the field (verified 2026-08-19), so no filter is
        # needed. Not "changed": nothing drawn reads it — start_session does.
        mode = entry.get("permissionMode")
        if isinstance(mode, str) and mode:
            self._permission_mode = mode
        self._count_turns(entry)
        self._track_tasks(entry)
        if entry.get("type") == "pr-link":  # bare metadata record, no message
            pr = parse_pr_link(entry)
            if pr is None or pr.url in self._prs:
                return False  # re-emitted on resume/compact; not news, and not a reorder
            self._prs[pr.url] = pr
            return True
        message = entry.get("message") or {}
        changed = self._record_model(entry, message)
        if self._record_effort(entry):
            changed = True
        if self._record_switch(entry, message):
            changed = True
        if self._record_images(entry, message):
            changed = True
        content = message.get("content")
        if not isinstance(content, list):
            return changed
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") in _TOUCH_TOOLS:
                key = _TOUCH_TOOLS[block.get("name")]
                path = (block.get("input") or {}).get(key)
                if isinstance(path, str) and path.strip() and self._record_touch(path.strip()):
                    changed = True
        return changed

    def _count_turns(self, entry: dict) -> None:
        """Advance the finish witnesses for a main-chain line.

        The CLI appends a bare ``system`` record with subtype
        ``turn_duration`` at the end of every completed turn (verified
        2026-09-07 across CLI 2.1.226 through 2.1.263), tens of
        milliseconds before it clears its progress hint — so by the time the
        window calls a turn over, the transcript has already said so. An
        interrupted turn writes no such record, but its partial ``assistant``
        lines are there, which is why replies are counted too: the row the
        user interrupted still flags once. Subagent turns (``isSidechain``)
        and injected context (``isMeta``) are written into the same file and
        are nobody's turn ending. Not a "change": nothing drawn reads these;
        the finish ledger (activity.FinishLedger) does.
        """
        if entry.get("isSidechain") or entry.get("isMeta"):
            return
        kind = entry.get("type")
        if kind == "system":
            if entry.get("subtype") == "turn_duration":
                self._turns_ended += 1
                self._turn_open = False
        elif kind == "assistant":
            self._replies += 1
        elif kind == "user" and _opens_turn(entry):
            if _text(entry).startswith(_INTERRUPTED):
                self._turn_open = False  # the turn ended, with no record of it
                return
            interim = _interim_wake_up(entry)
            if not self._turn_open:
                self._turn_interim = interim
            elif not interim:
                # A prompt inside an open turn: whatever opened it, this is
                # the person's (or the CLI's) turn now, and it counts.
                self._turn_interim = False
            # An interim notification inside an open turn is no opener: the
            # turn stays whatever it was, so a real run is never swallowed.
            self._turn_open = True

    def _track_tasks(self, entry: dict) -> None:
        """Keep the open background tasks for a main-chain line: one that
        starts a task opens it, one that says it is over closes it (the
        shapes measured 2026-12-22 on CLI 2.1.352 through 2.1.355). Not
        gated on ``isMeta``: an attachment line carries neither that nor a
        message. Every field is undocumented (rule 4), so a line of another
        shape changes nothing and nothing raises. Not a "change": nothing
        drawn reads it; the finish push's hold (`service.tracking`) does."""
        try:
            if entry.get("isSidechain"):
                return
            launched = _launched_task(entry)
            if launched is not None:
                task_id, kind = launched
                if 0 < len(task_id) <= _TASK_ID_MAX:
                    self._open_tasks.pop(task_id, None)  # started again: the newest
                    self._open_tasks[task_id] = kind
                    if len(self._open_tasks) > _MAX_OPEN_TASKS:
                        del self._open_tasks[next(iter(self._open_tasks))]
                return
            for task_id in _ended_tasks(entry):
                self._open_tasks.pop(task_id, None)
        except (AttributeError, KeyError, TypeError, ValueError):
            return

    @property
    def open_background_tasks(self) -> int:
        """How many background tasks (shells, agents) the session started
        and has not been told are over: the CLI wakes it for each, so a
        session with one that ended its turn is likely to go on by itself.
        Read off undocumented fields (rule 4): when they move this is 0,
        and the finish push is held by the tracker's busy alone. A task
        whose end is never written stays open here, so a reader bounds how
        long it believes this (`service.finishpush.TASK_HOLD_CAP_S`)."""
        return len(self._open_tasks)

    @property
    def latest_turn_interim(self) -> bool:
        """Whether the latest turn, ended or still being written, is a
        background task's interim wake-up: the CLI woke an idle agent with a
        task notification saying the task stopped while background work of
        its own still runs (its result "may be interim", the same task
        notifying again later), and the agent answered. Its turn ending is
        no run finishing: the finish judge (`service.finish`) does not count
        it. The mark is the opener's, so a finish edge judged before the
        turn's end has been read is judged the same. A notification that
        arrives inside an open turn never sets it, and a turn the person
        interrupted leaves none open (its end has no `turn_duration`).
        Read off undocumented fields (rule 4): when they move this is False
        and every turn counts, as before."""
        return self._turn_interim

    def _record_model(self, entry: dict, message: dict) -> bool:
        """Remember which model wrote this reply. False when it isn't one, or
        when it is the model already recorded.

        Only the session's own replies count. A subagent's turns are written
        into the same transcript (``isSidechain``) and routinely run on another
        model — a Haiku search agent must not be mistaken for the session
        switching to Haiku.
        """
        if entry.get("type") != "assistant" or entry.get("isSidechain"):
            return False
        model = message.get("model")
        if not isinstance(model, str) or not model or model == _SYNTHETIC_MODEL:
            return False
        if model == self._model:
            return False
        self._model = model
        return True

    def _record_effort(self, entry: dict) -> bool:
        """Remember the effort level this reply was answered at — the CLI
        stamps it on the line itself (``"effort": "high"``), beside the
        message rather than inside it. False when the line isn't a reply of
        the session's own (a sidechain's is a subagent's, as _record_model
        says), or when it repeats the level already recorded."""
        if entry.get("type") != "assistant" or entry.get("isSidechain"):
            return False
        effort = entry.get("effort")
        if not isinstance(effort, str) or not effort or effort == self._effort:
            return False
        self._effort = effort
        return True

    def _record_switch(self, entry: dict, message: dict) -> bool:
        """Take a ``/model`` or ``/effort`` the CLI has just run as the new
        model or level, so the footer and the composer's pickers say so at
        once rather than when the next reply stamps it — a switch posted
        mid-turn, or with no prompt to follow, would otherwise sit
        unreflected for as long as the session stays quiet.

        The CLI writes the command as a user line (``<command-name>`` and
        ``<command-args>``) and, right after, what it printed
        (``<local-command-stdout>``). The command line only arms the
        switch; the stdout line commits it, and only when it reads as the
        CLI's confirmation — a refused ``/model`` prints something else,
        and its args must not be taken for the model. The level is read
        off the confirmation itself (``Set effort level to high``), which
        names it whether the command carried it or the CLI's own picker
        chose it. The model is taken from the command's args — an id or
        alias, as ``--model`` takes — since the confirmation names it the
        way a person says it (``Set model to Opus 5``) and no id can be
        read back off that; a pick made in the CLI's own picker, with no
        args, waits for the next reply as before.
        """
        if entry.get("type") != "user" or entry.get("isSidechain"):
            return False
        content = message.get("content")
        if not isinstance(content, str):
            return False
        if content.startswith("<command-name>"):
            match = _COMMAND_RE.match(content)
            self._pending_switch = (match.group(1), match.group(2).strip()) if match else None
            return False
        if not content.startswith(_COMMAND_STDOUT):
            return False
        pending, self._pending_switch = self._pending_switch, None
        if pending is None:
            return False
        command, args = pending
        output = content[len(_COMMAND_STDOUT) :].lstrip()
        if command == "/effort":
            match = _EFFORT_SET_RE.match(output)
            level = match.group(1) if match else None
            if not level or level == self._effort:
                return False
            self._effort = level
            return True
        if not output.startswith(_MODEL_SET) or not args or args == self._model:
            return False
        self._model = args
        return True

    def _record_images(self, entry: dict, message: dict) -> bool:
        """Fold the images this message names into the session's list. False
        when it named none, or none the list didn't already have.

        Only what was actually *said* is read — the text blocks of the two
        sides' messages. Tool results are where a session's bulk lives, and
        they are mostly file listings and diffs: scanning them would turn a
        gallery of the pictures a conversation was about into every png
        under the project root. Sidechain records are skipped for the reason
        `_record_model` gives — a subagent's turns are somebody else's
        conversation that happens to share the file. ``isMeta`` records are
        skipped too: those are text the harness injected (a skill's SKILL.md,
        a slash command's expansion), which is neither side speaking, and
        instructions name paths for a hundred reasons — a repo-shipped
        example image mentioned in a skill would land in the gallery of
        every session that ever loaded it.

        One tool call *is* read: SendUserFile (see ``_deliveries``), because
        handing the user a file is saying it as deliberately as prose can,
        and the call's arguments are the only place its paths and caption
        ever appear — an agent that sends a file without also naming it in
        text would otherwise leave no trace here at all. It is also the one
        feed that records more than pictures: a delivered report or archive
        lands as a ``file`` row (attachrecords.delivered sorts the kinds),
        where the text scan stays images-only.

        The message's own cwd resolves its relative paths, and its own
        timestamp dates the sighting: read from byte 0, a morning's
        transcript arrives all at once, and stamping it `now` would file
        every image in it under this minute.
        """
        if entry.get("type") not in ("user", "assistant") or entry.get("isSidechain"):
            return False
        if entry.get("isMeta"):
            return False
        content = message.get("content")
        cwd = entry.get("cwd")
        roots = [cwd] if isinstance(cwd, str) and cwd else []
        at = _stamp(entry.get("timestamp"))
        seen: list[Attachment] = []
        for text in _texts(content):
            seen.extend(attachrecords.scan(text, roots=roots, now=at))
        for files, caption in _deliveries(content):
            for path in files:
                one = attachrecords.delivered(path, roots=roots, caption=caption, now=at)
                if one is not None:
                    seen.append(one)
        if not seen:
            return False
        before = self._images
        self._images = attachrecords.fold(before, *seen)
        return self._images != before

    def _record_touch(self, path: str) -> bool:
        """Move *path* to the front of the touched list. False when it was
        already the most recent one — no reorder, nothing to redraw."""
        if self._touched and self._touched[0] == path:
            return False
        try:
            self._touched.remove(path)
        except ValueError:
            pass
        self._touched.insert(0, path)
        del self._touched[_MAX_TOUCHED:]
        return True

    @property
    def stamp(self) -> tuple[int, int]:
        """Where the transcript stands as a witness to turns ending: the
        count of ``turn_duration`` records and of replies on the main chain
        (see `_count_turns`). Compared, never counted, by the finish ledger —
        a Workflow turn is two transcript turns under one progress hint, and
        an equal stamp is the one thing that says "nothing happened"."""
        return (self._turns_ended, self._replies)

    @property
    def loaded(self) -> bool:
        """Whether the file at `path` has been read at least once — the
        stamp is meaningless before then (a fresh spawn whose transcript
        the CLI hasn't written yet). `set_path` takes it back; `relocate`
        and a truncation keep it, the same file still being tailed."""
        return self._loaded

    def touched_files(self) -> list[str]:
        """Files the agent has written (Edit/Write/NotebookEdit), most recent
        first, as the transcript recorded them — absolute paths, unchecked
        against disk or project root; the editor pane does that filtering."""
        return list(self._touched)

    def model(self) -> str | None:
        """The model that answered the session's most recent turn, as the CLI
        recorded it (``claude-opus-5``), or None until one has.

        The most recent rather than the first: a session can change model
        mid-run — ``/model``, a fast-mode toggle — and what it is answering
        with now is the only interesting answer. A ``/model`` the CLI has
        confirmed counts as soon as it has (see _record_switch), so this can
        be the alias the command named until the next reply spells the id.
        """
        return self._model

    def effort(self) -> str | None:
        """The effort level the session's most recent reply was answered at
        (``high``), as the CLI stamped it, or None until one has been — an
        empty transcript, or a CLI old enough not to stamp it. The latest
        for the same reason model() gives: ``/effort`` moves it mid-run, and
        counts as soon as the CLI confirms it (see _record_switch)."""
        return self._effort

    def permission_mode(self) -> str | None:
        """The session's permission mode as of its last transcript line —
        the CLI's own value ("default", "acceptEdits", "plan", "auto", …) —
        or None until one has been recorded (an empty transcript, or a CLI
        old enough not to stamp it)."""
        return self._permission_mode

    def attachments(self) -> list[Attachment]:
        """Every image the conversation has named — plus every file it
        delivered outright — newest sighting first.

        Transcript-sourced, so each carries the line it was mentioned on as
        its context and none of them carries a caption: the tab merges these
        with what the lightbox recorded, where the captions come from (see
        attachrecords).
        """
        return list(self._images.values())

    def pull_requests(self) -> list[PullRequest]:
        """Every pull request this session has linked, oldest first.

        Unenriched — call ``prstatus.enrich()`` (which touches the filesystem)
        off the main loop to add CI status.
        """
        return list(self._prs.values())


def _texts(content: object) -> list[str]:
    """What a message actually said, as plain strings.

    A user turn is either the text itself or a list of blocks; an assistant
    turn is always blocks. Only ``text`` ones are taken: a ``tool_use``
    input is arguments, a ``tool_result`` is output, and ``thinking`` is a
    draft of what was later said properly.
    """
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    return [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]


def _deliveries(content: object) -> list[tuple[list, str | None]]:
    """Each SendUserFile call in a message, as ``(files, caption)``.

    The one tool whose *input* the image pass reads (see ``_record_images``
    for why). Shapes are taken on trust no further than typing: the files
    list is whatever the call carried — each entry is vetted individually by
    ``attachrecords.delivered`` — and a caption that isn't a string is no
    caption. The list is also cut to `scan`'s stat budget: a real call sends
    a handful of files, so anything longer is a doctored transcript, and
    every entry kept may cost a disk check on the update thread.
    """
    if not isinstance(content, list):
        return []
    calls = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        if block.get("name") != _SEND_FILE_TOOL:
            continue
        arguments = block.get("input") or {}
        if not isinstance(arguments, dict):
            continue
        files = arguments.get("files")
        caption = arguments.get("caption")
        calls.append((
            files[: attachrecords.MAX_SCAN_CANDIDATES] if isinstance(files, list) else [],
            caption if isinstance(caption, str) else None,
        ))
    return calls


def _stamp(value: object) -> float | None:
    """A transcript timestamp as unix seconds, or None when it can't be read
    — in which case the sighting is dated when it was noticed instead."""
    if not isinstance(value, str) or not value:
        return None
    try:
        # fromisoformat() can't parse a trailing "Z" until Python 3.11.
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
