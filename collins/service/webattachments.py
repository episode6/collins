# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""A session's attachments, for the web interface: the list on a page, and each
one as a browser takes it.

The records are the window's (`attachrecords`): what is saved for the session,
with what its transcript names over it. A session a window never showed has
nothing saved but its show_images, so the transcript of one that does not run is
read here, once for each version of it (`Transcripts`).

**`gather` is the main loop's and reads no file; everything else is a worker
thread's.** An attachment is asked for by `ref`, a hash of its key that is looked
up in the session's own list: no path comes from an address. The path is then
resolved, a file that is no picture by `blobs.DeliveredFiles` (the path it had
when the service first saw it, so that a link put there later leads nowhere new).

**An agent wrote these files, so none is a page of ours.** `POLICIES` has what
each kind is served under. HTML may run its own inline scripts, since a report
is often drawn by one, but in a sandbox: an origin of its own, with no cookie, and
nothing it can fetch. A picture, video or PDF runs nothing (`nosniff` holds the
browser to the type) and has no sandbox, under which a browser's own video player
is refused the cookie and its PDF viewer does not start.
"""

from __future__ import annotations

import codecs
import hashlib
import logging
import os
import re
import stat
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import quote, urlsplit

from .. import attachrecords, editorfiles, remoteimages
from ..store import _relative_time
from ..transcript import TranscriptModel
from . import blobs

log = logging.getLogger(__name__)

SIZE_MAX = blobs.FILE_MAX_BYTES  # a larger one is listed and not served
PART_MAX = 4 * 1024 * 1024  # the most of a video sent at once: the browser asks for the next
SNIFF = 64 * 1024  # what is read of a file to tell whether it is text
TRANSCRIPTS = 8  # how many are remembered

REF = re.compile(r"[0-9a-f]{32}")
OCTETS = "application/octet-stream"
TEXT = "text/plain; charset=utf-8"

# What a browser shows, by suffix, and the policy it is served under. Anything
# else is text if it reads as text, and a download if not.
TYPES = {
    ".png": ("image/png", "media"),
    ".jpg": ("image/jpeg", "media"),
    ".jpeg": ("image/jpeg", "media"),
    ".gif": ("image/gif", "media"),
    ".webp": ("image/webp", "media"),
    ".avif": ("image/avif", "media"),
    ".bmp": ("image/bmp", "media"),
    ".ico": ("image/x-icon", "media"),
    ".svg": ("image/svg+xml", "still"),
    ".mp4": ("video/mp4", "media"),
    ".m4v": ("video/mp4", "media"),
    ".webm": ("video/webm", "media"),
    ".ogv": ("video/ogg", "media"),
    ".mov": ("video/quicktime", "media"),
    ".mp3": ("audio/mpeg", "media"),
    ".m4a": ("audio/mp4", "media"),
    ".aac": ("audio/aac", "media"),
    ".wav": ("audio/wav", "media"),
    ".ogg": ("audio/ogg", "media"),
    ".oga": ("audio/ogg", "media"),
    ".opus": ("audio/ogg", "media"),
    ".flac": ("audio/flac", "media"),
    ".pdf": ("application/pdf", "pdf"),
    ".html": ("text/html; charset=utf-8", "html"),
    ".htm": ("text/html; charset=utf-8", "html"),
}
POLICIES = {
    "media": "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; "
    "frame-ancestors 'none'",
    "still": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'; sandbox",
    "pdf": "frame-ancestors 'none'",
    "html": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; media-src data: blob:; font-src data:; form-action 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; sandbox allow-scripts",
}


@dataclass(frozen=True)
class Source:
    """What the main loop knows of a session's attachments."""

    session_id: str
    saved: list
    live: list | None  # what the running session's transcript names; None: read `path`
    path: str
    delivered: blobs.DeliveredFiles
    remote: object  # the service's `RemoteBlobs`, or None


@dataclass(frozen=True)
class Served:
    status: int
    content_type: str = ""
    data: bytes = b""
    headers: dict = field(default_factory=dict)


def ref(key: str) -> str:
    """What an attachment is called in an address."""
    return hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def gather(core, session) -> Source:
    """Of the store's *session*. Main loop."""
    live = None
    for running in blobs._session_records(core, session.session_id, handles=False):
        transcript = getattr(running, "transcript", None)
        if transcript is not None and transcript.loaded():
            live = transcript.attachments()
    return Source(
        session.session_id,
        core.state.get_session_attachments(session.session_id),
        live,
        str(session.jsonl_path),
        getattr(core, "delivered_files", None) or blobs.DeliveredFiles(),
        getattr(core, "remote_blobs", None),
    )


class Transcripts:
    """What the transcripts of sessions that do not run name."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._read: OrderedDict[str, tuple[tuple[int, int], list]] = OrderedDict()

    def attachments(self, path: str) -> list:
        try:
            st = os.stat(path)
        except OSError:
            return []
        stamp = st.st_size, st.st_mtime_ns
        with self._lock:
            known = self._read.get(path)
        if known is not None and known[0] == stamp:
            return known[1]
        model = TranscriptModel(path)
        model.update()
        found = model.attachments()
        with self._lock:
            self._read[path] = stamp, found
            self._read.move_to_end(path)
            while len(self._read) > TRANSCRIPTS:
                self._read.popitem(last=False)
        return found


def records(source: Source, transcripts: Transcripts) -> list[attachrecords.Attachment]:
    """The session's attachments, the one seen last first, without those that
    were taken off the list in a window."""
    seen = source.live if source.live is not None else transcripts.attachments(source.path)
    saved = {one.key: one for one in attachrecords.from_records(source.saved)}
    return attachrecords.visible(attachrecords.fold(saved, *seen).values())


def _path(source: Source, one: attachrecords.Attachment) -> str:
    """The file of a local attachment, with no link left in it; "" for a
    picture whose name leads to something that is none."""
    if one.kind != "image":
        return source.delivered.resolved(source.session_id, one.key)
    real = os.path.realpath(one.key)
    return real if editorfiles.is_image_path(real) else ""


def _open(path: str) -> tuple[int, os.stat_result] | None:
    """A regular file's descriptor. *path* is resolved, so a link there is new."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
    except (OSError, ValueError):
        return None
    st = os.fstat(fd)
    if stat.S_ISREG(st.st_mode):
        return fd, st
    os.close(fd)
    return None


def _is_text(head: bytes) -> bool:
    if b"\x00" in head:
        return False
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head)  # it may end inside a character
    except UnicodeDecodeError:
        return False
    return True


def _shown_as(name: str, fd: int) -> tuple[str, str] | None:
    """The type and the policy a browser shows the file under; None for one that
    is only to be downloaded."""
    known = TYPES.get(os.path.splitext(name)[1].lower())
    if known is not None:
        return known
    return (TEXT, "still") if _is_text(os.pread(fd, SNIFF, 0)) else None


def _when(moment: float) -> str:
    try:
        return _relative_time(datetime.fromtimestamp(moment)) if moment else ""
    except (ValueError, OverflowError, OSError):  # state.json can say anything
        return ""


def listed(source: Source, transcripts: Transcripts) -> list[dict]:
    """The attachments as `webpages.render_attachments` takes them."""
    rows = []
    for one in records(source, transcripts):
        name = attachrecords.save_name(one)
        row = {
            "ref": ref(one.key),
            "name": name,
            "label": one.caption or one.context or "",
            "from": "",
            "when": _when(one.last),
            "size": None,
            "state": "gone",
        }
        if one.remote:
            # Fetched when it is asked for, and always a picture.
            if remoteimages.url_error(one.key) is None:
                row["from"], row["state"] = urlsplit(one.key).hostname or "", "shown"
        else:
            path = _path(source, one)
            opened = _open(path) if path else None
            if opened is not None:
                fd, st = opened
                try:
                    row["size"] = st.st_size
                    if st.st_size > SIZE_MAX:
                        row["state"] = "large"
                    else:
                        row["state"] = "shown" if _shown_as(path, fd) else "file"
                except OSError:
                    pass  # it stays "gone"
                finally:
                    os.close(fd)
        rows.append(row)
    return rows


def _span(asked: str | None, size: int) -> tuple[int, int] | None:
    """The first and last byte of a `Range` of one part, at most `PART_MAX` of
    them; None to send the whole file. A start past the end is (size, -1)."""
    match = re.fullmatch(r"\s*bytes=(\d{0,18})-(\d{0,18})\s*", asked or "")
    if match is None or not (match[1] or match[2]):
        return None
    if match[1]:
        first, last = int(match[1]), int(match[2]) if match[2] else size - 1
        if match[2] and last < first:
            return None
    else:
        first, last = max(0, size - int(match[2])), size - 1
    if first >= size:
        return size, -1
    return first, min(last, size - 1, first + PART_MAX - 1)


def _disposition(how: str, name: str) -> str:
    plain = re.sub(r'[^ -~]|["\\%]', "_", name)
    encoded = quote(name.encode("utf-8", "replace"), safe="")
    return f"{how}; filename=\"{plain}\"; filename*=UTF-8''{encoded}"


def serve(source: Source, transcripts: Transcripts, asked: str, download: bool, span: str | None) -> Served:
    """The attachment called *asked*: to look at, or with *download* (or where a
    browser has no way to show it) to keep. *span* is the request's `Range`."""
    one = next((one for one in records(source, transcripts) if ref(one.key) == asked), None)
    if one is None:
        return Served(404)
    if one.remote:
        if source.remote is None or remoteimages.url_error(one.key) is not None:
            return Served(404)
        try:
            path = str(source.remote.cached(one.key) or source.remote.download(one.key))
        except remoteimages.FetchError as err:
            log.info("web interface: %s", err)
            return Served(502)
    else:
        path = _path(source, one)
    opened = _open(path) if path else None
    if opened is None:
        return Served(404)
    fd, st = opened
    try:
        if st.st_size > SIZE_MAX:
            return Served(404)
        name = attachrecords.save_name(one, os.path.splitext(path)[1] if one.remote else "")
        shown = None if download else _shown_as(path, fd)
        if shown is None:
            headers = {"Content-Disposition": _disposition("attachment", name)}
            return Served(200, OCTETS, _read(fd, 0, SIZE_MAX), headers)
        content_type, policy = shown
        headers = {
            "Content-Disposition": _disposition("inline", name),
            "Content-Security-Policy": POLICIES[policy],
        }
        if not content_type.startswith(("video/", "audio/")):
            return Served(200, content_type, _read(fd, 0, SIZE_MAX), headers)
        headers["Accept-Ranges"] = "bytes"
        part = _span(span, st.st_size)
        if part is None:
            return Served(200, content_type, _read(fd, 0, SIZE_MAX), headers)
        first, last = part
        if last < first:
            return Served(416, headers={"Content-Range": f"bytes */{st.st_size}"})
        data = _read(fd, first, last - first + 1)
        if not data:  # it was cut short meanwhile
            return Served(404)
        headers["Content-Range"] = f"bytes {first}-{first + len(data) - 1}/{st.st_size}"
        return Served(206, content_type, data, headers)
    except OSError:
        return Served(404)
    finally:
        os.close(fd)


def _read(fd: int, start: int, most: int) -> bytes:
    with os.fdopen(fd, "rb", closefd=False) as fh:
        fh.seek(start)
        return fh.read(most)
