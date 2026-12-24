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

GTK-free: GObject only.
"""

from __future__ import annotations

import logging
from pathlib import Path

from gi.repository import GObject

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
    reply = _call(message, timeout)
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


def fetch_detail(url: str) -> prdetail.PullRequestDetail | None:
    """`prdetail.fetch`, on the service."""
    if not apilink.has(protocol.CAP_PRS):
        return None
    reply = _call({"t": "pr.detail", "url": url}) or {}
    record = reply.get("detail")
    detail = prdetail.detail_from_record(record)
    if detail is not None and detail.stack is not None:
        # Fill (never overwrite) this client's status cache with the stack's
        # entries it has not heard of, before the page's _landed reads them.
        prdetail.fill_stack_statuses(record, url, detail.stack)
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
