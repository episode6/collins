# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The whole of one pull request, fetched on demand for the native PR view.

prstatus keeps the running summary — the handful of fields a footer chip or a
sidebar mark can show, polled on a TTL and persisted whole in state.json. This
module is the other altitude: everything the PR *page* shows — description,
timeline, checks, per-file diffs — fetched only when a view asks for it, never
polled, and never persisted (a diff must not end up in state.json).

A load is four `gh` calls (more on the first load of a run, which also asks
who the signed-in user is and, for a stacked PR, whether ``gh stack`` is
installed), all through prstatus's transport so the URL gate, timeouts,
argv-only policy and missing-gh latch stay in one place: one ``gh pr view
--json`` with the full field list, one paginated ``gh api graphql`` for the
review threads (the CLI's --json surface has no thread anchors or resolution
state — GraphQL is the only way to them), one ``gh pr diff`` for the patch,
and one more GraphQL query for the stack the PR is in (prstack). Only the
view reply is load-bearing: the diff is the unbounded half, so it is the
capped one, and over the cap — or on any diff-only failure — the load
degrades to stat-only files rather than failing, while a failed thread fetch
degrades to a threadless conversation the same way, and an unanswered stack
question to a stack that is unknown (not absent). The view reply is also folded back into the summary layer
(`prstatus.absorb`), so opening a PR updates its chip and mark for free.

Everything parsed here is repository content — bodies, titles, branch names,
file paths, check names, URLs — i.e. untrusted. Parsing is therefore tolerant
(a malformed entry is dropped, never fatal), every string is bounded, and a
URL is only kept when it is http(s): nothing else may ever reach a browser.

GTK-free on purpose, like prstatus and practions: CI runs with no GTK
installed, so everything fixture-testable lives here and the widgets (prview,
a later PR) stay a thin shell beside it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace

from . import prstack, prstatus
from .i18n import _
from .prstatus import PullRequest

log = logging.getLogger(__name__)

# Everything the view renders, in one reply. A superset of prstatus._GH_FIELDS,
# which is what lets `absorb` treat the reply as a status fetch of our own.
_GH_DETAIL_FIELDS = (
    "number,url,title,state,isDraft,body,author,createdAt,baseRefName,"
    "headRefName,additions,deletions,changedFiles,labels,comments,reviews,"
    # The two commits the diff runs between, and (a fork's PR) the repository
    # the head one lives in: what names a blob when the Files view wants to
    # render an image rather than a patch — see prblobs.
    "baseRefOid,headRefOid,headRepository,headRepositoryOwner,"
    # Nothing on the page renders this one: it is here for `absorb`, which
    # reads the reply as a status fetch — and the page's own merge button is
    # what follows it (practions.header_actions). A field the summary layer
    # asks for and this reply doesn't carry comes back as "not enabled" and
    # overwrites whatever the last real fetch knew.
    "autoMergeRequest,"
    "statusCheckRollup,mergeable,files"
)

# The diff cap. A patch this size isn't going to be read in a panel, and the
# per-file stats from the view reply still give the Files list something to
# show; see `fetch`.
MAX_DIFF_BYTES = 5 * 1024 * 1024

# Bounds on what a repository can put in memory (and later on screen). Bodies
# stay generous — the view adds its own "Show more" fold well below this — and
# everything one-line gets the title treatment (see prstatus._MAX_TITLE).
_MAX_BODY = 100_000
_MAX_LINE = 200
_MAX_PATH = 500

# The one scheme family a stored URL may have: these are opened in a browser
# later, and a repository must not get to hand Collins a javascript:/file: URI.
_HTTP_URL = re.compile(r"^https?://", re.IGNORECASE)

# What a GraphQL node id may look like before it is kept — and, later, before
# practions puts one in an argv entry (base64ish, as GitHub mints them). Not a
# gate against injection (ids only ever travel inside a ``key=value`` argv
# entry) but against carrying anything that isn't plausibly an id at all.
THREAD_ID = re.compile(r"^[A-Za-z0-9+/=_-]{1,200}$")

# A commit sha, as gh spells one back. The gate a ref passes before it can
# name a blob in a fetch (see `_oid`): full-length, hex, nothing else.
_SHA = re.compile(r"[0-9a-fA-F]{40}")

# The review-thread fetch: the ceiling past which pagination stops (a PR with
# more threads has outgrown a side panel; the cut is logged), and how long a
# page cursor can be before it stops looking like one.
_MAX_THREADS = 200
_MAX_CURSOR = 500

# The query itself, 50 threads a page with a 100-comment window each (server
# capped; no second-level pagination). Variables rather than string-building:
# everything Collins knows about the PR travels as a typed GraphQL variable,
# never spliced into query text.
_THREADS_QUERY = """\
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 50, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          isResolved
          isOutdated
          path
          line
          comments(first: 100) {
            nodes { author { login } createdAt body url isMinimized }
          }
        }
      }
    }
  }
}
"""

# git's c-quoted path escapes, the non-octal half.
_ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}
_OCTAL = "01234567"


@dataclass(frozen=True)
class PrComment:
    """One issue comment, as the timeline shows it."""

    author: str  # the login; "" when gh didn't say
    created_at: str  # ISO-8601 UTC as gh sent it; "" when it didn't
    body: str
    url: str  # http(s) link to the comment on GitHub, or ""


@dataclass(frozen=True)
class PrReview:
    """One submitted review — a verdict, with or without words."""

    author: str
    created_at: str
    state: str  # APPROVED / CHANGES_REQUESTED / COMMENTED / DISMISSED
    body: str


@dataclass(frozen=True)
class PrThread:
    """One review thread: inline comments anchored to a file, resolvable.

    Only GraphQL serves these (the --json surface flattens them away), and
    only threads with something to show parse at all — a thread whose every
    comment is minimized or empty is dropped whole, so *comments* is never
    empty. *line* is None when GitHub has lost the anchor (an outdated thread
    on rewritten code, or a file-level comment).
    """

    id: str  # the GraphQL node id the reply/resolve mutations take
    path: str
    line: int | None
    is_resolved: bool
    is_outdated: bool
    comments: tuple[PrComment, ...]

    @property
    def created_at(self) -> str:
        """When the thread started — what anchors it in the timeline."""
        return self.comments[0].created_at


@dataclass(frozen=True)
class PrCheck:
    """One CI check row. *state* is a prstatus badge name (check_verdict).

    Nearly all of them come out of the rollup, but not quite all: a
    conflicting branch joins the list as a row of its own (see `_checks`),
    which is the one whose state is BADGE_CONFLICT and whose url is always
    empty.
    """

    name: str
    state: str  # a prstatus BADGE_* name: PASSED / FAILED / PENDING / CONFLICT
    url: str  # the check's details page, http(s) or ""


@dataclass(frozen=True)
class PrFile:
    """One changed file: its stats always, its patch when there is one.

    A None patch is a binary file, a diff over the cap, or a diff call that
    failed — all rendered as a stat-only row with a placeholder.

    *change_type* is gh's own word for what happened to the file — ADDED,
    REMOVED, MODIFIED, RENAMED, COPIED, CHANGED — or "" when the reply
    didn't say. What the Files view reads to know which sides of an image
    exist: an added file has no before, a removed one no after, and a
    rename's before is under a name gh's file list doesn't carry.
    """

    path: str
    additions: int
    deletions: int
    patch: str | None
    change_type: str = ""


@dataclass(frozen=True)
class PullRequestDetail:
    """Everything the PR view renders, one load's worth.

    *summary* is the same record the chips read, freshly enriched — the header
    reuses its state icon and title. *changed_files* is gh's own count rather
    than ``len(files)``: the files field is a list a big PR can outgrow, and
    the header should keep counting what the list can't hold. *checks* is the
    rollup plus, on a conflicting branch, the synthetic row that says so — so
    a PR with no CI at all still has a Checks list when its merge is blocked.
    """

    summary: PullRequest
    body: str
    author: str
    created_at: str
    base_ref: str
    head_ref: str
    # The commits those two branch names pointed at when the reply was made,
    # and the repository the head one is in ("" for a PR from a branch of the
    # base repository, an ``owner/name`` for one from a fork). A blob is only
    # ever asked for by commit, never by branch name: a branch moves under a
    # page that has been open a while, and a preview must show the diff the
    # page is showing rather than whatever the branch has become since.
    base_oid: str
    head_oid: str
    head_repository: str
    additions: int
    deletions: int
    changed_files: int
    labels: tuple[str, ...]
    checks: tuple[PrCheck, ...]
    timeline: tuple[PrComment | PrReview | PrThread, ...]
    files: tuple[PrFile, ...]
    threads: tuple[PrThread, ...] = ()
    # Whether the account gh is signed in as is the one who opened this PR.
    # What takes the review verdicts off the page (see prview's composer):
    # GitHub refuses an approval of your own pull request, so a button
    # offering one could only ever come back as an error. False whenever the
    # question can't be answered — no gh, offline, an author gh didn't name —
    # which leaves the page exactly as it was before anyone asked.
    viewer_is_author: bool = False
    # The GitHub stack this PR is in (prstack), and whether that was answered
    # at all: ``stack_known`` False is "couldn't ask" (no gh, offline, a
    # GitHub without stacks), which a page reads as "keep what you show",
    # never as "in no stack"; True with ``stack`` None is GitHub saying it is
    # in none.
    stack: prstack.PrStack | None = None
    stack_known: bool = False


def fetch(url: str) -> PullRequestDetail | None:
    """Everything the PR view shows about *url*, fetched right now.

    None when the view reply can't be had — a URL that isn't a PR page, no
    gh, offline — and the caller keeps showing what it has (stale beats blank
    here too). A failed or over-cap diff is *not* a failure (the files arrive
    stat-only, patches None), and neither is a failed thread fetch (the
    conversation arrives threadless) or an unanswerable "who am I" (the PR
    reads as somebody else's, which is what the page already assumed). The
    reply is folded into the summary cache on the way through
    (`prstatus.absorb`), so the chip and mark update with the view. Never call
    on the main thread — this waits on gh four times.
    """
    if prstatus.repository_for(url) is None:
        return None
    # The action timeout, not the poll's: this is one on-demand call the user
    # is waiting for, and a 19-field reply is the heavier half of the load.
    data = prstatus.gh_json(
        ["pr", "view", url, "--json", _GH_DETAIL_FIELDS],
        timeout=prstatus._GH_ACTION_TIMEOUT_S,
    )
    if not isinstance(data, dict):
        return None
    prstatus.absorb(url, data)
    threads = fetch_threads(url)
    diff = prstatus.gh_text(["pr", "diff", url], max_bytes=MAX_DIFF_BYTES)
    stack_known, stack = prstack.fetch(url)
    if stack is not None:
        stack = replace(stack, extension=prstack.extension_installed())
        _enrich_neighbours(url, stack)
    # Who "you" are, so the page knows whether this PR is the user's own. Asked
    # once for the whole run (prstatus.viewer_login caches it), so only the
    # first load of a session pays for it, and "" — the unanswerable case —
    # simply means no PR reads as authored here.
    return parse_detail(
        url, data, diff, threads, viewer=prstatus.viewer_login(), stack=(stack_known, stack)
    )


def _enrich_neighbours(url: str, stack: prstack.PrStack) -> None:
    """Ask the status cache about every PR of *stack* but *url*'s own.

    A live neighbour gets `prstatus.enrich`, which respects its TTL: at
    most one ``gh pr view`` per open or draft neighbour a minute. A
    neighbour whose cached state is not the stack's (`_cache_disagrees`)
    is fetched now, whatever its TTL and whatever the stack calls it: the
    stack query was answered a moment ago, so the cache is the old one (a
    neighbour cached open that has since merged, one reopened, a draft
    marked ready). Each change reaches every client as a ``pr-status``
    event through the feed that carries every other status, which is what
    keeps the rail's marks the same as every other mark; the rail never
    draws the stack's state over the cache's. A merged or closed neighbour
    the cache agrees about, or has never heard of, costs nothing: a
    settled PR wears no badge.
    """
    repository = prstatus.repository_for(url)
    if repository is None:
        return
    own = prstack.index_of(stack, url)
    for index, entry in enumerate(stack.entries):
        if index == own:
            continue
        moved = _cache_disagrees(entry)
        if moved:
            prstatus.invalidate(entry.url)
        if moved or entry.state in ("OPEN", "DRAFT"):
            prstatus.enrich(prstack.entry_pr(entry, repository))


def _cache_disagrees(entry: prstack.StackEntry) -> bool:
    """Whether the status cache holds a state for *entry* that is not
    the stack's."""
    cached = prstatus.status_entry(entry.url)
    state = cached.get("state") if cached is not None else None
    return isinstance(state, str) and state != "" and state != entry.state


def stack_statuses(url: str, stack: prstack.PrStack) -> dict[str, dict]:
    """The status cache's entry for each PR of *stack*, keyed by the URL the
    rail reads it under: *url* itself for the page's own entry (the page's
    URL may differ in case from the stack's copy, and `fetch` absorbed the
    view reply under it), `entry.url` for every other.

    What a ``pr.detail`` reply carries beside the record (service side), so
    a window that started after the service fetched these PRs draws their
    marks: a ``pr-status`` is sent only when an entry changes. Left out: a
    key with no entry, and a neighbour the cache disagrees with the stack
    about (its refetch is on its way as a ``pr-status``; the old entry
    would show a fresh window the very mark the neighbour rule corrects).
    """
    own = prstack.index_of(stack, url)
    statuses: dict[str, dict] = {}
    for index, entry in enumerate(stack.entries):
        if index != own and _cache_disagrees(entry):
            continue
        key = url if index == own else entry.url
        status = prstatus.status_entry(key)
        if status is not None:
            statuses[key] = status
    return statuses


def fill_stack_statuses(record: object, url: str, stack: prstack.PrStack) -> None:
    """Put a ``pr.detail`` record's `stack_statuses` into this process's
    status cache, only where it holds nothing for the URL (client side).

    Only the stack's own URLs are looked up in the foreign dict, under the
    same key rule as `stack_statuses`; its other keys are never read, and
    `prstatus.absorb_entry` drops a value that is not a dict. Fill, never
    overwrite: a ``pr-status`` that landed first is newer than the reply's
    copy, and a client that holds an entry is kept current by the events.
    """
    if not isinstance(record, dict):
        return
    statuses = record.get("stack_statuses")
    if not isinstance(statuses, dict):
        return
    own = prstack.index_of(stack, url)
    for index, entry in enumerate(stack.entries):
        key = url if index == own else entry.url
        prstatus.absorb_entry(key, statuses.get(key), only_missing=True)


def fetch_threads(url: str) -> tuple[PrThread, ...]:
    """*url*'s review threads, fetched right now over GraphQL.

    Paginated up to `_MAX_THREADS`, parsed tolerantly like everything else
    here. Degrades rather than fails: a first page that can't be had is no
    threads, a later one keeps the pages already fetched — the view renders
    what there is either way. Never call on the main thread.
    """
    pr = prstatus.parse_pr_url(url)
    if pr is None:
        return ()
    owner, _slash, name = pr.repository.partition("/")
    threads: list[PrThread] = []
    cursor: str | None = None
    while True:
        # owner/name/cursor as -f (raw strings), the number as -F so gh types
        # it as the Int the query declares. Values only ever ride inside a
        # key=value argv entry, never as their own.
        args = [
            "api", "graphql",
            "-f", f"query={_THREADS_QUERY}",
            "-f", f"owner={owner}",
            "-f", f"name={name}",
            "-F", f"number={pr.number}",
        ]
        if cursor is not None:
            args += ["-f", f"cursor={cursor}"]
        page = _threads_page(
            prstatus.gh_json(args, timeout=prstatus._GH_ACTION_TIMEOUT_S)
        )
        if page is None:
            log.info("prdetail: thread fetch for %s died %s threads in",
                     url, len(threads))
            break
        nodes, cursor = page
        for node in nodes:
            thread = _thread(node)
            if thread is not None:
                threads.append(thread)
        if cursor is None:
            break
        if len(threads) >= _MAX_THREADS:
            log.info("prdetail: %s has over %s review threads; truncating",
                     url, _MAX_THREADS)
            break
    return tuple(threads[:_MAX_THREADS])


def parse_detail(
    url: str,
    data: dict,
    diff: str | None,
    threads: tuple[PrThread, ...] = (),
    viewer: str = "",
    stack: tuple[bool, prstack.PrStack | None] = (False, None),
) -> PullRequestDetail | None:
    """One gh view reply (with its diff and threads, if any) as the record the
    view renders.

    Pure — module state is never touched — so recorded gh output drives it
    straight in tests; *viewer* is the signed-in login the caller looked up
    (`prstatus.viewer_login`), passed in rather than asked for here so this
    stays a function of its arguments. *stack* is `prstack.fetch`'s answer,
    ``(known, stack)``, likewise looked up by the caller. None only when
    *url*/*data* can't even identify a PR (`prstatus.summarize`'s answer).
    """
    summary = prstatus.summarize(url, data)
    if summary is None:
        return None
    stack_known, stack_value = stack
    patches = dict(split_unified_diff(diff)) if diff else {}
    author = _author(data.get("author"))
    return PullRequestDetail(
        summary=summary,
        body=_text(data.get("body")),
        author=author,
        created_at=_line(data.get("createdAt")),
        base_ref=_line(data.get("baseRefName")),
        head_ref=_line(data.get("headRefName")),
        base_oid=_oid(data.get("baseRefOid")),
        head_oid=_oid(data.get("headRefOid")),
        head_repository=_head_repository(data),
        additions=_int(data.get("additions")),
        deletions=_int(data.get("deletions")),
        changed_files=_int(data.get("changedFiles")),
        labels=_labels(data.get("labels")),
        checks=_checks(data.get("statusCheckRollup"), summary.conflicting),
        timeline=_timeline(data.get("comments"), data.get("reviews"), threads),
        files=_files(data.get("files"), patches),
        threads=threads,
        # Logins are case-insensitive on GitHub, and gh spells one back the
        # way the account was registered rather than the way it was asked for.
        viewer_is_author=bool(author) and author.casefold() == viewer.casefold(),
        stack=stack_value if stack_known else None,
        stack_known=bool(stack_known),
    )


def file_threads(threads: Iterable[PrThread], path: str) -> tuple[PrThread, ...]:
    """The threads anchored in *path*, top of the file first.

    How the Files view hangs a file's threads under its diff: ordered by
    line, threads that have lost their anchor (line None) after the anchored
    ones, ties broken by age so two threads on one line keep their history.
    """
    mine = [thread for thread in threads if thread.path == path]
    mine.sort(key=lambda t: (t.line is None, t.line or 0, t.created_at))
    return tuple(mine)


# What a check row is worth showing first, lowest first. The badge's own
# ranking (see prstatus.PullRequest.badge), one rung shorter: a row that
# blocks the merge, then one still to report, then one with nothing to say.
_CHECK_URGENCY = {
    prstatus.BADGE_FAILED: 0,
    prstatus.BADGE_CONFLICT: 0,
    prstatus.BADGE_PENDING: 1,
}


def by_urgency(checks: Iterable[PrCheck]) -> tuple[PrCheck, ...]:
    """*checks* with the ones worth seeing first, first.

    gh's own order is the one the list keeps whenever every row fits on the
    page — it is the repository's order, and reshuffling a list somebody can
    read whole buys nothing. This is for the other case: the view shows the
    first handful of a long list and folds the rest behind "Show more" (see
    prview's `_CHECK_ROWS_SHOWN`), and a twenty-context rollup whose two
    failures sat at positions eleven and nineteen would fold to four green
    rows over a button offering to fix errors none of them showed.

    Stable, so within a rung the repository's order survives — and the
    conflict row, which `_checks` puts first, stays first among the blockers.
    """
    return tuple(
        sorted(checks, key=lambda check: _CHECK_URGENCY.get(check.state, 2))
    )


# -- shaping the view reply ---------------------------------------------------


def _timeline(
    comments: object, reviews: object, threads: tuple[PrThread, ...] = ()
) -> tuple[PrComment | PrReview | PrThread, ...]:
    """Comments, reviews and review threads as one column, oldest first.

    Minimized comments are dropped — GitHub collapses those as spam or
    off-topic, so they demand nothing (the same stance prstatus._unresolved
    takes) — and so is anything with nothing to show: an empty comment, an
    unsubmitted PENDING review, and the bodiless COMMENTED shell gh leaves
    where a review's inline comments hang (the threads themselves arrive
    from GraphQL and anchor here by their first comment's stamp; the shell
    alone would render as an empty card). gh's stamps are ISO-8601 UTC, so
    sorting the strings is sorting the times, and the sort is stable:
    entries one second can't split keep gh's own order.
    """
    entries: list[PrComment | PrReview | PrThread] = list(threads)
    for comment in comments if isinstance(comments, list) else []:
        if not isinstance(comment, dict) or comment.get("isMinimized") is True:
            continue
        body = _text(comment.get("body"))
        if not body:
            continue
        entries.append(
            PrComment(
                author=_author(comment.get("author")),
                created_at=_line(comment.get("createdAt")),
                body=body,
                url=_http_url(comment.get("url")),
            )
        )
    for review in reviews if isinstance(reviews, list) else []:
        if not isinstance(review, dict):
            continue
        state = _line(review.get("state")).upper()
        body = _text(review.get("body"))
        if not state or state == "PENDING" or (state == "COMMENTED" and not body):
            continue
        entries.append(
            PrReview(
                author=_author(review.get("author")),
                created_at=_line(review.get("submittedAt")),
                state=state,
                body=body,
            )
        )
    entries.sort(key=lambda entry: entry.created_at)
    return tuple(entries)


def _threads_page(data: object) -> tuple[list, str | None] | None:
    """One GraphQL reply's thread nodes and the cursor after them.

    ``(nodes, cursor)`` — the cursor None on the last page, and the whole
    answer None when *data* isn't the reply the query earns (an error, an
    empty dict, a shape GitHub never sends): the caller stops there. A
    cursor that doesn't look like one reads as "last page" rather than being
    handed back to argv.
    """
    node: object = data
    for key in ("data", "repository", "pullRequest", "reviewThreads"):
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    if not isinstance(node, dict):
        return None
    nodes = node.get("nodes")
    if not isinstance(nodes, list):
        return None
    info = node.get("pageInfo")
    cursor = None
    if isinstance(info, dict) and info.get("hasNextPage") is True:
        after = info.get("endCursor")
        if isinstance(after, str) and 0 < len(after) <= _MAX_CURSOR:
            cursor = after
    return nodes, cursor


def _thread(node: object) -> PrThread | None:
    """One reviewThreads node as a PrThread, or None when it isn't one.

    Dropped rather than guessed at, like every malformed entry here: a
    thread needs an id its mutations can name, a path to anchor under, and
    at least one comment worth showing — minimized and empty ones are
    skipped exactly as the timeline skips them.
    """
    if not isinstance(node, dict):
        return None
    thread_id = node.get("id")
    if not isinstance(thread_id, str) or not THREAD_ID.match(thread_id):
        return None
    path = _path(node.get("path"))
    if not path:
        return None
    comments = []
    inner = node.get("comments")
    nodes = inner.get("nodes") if isinstance(inner, dict) else None
    for comment in nodes if isinstance(nodes, list) else []:
        if not isinstance(comment, dict) or comment.get("isMinimized") is True:
            continue
        body = _text(comment.get("body"))
        if not body:
            continue
        comments.append(
            PrComment(
                author=_author(comment.get("author")),
                created_at=_line(comment.get("createdAt")),
                body=body,
                url=_http_url(comment.get("url")),
            )
        )
    if not comments:
        return None
    line = node.get("line")
    if not isinstance(line, int) or isinstance(line, bool) or line <= 0:
        line = None
    return PrThread(
        id=thread_id,
        path=path,
        line=line,
        is_resolved=node.get("isResolved") is True,
        is_outdated=node.get("isOutdated") is True,
        comments=tuple(comments),
    )


def _checks(rollup: object, conflicting: bool = False) -> tuple[PrCheck, ...]:
    """The rollup as rows, one per context, in gh's order.

    Both of gh's shapes: a CheckRun has name/detailsUrl, a StatusContext has
    context/targetUrl. A context with no name at all has nothing to put in a
    row and is dropped — the summary's counts still include it.

    A *conflicting* branch leads them as a row nothing in the rollup put there:
    GitHub reports it on its own `mergeable` field, but it is a merge blocker
    exactly as a failed check is, and the Checks list is where the page
    enumerates those. It goes first because it outranks them (the badge's own
    order, see PullRequest.badge), it wears the conflict badge — the same red
    x a failure does — and it carries no URL, there being no run to open.
    """
    checks = []
    if conflicting:
        checks.append(
            PrCheck(name=_("Merge conflicts"), state=prstatus.BADGE_CONFLICT, url="")
        )
    for check in rollup if isinstance(rollup, list) else []:
        if not isinstance(check, dict):
            continue
        name = _line(check.get("name")) or _line(check.get("context"))
        if not name:
            continue
        checks.append(
            PrCheck(
                name=name,
                state=prstatus.check_verdict(check),
                url=_http_url(check.get("detailsUrl") or check.get("targetUrl")),
            )
        )
    return tuple(checks)


def _files(value: object, patches: dict[str, str]) -> tuple[PrFile, ...]:
    """gh's per-file stats joined with the split diff by path."""
    files = []
    for entry in value if isinstance(value, list) else []:
        if not isinstance(entry, dict):
            continue
        path = _path(entry.get("path"))
        if not path:
            continue
        files.append(
            PrFile(
                path=path,
                additions=_int(entry.get("additions")),
                deletions=_int(entry.get("deletions")),
                patch=patches.get(path),
                change_type=_line(entry.get("changeType")).upper(),
            )
        )
    return tuple(files)


def _labels(value: object) -> tuple[str, ...]:
    """The label names, bounded like every other one-liner here."""
    if not isinstance(value, list):
        return ()
    names = [_line(label.get("name")) for label in value if isinstance(label, dict)]
    return tuple(name for name in names if name)


def _author(value: object) -> str:
    """The login behind gh's author object — '' when there isn't one."""
    return _line(value.get("login")) if isinstance(value, dict) else ""


def _oid(value: object) -> str:
    """A commit sha, lowercased — '' for anything that isn't one.

    Held to the shape git mints rather than merely bounded: an oid parsed
    here later becomes a query argument in a blob fetch (see prblobs), and
    the one thing that must never travel there is a repository's idea of a
    "ref".
    """
    return _line(value).lower() if _SHA.fullmatch(_line(value)) else ""


def _head_repository(data: dict) -> str:
    """``owner/name`` for the repository the head branch is in, or "".

    "" whenever the reply doesn't name both halves — the caller falls back
    to the PR's own repository, which is where a same-repo branch (every PR
    Collins opens) has its blobs anyway.
    """
    owner = data.get("headRepositoryOwner")
    repo = data.get("headRepository")
    if not isinstance(owner, dict) or not isinstance(repo, dict):
        return ""
    login = _line(owner.get("login"))
    name = _line(repo.get("name"))
    return f"{login}/{name}" if login and name else ""


def _line(value: object) -> str:
    """A one-line bounded string out of untrusted *value*, or ''."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:_MAX_LINE]


def _text(value: object) -> str:
    """A body: newlines kept, length bounded, anything non-string ''."""
    return value[:_MAX_BODY] if isinstance(value, str) else ""


def _path(value: object) -> str:
    """A file path: kept as git spelled it (spaces and all), length bounded."""
    return value[:_MAX_PATH] if isinstance(value, str) else ""


def _int(value: object) -> int:
    """A non-negative count, or 0 for anything a reply shouldn't have said."""
    ok = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    return value if ok else 0


def _http_url(value: object) -> str:
    """*value* when it is a link a browser may be handed, else ''."""
    return value if isinstance(value, str) and _HTTP_URL.match(value) else ""


# -- splitting the unified diff -----------------------------------------------


def split_unified_diff(text: str) -> list[tuple[str, str]]:
    """*text* split at its ``diff --git`` boundaries: ``(path, patch)`` per file.

    The path is the file's *current* name — the b-side — read from the
    stanza's ``+++`` line when it has one, from ``--- a/…`` when the file was
    deleted (``+++`` says /dev/null), from its ``rename to`` line for a pure
    rename, and as a last resort off the ``diff --git`` header itself (binary
    stanzas have none of the above). git's c-quoted spellings are unquoted.
    Each patch keeps its whole stanza, header lines included — that is what a
    diff widget renders. A stanza whose path can't be worked out is dropped
    rather than guessed at; anything before the first boundary is preamble
    git never writes, and is ignored.
    """
    stanzas: list[list[str]] = []
    for line in text.splitlines(keepends=True):
        if line.startswith("diff --git "):
            stanzas.append([line])
        elif stanzas:
            stanzas[-1].append(line)
    split = []
    for lines in stanzas:
        path = _stanza_path(lines)
        if path:
            split.append((path, "".join(lines)))
    return split


def _stanza_path(lines: list[str]) -> str:
    """One stanza's b-side path, or '' when it can't be worked out."""
    minus = plus = None
    for line in lines[1:]:
        line = line.rstrip("\r\n")
        if line.startswith("+++ ") and plus is None:
            plus = _target(line[4:], "b/")
        elif line.startswith("--- ") and minus is None:
            minus = _target(line[4:], "a/")
        elif line.startswith("rename to ") and plus is None:
            # A pure rename has no ---/+++ pair; git spells the new name out.
            plus = _unquote(line[len("rename to "):])
        elif line.startswith("@@"):
            break  # hunks: the headers are over
    if plus:
        return _path(plus)
    if minus:  # +++ said /dev/null: a deletion keeps its old name
        return _path(minus)
    return _path(_header_path(lines[0].rstrip("\r\n")))


def _target(name: str, prefix: str) -> str | None:
    """A ---/+++ line's path with git's a/ or b/ shed; None for /dev/null."""
    name = _unquote(name.split("\t")[0])  # git may trail a tab + timestamp
    if name == "/dev/null":
        return None
    return name[len(prefix):] if name.startswith(prefix) else (name or None)


def _header_path(header: str) -> str:
    """The b-side name off a ``diff --git a/X b/Y`` line — the last resort.

    Only binary stanzas land here (everything else answered from ---/+++ or
    ``rename to``), and a binary stanza is never a rename — so both halves
    name the same file, which is what disambiguates an unquoted name with
    spaces in it: ``a/x y b/x y`` splits where the halves agree.
    """
    rest = header[len("diff --git "):]
    cut = rest.rfind(' "b/')
    if cut != -1 and rest.endswith('"'):
        return _unquote(rest[cut + 1:])[len("b/"):]
    positions = [i for i in range(len(rest)) if rest.startswith(" b/", i)]
    if not positions:
        return ""
    if not rest.startswith("a/"):
        # The a-side was quoted; the b-side is whatever follows the last " b/".
        return rest[positions[-1] + 3:]
    for pos in positions:
        if rest[len("a/"):pos] == rest[pos + 3:]:
            return rest[pos + 3:]
    return rest[positions[-1] + 3:]


def _unquote(name: str) -> str:
    """git's c-quoted path spelling undone; a bare name comes back as it is.

    Octal escapes are UTF-8 *bytes* — git writes ``\\303\\251`` for é — so
    they collect as bytes and decode at the end, with replacement: a path is
    untrusted input, and a bad sequence is the repository's problem to have,
    not ours to crash on.
    """
    if len(name) < 2 or not (name.startswith('"') and name.endswith('"')):
        return name
    body = name[1:-1]
    out = bytearray()
    at = 0
    while at < len(body):
        char = body[at]
        if char == "\\" and at + 1 < len(body):
            escape = body[at + 1]
            if escape in _ESCAPES:
                out += _ESCAPES[escape].encode()
                at += 2
                continue
            octal = ""
            while len(octal) < 3 and at + 1 + len(octal) < len(body) \
                    and body[at + 1 + len(octal)] in _OCTAL:
                octal += body[at + 1 + len(octal)]
            if octal and int(octal, 8) < 256:  # \777 isn't a byte; keep it literal
                out.append(int(octal, 8))
                at += 1 + len(octal)
                continue
        out += char.encode("utf-8")
        at += 1
    return out.decode("utf-8", "replace")


# ---- the page's data over the service's API (PR-1.11) ----------------------------
#
# `prdetail` runs on the service's machine (gh is authenticated there) and the
# page draws on the client: `pr.detail` and `pr.threads` carry the reply as
# JSON objects, rebuilt here into the same dataclasses (rule 5: every field
# re-typed and bounded on the way in). A file's patch longer than the
# protocol carries in one string (WIRE_PATCH_MAX) crosses as None, which the
# page already draws as "a diff over the cap".

WIRE_PATCH_MAX = 1024 * 1024 - 1024


def _comment_record(comment: PrComment) -> dict:
    return {
        "author": comment.author,
        "created_at": comment.created_at,
        "body": comment.body,
        "url": comment.url,
    }


def thread_record(thread: PrThread) -> dict:
    return {
        "id": thread.id,
        "path": thread.path,
        "line": thread.line,
        "is_resolved": thread.is_resolved,
        "is_outdated": thread.is_outdated,
        "comments": [_comment_record(c) for c in thread.comments],
    }


def _entry_record(entry) -> dict:
    if isinstance(entry, PrThread):
        return {"type": "thread", **thread_record(entry)}
    if isinstance(entry, PrReview):
        return {
            "type": "review",
            "author": entry.author,
            "created_at": entry.created_at,
            "state": entry.state,
            "body": entry.body,
        }
    return {"type": "comment", **_comment_record(entry)}


def detail_record(detail: PullRequestDetail) -> dict:
    """*detail* as `pr.detail`'s reply carries it.

    ``stack`` is three-way like the field pair it carries: a record when the
    PR is in a stack, null when GitHub said it is in none, and absent when
    the question went unanswered, which is also what a service from before
    stacks sends.
    """
    record = {
        "summary": prstatus.to_record(detail.summary)
        or {"number": detail.summary.number, "url": detail.summary.url},
        "body": detail.body,
        "author": detail.author,
        "created_at": detail.created_at,
        "base_ref": detail.base_ref,
        "head_ref": detail.head_ref,
        "base_oid": detail.base_oid,
        "head_oid": detail.head_oid,
        "head_repository": detail.head_repository,
        "additions": detail.additions,
        "deletions": detail.deletions,
        "changed_files": detail.changed_files,
        "labels": list(detail.labels),
        "checks": [{"name": c.name, "state": c.state, "url": c.url} for c in detail.checks],
        "timeline": [_entry_record(entry) for entry in detail.timeline],
        "files": [
            {
                "path": f.path,
                "additions": f.additions,
                "deletions": f.deletions,
                "patch": f.patch if f.patch is None or len(f.patch) <= WIRE_PATCH_MAX else None,
                "change_type": f.change_type,
            }
            for f in detail.files
        ],
        "threads": [thread_record(t) for t in detail.threads],
        "viewer_is_author": detail.viewer_is_author,
    }
    if detail.stack_known:
        record["stack"] = prstack.to_record(detail.stack) if detail.stack is not None else None
    return record


def _str(value: object, limit: int = _MAX_BODY) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _num(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _comment_from(raw: dict) -> PrComment:
    return PrComment(_str(raw.get("author"), _MAX_LINE), _str(raw.get("created_at"), _MAX_LINE),
                     _str(raw.get("body")), _http_url(raw.get("url")))


def thread_from_record(raw: object) -> PrThread | None:
    if not isinstance(raw, dict):
        return None
    thread_id = raw.get("id")
    if not isinstance(thread_id, str) or not THREAD_ID.match(thread_id):
        return None
    comments = tuple(_comment_from(c) for c in raw.get("comments") or [] if isinstance(c, dict))
    if not comments:
        return None
    line = raw.get("line")
    return PrThread(
        id=thread_id,
        path=_str(raw.get("path"), _MAX_PATH),
        line=line if isinstance(line, int) and not isinstance(line, bool) and line > 0 else None,
        is_resolved=raw.get("is_resolved") is True,
        is_outdated=raw.get("is_outdated") is True,
        comments=comments,
    )


def threads_from_records(records: object) -> tuple[PrThread, ...]:
    if not isinstance(records, list):
        return ()
    return tuple(t for t in map(thread_from_record, records) if t is not None)


def _entry_from(raw: object):
    if not isinstance(raw, dict):
        return None
    kind = raw.get("type")
    if kind == "thread":
        return thread_from_record(raw)
    if kind == "review":
        return PrReview(_str(raw.get("author"), _MAX_LINE), _str(raw.get("created_at"), _MAX_LINE),
                        _str(raw.get("state"), _MAX_LINE), _str(raw.get("body")))
    if kind == "comment":
        return _comment_from(raw)
    return None


def detail_from_record(record: object) -> PullRequestDetail | None:
    """The page's data from `pr.detail`'s reply, or None for anything that
    is not one."""
    if not isinstance(record, dict):
        return None
    summary = prstatus.from_record(record.get("summary"))
    if summary is None:
        return None
    files = []
    for raw in record.get("files") or []:
        if not isinstance(raw, dict):
            continue
        patch = raw.get("patch")
        files.append(
            PrFile(
                path=_str(raw.get("path"), _MAX_PATH),
                additions=_num(raw.get("additions")),
                deletions=_num(raw.get("deletions")),
                patch=patch if isinstance(patch, str) else None,
                change_type=_str(raw.get("change_type"), _MAX_LINE),
            )
        )
    checks = tuple(
        PrCheck(_str(c.get("name"), _MAX_LINE), _str(c.get("state"), _MAX_LINE), _http_url(c.get("url")))
        for c in record.get("checks") or []
        if isinstance(c, dict)
    )
    timeline = tuple(e for e in map(_entry_from, record.get("timeline") or []) if e is not None)
    stack_known, stack = _stack_from(summary.url, record)
    return PullRequestDetail(
        summary=summary,
        body=_str(record.get("body")),
        author=_str(record.get("author"), _MAX_LINE),
        created_at=_str(record.get("created_at"), _MAX_LINE),
        base_ref=_str(record.get("base_ref"), _MAX_LINE),
        head_ref=_str(record.get("head_ref"), _MAX_LINE),
        base_oid=_str(record.get("base_oid"), _MAX_LINE),
        head_oid=_str(record.get("head_oid"), _MAX_LINE),
        head_repository=_str(record.get("head_repository"), _MAX_LINE),
        additions=_num(record.get("additions")),
        deletions=_num(record.get("deletions")),
        changed_files=_num(record.get("changed_files")),
        labels=tuple(_str(x, _MAX_LINE) for x in record.get("labels") or [] if isinstance(x, str)),
        checks=checks,
        timeline=timeline,
        files=tuple(files),
        threads=threads_from_records(record.get("threads")),
        viewer_is_author=record.get("viewer_is_author") is True,
        stack=stack,
        stack_known=stack_known,
    )


def _stack_from(url: str, record: dict) -> tuple[bool, prstack.PrStack | None]:
    """The ``stack`` key of a `pr.detail` record as ``(known, stack)``.

    Absent is unknown; null is "in no stack"; a record that fails
    `prstack.from_record`'s gates reads as unknown too, so a page keeps
    what it shows rather than dropping a stack on a foreign server's say.
    """
    if "stack" not in record:
        return False, None
    raw = record["stack"]
    if raw is None:
        return True, None
    stack = prstack.from_record(url, raw)
    return (True, stack) if stack is not None else (False, None)
