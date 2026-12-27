# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Files over the API, the client's end (split-service spec §3.23, PR-2.3).

The editor opens no file of the project's and writes none: every path is
a path on the service's machine, and this module is how `editor.py`
reaches them.

- `read(path)` is `fs.read`: the file's text with the encoding the
  service decoded it as, its mtime (what the save that follows expects)
  and its size, or `binary`. `write(path, text, expect_mtime, encoding)`
  is `fs.write`: the new mtime, or a `RequestRefused` whose error is
  ``stale`` (`is_stale`) when the file moved underneath the editor since
  its last read or write — the editor's "changed on disk" dialog. Both
  block on the link's sync channel, so the editor calls them on a worker
  thread and lands the answer at `GLib.PRIORITY_DEFAULT`.
- `Watcher` is the editor's file monitors, installed on the service:
  `watch(path, listener)` sends `fs.watch` under a handle this client
  mints and hands every `file-changed` event for that handle to the
  listener (on the main loop, where the link lands events); `unwatch`
  sends `fs.unwatch`. A reconnect loses the service's watches, so
  `reset()` sends every live watch again.

PR-2.4 adds the tree's, quick open's and the roots' reads, blocking on
the sync channel like `read` (a worker thread's; `off_main` is the
pattern: the work on a daemon thread, its answer landed at
`GLib.PRIORITY_DEFAULT`):

- `stat_path(path, root)` is `fs.stat`: the kind (a symlink followed), a
  file's size, the mtime and `inside`, whether the path resolves inside
  *root* (the asking editor's; every root the service knows when None).
- `list_dir(path, root, hidden)` is `fs.list`: the directory's entries in
  the tree's order with the ignored names marked, and `truncated`.
- `walk_root(root, hidden)` is `fs.walk`: every file under the root, relative,
  at most 20 000, and `truncated`.
- `Watcher.watch(path, listener, kind=WATCH_DIR)` watches a directory's
  entries; its listener hears `dir-changed {handle, path}`.

PR-2.5 adds the tree's file operations, blocking like the rest:
`rename_path(path, target, root)` is `fs.rename` (the renamed file's
mtime; `rename_reason` names the rule a refusal broke), `paste_files
(entries, target, cut, root)` is `fs.paste` (a `PasteOutcome` per entry,
each landed file's mtime with it; the entries go in slices of
`protocol.FS_PASTE_MAX`, one request each, and the wait is as long as the
move takes, `PASTE_TIMEOUT_S`: D41, D42), `make_dir(path, root)` is
`fs.mkdir`; and `clipboard_scope()` is what the file clipboard may say
(D35): the link's `service_id` and its `local` proof.

PR-2.6 adds the links' reads (`terminal`'s click gate and bare root-name
links), blocking the same way:

- `present(path)` is `fs.stat` as the click's gate wants it: whether
  anything is at the path (a dangling link is not).
- `root_names(root)` is `fs.names`: the non-directory names of a root, and
  `truncated`; the root's watch is `Watcher.watch(root, listener,
  kind=WATCH_DIR)` and its `dir-changed` is the cue to ask again.
  `covers(root, cwds)` is when a root the service refused is worth
  asking about again (PR-3.2): a session listed at it or above it.

PR-3.2 adds the path picker's two (D60), unconfined on the service:
`list_dirs(path, hidden)` is `fs.dirs` (the folder listed, its
subfolders as `(name, symlink)`, `truncated`) and `new_dir(path)` is
`fs.newdir` (the folder made). The picker never sends `fs.list` or
`fs.mkdir`, which stay the editor's, confined to its tree root.

`install(link)` wires the module's watcher (the app, once the link is
connected; a harness, its own link); the reads and writes go through
`apilink.current()` as every other ask of the service. GTK-free; the
unit tests drive it through a fake link.
"""

from __future__ import annotations

import inspect
import logging
import os
import threading
import types
from collections.abc import Callable
from dataclasses import dataclass

from gi.repository import GLib

from . import apilink, weakly
from .api import protocol
from .api.protocol import RequestRefused
from .i18n import N_, _
from .projectfiles import PasteError, RenameError
from .sessions import worktree_project_root

log = logging.getLogger(__name__)

# A read or write of a file of FILE_TEXT_MAX over a loaded service.
CALL_TIMEOUT_S = 60.0
# An `fs.paste`: a folder copy or a cut across filesystems takes as long as
# it takes, and the client waits for it (D41) — the sync channel pipelines
# calls, so nothing else waits behind it, and the link's death ends the
# wait sooner (`_fail_pending`). A day is a guard against a hung service
# thread, not a deadline.
PASTE_TIMEOUT_S = 24 * 3600.0

Listener = Callable[[dict], None]


@dataclass(frozen=True)
class FileText:
    """What `fs.read` answered."""

    text: str
    encoding: str
    mtime: int
    size: int
    binary: bool


@dataclass(frozen=True)
class Written:
    """What `fs.write` answered."""

    mtime: int
    size: int
    encoding: str


@dataclass(frozen=True)
class Stat:
    """What `fs.stat` answered."""

    kind: str
    size: int | None
    mtime: int | None
    inside: bool
    # The path the service stat'ed: the one asked about, a `~` expanded
    # with the service's home (PR-3.0 item 4); "" from an older service.
    path: str = ""
    # A folder's alone: whether it holds no entry at all (dotted names
    # counted). None for anything else, for a folder the service could
    # not read, and from an older service.
    empty: bool | None = None

    @property
    def is_file(self) -> bool:
        return self.kind == "file"

    @property
    def is_dir(self) -> bool:
        return self.kind == "dir"


@dataclass(frozen=True)
class Entry:
    """One entry of an `fs.list`: a file, a directory, or a symlink to a
    directory inside the root (a folder never expanded)."""

    name: str
    kind: str
    ignored: bool

    @property
    def is_dir(self) -> bool:
        return self.kind != "file"

    @property
    def expandable(self) -> bool:
        return self.kind == "dir"


# What every `fs.*` answers on a service that serves no `files` (D5, ruling
# 17): nothing crosses the wire, and the editor's banner says this instead of
# a refusal per open.
NO_FILES = N_("This service has no files")


def no_files() -> RequestRefused:
    return RequestRefused(protocol.ERROR_UNKNOWN, NO_FILES, {})


def refusal_words(refusal: RequestRefused) -> str:
    """A refusal's msgid translated and filled, for a banner (§3.14); the
    code when the service sent no words."""
    try:
        return _(refusal.msgid).format_map(refusal.details) if refusal.msgid else refusal.error
    except (KeyError, IndexError, ValueError):
        return refusal.msgid


def refusal_line(refusal: RequestRefused) -> str:
    """A refusal's words for a log: English, filled, on one line."""
    try:
        words = refusal.msgid.format_map(refusal.details) if refusal.msgid else refusal.error
    except (KeyError, IndexError, ValueError):
        words = refusal.msgid
    return " ".join(words.split())


def is_stale(refusal: RequestRefused) -> bool:
    return refusal.error == protocol.ERROR_STALE


def read(path: str, max_bytes: int | None = None) -> FileText:
    """`fs.read` of *path*: blocking, on the caller's thread (a worker's).
    Raises `RequestRefused` (``refused`` over the cap or outside every
    root, ``gone`` for a file that is not there, ``failed``)."""
    if not apilink.has(protocol.CAP_FILES):
        raise no_files()
    message: dict = {"t": "fs.read", "path": path}
    if max_bytes is not None:
        message["max"] = int(max_bytes)
    fields = apilink.call(message, timeout=CALL_TIMEOUT_S)
    return FileText(
        text=str(fields.get("text", "")),
        encoding=str(fields.get("encoding") or protocol.FILE_ENCODING_UTF8),
        mtime=int(fields.get("mtime", 0)),
        size=int(fields.get("size", 0)),
        binary=bool(fields.get("binary", False)),
    )


def write(
    path: str, text: str, expect_mtime: int | None, encoding: str = protocol.FILE_ENCODING_UTF8
) -> Written:
    """`fs.write` of *text* to *path*: blocking, on the caller's thread.
    *expect_mtime* is the mtime the last read or write answered (None:
    write regardless). Raises `RequestRefused`; ``stale`` (`is_stale`)
    when the file moved and nothing was written."""
    if not apilink.has(protocol.CAP_FILES):
        raise no_files()
    message = {
        "t": "fs.write",
        "path": path,
        "text": text,
        "expect_mtime": expect_mtime,
        "encoding": encoding if encoding in protocol.FILE_ENCODINGS else protocol.FILE_ENCODING_UTF8,
    }
    fields = apilink.call(message, timeout=CALL_TIMEOUT_S)
    return Written(
        mtime=int(fields.get("mtime", 0)),
        size=int(fields.get("size", 0)),
        encoding=str(fields.get("encoding") or protocol.FILE_ENCODING_UTF8),
    )


def stat_path(
    path: str, root: str | None = None, timeout: float | None = None, check_empty: bool = False
) -> Stat:
    """`fs.stat` of *path* (absolute, or led by `~`, which the service
    expands with its own home): blocking, on the caller's thread (a
    worker's). *root* is what `inside` is of (every root the service knows when
    None). *timeout* is for a caller something waits on (a held launch:
    `checkouts.ask_answer`), CALL_TIMEOUT_S otherwise. *check_empty* asks
    a folder's `empty` too (`Stat.empty`). Raises `RequestRefused`."""
    if not apilink.has(protocol.CAP_FILES):
        raise no_files()
    message: dict = {"t": "fs.stat", "path": str(path)}
    if root is not None:
        message["root"] = str(root)
    if check_empty:
        message["check_empty"] = True
    fields = apilink.call(message, timeout=CALL_TIMEOUT_S if timeout is None else timeout)
    size = fields.get("size")
    mtime = fields.get("mtime")
    where = fields.get("path")
    empty = fields.get("empty")
    return Stat(
        kind=str(fields.get("kind") or "missing"),
        size=int(size) if isinstance(size, int) else None,
        mtime=int(mtime) if isinstance(mtime, int) else None,
        inside=bool(fields.get("inside", False)),
        path=where if isinstance(where, str) else "",
        empty=empty if isinstance(empty, bool) else None,
    )


def list_dir(path: str, root: str, hidden: bool = False) -> tuple[list[Entry], bool]:
    """`fs.list` of the directory *path* under the tree's *root*:
    (entries, truncated). Blocking; raises `RequestRefused`."""
    if not apilink.has(protocol.CAP_FILES):
        raise no_files()
    fields = apilink.call(
        {"t": "fs.list", "path": str(path), "hidden": bool(hidden), "root": str(root)},
        timeout=CALL_TIMEOUT_S,
    )
    entries = [
        Entry(str(item.get("name")), str(item.get("kind")), bool(item.get("ignored")))
        for item in fields.get("entries") or ()
        if isinstance(item, dict)
    ]
    return entries, bool(fields.get("truncated", False))


def walk_root(root: str, hidden: bool = False) -> tuple[list[str], bool]:
    """`fs.walk` of *root*: (relative paths, truncated). Blocking; raises
    `RequestRefused`."""
    if not apilink.has(protocol.CAP_FILES):
        raise no_files()
    fields = apilink.call({"t": "fs.walk", "root": str(root), "hidden": bool(hidden)}, timeout=CALL_TIMEOUT_S)
    return [str(p) for p in fields.get("paths") or ()], bool(fields.get("truncated", False))


def locate(path: str) -> str | None:
    """Where something is at *path* on the service's machine, or None:
    `fs.stat`'s answer as the click's gate wants it (`present`), with the
    path the service stat'ed (a `~` expanded there with its home, PR-3.0
    item 4). Blocking; a refusal or no link is None."""
    try:
        found = stat_path(path)
    except RequestRefused:
        return None
    if found.kind in ("missing", "symlink"):
        return None
    return found.path or path


def present(path: str) -> bool:
    """Whether anything is at *path* on the service's machine: `fs.stat`'s
    kind is a file, a directory or something else (a dangling symlink and
    a missing path are not). Blocking; a refusal or no link is "no" (the
    click's gate fails soft: nothing opens)."""
    try:
        return stat_path(path).kind not in ("missing", "symlink")
    except RequestRefused:
        return False


def root_names(root: str) -> tuple[list[str], bool]:
    """`fs.names` of *root*: (the names that are not directories,
    truncated). Blocking; raises `RequestRefused`."""
    if not apilink.has(protocol.CAP_FILES):
        raise no_files()
    fields = apilink.call({"t": "fs.names", "root": str(root)}, timeout=CALL_TIMEOUT_S)
    return [str(n) for n in fields.get("names") or ()], bool(fields.get("truncated", False))


def covers(root: str, cwds) -> bool:
    """Whether a session working in one of *cwds* makes *root* a folder
    the service may now answer about: a cwd that is the root or one of its
    parents, or the project a Claude worktree among them belongs to (what
    the service's `files.roots` counts). A cue to ask again, nothing more:
    the service decides (PR-2.8's nit 2, PR-3.2). Text only: no disk."""
    if not root:
        return False
    target = os.path.normpath(root)
    for cwd in cwds:
        if not isinstance(cwd, str) or not cwd:
            continue
        for known in (cwd, worktree_project_root(cwd)):
            if not known:
                continue
            known = os.path.normpath(known)
            if target == known or target.startswith(known.rstrip("/") + "/"):
                return True
    return False


def off_main(
    work: Callable[[], object], land: Callable[[str, object], None], name: str = "remotefiles"
) -> None:
    """*work* (a blocking call of the service's) on a daemon thread;
    `land(kind, value)` on the main loop at `GLib.PRIORITY_DEFAULT` with
    ``("ok", result)`` or ``("refused", RequestRefused)`` — anything else
    the work raised (the link gone mid-call, a bug) lands as a ``failed``
    refusal, never a hang."""

    def run() -> None:
        try:
            result: tuple[str, object] = ("ok", work())
        except RequestRefused as refusal:
            result = ("refused", refusal)
        except Exception as exc:
            log.exception("remotefiles: %s failed", name)
            result = ("refused", RequestRefused(protocol.ERROR_FAILED, str(exc), {}))
        GLib.idle_add(lambda: land(*result) and False, priority=GLib.PRIORITY_DEFAULT)

    threading.Thread(target=run, name=name, daemon=True).start()


# -- file operations and the clipboard (PR-2.5) -----------------------------------------------


@dataclass
class PasteOutcome:
    """What became of one clipboard entry (`fs.paste`'s result): *target*
    is where it landed (None when it didn't), *error* why not
    (`editorfiles.PasteError`), *message* the OS's words for a FAILED one,
    *mtime* the landed file's (None for a folder, or nothing landed: what
    an editor holding a moved file open takes). The shape
    `editorfiles.paste_entries` answered before the paste moved to the
    service, with paths as strings."""

    source: str
    target: str | None = None
    error: PasteError | None = None
    message: str = ""
    mtime: int | None = None


def rename_path(path: str, target: str, root: str) -> int | None:
    """`fs.rename` of *path* to *target* (the same directory's) inside
    *root*: blocking, on the caller's thread (a worker's). The renamed
    file's mtime (None for a folder, or a name that was unchanged).
    Raises `RequestRefused`; `rename_reason` names the rule a refusal
    broke."""
    if not apilink.has(protocol.CAP_FILES):
        raise no_files()
    fields = apilink.call(
        {"t": "fs.rename", "path": str(path), "target": str(target), "root": str(root)},
        timeout=CALL_TIMEOUT_S,
    )
    mtime = fields.get("mtime")
    return int(mtime) if isinstance(mtime, int) and not isinstance(mtime, bool) else None


def rename_reason(refusal: RequestRefused) -> RenameError | None:
    """The rule a refused `fs.rename` broke (its `reason`), or None for a
    refusal that names none (a failure, a root the service does not know)."""
    try:
        return RenameError(refusal.details.get("reason"))
    except ValueError:
        return None


def paste_files(entries: list[str], target: str, cut: bool, root: str) -> list[PasteOutcome]:
    """`fs.paste` of *entries* into the folder *target* inside *root*, a
    move when *cut*: blocking, on the caller's thread, for as long as the
    move takes (`PASTE_TIMEOUT_S`, D41). One outcome per entry, in order.

    The entries go in slices of `protocol.FS_PASTE_MAX`, one request each
    (D42): a slice refused before anything landed raises its
    `RequestRefused` as one request's would (an invalid list, a root the
    service does not know: the "Couldn't paste" banner); one refused after
    something landed ends the batching, its entries and the unsent ones
    answered as `FAILED` outcomes carrying the refusal's words, so the
    caller always sees one outcome per entry, spends the cut only for
    what landed and counts the rest."""
    if not apilink.has(protocol.CAP_FILES):
        raise no_files()
    entries = [str(e) for e in entries]
    outcomes: list[PasteOutcome] = []
    for start in range(0, len(entries), protocol.FS_PASTE_MAX):
        batch = entries[start : start + protocol.FS_PASTE_MAX]
        message = {"t": "fs.paste", "entries": batch, "target": str(target), "cut": bool(cut)}
        message["root"] = str(root)
        try:
            fields = apilink.call(message, timeout=PASTE_TIMEOUT_S)
        except RequestRefused as refusal:
            if not any(o.target is not None for o in outcomes):
                raise
            words = refusal_words(refusal)
            outcomes.extend(PasteOutcome(entry, None, PasteError.FAILED, words) for entry in entries[start:])
            return outcomes
        outcomes.extend(_paste_outcomes(fields))
    return outcomes


def _paste_outcomes(fields: dict) -> list[PasteOutcome]:
    """One request's `results` as outcomes: an `error` this client does
    not know reads as `FAILED`, never as a landing."""
    outcomes: list[PasteOutcome] = []
    for item in fields.get("results") or ():
        if not isinstance(item, dict):
            continue
        error = item.get("error")
        try:
            paste_error = PasteError(error) if error is not None else None
        except ValueError:
            paste_error = PasteError.FAILED
        landed = item.get("target")
        mtime = item.get("mtime")
        outcomes.append(
            PasteOutcome(
                str(item.get("source", "")),
                str(landed) if isinstance(landed, str) else None,
                paste_error,
                str(item.get("message") or ""),
                int(mtime) if isinstance(mtime, int) and not isinstance(mtime, bool) else None,
            )
        )
    return outcomes


class StatProbes:
    """`clonerepo.destination_status`'s probes over the service's machine,
    for one check of *destination* (a worker thread's calls; each raises
    `RequestRefused`). `kind_of` is `fs.stat`, asked with `check_empty` for
    the destination alone (the folders the walk climbs through are never
    asked whether they are empty, so they cost no folder read), and that
    reply for a folder says whether it is `empty`, so `is_empty` of it
    costs no second request. A service that predates `empty`, or a folder
    the service cannot list, is asked `fs.dirs` instead, which lists
    subfolders only: a folder holding nothing but files reads as empty
    there, and git's own refusal at clone time says otherwise; a refusal
    of that `fs.dirs` reaches the caller. *timeout* bounds each request."""

    def __init__(self, destination: str, timeout: float | None = None) -> None:
        self._destination = destination
        self._timeout = timeout
        self._stats: dict[str, Stat] = {}

    def kind_of(self, path: str) -> str:
        found = stat_path(path, timeout=self._timeout, check_empty=path == self._destination)
        self._stats[path] = found
        return found.kind

    def is_empty(self, path: str) -> bool:
        found = self._stats.get(path)
        if found is not None and found.empty is not None:
            return found.empty
        return not list_dirs(path, hidden=True, timeout=self._timeout).folders


@dataclass(frozen=True)
class Dirs:
    """What `fs.dirs` answered: the folder listed (`~` expanded and
    normalised by the service), its subfolders as `(name, symlink)` in
    the service's order, and whether the list was cut."""

    path: str
    folders: list[tuple[str, bool]]
    truncated: bool


def list_dirs(path: str, hidden: bool = False, timeout: float | None = None) -> Dirs:
    """`fs.dirs` of *path* (absolute, or led by `~`, the service's home):
    blocking, on the caller's thread. *timeout* as `stat_path`'s. Raises
    `RequestRefused` (``gone`` when no folder is there; ``unknown`` from a
    service without it)."""
    if not apilink.has(protocol.CAP_FILES):
        raise no_files()
    fields = apilink.call(
        {"t": "fs.dirs", "path": str(path), "hidden": bool(hidden)},
        timeout=CALL_TIMEOUT_S if timeout is None else timeout,
    )
    where = fields.get("path")
    return Dirs(
        path=where if isinstance(where, str) else str(path),
        folders=[
            (str(item.get("name")), bool(item.get("symlink")))
            for item in fields.get("entries") or ()
            if isinstance(item, dict) and item.get("name")
        ],
        truncated=bool(fields.get("truncated", False)),
    )


def new_dir(path: str) -> str:
    """`fs.newdir` of *path*: one folder made under a folder that is
    there; the path made. Blocking. Raises `RequestRefused` (its `reason`
    one of `protocol.FS_MKDIR_REASONS`)."""
    if not apilink.has(protocol.CAP_FILES):
        raise no_files()
    fields = apilink.call({"t": "fs.newdir", "path": str(path)}, timeout=CALL_TIMEOUT_S)
    made = fields.get("path")
    return made if isinstance(made, str) else str(path)


def make_dir(path: str, root: str) -> None:
    """`fs.mkdir` of the folder *path* inside *root*: blocking, on the
    caller's thread. Raises `RequestRefused` (its `reason` one of
    `protocol.FS_MKDIR_REASONS`)."""
    if not apilink.has(protocol.CAP_FILES):
        raise no_files()
    apilink.call({"t": "fs.mkdir", "path": str(path), "root": str(root)}, timeout=CALL_TIMEOUT_S)


@dataclass(frozen=True)
class ClipboardScope:
    """What the file clipboard may say (D35): the service whose paths it
    carries (`collins://<service_id>/<path>`), and whether this client is
    `local` to it, so a `file:` URI names the same file on both sides."""

    service_id: str | None
    local: bool


def clipboard_scope() -> ClipboardScope:
    """The current link's scope: its hello's `service_id` and its `local`
    proof (`apilink.is_local`, which is `App.local`: PR-2.8). With no
    link, no service and not local: nothing is put on the clipboard but
    the plain text, and nothing is read back."""
    link = apilink.current()
    if link is None:
        return ClipboardScope(None, False)
    hello = getattr(link, "hello", None) or {}
    service_id = hello.get("service_id") if isinstance(hello, dict) else None
    return ClipboardScope(
        str(service_id) if isinstance(service_id, str) and service_id else None,
        apilink.is_local(),
    )


class Watcher:
    """The editor's file watches on the service (see the module
    docstring). *link_of* is where the link comes from (`apilink.current`
    by default: the app's, or a harness's)."""

    def __init__(self, link_of: Callable[[], apilink.Link | None] = apilink.current) -> None:
        self._link_of = link_of
        self._lock = threading.Lock()
        self._next = 1
        # handle -> _Watch; a listener that is a bound method is held
        # weakly (`_held_weakly`), so a pane dropped without its
        # `shutdown` does not live on through its watches: a dead listener's
        # watch is dropped at the next event.
        self._watches: dict[str, _Watch] = {}
        self._installed_on: apilink.Link | None = None
        # What hears a reconnect after the watches are re-sent (`on_reset`:
        # a file tree lists its folders again), held weakly.
        self._reset_listeners: list[Callable[[], Callable[[], None] | None]] = []

    def install(self, link: apilink.Link) -> None:
        """Hear the link's `file-changed` events (once per link: a
        reconnect keeps the link and its handlers)."""
        if self._installed_on is link:
            return
        if self._installed_on is not None:
            for name in _EVENTS:
                self._installed_on.off(name, self._on_changed)
        for name in _EVENTS:
            link.on(name, self._on_changed)
        self._installed_on = link

    def uninstall(self) -> None:
        if self._installed_on is not None:
            for name in _EVENTS:
                self._installed_on.off(name, self._on_changed)
            self._installed_on = None

    @property
    def installed(self) -> bool:
        """Whether a link with the `files` capability is installed: with
        none (an older service) no watch is sent, and the editor's reads
        and writes come back refused."""
        return self._installed_on is not None

    def watch(
        self, path: str, listener: Listener, mtime: int | None = None, kind: str = protocol.WATCH_FILE
    ) -> str:
        """Watch *path* for *listener*: the handle, which `unwatch` takes.
        *kind* is WATCH_FILE (`file-changed`) or WATCH_DIR (a directory's
        entries, `dir-changed`; no *mtime*).
        *mtime* is the file as the caller last read or wrote it: the
        service's first stat is compared against it, so a change in
        between is one `file-changed` at once (`update` keeps it current
        for a reconnect's `reset`). Non-blocking (`send`); a refusal is
        logged and the watch kept, so a reconnect's `reset` asks again.
        With no link installed the watch is kept and nothing is sent (a
        service with no `files` cap)."""
        with self._lock:
            handle = f"w{self._next}"
            self._next += 1
            self._watches[handle] = _Watch(path, listener, mtime, kind)
        self._send_watch(handle)
        return handle

    def update(self, handle: str | None, mtime: int | None) -> None:
        """The file was read or written again: *mtime* is what a
        reconnect's `reset` seeds the watch with."""
        if handle is None:
            return
        with self._lock:
            watch = self._watches.get(handle)
            if watch is not None:
                watch.mtime = mtime

    def unwatch(self, handle: str | None) -> None:
        if handle is None:
            return
        with self._lock:
            known = self._watches.pop(handle, None)
        if known is None or not self.installed or not apilink.has(protocol.CAP_FILES):
            return
        link = self._link_of()
        if link is not None:
            link.send({"t": "fs.unwatch", "handle": handle}, on_refused=lambda _r: None)

    def watching(self, handle: str) -> bool:
        with self._lock:
            return handle in self._watches

    def reset(self) -> None:
        """A reconnect: the service's watches are gone; every live one is
        sent again under its handle."""
        with self._lock:
            live = list(self._watches)
        for handle in live:
            self._send_watch(handle)
        for ref in list(self._reset_listeners):
            listener = ref()
            if listener is None:
                self._reset_listeners.remove(ref)
                continue
            try:
                listener()
            except Exception:
                log.exception("remotefiles: a reset listener failed")

    def on_reset(self, listener: Callable[[], None]) -> None:
        """Call *listener* after every reconnect's `reset` (a bound method
        is held weakly)."""
        self._reset_listeners.append(_held_weakly(listener))

    def off_reset(self, listener: Callable[[], None]) -> None:
        self._reset_listeners = [ref for ref in self._reset_listeners if ref() not in (None, listener)]

    def _send_watch(self, handle: str) -> None:
        link = self._link_of()
        with self._lock:
            watch = self._watches.get(handle)
        if link is None or not self.installed or watch is None or not apilink.has(protocol.CAP_FILES):
            return
        path = watch.path
        message = {"t": "fs.watch", "path": path, "kind": watch.kind, "handle": handle}
        if watch.mtime is not None and watch.kind == protocol.WATCH_FILE:
            message["mtime"] = watch.mtime
        link.send(
            message,
            on_refused=lambda refusal: log.warning(
                "remotefiles: a watch of %s was refused: %s", path, refusal_line(refusal)
            ),
        )

    def _on_changed(self, event: dict) -> None:
        handle = str(event.get("handle"))
        with self._lock:
            watch = self._watches.get(handle)
        if watch is None:
            return
        listener = watch.listener()
        if listener is None:
            self.unwatch(handle)  # its owner is gone: the watch goes with it
            return
        try:
            listener(dict(event))
        except Exception:
            log.exception("remotefiles: a %s listener failed", event.get("t"))


def _held_weakly(listener: Callable) -> Callable[[], Callable | None]:
    """A callable that answers *listener*, a bound method of what still lives,
    and None once it does not. Anything else is held. Not a
    `weakref.WeakMethod`: a widget whose wrapper Python dropped is alive
    (`weakly`)."""
    if not inspect.ismethod(listener):
        return lambda: listener
    owner_ref, function = weakly.ref(listener.__self__), listener.__func__

    def held() -> Callable | None:
        owner = owner_ref()
        return None if owner is None else types.MethodType(function, owner)

    return held


class _Watch:
    """One watch of the client's: the path, the listener (weakly, for a
    bound method) and the mtime the service's watch is seeded with."""

    __slots__ = ("path", "_ref", "mtime", "kind")

    def __init__(
        self, path: str, listener: Listener, mtime: int | None, kind: str = protocol.WATCH_FILE
    ) -> None:
        self.path = path
        self.mtime = mtime
        self.kind = kind
        self._ref: Callable[[], Listener | None] = _held_weakly(listener)

    def listener(self) -> Listener | None:
        return self._ref()


# The events a watch's listener hears: a file's, a directory's.
_EVENTS = ("file-changed", "dir-changed")

_WATCHER = Watcher()


def watcher() -> Watcher:
    return _WATCHER


def install(link: apilink.Link) -> None:
    """Hear *link*'s `file-changed` events (the app, once connected)."""
    _WATCHER.install(link)


def uninstall() -> None:
    _WATCHER.uninstall()


def reset() -> None:
    """A reconnect: the watches are installed on the service again."""
    _WATCHER.reset()
