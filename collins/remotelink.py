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
file, once until the file has grown, and never again once it has the id.
"""

from __future__ import annotations

import logging
import os
import re
from collections import OrderedDict
from pathlib import Path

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
# first within 653 KB of the start.
TAIL_BYTES = 256 * 1024
HEAD_BYTES = 2 * 1024 * 1024


def bridge_id_bounded(jsonl_path: Path) -> str | None:
    """The transcript's bridge id from its last ``TAIL_BYTES``, else from its
    first ``HEAD_BYTES``; None when neither holds one or the file can't be
    read. Never the whole file, so an id between the two is not found."""
    try:
        with open(jsonl_path, "rb") as handle:
            start = max(0, os.fstat(handle.fileno()).st_size - TAIL_BYTES)
            handle.seek(start)
            tail = handle.read(TAIL_BYTES)
            if start:  # begun mid-line
                tail = tail.partition(b"\n")[2]
            found = _last_id(tail)
            if found is None and start:
                handle.seek(0)
                found = _last_id(handle.read(HEAD_BYTES).rpartition(b"\n")[0])
            return found
    except (OSError, ValueError) as err:  # ValueError: a path with a NUL in it
        log.debug("remotelink: cannot read %s: %s", jsonl_path, err)
        return None


def _last_id(data: bytes) -> str | None:
    return last_bridge_id(data.decode("utf-8", "replace").split("\n"))


CACHE_MAX = 1000


class LinkCache:
    """The link per transcript, each file read at most once per size: an id
    never changes once it is there, and a file without one is read again only
    when it has grown. One thread's; the read is bounded
    (``bridge_id_bounded``), so that thread may be the main loop's."""

    def __init__(self) -> None:
        self._found: OrderedDict[str, str] = OrderedDict()  # path -> bridge id
        self._missed: OrderedDict[str, int] = OrderedDict()  # path -> its size then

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
        size = os.stat(path).st_size
        if size <= self._missed.get(path, -1):
            self._missed.move_to_end(path)
            return ""
        # Noted before the read, so that one which fails is not tried again
        # at this size either.
        _keep(self._missed, path, size)
        bridge_id = bridge_id_bounded(Path(path))
        url = url_for(bridge_id)
        if bridge_id is not None and url:
            del self._missed[path]
            _keep(self._found, path, bridge_id)
        return url


def _keep(entries: OrderedDict, path: str, value: object) -> None:
    """*value* under *path*, the least recently used past ``CACHE_MAX`` gone."""
    entries[path] = value
    entries.move_to_end(path)
    while len(entries) > CACHE_MAX:
        entries.popitem(last=False)
