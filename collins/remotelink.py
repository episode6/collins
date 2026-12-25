# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The claude.ai address of a session that is under Remote Control.

The CLI registers a remote-controlled session with claude.ai and writes the
id it got into the transcript (the ``bridge-session`` record,
``remotearchive.bridge_session_id``); claude.ai serves the same session at
``/code/session_<id>`` with the record's ``cse_`` prefix gone. Neither the
record nor the address is documented, so anything unexpected is "no link".

The record says the session was registered, not that it still is: the CLI
keeps the id across a resume and writes nothing when Remote Control is
turned off.

GTK-free. ``session_url`` scans the whole transcript: off the main loop.
``LinkCache`` is for the main loop: it reads at most a tail and a head of a
file, then only what was appended, and nothing once it has the id.
``on_at_startup`` reads two small settings files.
"""

from __future__ import annotations

import logging
import os
import re
from collections import OrderedDict
from pathlib import Path
from typing import BinaryIO, NamedTuple

from . import claudemodels
from .remotearchive import bridge_session_id, last_bridge_id

log = logging.getLogger(__name__)

_BRIDGE_ID = re.compile(r"cse_([A-Za-z0-9_-]{8,64})")


def url_for(bridge_id: str | None) -> str:
    """The session's page for a ``cse_<rest>`` id, or ``""`` for any other."""
    match = _BRIDGE_ID.fullmatch(bridge_id or "")
    return f"https://claude.ai/code/session_{match[1]}" if match else ""


def session_url(jsonl_path: Path | None) -> str:
    """The page of the session *jsonl_path* is the transcript of; ``""``
    when it never was under Remote Control or cannot be read."""
    return url_for(bridge_session_id(jsonl_path)) if jsonl_path is not None else ""


# The CLI writes the record again as a session goes on, so the last one is near
# the end: within 35 KB of it in each of 150 transcripts (2026-12-24), and the
# first within 653 KB of the start. The id never changes: 149 of the 150 carry
# several records, and in none do two differ, a resumed session's included.
TAIL_BYTES = 256 * 1024
HEAD_BYTES = 2 * 1024 * 1024


def bridge_id_bounded(jsonl_path: Path) -> str | None:
    """The transcript's bridge id from its last ``TAIL_BYTES``, else from its
    first ``HEAD_BYTES``; None when neither holds one or the file can't be
    read. Never the whole file, so an id between the two is not found."""
    try:
        with open(jsonl_path, "rb") as handle:
            return _first_read(handle, os.fstat(handle.fileno()).st_size)[0]
    except (OSError, ValueError) as err:  # ValueError: a path with a NUL in it
        log.debug("remotelink: cannot read %s: %s", jsonl_path, err)
        return None


def _first_read(handle: BinaryIO, size: int) -> tuple[str | None, int]:
    """The id in the tail or the head of a file of *size* bytes, and where to
    read on from: past the last newline seen, so that a line still being
    written is read whole the next time."""
    start = max(0, size - TAIL_BYTES)
    handle.seek(start)
    tail = handle.read(size - start)
    end = tail.rfind(b"\n") + 1
    # A tail that is all one line is given up, like the middle of the file.
    offset = start + (end or len(tail)) if start else end
    found = _last_id(tail.partition(b"\n")[2] if start else tail)  # begun mid-line
    if found is None and start:
        handle.seek(0)
        found = _last_id(handle.read(HEAD_BYTES).rpartition(b"\n")[0])
    return found, offset


def _read_on(handle: BinaryIO, offset: int, size: int) -> tuple[str | None, int]:
    """The id in what was appended since *offset*, of a file now of *size*
    bytes, and where to read on from. At most the last ``TAIL_BYTES`` of it."""
    start = max(offset, size - TAIL_BYTES)
    cut = start > offset
    handle.seek(start)
    data = handle.read(size - start)
    end = data.rfind(b"\n") + 1
    if not end:
        return None, start + len(data) if cut else offset
    lines = data[:end]
    return _last_id(lines.partition(b"\n")[2] if cut else lines), start + end


def _last_id(data: bytes) -> str | None:
    return last_bridge_id(data.decode("utf-8", "replace").split("\n"))


CACHE_MAX = 1000


class _Miss(NamedTuple):
    """A file with no link so far: which one, its size when it was last read,
    and where to read on from (None: its first read never finished)."""

    dev: int
    ino: int
    size: int
    offset: int | None


class LinkCache:
    """The link per transcript. An id is kept for good (it never changes); a
    file without one is read on from where the last read ended, once it has
    grown, and from the start only when it is another file or was cut short.
    One thread's; the first read of a file is at most ``TAIL_BYTES`` and
    ``HEAD_BYTES`` and each later one ``TAIL_BYTES``, so that thread may be
    the main loop's."""

    def __init__(self) -> None:
        self._found: OrderedDict[str, str] = OrderedDict()  # path -> bridge id
        self._missed: OrderedDict[str, _Miss] = OrderedDict()

    def link(self, jsonl_path: Path | None) -> str:
        """The page of the session *jsonl_path* is the transcript of, or
        ``""``."""
        if jsonl_path is None:
            return ""
        try:
            return self._link(str(jsonl_path))
        except Exception:  # an undocumented record: no link, never a crash
            log.debug("remotelink: no link for %s", jsonl_path, exc_info=True)
            return ""

    def _link(self, path: str) -> str:
        if path in self._found:
            self._found.move_to_end(path)
            return url_for(self._found[path])
        with open(path, "rb") as handle:
            now = os.fstat(handle.fileno())  # of the file opened, which may grow meanwhile
            size, miss = now.st_size, self._missed.get(path)
            if miss is not None and (
                (miss.dev, miss.ino) != (now.st_dev, now.st_ino) or size < (miss.offset or 0)
            ):
                miss = None  # another file, or a shorter one: never seen
            if miss is not None and size in (miss.size, miss.offset):
                self._missed.move_to_end(path)
                return ""
            seen = _Miss(now.st_dev, now.st_ino, size, miss.offset if miss is not None else None)
            # Noted before the read, so that one which fails is not tried again
            # at this size.
            _keep(self._missed, path, seen)
            if seen.offset is None:
                bridge_id, offset = _first_read(handle, size)
            else:
                bridge_id, offset = _read_on(handle, seen.offset, size)
        url = url_for(bridge_id)
        if bridge_id is not None and url:
            del self._missed[path]
            _keep(self._found, path, bridge_id)
        else:
            _keep(self._missed, path, seen._replace(offset=offset))
        return url


def _keep(entries: OrderedDict, path: str, value: object) -> None:
    """*value* under *path*, the least recently used past ``CACHE_MAX`` gone."""
    entries[path] = value
    entries.move_to_end(path)
    while len(entries) > CACHE_MAX:
        entries.popitem(last=False)


STARTUP_KEY = "remoteControlAtStartup"
RC_ON = "on"
RC_OFF_MANAGED = "off-managed"  # by the managed file: the user cannot turn it on
RC_OFF = "off"
RC_UNSET = "unset"


def on_at_startup() -> str:
    """What the settings of Claude Code say of putting every new session under
    Remote Control, one of the four above: the managed file's word, else the
    user's own; a word is a JSON ``true`` or ``false``. A ``true`` of a
    project's files is ignored by the CLI ("repo-scoped settings cannot enable
    Remote Control"); a ``false`` there is one project's, and not read here
    (code.claude.com/docs/en/remote-control, and the CLI's own text, 2.1.358).

    **Unset is not off**: the CLI's default then holds (the organization's, else
    its own), which no file says, and settings from a server are in none either.
    The same for a file that cannot be read, whatever a lesser one says."""
    managed, user = claudemodels.cli_settings_read()
    for settings, off in ((managed, RC_OFF_MANAGED), (user, RC_OFF)):
        if settings is None:
            return RC_UNSET
        value = settings.get(STARTUP_KEY)
        if isinstance(value, bool):
            return RC_ON if value else off
    return RC_UNSET
