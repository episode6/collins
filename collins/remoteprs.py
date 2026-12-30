# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""The client's end of the pull requests (split-service spec §3.15, PR-1.11).

**The hub's mirror.** `RemotePrStore` is what `store.pr_store` is on a
client: `prstore.PrStore`'s signals (``status-changed``,
``session-changed``, ``pr-attached``) and methods (`records`, `prs`,
`set_records`, `set_prs`, `attach`), over a copy of the service hub's
lists filled by the `pr` events (the subscribe snapshot, then every change)
and its statuses kept by `pr-status` (absorbed into `prstatus`'s cache,
which `prs` and every widget read with `prstatus.known`; an entry already
there changes nothing). **The equality guard holds on both sides**: an identical write is
dropped here without a request or a signal, and an event that brings the
list the mirror already has (the echo of its own write) emits nothing, so
the subscribers that write back what they adopted still start no
carousel. Writes are optimistic: the list and its signals here first, then
`pr.set`; a refusal puts the old list back and says so again. Requests and
events ride two connections, so a write can cross an event on its way here:
it carries the URLs of the list it started from (`base`), and the service
merges it (`prstore.merge_written`) rather than drop what this end had not
heard of. The `pr` event after a merged write is then no echo, and the
mirror adopts it.

**The gh calls** (`perform`, `comment`, `review`, `reply_in_thread`,
`set_thread_resolved`, `fetch_detail`, `fetch_threads`, `fetch_blob`,
`invalidate` and its several-at-once `invalidate_all`, `sweep`, `resync`)
keep the names and return shapes of the
`practions`, `prdetail`, `prblobs` and `prstatus` functions the page, the
menus and the sidebar called, and are requests to the service on the
app's link (`apilink.current`). They block on gh, so they are called from
worker threads, as before. A link that refuses reads as the failure the
function would have answered (an error's words, None, an empty list).

**The details read are kept** (`cached_detail`), for the app's life and by
URL: a page dies with its tab, and a window that shows one session closes a
tab at every switch, so a page alone would load its PR from nothing each
time its session came back. A new page draws the kept copy at once, and
reads again only when that is no longer current (`detail_is_current`).

GTK-free: GLib and GObject only.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from gi.repository import GLib, GObject

from . import apilink, practions, prdetail, prstatus
from .api import protocol
from .api.protocol import RequestRefused
from .i18n import N_, _, translate
from .prstatus import PullRequest
from .prstore import merge_refreshed, record_urls

log = logging.getLogger(__name__)

# What an action answers on a service that serves no `prs` (D5): nothing
# crosses the wire, and every surface that could reach one is hidden.
NO_PRS = N_("This service has no pull requests")

# How many PRs' details are kept (a detail holds its whole diff, so this is
# bounded by count and the least recently used goes first), and how long one
# is shown again without asking gh. Short of that age it is asked for again
# as soon as something says the PR moved (see `detail_is_current`).
DETAILS_KEPT = 16
DETAIL_FRESH_S = 60.0


class RemotePrStore(GObject.Object):
    """See the module docstring. *link* is an `apilink.Link`."""

    __gsignals__ = {
        "status-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "session-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "pr-attached": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),
    }

    def __init__(self, link) -> None:
        super().__init__()
        self._link = link
        self._records: dict[str, list] = {}
        # session id -> the URLs its list has held here, so that a PR is
        # announced once: an event sent before a write made here lacks the
        # write's newcomer, and the one after names it as new.
        self._seen: dict[str, set[str]] = {}
        link.on("pr", self._on_pr)
        link.on("pr-status", self._on_status)

    # -- events ------------------------------------------------------------------

    def _on_pr(self, event: dict) -> None:
        session_id = event["session"]
        records = [r for r in event.get("prs") or [] if isinstance(r, dict)]
        if records == self._records.get(session_id, []):
            return  # the echo of a write made here, or nothing new
        seen = set(self._seen.get(session_id, ()))
        self._store(session_id, records)
        self.emit("session-changed", session_id)
        for url in event.get("attached") or []:
            if url not in seen:
                self.emit("pr-attached", session_id, url)

    def _on_status(self, event: dict) -> None:
        url = event["url"]
        prstatus.absorb_entry(url, event.get("status"))
        self.emit("status-changed", url)

    def _store(self, session_id: str, records: list) -> None:
        if records:
            self._records[session_id] = list(records)
            self._seen.setdefault(session_id, set()).update(pr.url for pr in prstatus.from_records(records))
        else:
            self._records.pop(session_id, None)
            self._seen.pop(session_id, None)  # forgotten: attached again, a PR is news

    def reset(self) -> None:
        """The link was lost and is back (spec §3.20): the records are the
        service's, and the snapshot that follows names only the sessions
        that still have some, so a session whose records went while the
        link was down would keep them here behind the equality guard.
        Cleared, each cleared session announced once. The statuses stay:
        the snapshot replays every one the service holds over them, and a
        service that just started holds none, so what is here is newer than
        its saved records (a switch of service forgets them,
        `App._switch_now`)."""
        sessions = list(self._records)
        self._records.clear()
        self._seen.clear()
        for session_id in sessions:
            self.emit("session-changed", session_id)

    # -- the hub's API --------------------------------------------------------------

    def records(self, session_id: str) -> list:
        return list(self._records.get(session_id, []))

    def prs(self, session_id: str) -> list[PullRequest]:
        return [prstatus.known(pr) for pr in prstatus.from_records(self.records(session_id))]

    def set_records(self, session_id: str, records: list) -> None:
        if not apilink.has(protocol.CAP_PRS):
            return
        if not session_id or records == self._records.get(session_id, []):
            return
        old = self.records(session_id)
        seen = self._seen.get(session_id, ())
        fresh = list(dict.fromkeys(pr.url for pr in prstatus.from_records(records) if pr.url not in seen))
        self._store(session_id, list(records))
        self.emit("session-changed", session_id)
        for url in fresh:
            self.emit("pr-attached", session_id, url)
        base = record_urls(old)[: protocol.PRS_MAX]  # one left out counts as joined, and is kept
        try:
            self._link.call({"t": "pr.set", "session": session_id, "prs": list(records), "base": base})
        except RequestRefused as refusal:
            log.warning("prs: the service refused %s's list: %s", session_id, refusal.msgid)
            if self._records.get(session_id, []) == list(records):
                self._store(session_id, old)
                self.emit("session-changed", session_id)

    def set_prs(self, session_id: str, prs: list[PullRequest]) -> None:
        self.set_records(session_id, prstatus.to_records(prs))

    def refresh(self, session_id: str, asked: list[PullRequest], prs: list[PullRequest]) -> None:
        """`PrStore.refresh`: a fetch's answer laid over the list as it is now."""
        self.set_prs(session_id, merge_refreshed(self.records(session_id), asked, prs))

    def reread(self, session_id: str) -> None:
        """One of the session's pull requests was acted on from this window:
        ask for its list again, whatever became of the menu, the page or the
        tab that did it. The service asks `gh` for what is marked due
        (`invalidate`) and answers the rest from what it knows; the marks follow
        by `status-changed`, the saved list by `refresh`."""
        asked = self.prs(session_id)
        if not asked:
            return

        def work() -> None:
            try:
                prs = resync(asked)
            except ValueError as exc:  # a list the protocol won't carry; the poll goes on
                log.debug("prs: reread of %s failed: %s", session_id, exc)
                return
            GLib.idle_add(self._reread, session_id, asked, prs, priority=GLib.PRIORITY_DEFAULT)

        threading.Thread(target=work, name="pr-reread", daemon=True).start()

    def _reread(self, session_id: str, asked: list[PullRequest], prs: list[PullRequest]) -> bool:
        self.refresh(session_id, asked, prs)
        return GLib.SOURCE_REMOVE

    def attach(self, session_id: str, prs: list[PullRequest]) -> None:
        saved = prstatus.from_records(self.records(session_id))
        have = {pr.url for pr in saved}
        fresh = [pr for pr in prs if pr.url not in have]
        if fresh:
            self.set_prs(session_id, saved + fresh)


# ---- the gh calls, on the service ----------------------------------------------------


def _call(message: dict, timeout: float | None = None) -> dict | None:
    """One request on the app's link. *timeout* is how long to wait for the
    reply, the link's default when None (which is what every request but
    the stack merge passes, see `perform`)."""
    try:
        return apilink.call(message, timeout)
    except RequestRefused as refusal:
        log.debug("prs: %s refused: %s", message.get("t"), refusal.msgid)
        return {"error": translate(refusal.msgid, refusal.details) or "Not connected to the service"}


def _action(message: dict, timeout: float | None = None) -> str | None:
    try:
        reply = _call(message, timeout)
    finally:
        # Failed or not: a wait that ran out may be for an action that lands.
        if message.get("key") in practions.STACK_MERGES:
            all_details_moved()  # the stack's other PRs moved with it
        else:
            details_moved([message["pr"]["url"]])
    return (reply or {}).get("error") or None


def _record(pr: PullRequest) -> dict:
    return prstatus.to_record(pr) or {"number": pr.number, "url": pr.url}


def perform(key: str, pr: PullRequest) -> str | None:
    """`practions.perform`, on the service: None, or the failure's words.

    A stack merge is waited for longer than the link's default: gh may run
    it for minutes (GitHub merges asynchronously and the extension polls),
    and a wait that ran out first would report a failure for a merge that
    then lands. So is the one with the archive behind it, the same run on
    the service. The request is the same two fields either way."""
    if not apilink.has(protocol.CAP_PRS):
        return _(NO_PRS)
    timeout = practions.STACK_MERGE_CALL_TIMEOUT_S if key in practions.STACK_MERGES else None
    return _action({"t": "pr.action", "pr": _record(pr), "key": key}, timeout)


def comment(pr: PullRequest, body: str) -> str | None:
    if not apilink.has(protocol.CAP_PRS):
        return _(NO_PRS)
    return _action({"t": "pr.comment", "pr": _record(pr), "body": body})


def review(pr: PullRequest, verdict: str, body: str = "") -> str | None:
    if not apilink.has(protocol.CAP_PRS):
        return _(NO_PRS)
    message = {"t": "pr.review", "pr": _record(pr), "verdict": verdict}
    if body:
        message["body"] = body
    return _action(message)


def reply_in_thread(pr: PullRequest, thread_id: str, body: str) -> str | None:
    if not apilink.has(protocol.CAP_PRS):
        return _(NO_PRS)
    return _action({"t": "pr.thread", "pr": _record(pr), "thread": thread_id, "body": body})


def set_thread_resolved(pr: PullRequest, thread_id: str, resolved: bool) -> str | None:
    if not apilink.has(protocol.CAP_PRS):
        return _(NO_PRS)
    return _action({"t": "pr.thread", "pr": _record(pr), "thread": thread_id, "resolved": bool(resolved)})


# -- the details kept ----------------------------------------------------------------

_details_lock = threading.Lock()  # fetches land on worker threads
# `_key` of a URL -> (detail, when it was asked for), least recently used first.
_details: dict[str, tuple[prdetail.PullRequestDetail, float]] = {}
# `_key` of a URL -> when the PR was last known to have moved: a detail asked for before
# then is out of date however young it is, one still on its way included.
_moved: dict[str, float] = {}
_all_moved = float("-inf")  # the same for every PR at once (`all_details_moved`)
_details_service = 0  # bumped by `forget_details`: an older fetch keeps nothing


def _now() -> float:
    return time.monotonic()


def _key(url: str) -> str:
    """One PR whatever case its owner and repository were written in, which
    is how GitHub reads them (`prstack.index_of` compares the same way)."""
    return url.lower()


def _keep_detail(url: str, detail: prdetail.PullRequestDetail, asked: float, service: int) -> None:
    url = _key(url)
    with _details_lock:
        kept = _details.get(url)
        if service != _details_service or (kept is not None and kept[1] > asked):
            return
        _details.pop(url, None)
        _details[url] = (detail, asked)
        while len(_details) > DETAILS_KEPT:
            _details.pop(next(iter(_details)))


def cached_detail(url: str) -> prdetail.PullRequestDetail | None:
    """The last detail read of *url*, whatever its age, or None. A dictionary
    lookup, so the main loop may ask."""
    url = _key(url)
    with _details_lock:
        kept = _details.pop(url, None)
        if kept is None:
            return None
        _details[url] = kept  # the most recently used now
        return kept[0]


def detail_is_current(url: str) -> bool:
    """Whether `cached_detail` can stand in for a new read: young enough, no
    `details_moved` since it was asked for, and saying what the status cache
    says (a `pr-status` that brought another state or other checks is news
    the detail lacks)."""
    url = _key(url)
    with _details_lock:
        kept = _details.get(url)
        moved = max(_moved.get(url, _all_moved), _all_moved)
    if kept is None:
        return False
    detail, asked = kept
    if _now() - asked >= DETAIL_FRESH_S or asked <= moved:
        return False
    return prstatus.known(detail.summary) == detail.summary


def details_moved(urls) -> None:
    """These PRs have probably changed (an action, a finished run): what is
    kept of them is still shown, and read again when it is."""
    now = _now()
    with _details_lock:
        for url in urls:
            _moved[_key(url)] = now
        # Past the fresh age a mark says nothing the age does not, unless a
        # read asked for before it is still out; none is out that long.
        for url in [u for u, at in _moved.items() if now - at > 10 * DETAIL_FRESH_S]:
            del _moved[url]


def all_details_moved() -> None:
    """`details_moved` for every PR, those whose first read is still on its
    way included: what a stack merge moves is not known by name here."""
    global _all_moved
    with _details_lock:
        _all_moved = _now()


def forget_details() -> None:
    """Drop everything kept: another service, maybe another gh login."""
    global _details_service, _all_moved
    with _details_lock:
        _details_service += 1
        _all_moved = float("-inf")
        _details.clear()
        _moved.clear()


def fetch_detail(url: str) -> prdetail.PullRequestDetail | None:
    """`prdetail.fetch`, on the service; what it answers is kept."""
    if not apilink.has(protocol.CAP_PRS):
        return None
    asked, service = _now(), _details_service
    reply = _call({"t": "pr.detail", "url": url}) or {}
    record = reply.get("detail")
    detail = prdetail.detail_from_record(record)
    if detail is not None and detail.stack is not None:
        # Fill (never overwrite) this client's status cache with the stack's
        # entries it has not heard of, before the page's _landed reads them.
        prdetail.fill_stack_statuses(record, url, detail.stack)
    if detail is not None:
        _keep_detail(url, detail, asked, service)
    return detail


def fetch_threads(url: str) -> tuple:
    if not apilink.has(protocol.CAP_PRS):
        return ()
    reply = _call({"t": "pr.threads", "url": url}) or {}
    return prdetail.threads_from_records(reply.get("threads"))


def fetch_blob(repository: str, ref: str, path: str) -> Path:
    """One PR file's blob in this device's blobcache (§3.23, PR-2.2):
    `pr.blob` checks the gates on the service and answers the blob GET's
    URL (`GET /api/blob?kind=pr&…`), which `blobcache.fetch` GETs with
    ``If-None-Match`` (the service runs gh for it; a commit's file is
    answered ``304`` once held). Raises `prblobs.BlobError` with the
    reason — the stand-in's tooltip. Worker thread."""
    from . import blobcache, prblobs

    if not apilink.has(protocol.CAP_PRS):
        raise prblobs.BlobError(_(NO_PRS))
    reply = _call({"t": "pr.blob", "repository": repository, "ref": ref, "path": path}) or {}
    url = reply.get("url")
    if not isinstance(url, str) or not url.startswith(BLOB_URL_PREFIX):
        raise prblobs.BlobError(reply.get("error") or f"GitHub wouldn't hand over {path}")
    try:
        return blobcache.fetch(url, prblobs.image_suffix(path) or "")
    except ValueError as error:
        raise prblobs.BlobError(str(error)) from None


# What a `pr.blob` reply's URL must start with (rule 5: the service's
# words are checked before they are fetched).
BLOB_URL_PREFIX = "/api/blob?kind=pr&"


def invalidate(url: str) -> None:
    """`prstatus.invalidate`, on the service (whose cache it is)."""
    invalidate_all([url])


def invalidate_all(urls) -> None:
    """`invalidate` for several URLs in one request: what follows a stack
    merge, which moves every live PR of the stack at once (the page asks
    on the GTK thread, so one round trip rather than one per PR). URLs
    that are no PR page are left out; past the request's bound the rest go
    in further requests."""
    wanted = [url for url in dict.fromkeys(urls) if prstatus._FETCHABLE.match(url or "")]
    if not wanted or not apilink.has(protocol.CAP_PRS):
        return
    for start in range(0, len(wanted), protocol.PRS_MAX):
        _call({"t": "pr.fetch", "urls": wanted[start : start + protocol.PRS_MAX], "invalidate": True})


def sweep(targets) -> dict[str, list[PullRequest]]:
    """`prstatus.sweep`, on the service: ``(session id, PRs, cwd)`` each."""
    if not apilink.has(protocol.CAP_PRS):
        return {}
    message_targets = []
    for session_id, prs, cwd in targets:
        target = {"session": session_id, "prs": prstatus.to_records(prs)}
        if isinstance(cwd, str) and cwd.startswith("/"):
            target["cwd"] = cwd
        message_targets.append(target)
    if not message_targets:
        return {}
    reply = _call({"t": "pr.sweep", "targets": message_targets}) or {}
    return {sid: prstatus.from_records(records) for sid, records in (reply.get("results") or {}).items()}


def resync(prs) -> list[PullRequest]:
    """`prstatus.resync`, on the service: the sweep with no directory to
    look for a PR in, which is what a resync is."""
    prs = list(prs)
    if not prs:
        return []
    return sweep([("resync", prs, None)]).get("resync", prs)
