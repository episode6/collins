# Modified from the original agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
# fork. Last modified: 2026-12-24. Full change history: git log for this file.

"""Session model + Claude Code transcript parsing.

Discovery is delegated to per-agent providers (see providers.py);
discover_sessions() aggregates every agent's sessions on disk.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# How many recent messages the details dialog peeks at.
PEEK_MESSAGES = 12

# The CLI's own projects directory: the user's real sessions.
DEFAULT_PROJECTS_DIR = Path.home() / ".claude" / "projects"
# Override with COLLINS_PROJECTS_DIR for demos and development.
CLAUDE_PROJECTS_DIR = Path(
    os.environ.get("COLLINS_PROJECTS_DIR") or DEFAULT_PROJECTS_DIR
)
CLAUDE_CONFIG = Path(os.environ.get("COLLINS_CLAUDE_CONFIG") or Path.home() / ".claude.json")

# Session transcripts are named <uuid>.jsonl; skip anything else (agent files, etc.)
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)

# How much of a transcript to scan for cwd/preview before giving up.
_MAX_SCAN_LINES = 50
_MAX_SCAN_BYTES = 256 * 1024


def worktree_project_root(cwd: str | None) -> str | None:
    """The repository a Claude-managed worktree belongs to, or None.

    Claude Code creates session worktrees under <repo>/.claude/worktrees/<name>,
    and its /bg fork copies re-record the worktree as the conversation's cwd. A
    session working in one still belongs to <repo>'s project — grouping it by
    its cwd's basename would surface a phantom project named after the worktree
    directory."""
    if not cwd:
        return None
    parts = Path(cwd).parts
    for i in range(1, len(parts) - 1):
        if parts[i] == ".claude" and parts[i + 1] == "worktrees":
            root = Path(*parts[:i])
            if root.name:
                return str(root)
            break
    return None


def worktree_dir(cwd: str | None) -> str | None:
    """The Claude-managed worktree *cwd* is in, `<repo>/.claude/worktrees/<name>`,
    or None (see `worktree_project_root`)."""
    root = worktree_project_root(cwd)
    if root is None:
        return None
    parts = Path(cwd).parts
    depth = len(Path(root).parts) + 3
    return str(Path(*parts[:depth])) if len(parts) >= depth else None


def worktree_shares_project(cwd: str | None, project_dir: str | None) -> bool:
    """Whether `cwd` is a Claude-managed worktree belonging to the same project
    as `project_dir`.

    `project_dir` may itself be a worktree of that project — the case a
    background `start_session` makes ordinary, when an agent already working in
    a worktree spawns a sibling and git roots the sibling's new worktree at the
    *main* repo, not under the caller's worktree. Both sides are collapsed to
    the repo they belong to before comparing (a `project_dir` that is already a
    repo root is its own root, since worktree_project_root returns None there).

    False when `cwd` isn't a worktree at all — there is no project to share."""
    root = worktree_project_root(cwd)
    if root is None or not project_dir:
        return False
    project_root = worktree_project_root(project_dir) or project_dir
    return os.path.realpath(root) == os.path.realpath(project_root)


def path_within(root: str, path: str) -> bool:
    """Whether *path* is *root* itself or something under it. Purely lexical."""
    root, path = os.path.normpath(root), os.path.normpath(path)
    return path == root or path.startswith(root + os.sep)


def project_name_for_cwd(cwd: str) -> str:
    """The project a working directory belongs to: the repository for
    Claude-managed worktrees, the directory's own name otherwise."""
    root = worktree_project_root(cwd)
    if root:
        return Path(root).name
    return Path(cwd).name or cwd


@dataclass
class Session:
    session_id: str
    jsonl_path: Path
    cwd: str | None  # project directory recorded in the transcript
    preview: str  # first user message, truncated
    mtime: float  # last activity (file mtime)
    created: float = 0.0  # session start (first transcript timestamp; mtime fallback)
    size: int = 0  # transcript size in bytes
    state: str = ""  # "" or "interrupted" (see _scan_tail_facts)
    provider: str = "claude"  # provider id (see providers.py)
    # The agent CLI's own name for the session — the last title record in the
    # transcript's tail, "" when the tail holds none (see _scan_tail_facts).
    cli_title: str = ""
    # Where a resume starts (`resume_cwd`'s rule), worked out by the
    # service's scan, or the `item` event's `resume_cwd` on a client (PR-3.0
    # item 3: a client reads no transcript and no directory of the
    # service's). None when nobody worked it out: `resume_at` falls back to
    # `cwd`.
    resume_dir: str | None = None

    @property
    def has_transcript(self) -> bool:
        """Whether this session names a transcript. Every session the scan
        finds does; an `item` from a server that has none to name builds a
        row without one (spec D6), and its transcript actions are hidden."""
        return str(self.jsonl_path) not in ("", ".")

    @property
    def resume_at(self) -> str | None:
        """Where to start the CLI to resume this session: the scan's (or the
        service's) `resume_dir`, else the session's starting directory."""
        return self.resume_dir if self.resume_dir is not None else self.cwd

    @property
    def project_name(self) -> str:
        if self.cwd:
            return project_name_for_cwd(self.cwd)
        return self.jsonl_path.parent.name

    @property
    def last_active(self) -> datetime:
        return datetime.fromtimestamp(self.mtime)


def session_from_file(path: Path) -> Session | None:
    """Build a Session from an arbitrary transcript .jsonl on disk (for the
    'open session from file' action). Returns None if it can't be read."""
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        return None
    if not path.is_file():
        return None
    cwd, preview, created = _scan_transcript(path)
    return Session(
        session_id=path.stem,
        jsonl_path=path,
        cwd=cwd,
        preview=preview,
        mtime=stat.st_mtime,
        created=created if created is not None else stat.st_mtime,
        size=stat.st_size,
        state="",
        provider="claude",
    )


def _extract_text(content) -> str:
    """Message content is either a plain string or a list of content blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        return " ".join(p for p in parts if p)
    return ""


def _parse_timestamp(value) -> float | None:
    """Epoch seconds from a transcript entry's ISO-8601 timestamp, or None."""
    if not isinstance(value, str):
        return None
    try:
        # fromisoformat() can't parse a trailing "Z" until Python 3.11.
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _scan_transcript(path: Path) -> tuple[str | None, str, float | None]:
    """Return (cwd, preview, created) from the first lines of a transcript."""
    cwd: str | None = None
    preview = ""
    created: float | None = None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            read = 0
            for _i in range(_MAX_SCAN_LINES):
                # A bounded read: one first line holding a pasted image's
                # base64 (megabytes) would otherwise be read whole before
                # the byte bound applied (V2-N3 of the verification of PR
                # 629); a line cut at the bound is no record and ends the
                # scan.
                line = fh.readline(_MAX_SCAN_BYTES + 1)
                if not line:
                    break
                read += len(line)
                if read > _MAX_SCAN_BYTES:
                    break
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(entry, dict):
                    continue
                if created is None:
                    created = _parse_timestamp(entry.get("timestamp"))
                if cwd is None and isinstance(entry.get("cwd"), str):
                    cwd = entry["cwd"]
                if not preview and entry.get("type") == "user":
                    message = entry.get("message") or {}
                    text = _extract_text(message.get("content")).strip()
                    # Skip harness-injected content (commands, reminders)
                    if text and not text.startswith("<"):
                        preview = " ".join(text.split())[:120]
                if cwd and preview and created is not None:
                    break
    except OSError:
        pass
    return cwd, preview, created


def cut_on_word(prompt: str, limit: int) -> str:
    """At most *limit* characters of *prompt*, cut on a word boundary.

    Cutting blind would leave a half-word at the end, and a half-number is
    worse than that: "PR 1834" sliced down to "PR 183" is not a truncated
    reference, it is a reference to a different pull request — one the prompt
    never mentioned. Everything that reads prompts for references (session
    titling, prompt PR attachment) cuts with this.
    """
    if len(prompt) <= limit:
        return prompt
    head = prompt[:limit]
    if head[-1].isspace() or prompt[limit].isspace():
        return head  # the cut already fell between two words
    words = head.rsplit(None, 1)
    return words[0] if len(words) > 1 else head  # one very long word: keep it


# How much of a first prompt `first_user_prompt` hands back. Far past where
# a prompt says what it is about, but a bound all the same: a pasted log can
# make a first prompt arbitrarily large.
_MAX_PROMPT_CHARS = 4000


def first_user_prompt(path: Path) -> str:
    """The session's first real user prompt, whole — bounded, not previewed.

    `_scan_transcript`'s preview is cut down to a row subtitle, which is no
    good to a reader hunting for a PR reference the prompt makes in its third
    sentence (see prattach). Same rules otherwise: the first user entry whose
    text isn't harness-injected, whitespace collapsed. Empty when there is no
    such prompt or the file can't be read.
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            read = 0
            for i, line in enumerate(fh):
                read += len(line)
                if i >= _MAX_SCAN_LINES or read > _MAX_SCAN_BYTES:
                    break
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(entry, dict) or entry.get("type") != "user":
                    continue
                message = entry.get("message") or {}
                text = _extract_text(message.get("content")).strip()
                # Skip harness-injected content (commands, reminders)
                if text and not text.startswith("<"):
                    return cut_on_word(" ".join(text.split()), _MAX_PROMPT_CHARS)
    except OSError:
        pass
    return ""


def transcript_is_stub(cwd: str | None, preview: str) -> bool:
    """Whether a transcript's scan results mark it as a metadata-only stub.

    Claude leaves such transcripts (ai-title / agent-name lines only — no
    cwd, no user message) behind for worktree agent runs, and for /bg
    forks whose background agent exited before the conversation copy was
    written. They can't be resumed, so discovery skips them.
    """
    return cwd is None and not preview


def is_discoverable_transcript(path: Path) -> bool:
    """Whether a scan would surface `path` as a session row: a non-empty
    transcript file that isn't a metadata-only stub. Mirrors the filters in
    ClaudeProvider.discover()."""
    try:
        if path.stat().st_size == 0:
            return False
    except OSError:
        return False
    cwd, preview, _created = _scan_transcript(path)
    return not transcript_is_stub(cwd, preview)


def first_message_uuid(path: Path) -> str | None:
    """The uuid of a transcript's first user/assistant message, or None.

    Claude's /bg copies the conversation into a new session id verbatim —
    message uuids included — so a matching first uuid identifies two
    transcripts as the same conversation (used to pair a backgrounded
    session with its fork).
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            read = 0
            for i, line in enumerate(fh):
                read += len(line)
                if i >= _MAX_SCAN_LINES or read > _MAX_SCAN_BYTES:
                    break
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(entry, dict):
                    continue
                if entry.get("type") in ("user", "assistant") and isinstance(
                    entry.get("uuid"), str
                ):
                    return entry["uuid"]
    except OSError:
        pass
    return None


_TAIL_BYTES = 64 * 1024


def _read_tail(path: Path) -> str:
    """The last _TAIL_BYTES of a transcript, decoded; "" if unreadable."""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > _TAIL_BYTES:
                fh.seek(-_TAIL_BYTES, os.SEEK_END)
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _tail_cwd(blob: str) -> str | None:
    """The last cwd a transcript's tail records, or None."""
    cwd: str | None = None
    for line in blob.splitlines():
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(entry, dict) and isinstance(entry.get("cwd"), str):
            cwd = entry["cwd"]
    return cwd


def resume_cwd_from(session_cwd: str | None, tail_cwd: str | None) -> str | None:
    """`resume_cwd`'s rule on what the tail recorded (*tail_cwd*): that
    directory, unless it is a degraded chat's fallback or no directory any
    more, else the session's starting one (*session_cwd*)."""
    # Local import breaks the sessions<->chats cycle (chats imports this module
    # at load time; this runs only at call time).
    from .chats import is_degraded_chat_cwd

    cwd = tail_cwd
    if is_degraded_chat_cwd(session_cwd, cwd):
        # The tail records where this chat was pushed when its own directory
        # went missing, not a move it chose. Resuming there would pin it to
        # the fallback (or $HOME) for good; go back to its own directory,
        # which the caller recreates.
        cwd = None
    if cwd and Path(cwd).is_dir():
        return cwd
    return session_cwd


def resume_cwd(session: Session) -> str | None:
    """Where to start the CLI when resuming: the last cwd recorded in the
    transcript, since the agent may have left the project directory
    mid-session (e.g. moved into a git worktree). Falls back to the
    session's starting directory when the tail records no cwd or the
    directory no longer exists. Read now, off the transcript: the
    service's (a client reads `Session.resume_at`, the service's answer)."""
    return resume_cwd_from(session.cwd, _tail_cwd(_read_tail(session.jsonl_path)))


def last_worktree_state(path: Path) -> dict | None:
    """The live worktree session the transcript currently records, or None.

    The CLI appends a `worktree-state` record on every launch and resume; a
    session that left its worktree — or was relocated out of it because the
    directory went missing — gets a final record with `worktreeSession: null`.
    Only the last record counts, so a relocated session reads as having no
    worktree rather than the one it lost.
    """
    state: dict | None = None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                # Cheap prefilter: the records are rare and small, the
                # transcript can be megabytes.
                if '"worktree-state"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(entry, dict) and entry.get("type") == "worktree-state":
                    session = entry.get("worktreeSession")
                    state = session if isinstance(session, dict) else None
    except OSError:
        return None
    return state


def worktree_at_end(path: Path) -> str | None:
    """The worktree a resume of this transcript goes back into, as far as its
    last stretch tells: "" for none (the session left it), None where that says
    nothing of one. A bounded read, for where the whole file
    (`last_worktree_state`) would take too long. The last `worktree-state`
    record in it decides, else the last directory."""
    blob = _read_tail(path)
    for line in reversed(blob.splitlines()):
        if '"worktree-state"' not in line:
            continue
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(entry, dict) and entry.get("type") == "worktree-state":
            state = entry.get("worktreeSession")
            where = state.get("worktreePath") if isinstance(state, dict) else None
            return where if isinstance(where, str) else ""
    return worktree_dir(_tail_cwd(blob))


def filed_under(path: Path, cwd: str) -> bool:
    """Whether the CLI files the transcript at *path* as one of *cwd*: its
    directory is named after that one, every character but letters and digits a
    dash."""
    return path.parent.name == re.sub(r"[^A-Za-z0-9]", "-", cwd)


def _worktree_related(jsonl_path: Path, cwd: str) -> bool:
    """Whether a transcript is worth reading for worktree records at all.

    last_worktree_state() reads a whole transcript, which is wasted on the
    ordinary session that never saw a worktree — so only sessions that could
    plausibly have one pay for it: a directory that is gone, a directory that
    is itself a Claude worktree, or a transcript the CLI has filed under one
    (it names a transcript's project directory after the session's working
    directory, and moves the file when a session enters a worktree — so a
    session that left the repository root for one is filed under the worktree
    while its own records still say root).
    """
    if not cwd or not Path(cwd).is_dir():
        return True
    if worktree_project_root(cwd):
        return True
    return "--claude-worktrees-" in jsonl_path.parent.name


def _worktree_present(path: str) -> bool:
    """Whether a worktree's directory is there with something in it. An
    empty one is a reaped worktree too: the CLI removing a worktree from
    inside a sandbox empties the directory and drops the registration, and
    can't remove the directory itself — that is a mount point there — and
    `git worktree add` takes an empty directory as it takes a missing one."""
    try:
        with os.scandir(path) as entries:
            return next(entries, None) is not None
    except OSError:
        return False


def recreatable_worktree(jsonl_path: str | Path | None, cwd: str) -> dict | None:
    """The worktree a session needs put back before it resumes, or None.

    Exiting the CLI reaps a session worktree it considers untouched — no
    changes, no commits — deleting both the directory and its `worktree-*`
    branch, so resuming later silently relocates the session to the repository
    root. The worktree the transcript still records as current is where the
    session belongs whatever directory the tab is about to start in: the CLI
    re-enters it on resume as long as the directory is there (and drops the
    session out of it for good when it isn't), so a session that entered its
    worktree mid-run — and is handed the repository root it started in —
    needs the same repair as one that was launched into it. A recreated
    worktree at the same path, branch and base commit resumes seamlessly
    (verified against CLI 2.1.232).

    *cwd* is only the tab's starting directory, used to skip the read for
    sessions that plainly never had a worktree (see _worktree_related).
    """
    if not jsonl_path:
        return None
    jsonl_path = Path(jsonl_path)
    if not _worktree_related(jsonl_path, cwd):
        return None
    state = last_worktree_state(jsonl_path)
    if not state:
        return None
    path = state.get("worktreePath")
    # A worktree that is still there needs nothing; one that never had a
    # branch recorded (a session that entered somebody else's worktree)
    # can't be put back.
    if not isinstance(path, str) or _worktree_present(path) or not state.get("worktreeBranch"):
        return None
    root = worktree_project_root(path)
    if root is None or not Path(root, ".git").exists():
        return None
    return state


def recreate_worktree(state: dict) -> bool:
    """Re-create a reaped session worktree at its recorded path, branch and
    base commit. True when the directory exists afterwards. Runs git
    subprocesses — call off the main loop."""
    path = str(state["worktreePath"])
    root = worktree_project_root(path)
    if root is None:
        return False

    def git(*args: str) -> bool:
        try:
            return (
                subprocess.run(
                    ["git", "-C", root, *args],
                    capture_output=True,
                    timeout=60,
                ).returncode
                == 0
            )
        except (OSError, subprocess.TimeoutExpired):
            return False

    branch = str(state["worktreeBranch"])
    # -f twice, in both forms: one -f covers a path git still has registered,
    # but the CLI locks every worktree it creates and a lock outlives the
    # session, so a directory that went missing behind git's back leaves a
    # "missing but locked" registration that only `add -f -f` will overwrite.
    if git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"):
        # The branch survived (a reap deletes it), so it may hold commits the
        # base doesn't: check it back out instead of clobbering it.
        ok = git("worktree", "add", "-f", "-f", path, branch)
    elif state.get("originalHeadCommit"):
        base = str(state["originalHeadCommit"])
        ok = git("worktree", "add", "-f", "-f", "-b", branch, path, base)
    else:
        ok = False  # no branch left and no base to branch from
    return ok and Path(path).is_dir()


def removable_worktree(jsonl_path: str | Path | None, cwd: str) -> dict | None:
    """The session worktree a session still occupies on disk, or None.

    The counterpart of recreatable_worktree for archiving: the worktree the
    transcript records as current (see last_worktree_state) when its
    directory is still there and belongs to a repository that is too. A
    session that left its worktree, one the CLI already reaped on exit, or
    one that entered somebody else's worktree (no branch recorded) offers
    nothing to remove. *cwd* only skips the read for sessions that plainly
    never had a worktree (see _worktree_related).
    """
    if not jsonl_path:
        return None
    jsonl_path = Path(jsonl_path)
    if not _worktree_related(jsonl_path, cwd):
        return None
    state = last_worktree_state(jsonl_path)
    if not state:
        return None
    path = state.get("worktreePath")
    if not isinstance(path, str) or not Path(path).is_dir() or not state.get("worktreeBranch"):
        return None
    root = worktree_project_root(path)
    if root is None or not Path(root, ".git").exists():
        return None
    return state


def _git_words(root: str, *args: str) -> tuple[bool, str]:
    """Run git in *root*: (ok, what it said) — its stderr, its stdout, or
    the exit code when it said nothing. Never prompts."""
    try:
        result = subprocess.run(
            ["git", "-C", root, *args],
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true"},
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    words = (result.stderr or result.stdout).strip()
    return result.returncode == 0, words or f"git exited {result.returncode}"


def _trash_path(path: str) -> str:
    """Move a file or directory to the system trash (Gio picks the trash
    directory for its filesystem, freedesktop style). "" on success, the
    error's words otherwise."""
    from gi.repository import Gio, GLib  # lazy: this module is otherwise stdlib

    try:
        Gio.File.new_for_path(path).trash(None)
    except GLib.Error as err:
        return err.message
    return ""


def trash_worktree(state: dict) -> str:
    """Move a session worktree's directory to the system trash, where
    restore_worktree (the archive's Undo) can bring it back whole —
    uncommitted changes, untracked files and all. Returns "" on success,
    the error's words otherwise. Runs git and moves a tree — call off the
    main loop.

    git's registration of the worktree stays put on purpose: it is what
    makes the restored directory a worktree again the moment it is back.
    Meanwhile git lists the missing directory as prunable, and its own
    `worktree prune` — which gc runs once gc.worktreePruneExpire has
    passed — forgets it if the trash is emptied instead. It is unlocked
    first: the CLI locks every worktree it creates, and a locked entry is
    never pruned. The branch stays with the registration (git refuses to
    delete a branch a registered worktree has checked out), which is also
    what the restore needs.
    """
    path = str(state["worktreePath"])
    root = worktree_project_root(path)
    if root is None:
        return "not a session worktree"
    if not Path(path).is_dir():
        return ""  # already gone: nothing left to do
    _git_words(root, "worktree", "unlock", path)  # best effort: may not be locked
    return _trash_path(path)


def _topdir(path: str) -> str:
    """The mount point holding *path* (or its nearest existing ancestor)."""
    here = Path(path)
    while not here.exists():
        if here.parent == here:
            return ""
        here = here.parent
    try:
        dev = here.stat().st_dev
        while here.parent != here and here.parent.stat().st_dev == dev:
            here = here.parent
    except OSError:
        return ""
    return str(here)


def _trash_dirs(near: str) -> list[tuple[Path, str]]:
    """The freedesktop trash directories something at *near* could have
    been trashed into: (trash directory, the topdir its Path= entries are
    relative to — "" for the home trash, whose entries are absolute)."""
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    dirs: list[tuple[Path, str]] = [(Path(data_home) / "Trash", "")]
    top = _topdir(near)
    if top:
        uid = os.getuid()
        dirs.append((Path(top) / ".Trash" / str(uid), top))
        dirs.append((Path(top) / f".Trash-{uid}", top))
    return dirs


def _trashed_entry(path: str) -> tuple[Path, Path] | None:
    """Where the trash holds what was at *path*: (the trashed item, its
    .trashinfo), the most recently trashed one if several, or None."""
    import urllib.parse

    want = os.path.normpath(path)
    best: tuple[str, Path, Path] | None = None
    for trash, top in _trash_dirs(os.path.dirname(want)):
        info_dir = trash / "info"
        try:
            names = os.listdir(info_dir)
        except OSError:
            continue
        for name in names:
            if not name.endswith(".trashinfo"):
                continue
            info = info_dir / name
            try:
                text = info.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            original = deleted = ""
            for line in text.splitlines():
                if line.startswith("Path="):
                    original = urllib.parse.unquote(line[5:].strip())
                elif line.startswith("DeletionDate="):
                    deleted = line[13:].strip()
            if not original:
                continue
            if not os.path.isabs(original):
                original = os.path.join(top, original)
            if os.path.normpath(original) != want:
                continue
            item = trash / "files" / name[: -len(".trashinfo")]
            if not os.path.lexists(item):
                continue
            if best is None or deleted > best[0]:
                best = (deleted, item, info)
    return None if best is None else (best[1], best[2])


def restore_worktree(state: dict) -> str:
    """Undo trash_worktree: move the worktree's directory back out of the
    trash to its recorded path. Returns "" when it is back and git knows it
    as a worktree again, the trouble's words otherwise: nothing of it in
    the trash; something else already at its path (a resume that recreated
    it fresh, say — the trashed copy then stays put); git having pruned its
    registration meanwhile (the directory is back, but is no worktree).
    Moves a tree and runs git — call off the main loop.
    """
    path = str(state["worktreePath"])
    root = worktree_project_root(path)
    if root is None:
        return "not a session worktree"
    if os.path.lexists(path):
        return f"{path} already exists"
    entry = _trashed_entry(path)
    if entry is None:
        return "the worktree is not in the trash"
    item, info = entry
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.rename(item, path)
    except OSError as e:
        return str(e)
    try:
        info.unlink()
    except OSError:
        pass
    # The registration should be intact (see trash_worktree); repair covers
    # admin files that drifted meanwhile, when it can.
    _git_words(root, "worktree", "repair", path)
    ok, words = _git_words(path, "rev-parse", "--is-inside-work-tree")
    if ok:
        return ""
    return "" if _reregister_worktree(root, path, state) else words


def _reregister_worktree(root: str, path: str, state: dict) -> bool:
    """git forgot the worktree at *path* while it was in the trash (pruned,
    or reaped along with a fresh copy a resume checked out meanwhile), so
    the directory's .git file points at an admin directory that is gone.
    Put that directory back — the three files `worktree add` writes — on
    the recorded branch (or detached at the recorded base when the branch
    went too), and have git rebuild the index it lost. True when git knows
    the worktree again."""
    try:
        gitfile = Path(path, ".git").read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if not gitfile.startswith("gitdir: "):
        return False
    admin = Path(gitfile[len("gitdir: ") :])
    if not admin.is_absolute():
        admin = Path(path, admin)
    ok, common = _git_words(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not ok or not path_within(str(Path(common, "worktrees")), str(admin)):
        return False
    branch = state.get("worktreeBranch")
    has_branch = isinstance(branch, str) and bool(branch)
    if has_branch and _git_words(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[0]:
        head = f"ref: refs/heads/{branch}\n"
    elif isinstance(state.get("originalHeadCommit"), str) and state["originalHeadCommit"]:
        head = f"{state['originalHeadCommit']}\n"
    else:
        return False
    try:
        admin.mkdir(parents=True, exist_ok=True)
        (admin / "gitdir").write_text(f"{Path(path, '.git')}\n", encoding="utf-8")
        (admin / "HEAD").write_text(head, encoding="utf-8")
        (admin / "commondir").write_text(os.path.relpath(common, admin) + "\n", encoding="utf-8")
    except OSError:
        return False
    # A mixed reset rebuilds the missing index from HEAD and touches nothing
    # in the working tree, so uncommitted work stays exactly as trashed.
    return _git_words(path, "reset", "-q")[0]


# The CLI's session-name records: it appends one whenever it names or renames
# a session, and keeps re-emitting the current name as the session runs.
# ai-title is its automatic title; a /rename replaces those with custom-title
# (paired with agent-name) for good — so within any one transcript the last
# record of any kind is the current name.
_TITLE_KEYS = {"ai-title": "aiTitle", "custom-title": "customTitle", "agent-name": "agentName"}
_MAX_CLI_TITLE_CHARS = 200


def _scan_tail_facts(path: Path) -> tuple[str, str, str | None]:
    """Cheaply read the transcript's tail: (state, cli_title, cwd), from one
    read and one parse.

    state:
    - "interrupted": the last event was the user stopping Claude mid-task.
    - "" otherwise.

    Anything after the interruption — the agent picking back up, or the user
    saying something else — means the session moved on, so the marker only
    stands when it is the last thing in the transcript.

    cli_title is the newest _TITLE_KEYS record in the tail window, "" when
    it holds none — which does not mean the session has no title: a busy
    session can push its title records past the window between re-emissions,
    so callers keep the last non-empty answer (see AppState.cli_titles).

    cwd is the last cwd the tail records, None when it records none:
    `resume_cwd`'s input (`_tail_cwd`'s answer, read in the same loop).
    """
    blob = _read_tail(path)

    latest: str | None = None  # "other" or "interrupted"
    title = ""
    cwd: str | None = None
    for line in blob.splitlines():
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue  # likely a partial first line from the tail window
        if not isinstance(entry, dict):
            continue
        if isinstance(entry.get("cwd"), str):
            cwd = entry["cwd"]
        key = _TITLE_KEYS.get(entry.get("type"))
        if key is not None:
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                title = " ".join(value.split())[:_MAX_CLI_TITLE_CHARS]
            continue
        text = _extract_text((entry.get("message") or {}).get("content")).strip()
        if not text:
            continue
        if "[Request interrupted by user" in text:
            latest = "interrupted"
        elif entry.get("type") == "assistant":
            latest = "other"
        elif entry.get("type") == "user" and not text.startswith("<"):
            latest = "other"  # a real user reply, not a tool result / command

    return ("interrupted" if latest == "interrupted" else "", title, cwd)


def discover_sessions() -> list[Session]:
    """All sessions from every agent with transcripts on disk, newest
    activity first (`providers.discoverable_providers`)."""
    # Local import breaks the sessions<->providers cycle (providers imports the
    # parsing helpers above at module load; this runs only at call time).
    from .providers import discoverable_providers

    sessions: list[Session] = []
    for provider in discoverable_providers():
        sessions.extend(provider.discover())
    sessions.sort(key=lambda s: s.mtime, reverse=True)
    return sessions


@dataclass
class SessionDetails:
    """Full-transcript statistics for the details dialog."""

    user_messages: int = 0
    assistant_messages: int = 0
    tool_calls: int = 0
    models: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    first_timestamp: str | None = None
    last_timestamp: str | None = None
    file_size: int = 0
    # Recent (role, text) messages, oldest first, for the transcript peek.
    messages: list[tuple[str, str]] = field(default_factory=list)
    # MCP server name -> number of tool calls in this session.
    mcp_tools: dict[str, int] = field(default_factory=dict)


def parse_details(path: Path) -> SessionDetails:
    """Scan the whole transcript. Run off the main thread for big files."""
    details = SessionDetails()
    models: set[str] = set()
    recent: deque[tuple[str, str]] = deque(maxlen=PEEK_MESSAGES)
    try:
        details.file_size = path.stat().st_size
    except OSError:
        pass
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(entry, dict):
                    continue
                ts = entry.get("timestamp")
                if isinstance(ts, str):
                    details.first_timestamp = details.first_timestamp or ts
                    details.last_timestamp = ts
                etype = entry.get("type")
                message = entry.get("message") or {}
                content = message.get("content")
                if etype == "user":
                    text = _extract_text(content).strip()
                    # Skip tool results and harness-injected content
                    if text and not text.startswith("<"):
                        details.user_messages += 1
                        recent.append(("user", " ".join(text.split())[:500]))
                elif etype == "assistant":
                    details.assistant_messages += 1
                    model = message.get("model")
                    if isinstance(model, str) and not model.startswith("<"):
                        models.add(model)
                    usage = message.get("usage") or {}
                    details.input_tokens += usage.get("input_tokens") or 0
                    details.output_tokens += usage.get("output_tokens") or 0
                    details.cache_read_tokens += usage.get("cache_read_input_tokens") or 0
                    if isinstance(content, list):
                        for b in content:
                            if not (isinstance(b, dict) and b.get("type") == "tool_use"):
                                continue
                            details.tool_calls += 1
                            name = b.get("name")
                            # MCP tools are named mcp__<server>__<tool>
                            if isinstance(name, str) and name.startswith("mcp__"):
                                parts = name.split("__")
                                if len(parts) >= 2 and parts[1]:
                                    server = parts[1]
                                    details.mcp_tools[server] = details.mcp_tools.get(server, 0) + 1
                    text = _extract_text(content).strip()
                    if text:
                        recent.append(("assistant", " ".join(text.split())[:500]))
    except OSError:
        pass
    details.models = sorted(models)
    details.messages = list(recent)
    return details


def export_markdown(path: Path, title: str, session_id: str, cwd: str | None) -> str:
    """Render a whole transcript to Markdown. Run off the main thread."""
    out: list[str] = [f"# {title}", ""]
    meta = [f"- **Session:** `{session_id}`"]
    if cwd:
        meta.append(f"- **Project:** `{cwd}`")
    first_ts: str | None = None
    last_ts: str | None = None
    turns: list[str] = []

    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(entry, dict):
                    continue
                ts = entry.get("timestamp")
                if isinstance(ts, str):
                    first_ts = first_ts or ts
                    last_ts = ts
                etype = entry.get("type")
                message = entry.get("message") or {}
                content = message.get("content")
                if etype == "user":
                    text = _extract_text(content).strip()
                    if text and not text.startswith("<"):
                        turns.append(f"### You\n\n{text}")
                elif etype == "assistant":
                    text = _extract_text(content).strip()
                    tools = []
                    if isinstance(content, list):
                        tools = [
                            b["name"]
                            for b in content
                            if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name")
                        ]
                    if not text and not tools:
                        continue
                    block = "### Claude"
                    if text:
                        block += f"\n\n{text}"
                    if tools:
                        used = ", ".join(f"`{name}`" for name in tools)
                        block += f"\n\n*Used {used}*"
                    turns.append(block)
    except OSError:
        pass

    if first_ts:
        meta.append(f"- **Created:** {first_ts}")
    if last_ts:
        meta.append(f"- **Last activity:** {last_ts}")
    out.extend(meta)
    out.append("\n---\n")
    out.append("\n\n".join(turns) if turns else "_No messages._")
    out.append("")
    return "\n".join(out)


def configured_mcp_servers(cwd: str | None) -> list[str]:
    """MCP servers available to a session: global servers from ~/.claude.json
    plus any configured for the session's project directory. Read-only."""
    try:
        data = json.loads(CLAUDE_CONFIG.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict):
        return []
    servers: set[str] = set()
    global_servers = data.get("mcpServers")
    if isinstance(global_servers, dict):
        servers.update(global_servers)
    projects = data.get("projects")
    if cwd and isinstance(projects, dict):
        project = projects.get(cwd)
        if isinstance(project, dict) and isinstance(project.get("mcpServers"), dict):
            servers.update(project["mcpServers"])
    return sorted(servers)


@dataclass
class McpServer:
    name: str
    summary: str  # short description: transport + command/url


@dataclass
class McpConfig:
    """Read-only snapshot of MCP servers configured in ~/.claude.json."""

    global_servers: list[McpServer] = field(default_factory=list)
    # (project_path, servers) for projects that define their own servers
    project_servers: list[tuple[str, list[McpServer]]] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.global_servers and not self.project_servers


def _summarize_mcp(config: object) -> str:
    if not isinstance(config, dict):
        return ""
    transport = config.get("type")
    url = config.get("url")
    if url:
        return f"{transport or 'http'} · {url}"
    command = config.get("command")
    if command:
        args = config.get("args") or []
        joined = " ".join(str(a) for a in args) if isinstance(args, list) else ""
        return f"{transport or 'stdio'} · {command} {joined}".strip()
    return transport or "—"


def _servers_from(mapping: object) -> list[McpServer]:
    if not isinstance(mapping, dict):
        return []
    return [McpServer(name, _summarize_mcp(cfg)) for name, cfg in sorted(mapping.items())]


def read_mcp_config() -> McpConfig:
    """All configured MCP servers — global and per-project. Read-only."""
    try:
        data = json.loads(CLAUDE_CONFIG.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return McpConfig()
    if not isinstance(data, dict):
        return McpConfig()
    config = McpConfig(global_servers=_servers_from(data.get("mcpServers")))
    projects = data.get("projects")
    if isinstance(projects, dict):
        for path, project in sorted(projects.items()):
            if isinstance(project, dict):
                servers = _servers_from(project.get("mcpServers"))
                if servers:
                    config.project_servers.append((path, servers))
    return config
