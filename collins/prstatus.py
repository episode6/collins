# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The pull request a Claude Code session is working on, read off disk.

Claude Code links a session to a PR the moment one shows up in tool output:
it appends a ``pr-link`` record to the session's JSONL transcript ::

    {"type":"pr-link","sessionId":"…","prNumber":55,
     "prUrl":"https://github.com/episode6/collins/pull/55",
     "prRepository":"episode6/collins","timestamp":"…"}

and re-emits it on resume/compact, so the *last* such record wins. Reading the
number back is therefore a plain filesystem read that can't fail loudly.

CI status is the harder half. Claude Code keeps a URL-keyed cache of PR state
and check counts at ``~/.claude/gh-pr-status-cache.json``, but as of CLI 2.1.220
only FleetView refreshes it — an ordinary session never does, so the file can
sit untouched for days while its entries rot. Trusting it wholesale means
badging a PR as failed when it has long since gone green. So the cache is used
only while the file itself is recent (a free warm start for the first seconds
after launch), and Collins otherwise refreshes status itself with a short
``gh pr view`` per linked PR, at most once a minute — and more seldom once
the PR is merged or closed.

A PR with checks still running is the one being watched, and a minute is a
long time to stare at a yellow mark that turned green forty seconds ago. So
while a live PR has pending checks, the run between two full fetches is
filled with cheap *probes* (`probe`): a conditional ``gh api`` for its head
commit's check-runs, sent with the ETag of the previous answer, which GitHub
answers with an empty ``304 Not Modified`` — free of the rate limit — until
something about those runs changes, at which point the full fetch happens at
once instead of when the minute is up. There is no push channel to subscribe
to; this is as close as polling gets.

A transcript is not the only way a session gets a PR, though: one opened by
hand never shows up in it. So the footer's refresh button can also ask gh which
PR belongs to the checked-out branch (`discover_pr`), which fills the chip in
for a session whose transcript will never mention one. The sidebar's refresh
button does both halves for every session it lists at once (`sweep`), so the
marks down the panel are current without every row being visited.

A session accumulates PRs — the footer shows every one of them — so its list
outlives the app run: `to_record`/`from_record` write a PR out whole, status
included (see AppState.set_session_prs). What was true when the app last looked
is not what is true now, but it is the closest thing to it that costs nothing:
the alternative is a panel of grey "nothing known" marks on every launch, which
reads as a verdict of its own. So a restored mark is last week's answer until a
fetch replaces it, and every path that shows one is already asking for that
fetch (an open tab's poll, a menu opening, the refresh sweep).

Those gh calls are the only subprocesses here; everything else is a filesystem
read, they always happen off the main thread, and every failure degrades to "no
status" (or "no PR") rather than raising.

Every fetch lands in one URL-keyed cache, wherever it was asked from — a tab's
poll, a sweep, the PR page absorbing its own bigger reply — and whenever what
is stored for a URL actually moves, registered listeners hear which one
(`add_listener`), on whatever thread did the storing. The app's one listener is
the PrStore (see prstore), which turns those into main-loop signals so every
surface showing a PR follows every fetch, whoever made it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from .gitinfo import current_branch
from .i18n import N_, _

log = logging.getLogger(__name__)

# Override with COLLINS_PR_STATUS_CACHE for demos and development.
PR_STATUS_CACHE = Path(
    os.environ.get("COLLINS_PR_STATUS_CACHE")
    or Path.home() / ".claude" / "gh-pr-status-cache.json"
)

# Guards against reading something that isn't the cache we expect.
_MAX_CACHE_BYTES = 1024 * 1024

# How long the CLI's cache is worth reading after it was last written. Only
# FleetView refreshes it, so beyond this it is a fossil, not a cache.
CACHE_MAX_AGE_S = 300

# Our own fetched status: how long it stays fresh, and how long a *failed*
# fetch is remembered before that PR is tried again. The footer polls every
# second, so both intervals are what keeps `gh` off the CPU.
_TTL_S = 60
_ERROR_TTL_S = 300
# A merged or closed PR stays fresh far longer: nothing about one changes
# short of someone reopening it, and the marks don't show its checks anyway.
_SETTLED_TTL_S = 600
# How often a live PR with checks still running is *probed* between full
# fetches (see `probe`). Each probe is a conditional request, and the ``304``
# it almost always gets back is a few hundred bytes of headers that GitHub
# doesn't count against the rate limit — so this can be much shorter than
# `_TTL_S` without `gh` becoming a load.
_PROBE_S = 10
# How long a live PR with *no* checks at all is probed the same way. The page
# is usually opened on the heels of a push, before any run has registered,
# and "no checks" then means "not yet" — for a while. A PR that still has
# none after this long most likely never will, and is left to the full fetch.
_BARE_WATCH_S = 60
_GH_TIMEOUT_S = 10
# A status fetch is one of many and nobody is waiting on any single one; an
# action the user picked from a menu is one call they are waiting for, and
# GitHub takes its time over a merge.
_GH_ACTION_TIMEOUT_S = 30
# How much of gh's complaint about a failed action is worth putting in a
# dialog. It comes from GitHub, so it is capped like every other bit of
# untrusted text here.
_MAX_GH_ERROR = 500
# The stamp of a status that is due no matter which TTL applies to it (see
# invalidate) — every interval measured against it is already over.
_DUE = float("-inf")
# ``comments`` rides along for two bits about the newest one: whether it is
# someone else's, and whether that someone is Claude. Each comment carries
# ``viewerDidAuthor`` — GitHub answering "did the logged-in user write this?" —
# which spares a separate call to learn who that user is, and an ``author``
# whose login is what names Claude. ``commits`` answers the question that
# outranks both: whether the branch has moved since that comment, because a
# review of code nobody is looking at any more is worth asking for again.
# ``autoMergeRequest`` rides along for one bit: whether GitHub has already been
# told to land this PR on its own. It answers with the request (who asked, and
# with which merge method) or with null, so only its presence is kept.
# ``headRefOid`` is the commit the checks ran on — what the probe between
# fetches asks GitHub about (see `probe`).
_GH_FIELDS = (
    "title,state,isDraft,statusCheckRollup,mergeable,comments,commits,"
    "autoMergeRequest,headRefOid"
)
# How deep gh reads a PR's list fields. It asks GitHub for one page of each and
# doesn't page further, so a list exactly this long is a truncated one — and
# commits arrive oldest-first, which is what makes the truncation matter: the
# entries dropped off the end are the newest, exactly the ones being asked
# about. Such a list can't say when the branch last moved and is read as if it
# hadn't said. That order is load-bearing only here, for deciding that a list
# is short of the answer; the answer itself is a max over whatever did arrive
# (see `_newest_commit`), which doesn't care what order it came in.
_GH_PAGE = 100
# The logins the `anthropics/claude-code-action` workflow comments under, with
# any ``[bot]`` suffix already stripped and compared lowercased. GitHub Apps
# post as ``<app>[bot]``, and the same workflow installed under a differently
# named app answers under a different login — so this is a short list of the
# ones seen rather than a rule, and a login it doesn't know simply reads as a
# person, which only ever leaves the review offer where it was.
_CLAUDE_LOGINS = frozenset({"claude", "claude-code", "claude-bot"})
# What gh may say in the mergeable field. GitHub works the answer out lazily —
# the first fetch after a push routinely says UNKNOWN while a background job
# recomputes — so only a definite verdict is kept and UNKNOWN is stored as "no
# answer", to be corrected by the refresh after the next TTL.
_MERGEABLE_STATES = frozenset({"MERGEABLE", "CONFLICTING"})
# The states a record may carry, in and out (see `to_record`). A state gh has
# never reported isn't written, and one nothing here recognizes isn't read: a
# saved list is a file on disk, and a mark is built out of whatever it says.
_SAVED_STATES = frozenset({"OPEN", "DRAFT", "MERGED", "CLOSED"})
# Check counts are small integers about a single PR. A saved list that claims
# otherwise is not describing a PR, so it doesn't get to describe a mark.
_MAX_CHECK_COUNT = 9999
# Long PR titles are a thing; the menu ellipsizes them anyway, and this keeps
# what a repository can put on screen (and on disk) bounded.
_MAX_TITLE = 200
# A branch lookup needs to learn which PR it found, and when it was opened, on
# top of that PR's status.
_GH_DISCOVER_FIELDS = "number,url,createdAt," + _GH_FIELDS
# A branch with more PRs than this behind it has no plausible "current" one.
_DISCOVER_LIMIT = 20
# How many of a session's PRs `resync` fetches at once. Each one is a `gh`
# subprocess and someone is watching a spinner, so a session with twenty of
# them doesn't wait twenty round trips — but it isn't a fan-out either.
_RESYNC_WORKERS = 4
# The same, for a `sweep` across every session in the sidebar: a wider pool,
# because that is a whole panel's worth of directories and PRs behind one
# click, and still narrow enough that Collins doesn't look like a load test to
# the machine or to GitHub.
_SWEEP_WORKERS = 8
# How many PRs a row's tooltip spells out before it starts counting them.
_MAX_TOOLTIP_PRS = 8
# The longest a GitHub login can plausibly be: 39 characters for an account,
# plus room for the ``[bot]`` an app posts under. What `viewer_login` keeps.
_MAX_LOGIN = 50

# Only fetch for URLs shaped like a PR page. The URL comes out of a transcript
# — repo content, i.e. untrusted — and lands in an argv, so this also keeps a
# value like "--version" from ever reaching `gh`. The groups are the
# repository and the PR number.
_FETCHABLE = re.compile(r"https://[\w.-]+/([\w.-]+/[\w.-]+)/pull/(\d+)$")

# A commit id as gh reports it: forty hex digits, and nothing else. The head
# goes into an argv too (see `_check_runs`), so it is held to that shape.
_SHA = re.compile(r"^[0-9a-f]{40}$")
# The host a PR URL lives on — `gh api` needs telling when it isn't github.com.
_HOST = re.compile(r"^https://([\w.-]+)/")

# Branch names reach argv the same way, from a `git branch --show-current` in a
# directory we didn't choose. git forbids a leading "-", but this is the code
# that hands the name to a subprocess, so it says so itself.
_BRANCH = re.compile(r"^\w[\w./+-]*$")

# gh's rollup verdicts, mapped the way the CLI maps them.
_PASSED = frozenset({"SUCCESS", "NEUTRAL", "SKIPPED"})
_FAILED = frozenset({"FAILURE", "ERROR"})
_PENDING = frozenset({"ACTION_REQUIRED", "PENDING", "EXPECTED"})

_lock = threading.Lock()
# url -> (fetched-at, cache-shaped entry or None for a failed fetch)
_statuses: dict[str, tuple[float, dict | None]] = {}
_inflight: set[str] = set()
# url -> (probed-at, head commit, ETag of that head's check-runs or None):
# what the last probe learned, so the next one can ask "anything new?"
_probes: dict[str, tuple[float, str, str | None]] = {}
# url -> when a fetch first found the PR live with no checks on its current
# head (see `_BARE_WATCH_S`); dropped once it has some, or moves its head.
_bare: dict[str, float] = {}
_gh_missing = False  # gh isn't on PATH; nothing to retry against this run
_viewer = ""  # the signed-in login, once asked for; "" until then (viewer_login)
# Told which URL whenever what `_statuses` holds for it changes (see
# add_listener). Fired outside `_lock`, on whatever thread stored the entry.
_listeners: list = []

# What a PR's badge — the small status mark riding its base icon — can say.
# Pure names rather than icon names: which icon and color each one gets is the
# chips' business (see prmenu), and this module stays importable without Gtk.
BADGE_FAILED = "failed"
BADGE_CONFLICT = "conflict"
BADGE_PENDING = "pending"
BADGE_UNRESOLVED = "unresolved"
BADGE_PASSED = "passed"


@dataclass(frozen=True)
class PullRequest:
    """A session's linked PR, optionally enriched with cached CI status."""

    number: int
    url: str
    repository: str | None = None
    # What the PR is called. A transcript never says, so this arrives with the
    # first `gh` reply — and stays with the PR from then on, saved list
    # included: it is what the chips' menu reads.
    title: str | None = None
    # Everything below is status: what `gh` last said. All of it is saved with
    # the PR (see `to_record`) and all of it is what the next fetch replaces —
    # a restored value is the last answer, not the current one.
    state: str | None = None  # OPEN / DRAFT / MERGED / CLOSED
    passed: int | None = None
    failed: int | None = None
    pending: int | None = None
    # MERGEABLE / CONFLICTING, or None while GitHub hasn't said (an unfetched
    # PR, gh's transient UNKNOWN, or a warm start from the CLI cache — which
    # has no such field).
    mergeable: str | None = None
    # Whether the PR's newest comment is someone else's — the conversation is
    # waiting on us.
    unresolved: bool = False
    # Whether that newest comment is Claude's.
    claude_replied: bool = False
    # Whether a commit landed on the branch after that newest comment — the
    # code has moved on from whatever was said about it.
    pushed_since: bool = False
    # Whether GitHub is already holding this PR to merge itself once its
    # requirements are met. False for an unfetched PR and for a warm start from
    # the CLI cache, exactly like `mergeable`: unknown reads as "not enabled",
    # which only ever leaves the merge offer where it has always been.
    auto_merge: bool = False

    @property
    def slug(self) -> str:
        """``episode6/collins#55``, or just ``#55`` without a repository."""
        return f"{self.repository}#{self.number}" if self.repository else f"#{self.number}"

    def tab_label(self, home_repository: str | None) -> str:
        """``#55`` when the PR is in *home_repository* (the session's own
        ``owner/repo``, compared the way GitHub does, ignoring case), else the
        full `slug` so a PR from another repository is told apart."""
        if self.repository and (
            home_repository is None or self.repository.lower() != home_repository.lower()
        ):
            return self.slug
        return f"#{self.number}"

    @property
    def merged(self) -> bool:
        """Merged PRs get GitHub's purple git-merge mark as their base icon."""
        return self.state == "MERGED"

    @property
    def closed(self) -> bool:
        """Closed-without-merging PRs get GitHub's red closed-PR mark."""
        return self.state == "CLOSED"

    @property
    def settled(self) -> bool:
        """Whether the PR is over — merged or closed — so nothing about it can change.

        The line every status mark stops at: a settled PR's base icon already
        says everything there is to say, and whatever its checks read at the
        end is history rather than something to act on. A PR nothing has been
        fetched for is *not* settled: unknown is not the same as finished.
        """
        return self.merged or self.closed

    @property
    def conflicting(self) -> bool:
        """Whether GitHub has said this PR can't merge as it stands.

        Only a live PR can conflict in any sense worth showing: a merged or
        closed one isn't going anywhere, whatever gh reports for it.
        """
        return self.state in ("OPEN", "DRAFT") and self.mergeable == "CONFLICTING"

    @property
    def auto_merging(self) -> bool:
        """Whether GitHub is waiting to land this PR by itself.

        Only a live PR can be waiting on anything: a merged one already landed
        — by auto-merge as often as not, and GitHub keeps reporting the request
        that did it — and a closed one never will. What turns the page's merge
        button into the offer to call it off (see practions.header_actions).
        """
        return self.state in ("OPEN", "DRAFT") and self.auto_merge

    @property
    def awaiting_reply(self) -> bool:
        """Whether someone else has the last word on a PR that is still live.

        Only live PRs count, as with `conflicting`: a comment on a merged or
        closed PR isn't waiting on anyone.
        """
        return self.state in ("OPEN", "DRAFT") and self.unresolved

    @property
    def claude_had_the_last_word(self) -> bool:
        """Whether Claude's answer is still the last thing that happened here.

        What takes the review offer out of the menu (see practions.actions_for),
        and it takes both halves: Claude wrote the newest comment *and* the
        branch has stood still since it did. A commit pushed afterwards makes
        that review a review of code that is no longer there, which is exactly
        when asking for another pass is the point.
        """
        return self.claude_replied and not self.pushed_since

    @property
    def badge(self) -> str | None:
        """The one status worth acting on, or None when there is nothing to do.

        The chips show it as a small badge over the PR's base icon, and the
        slot holds one mark, so these outrank each other: a failed check needs
        fixing whatever else is true; a conflict blocks the merge even when
        every check is green; pending runs beat the all-clear that some checks
        already gave; a conversation waiting on a reply only surfaces once
        nothing above blocks the merge — checks passed (or none exist) and the
        branch merges clean; and a clean sweep gets GitHub's green check.

        A settled PR carries none: its base — purple merged, red closed — says
        all there is to say, and whether CI passed on the way in or out is
        history. A PR with no checks at all earns no green check either — one
        it never ran would be a lie — though unanswered comments still show on
        it.
        """
        if self.settled:
            return None
        if self.failed:
            return BADGE_FAILED
        if self.conflicting:
            return BADGE_CONFLICT
        if self.pending:
            return BADGE_PENDING
        if self.awaiting_reply:
            return BADGE_UNRESOLVED
        if self.passed:
            return BADGE_PASSED
        return None


def state_text(state: str) -> str:
    """Translate a gh PR state, falling back to the raw value for new ones.

    Spelled out rather than a bare "Open"/"Draft": the sidebar already
    translates "Open" as a verb, and one msgid can't be both.
    """
    return _(_STATE_MSGIDS[state]) if state in _STATE_MSGIDS else state


_STATE_MSGIDS = {
    "OPEN": N_("Open pull request"),
    "DRAFT": N_("Draft pull request"),
    "MERGED": N_("Merged pull request"),
    "CLOSED": N_("Closed pull request"),
}


def standing(pr: PullRequest) -> list[tuple[str, dict]]:
    """What the PR is and what stands in its way, each a msgid and its args: for
    `describe`, and for a page whose reader has a language of their own."""
    said = [_STATE_MSGIDS.get(pr.state, pr.state)] if pr.state else []
    if pr.conflicting:
        said.append(N_("Has merge conflicts"))
    if pr.auto_merging:
        said.append(N_("Merging when checks pass"))
    if pr.awaiting_reply:
        said.append(N_("Has unresolved comments"))
    return [(msgid, {}) for msgid in said]


def check_counts(pr: PullRequest) -> list[tuple[str, dict]]:
    """How its checks are doing, as `standing` has it; a count of none is left out."""
    counts = (
        (N_("{n} passed"), pr.passed),
        (N_("{n} failed"), pr.failed),
        (N_("{n} pending"), pr.pending),
    )
    return [(msgid, {"n": n}) for msgid, n in counts if n]


def menu_name(pr: PullRequest) -> str:
    """What a PR is called in the chips' menu — the middle of the line there.

    The status mark that precedes it is a widget (colored, or the merge icon)
    and the number that follows it is its own label, so that an over-long title
    ellipsizes without taking the number with it. A PR whose title hasn't
    arrived yet falls back to the repository it is in, which offline is still
    better than a bare number.
    """
    return pr.title or pr.repository or _("Pull request")


def describe(pr: PullRequest) -> str:
    """The chip's long form: what the PR is and how its checks are doing.

    e.g. ``Add the thing · episode6/collins#55 · Draft pull request · 1 passed``.
    Lives here rather than beside the widget so it stays testable without a
    Gtk namespace — CI installs PyGObject but no GTK.
    """
    parts = [pr.title] if pr.title else []
    parts.append(pr.slug)
    parts += [_(msgid) for msgid, _args in standing(pr)]
    running = ", ".join(_(msgid).format(**args) for msgid, args in check_counts(pr))
    if running:
        parts.append(running)
    return " · ".join(parts)


def repository_for(url: str) -> str | None:
    """The ``owner/name`` behind a PR URL, or None when it isn't a PR URL.

    The gate every `gh` call goes through before a URL becomes an argv entry
    (see `_FETCHABLE`), and the one way to learn which repository a PR is in
    without trusting the ``prRepository`` a transcript claimed.
    """
    match = _FETCHABLE.match(url) if isinstance(url, str) else None
    return match.group(1) if match else None


def parse_pr_url(url: str) -> PullRequest | None:
    """A bare PullRequest built from a PR page URL, or None for anything else.

    What the attach_pr session tool starts from: number and repository read
    off the URL itself, everything else left blank for the next status fetch
    to fill in. The gate is `_FETCHABLE` — the same one every URL passes
    before reaching `gh` — so a URL accepted here is one the refresh
    machinery can actually work with.
    """
    match = _FETCHABLE.match(url) if isinstance(url, str) else None
    if match is None:
        return None
    return PullRequest(number=int(match.group(2)), url=url, repository=match.group(1))


def parse_pr_link(entry: dict) -> PullRequest | None:
    """Build a PullRequest from a decoded ``pr-link`` transcript record.

    Returns None for any other record type or a malformed one.
    """
    if entry.get("type") != "pr-link":
        return None
    number = entry.get("prNumber")
    url = entry.get("prUrl")
    if not isinstance(number, int) or isinstance(number, bool) or not isinstance(url, str) or not url:
        return None
    repository = entry.get("prRepository")
    return PullRequest(
        number=number,
        url=url,
        repository=repository if isinstance(repository, str) and repository else None,
    )


def merge_ordered(
    saved: Iterable[PullRequest], links: Iterable[PullRequest]
) -> list[PullRequest]:
    """*saved* and *links* as one list, in an order that respects both.

    A transcript's pr-links are chronological and a row's saved list was built
    the same way, but neither is the whole story: a PR found by a branch lookup
    was never in a transcript, and a transcript can hold links that aged out of
    what was saved. Appending one to the other therefore gets the order wrong
    in one direction or the other.

    So this walks *saved* and, for each entry the transcript also knows, first
    emits every link that comes before it; an entry the transcript has never
    heard of keeps the slot it had. Both orders survive, and a PR either side
    knows about survives with them.

    When both sides have a PR, *saved*'s copy is the one returned — it is the
    one carrying whatever has been learned about it since.
    """
    saved, links = list(saved), list(links)
    by_url = {pr.url: pr for pr in links}
    by_url.update({pr.url: pr for pr in saved})
    at = {pr.url: index for index, pr in enumerate(links)}
    order: list[str] = []
    seen: set[str] = set()
    cursor = 0

    def emit(url: str) -> None:
        if url not in seen:
            seen.add(url)
            order.append(url)

    for pr in saved:
        index = at.get(pr.url)
        if index is not None:
            for link in links[cursor : index + 1]:
                emit(link.url)
            cursor = max(cursor, index + 1)
        emit(pr.url)
    for link in links[cursor:]:
        emit(link.url)
    return [by_url[url] for url in order]


def to_record(pr: PullRequest) -> dict | None:
    """*pr* as a JSON-safe record for AppState, or None when it isn't one.

    A URL that doesn't look like a PR page is dropped rather than written: it
    can't be refreshed (see `_FETCHABLE`), so the only thing persisting it
    would achieve is putting an unvalidated URL on disk.

    Status goes out with the PR — state, check counts, mergeability, whether
    GitHub is holding it to merge itself, whether someone is waiting on a reply
    and whether Claude was the one who spoke last — so a mark reads as the last
    thing gh said rather than as "nothing known" until the run's first fetch.
    Stale beats blank: grey says a PR nothing is known about, and saying that
    about a PR the app has watched all week is the more wrong of the two
    answers. A field gh never answered is left out of the
    record rather than written as null, so a record only ever says what was
    actually known.
    """
    if not _FETCHABLE.match(pr.url):
        return None
    record: dict = {"number": pr.number, "url": pr.url}
    if pr.repository:
        record["repository"] = pr.repository
    if pr.title:
        record["title"] = pr.title
    if pr.state in _SAVED_STATES:
        record["state"] = pr.state
    checks = {
        name: count
        for name, count in (("passed", pr.passed), ("failed", pr.failed),
                            ("pending", pr.pending))
        if count is not None
    }
    if checks:
        record["checks"] = checks
    if pr.mergeable in _MERGEABLE_STATES:
        record["mergeable"] = pr.mergeable
    if pr.unresolved:
        record["unresolved"] = True
    if pr.claude_replied:
        record["claude_replied"] = True
    if pr.pushed_since:
        record["pushed_since"] = True
    if pr.auto_merge:
        record["auto_merge"] = True
    return record


def to_records(prs: Iterable[PullRequest]) -> list[dict]:
    """The persistable records for *prs*, in order, skipping any that aren't."""
    return [record for pr in prs if (record := to_record(pr)) is not None]


def from_record(record: object) -> PullRequest | None:
    """A PullRequest read back from `to_record`, or None if it can't be used.

    Everything is re-validated on the way in. These records started life in a
    transcript — repo content, i.e. untrusted — and a restored PR's URL is
    handed to a browser and to `gh`, so being the one that wrote the file
    earns no shortcut here. Status is read back the same way `gh`'s own reply
    is: a state nothing recognizes, a count that isn't a small integer or a
    mergeability GitHub never uses is dropped, and that field reads as "not
    known" — which is what it is.
    """
    if not isinstance(record, dict):
        return None
    number = record.get("number")
    url = record.get("url")
    if not isinstance(number, int) or isinstance(number, bool):
        return None
    if not isinstance(url, str) or not _FETCHABLE.match(url):
        return None
    repository = record.get("repository")
    checks = record.get("checks")
    mergeable = record.get("mergeable")
    return PullRequest(
        number=number,
        url=url,
        repository=repository if isinstance(repository, str) and repository else None,
        title=_title(record.get("title")),
        state=record["state"] if record.get("state") in _SAVED_STATES else None,
        passed=_saved_count(checks, "passed"),
        failed=_saved_count(checks, "failed"),
        pending=_saved_count(checks, "pending"),
        mergeable=mergeable if mergeable in _MERGEABLE_STATES else None,
        unresolved=record.get("unresolved") is True,
        claude_replied=record.get("claude_replied") is True,
        pushed_since=record.get("pushed_since") is True,
        auto_merge=record.get("auto_merge") is True,
    )


def _saved_count(checks: object, key: str) -> int | None:
    """One saved check count, or None when the file doesn't have a usable one."""
    count = _count(checks, key)
    return count if count is not None and 0 <= count <= _MAX_CHECK_COUNT else None


def from_records(records: object) -> list[PullRequest]:
    """Every usable PullRequest in a saved list, in the order it was saved."""
    if not isinstance(records, list):
        return []
    return [pr for record in records if (pr := from_record(record)) is not None]


def newest_titled(records: object) -> PullRequest | None:
    """The newest saved PR that has a title, or None while none of them has.

    The PR a session gets named after — by the pr_title_sessions setting (see
    SessionStore.apply_pr_title) and by the row menu's "Rename to match PR",
    which needs the whole PR rather than just its title so it can say which
    one it means. A saved list is oldest-first, so the last titled entry is
    the PR the session opened most recently; a PR whose title hasn't arrived
    from `gh` yet (a bare pr-link, say) contributes nothing until a refresh
    lands one.
    """
    titled = [pr for pr in from_records(records) if pr.title]
    return titled[-1] if titled else None


def newest_title(records: object) -> str | None:
    """The newest saved PR's title, or None while no saved PR has one."""
    pr = newest_titled(records)
    return pr.title if pr is not None else None


def _load_cache() -> dict:
    """The whole gh PR status cache, or {} when it is missing or unusable."""
    try:
        if PR_STATUS_CACHE.stat().st_size > _MAX_CACHE_BYTES:
            return {}
        raw = PR_STATUS_CACHE.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _count(checks: object, key: str) -> int | None:
    if not isinstance(checks, dict):
        return None
    value = checks.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _now() -> float:
    return time.monotonic()


def _cached_status(url: str) -> dict | None:
    """The CLI's cached entry for *url*, but only while the cache is recent.

    The whole file shares one mtime, so a refresh for any PR vouches for every
    entry in it. That's as fine-grained as the file allows, and it errs the
    right way: our own fetch overrides this within the minute anyway.
    """
    try:
        age = time.time() - PR_STATUS_CACHE.stat().st_mtime
    except OSError:
        return None
    if age > CACHE_MAX_AGE_S:
        return None
    entry = _load_cache().get(url)
    return entry if isinstance(entry, dict) else None


def check_verdict(check: dict) -> str:
    """One statusCheckRollup context's verdict, as the badge name it counts as.

    A context with no verdict yet, or one whose run hasn't completed, is
    pending; anything unrecognized counts as a failure, so a state we've never
    heard of surfaces as something to look at rather than silently passing.
    Handles both of gh's shapes — a CheckRun's conclusion/status pair and a
    StatusContext's bare state. The names are BADGE_PASSED / BADGE_FAILED /
    BADGE_PENDING: what `_counts` tallies, and what the PR view's check rows
    (prdetail) key their icons on.
    """
    verdict = str(check.get("conclusion") or check.get("state") or "").upper()
    status = str(check.get("status") or "").upper()
    if verdict in _PASSED:
        return BADGE_PASSED
    if verdict in _FAILED:
        return BADGE_FAILED
    if not verdict or verdict in _PENDING or status != "COMPLETED":
        return BADGE_PENDING
    return BADGE_FAILED


def _counts(rollup: object) -> dict:
    """Tally gh's statusCheckRollup contexts into passed/failed/pending."""
    counts = {BADGE_PASSED: 0, BADGE_FAILED: 0, BADGE_PENDING: 0}
    for check in rollup if isinstance(rollup, list) else []:
        if isinstance(check, dict):
            counts[check_verdict(check)] += 1
    return {"passed": counts[BADGE_PASSED], "failed": counts[BADGE_FAILED],
            "pending": counts[BADGE_PENDING]}


def _state(data: dict) -> str | None:
    """gh reports draft-ness separately; the chip wants it as a state."""
    state = data.get("state")
    if not isinstance(state, str) or not state:
        return None
    if state in ("MERGED", "CLOSED"):
        return state
    return "DRAFT" if data.get("isDraft") is True else state


def _gh(
    args: list[str],
    cwd: str | None = None,
    timeout: float = _GH_TIMEOUT_S,
    stdin: str | None = None,
    binary: bool = False,
    env: dict[str, str] | None = None,
    raise_timeout: bool = False,
) -> subprocess.CompletedProcess | None:
    """One `gh` call, run to completion. None when it couldn't be run at all.

    Never a shell, and never a caller-built string: *args* trails the gh binary
    as argv, so nothing in it can become a second command. *stdin*, when given,
    is fed to gh as its standard input — how a comment body travels without
    ever being an argument. Output is decoded with replacement rather than
    strictly: a diff can carry any bytes a repository does, and one stray
    non-UTF-8 line must not turn a reply into an exception. *binary* turns
    that decoding off altogether and hands the reply back as bytes, which is
    the only way a reply that isn't text at all — a PNG blob (see prblobs) —
    survives the trip: replacement decoding would quietly corrupt it.

    *env* is extra environment for this one call, laid over the process's
    own in a copy built here. `os.environ` itself is never written: gh calls
    run on many threads at once, and a ``GH_REPO`` put there would repoint
    every one of them that names no repository. With none given the child
    inherits the environment as it always did (no ``env`` is passed at all).

    *raise_timeout* lets the one failure a caller may want to tell apart
    through: a gh that ran past *timeout* raises `subprocess.TimeoutExpired`
    (gh has been killed and reaped by then) instead of answering None. Every
    other failure still answers None.
    """
    global _gh_missing
    gh = shutil.which("gh")
    if gh is None:
        _gh_missing = True
        log.info("prstatus: gh not on PATH; PR chips will show the number only")
        return None
    extra: dict = {} if binary else {"text": True, "errors": "replace"}
    if env is not None:
        extra["env"] = {**os.environ, **env}
    try:
        return subprocess.run(
            [gh, *args],
            capture_output=True,
            timeout=timeout,
            cwd=cwd,
            input=stdin,
            **extra,
        )
    except subprocess.TimeoutExpired as err:
        log.debug("prstatus: gh %s failed: %s", " ".join(args), err)
        if raise_timeout:
            raise
        return None
    except (OSError, subprocess.SubprocessError) as err:
        log.debug("prstatus: gh %s failed: %s", " ".join(args), err)
        return None


def gh_json(
    args: list[str], cwd: str | None = None, timeout: float = _GH_TIMEOUT_S
) -> object | None:
    """One `gh` call, returning its parsed --json output. None on any failure.

    An object or a list, depending on the subcommand, so callers check the shape
    they asked for. *timeout* defaults to the short poll budget — one fetch
    among many, nobody waiting on it in particular; an on-demand call someone
    *is* waiting on (prdetail's full view fetch) passes the action timeout
    instead, so a heavy reply on a slow connection doesn't fail a load the
    lighter calls would have survived.
    """
    result = _gh(args, cwd, timeout=timeout)
    if result is None:
        return None
    if result.returncode != 0:
        log.debug(
            "prstatus: gh %s exited %s: %s",
            " ".join(args),
            result.returncode,
            (result.stderr or result.stdout).strip()[:200],
        )
        return None
    try:
        return json.loads(result.stdout)
    except (json.JSONDecodeError, ValueError):
        return None


def gh_succeeds(args: list[str]) -> bool:
    """Whether one `gh` call exited 0 — its output never read, never logged.

    For a question whose whole answer is the exit code, and whose output is
    better not carried around: `gh auth token` says whether this machine has
    GitHub credentials at all (see ghsetup) and prints one to do it. False
    when gh isn't installed either, so a caller that needs to tell the two
    apart asks `shutil.which` first.
    """
    result = _gh(args)
    return result is not None and result.returncode == 0


def gh_run(
    args: list[str],
    stdin: str | None = None,
    *,
    cwd: str | None = None,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
    timeout_message: str | None = None,
) -> tuple[bool, str]:
    """One `gh` call run for what it *does*: ``(it worked, what to say if not)``.

    The reading half of this module can shrug a failure off — a chip without a
    status is a chip — but a menu item the user picked has to say why nothing
    happened, so this hands back gh's own complaint rather than logging it.
    That text comes from GitHub and from a repository, i.e. is untrusted, so it
    is capped before it is ever put in a dialog.

    *stdin* is for the subcommands that read their input rather than take it —
    ``gh pr comment --body-file -`` and kin — so a comment body written in the
    app reaches gh without ever being an argv entry.

    Given longer than a status fetch gets: a merge waits on GitHub doing the
    merge. *timeout* is for the one call known to take longer still (a stack
    merge, see practions); None is the action timeout. *cwd* and *env* go to
    `_gh` as they are, for the call that must not run where the service
    happens to, or that names its repository in ``GH_REPO``.

    A gh killed by the timeout reads as "Collins couldn't run gh." like any
    other gh that could not be run, unless the caller has something truer to
    say: with a *timeout_message*, that is the answer for a timeout (and for
    a timeout alone). Never call on the main thread.
    """
    if shutil.which("gh") is None:
        return False, _("The GitHub CLI (gh) isn't installed, or isn't on PATH.")
    try:
        result = _gh(
            args,
            cwd,
            timeout=_GH_ACTION_TIMEOUT_S if timeout is None else timeout,
            stdin=stdin,
            env=env,
            raise_timeout=timeout_message is not None,
        )
    except subprocess.TimeoutExpired:
        return False, timeout_message or _("Collins couldn't run gh.")
    if result is None:
        return False, _("Collins couldn't run gh.")
    if result.returncode == 0:
        return True, ""
    complaint = (result.stderr or result.stdout or "").strip()[:_MAX_GH_ERROR]
    log.info("prstatus: gh %s exited %s", " ".join(args), result.returncode)
    return False, complaint or _("gh exited with status {code}.").format(code=result.returncode)


def gh_text(args: list[str], max_bytes: int | None = None) -> str | None:
    """One `gh` call run for its raw stdout. None on any failure.

    The transport for replies that aren't ``--json``: ``gh pr diff`` hands
    back a patch, not a document. Given the action timeout — a whole diff
    takes GitHub longer than a status summary — and an optional *max_bytes*
    cap, over which the reply is dropped rather than returned: a caller with
    a cap has a cheaper fallback for the oversized case (prdetail degrades to
    stat-only files). The whole reply has already been buffered by the time
    it can be measured, so the cap bounds what gets *kept* and handed on —
    not the one spike while gh's output is read. Never call on the main
    thread.
    """
    result = _gh(args, timeout=_GH_ACTION_TIMEOUT_S)
    if result is None:
        return None
    if result.returncode != 0:
        log.debug(
            "prstatus: gh %s exited %s: %s",
            " ".join(args),
            result.returncode,
            (result.stderr or result.stdout).strip()[:200],
        )
        return None
    if max_bytes is not None and len(result.stdout.encode("utf-8", "replace")) > max_bytes:
        log.info("prstatus: gh %s reply over %s bytes; dropped", " ".join(args), max_bytes)
        return None
    return result.stdout


class TooLarge(Exception):
    """`gh_bytes`' one failure that is not None: the reply came back whole
    and was over the caller's *max_bytes*. The caller can say so (a blob
    route's 413) where "None on any failure" could only say 404."""


def gh_bytes(args: list[str], max_bytes: int | None = None) -> bytes | None:
    """`gh_text`'s sibling for a reply that isn't text: raw stdout, undecoded.

    What fetches a file's bytes out of a repository (`prblobs`): an image
    blob is not UTF-8, and the replacement decoding every other call here
    relies on would hand back something that no longer is the file. Same
    action timeout, same "None on any failure" contract — stderr is still
    text, and is logged as the reason — with one exception: a reply over
    the optional *max_bytes* cap is dropped and `TooLarge` raised, since
    gh has no cap of its own (the reply is read whole, then measured) and
    the caller can tell that outcome from a miss. Never call on the main
    thread.
    """
    result = _gh(args, timeout=_GH_ACTION_TIMEOUT_S, binary=True)
    if result is None:
        return None
    if result.returncode != 0:
        stderr = (result.stderr or b"").decode("utf-8", "replace")
        log.debug("prstatus: gh %s exited %s: %s", " ".join(args),
                  result.returncode, stderr.strip()[:200])
        return None
    if max_bytes is not None and len(result.stdout) > max_bytes:
        log.info("prstatus: gh %s reply over %s bytes; dropped", " ".join(args), max_bytes)
        raise TooLarge(f"{len(result.stdout)} bytes, over {max_bytes}")
    return result.stdout


def viewer_login() -> str:
    """The GitHub login gh is signed in as — "" when it can't be had.

    One ``gh api user`` the first time somebody asks, then that answer for the
    rest of the run: the signed-in account doesn't change under a running app,
    and the question is asked on every PR page load (whether the PR is the
    user's own decides what the page offers to do about it — see
    prdetail.PullRequestDetail.viewer_is_author). A failure isn't remembered:
    no gh, offline or signed out is a state that gets better, so the next
    caller asks again. Never call on the main thread.

    The lock is held around the answer, never around the call: two pages
    loading cold at the same moment may both ask gh, which costs one spare
    subprocess and writes the same login twice. Holding it across a
    subprocess to save that would park every other thread that wants a
    status behind a network round trip — the worse of the two.
    """
    global _viewer
    with _lock:
        if _viewer:
            return _viewer
    if _gh_missing:
        return ""
    data = gh_json(["api", "user"])
    login = data.get("login") if isinstance(data, dict) else None
    # GitHub's own logins are short; anything else isn't one, and this is the
    # value every PR's author is compared against.
    if not isinstance(login, str) or not login or len(login) > _MAX_LOGIN:
        return ""
    with _lock:
        _viewer = login
    return login


def _entry(data: dict) -> dict:
    """A gh reply reduced to the CLI cache's `{state, checks}` shape, plus the
    title and mergeability — which that cache has no room for and the chips'
    menu needs."""
    mergeable = data.get("mergeable")
    last = _last_comment(data.get("comments"))
    return {
        "state": _state(data),
        "checks": _counts(data.get("statusCheckRollup")),
        "title": _title(data.get("title")),
        "mergeable": mergeable if mergeable in _MERGEABLE_STATES else None,
        "unresolved": _unresolved(last),
        "claude_replied": _by_claude(last),
        "pushed_since": _pushed_since(last, data.get("commits")),
        # gh answers with the request itself when auto-merge is on and null
        # when it isn't; only that much is kept — who asked for it and by which
        # method is GitHub's business, not the app's.
        "auto_merge": isinstance(data.get("autoMergeRequest"), dict),
        "head": _sha(data.get("headRefOid")),
    }


def _sha(value: object) -> str | None:
    """A commit id worth putting in an argv, or None for anything else."""
    return value if isinstance(value, str) and _SHA.match(value) else None


def _last_comment(comments: object) -> dict | None:
    """The newest comment on the PR that still counts, or None when none does.

    gh hands the PR's comments back oldest-first, so this walks them backwards
    and stops at the first one worth reading. Minimized comments are skipped —
    GitHub collapses those as spam or off-topic, so they demand nothing — and
    so is anything that isn't a comment-shaped dict at all, like the whole
    field when it isn't a list.
    """
    if not isinstance(comments, list):
        return None
    for comment in reversed(comments):
        if isinstance(comment, dict) and comment.get("isMinimized") is not True:
            return comment
    return None


def _unresolved(last: dict | None) -> bool:
    """Whether the newest comment on the PR is someone else's.

    Each comment is stamped with ``viewerDidAuthor``; the last word being
    anyone else's means there is plausibly something to answer. No comment at
    all is nothing to answer. A comment that is missing its authorship stamp
    reads as someone else's, though — erring toward "look at it" beats
    silently swallowing a reply.
    """
    return last is not None and last.get("viewerDidAuthor") is not True


def _by_claude(last: dict | None) -> bool:
    """Whether the newest comment on the PR was written by Claude.

    Half of what takes "Ask Claude for a review" out of the menu — the other
    half is that nothing has been pushed since (see `_pushed_since`). Claude
    having the last word means a review was already asked for and answered,
    and asking again on top of its own comment is the one action in that menu
    that would plainly repeat itself. Only a login this recognizes counts (see
    `_CLAUDE_LOGINS`) — an unrecognized one reads as a person, which leaves
    the offer exactly where it has always been.
    """
    author = (last or {}).get("author")
    login = author.get("login") if isinstance(author, dict) else None
    if not isinstance(login, str):
        return False
    return login.lower().removesuffix("[bot]") in _CLAUDE_LOGINS


def _pushed_since(last: dict | None, commits: object) -> bool:
    """Whether the branch moved after the newest comment was posted.

    The other half of the review offer: an answer is only the last word while
    the code it was written about is still the code on the branch. Push a
    commit after it and that review is a review of something else, which is
    precisely the round-of-changes case the offer exists for — so it comes
    back, Claude's comment still sitting there or not.

    No comment at all is nothing to be *since*, and reads as no push. A date
    neither side can be read from does not: an unstamped comment, a commits
    list gh didn't answer with, and one long enough to have been paged (its
    newest entries are the ones cut) all leave the offer standing, on the same
    reasoning as `_unresolved` — one offer too many beats one missing.
    """
    if last is None:
        return False
    written = _when(last.get("createdAt"))
    pushed = _newest_commit(commits)
    return written is None or pushed is None or pushed > written


def _newest_commit(commits: object) -> float | None:
    """When the newest commit gh listed for the PR landed, or None if it can't say.

    ``committedDate`` rather than ``authoredDate``, because a rebase rewrites
    the former and a rebased branch is one that moved — as is a branch that
    merged its base back in, whose newest commits are someone else's work
    arriving.

    Only wholeness is required of the list, not order: a full page has been
    truncated (see `_GH_PAGE`, where gh's oldest-first ordering is what makes
    that fatal) and answers nothing, while a list that did arrive whole is read
    for its latest stamp wherever that sits in it.
    """
    if not isinstance(commits, list) or not commits or len(commits) >= _GH_PAGE:
        return None
    landed = [
        when
        for commit in commits
        if isinstance(commit, dict)
        and (when := _when(commit.get("committedDate"))) is not None
    ]
    return max(landed) if landed else None


def _when(value: object) -> float | None:
    """Epoch seconds from one of GitHub's ISO-8601 stamps, or None if it isn't one."""
    if not isinstance(value, str):
        return None
    try:
        # fromisoformat() can't parse a trailing "Z" until Python 3.11.
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _title(value: object) -> str | None:
    """A PR title as it is worth keeping: non-empty, one line, bounded.

    Comes from a repository, so it is treated like any other repo content:
    newlines would break the menu row it is put in, and length is capped.
    """
    if not isinstance(value, str):
        return None
    title = " ".join(value.split())
    return title[:_MAX_TITLE] or None


def _run_gh(url: str) -> dict | None:
    """One `gh pr view`, shaped like a CLI cache entry. None on any failure.

    A URL argument means this works from anywhere — no repository cwd needed —
    and covers GitHub Enterprise hosts the user is logged in to.
    """
    data = gh_json(["pr", "view", url, "--json", _GH_FIELDS])
    return _entry(data) if isinstance(data, dict) else None


def add_listener(listener) -> None:
    """Register a callable told which URL whenever its stored status moves.

    Fired for every write that changes what the cache holds for a URL —
    a poll's refresh, a sweep's, a branch discovery, an absorbed detail reply
    — and only for those: a re-fetch that came back identical says nothing.
    Delivery is on whatever thread stored the entry, so a listener that
    touches widgets must hop to the main loop itself (PrStore does).
    """
    _listeners.append(listener)


def remove_listener(listener) -> None:
    """Unregister *listener*; unknown ones are ignored."""
    if listener in _listeners:
        _listeners.remove(listener)


def _notify(url: str) -> None:
    """Tell every listener *url*'s stored status changed. Never raises."""
    for listener in list(_listeners):
        try:
            listener(url)
        except Exception:
            log.debug("prstatus: a status listener failed for %s", url, exc_info=True)


def _put(url: str, entry: dict | None) -> bool:
    """Store *url*'s entry (caller holds `_lock`); whether it changed anything.

    The one way an entry reaches `_statuses`, so every fetch stamps its TTL
    the same way and the changed verdict — what `_notify` fans out on — is
    computed against whatever was there before, a failed fetch's None
    included.
    """
    stamped = _statuses.get(url)
    before = stamped[1] if stamped else None
    _statuses[url] = (_now(), entry)
    if not _is_bare(entry):
        _bare.pop(url, None)
    elif url not in _bare or (before or {}).get("head") != entry.get("head"):
        _bare[url] = _now()  # first seen bare, or bare again on a new head
    return before != entry


def _is_bare(entry: dict | None) -> bool:
    """Whether *entry* is a live PR with no checks at all — probably not yet."""
    if not isinstance(entry, dict) or entry.get("state") not in ("OPEN", "DRAFT"):
        return False
    checks = entry.get("checks")
    return all(_count(checks, key) == 0 for key in ("passed", "failed", "pending"))


def refresh(url: str) -> None:
    """Fetch *url*'s status now and remember it. Never call on the main thread.

    A failure is remembered too (as "no status"), so an unauthenticated or
    offline `gh` is retried once every few minutes instead of every poll.
    """
    try:
        entry = _run_gh(url)
    except Exception:  # never leave a PR wedged as in-flight
        log.debug("prstatus: refreshing %s failed", url, exc_info=True)
        entry = None
    with _lock:
        changed = _put(url, entry)
        _inflight.discard(url)
    if changed:
        _notify(url)


def _schedule(url: str) -> None:
    threading.Thread(target=refresh, args=(url,), name="pr-status", daemon=True).start()


def probe(url: str) -> None:
    """Ask whether *url*'s running checks moved, and fetch in full if they did.

    The between-fetches path for a PR with pending checks, or none yet (see
    `_watched`):
    one conditional request for its head commit's check-runs, carrying the
    ETag the last probe was answered with. GitHub answers a ``304`` while
    nothing changed — a reply that costs no rate limit and carries no body —
    and a ``200`` with a new ETag once a run started, finished or was added,
    which is when the full `refresh` happens instead of at the minute mark.

    The first probe after a fetch has no ETag to send and only learns one: the
    fetch that just landed already said what those runs look like. A probe
    that can't be answered (offline, a host gh isn't signed in to, a reply
    missing its ETag) changes nothing and is simply tried again in `_PROBE_S`;
    the full fetch at the TTL stands whatever the probes say, so nothing
    they miss — a commit *status* rather than a check-run, say, which this
    endpoint doesn't list — stays missed for longer than it would have anyway.
    Never call on the main thread.
    """
    try:
        changed = _run_probe(url)
    except Exception:  # never leave a PR wedged as in-flight
        log.debug("prstatus: probing %s failed", url, exc_info=True)
        changed = False
    if changed:
        refresh(url)  # lets go of the in-flight mark itself
        return
    with _lock:
        _inflight.discard(url)


def _run_probe(url: str) -> bool:
    """One probe of *url*, remembered; whether its check-runs changed."""
    match = _FETCHABLE.match(url)
    host = _HOST.match(url)
    with _lock:
        stamped = _statuses.get(url)
        probed = _probes.get(url)
    entry = stamped[1] if stamped else None
    head = entry.get("head") if isinstance(entry, dict) else None
    if match is None or host is None or not isinstance(head, str):
        return False
    # An ETag is for one head's check-runs: a push moved the head, and the
    # old tag would read as "changed" against runs that merely belong to a
    # different commit — right after the fetch that reported the push.
    known = probed[2] if probed is not None and probed[1] == head else None
    etag, changed = _check_runs(host.group(1), match.group(1), head, known)
    with _lock:
        _probes[url] = (_now(), head, etag or known)
    return changed


def _check_runs(
    host: str, repository: str, head: str, etag: str | None
) -> tuple[str | None, bool]:
    """Conditionally GET *head*'s check-runs: ``(ETag answered, changed)``.

    *changed* is only ever True against an *etag* that was sent and answered
    with a different one on a ``200``. A ``304`` is "no"; so is any failure,
    and so is the first ask, which has nothing to compare to. ``gh api -i``
    puts the status line and headers ahead of the body on stdout, and exits
    non-zero for the ``304`` — which is why the exit code isn't consulted.
    """
    args = [
        "api", "-i", "--hostname", host,
        f"repos/{repository}/commits/{head}/check-runs?per_page={_GH_PAGE}",
    ]
    if etag:
        args += ["-H", f"If-None-Match: {etag}"]
    result = _gh(args)
    if result is None or not result.stdout:
        return None, False
    status, _, headers = result.stdout.partition("\n")
    code = status.split()[1] if len(status.split()) > 1 else ""
    answered = _header(headers, "etag")
    if code == "304":
        return answered, False
    if code != "200":
        return None, False
    return answered, bool(etag and answered and answered != etag)


def _header(text: str, name: str) -> str | None:
    """The value of the first *name* header in a ``gh api -i`` reply, or None."""
    for line in text.split("\n"):
        if not line.strip():
            break  # the blank line: headers are over, the body follows
        key, sep, value = line.partition(":")
        if sep and key.strip().lower() == name:
            return value.strip() or None
    return None


def _schedule_probe(url: str) -> None:
    threading.Thread(target=probe, args=(url,), name="pr-probe", daemon=True).start()


def _own_status(url: str) -> dict | None:
    """Our last fetched status for *url*, kicking off a refresh when it's due.

    Returns what we have even when it's past its TTL: a minute-old status beats
    a blank one, and the refresh lands before the next poll or two.
    """
    if not _FETCHABLE.match(url):
        return None
    with _lock:
        stamped = _statuses.get(url)
        entry = stamped[1] if stamped else None
        due = stamped is None or _now() - stamped[0] >= _ttl(entry)
        free = not _gh_missing and url not in _inflight
        fetch = due and free
        probe = free and not due and _probe_due(url, entry)
        if fetch or probe:
            _inflight.add(url)
    if fetch:
        _schedule(url)
    elif probe:
        _schedule_probe(url)
    return entry


def _ttl(entry: dict | None) -> float:
    """How long *entry* — a stored status, or None for a failed fetch — stays fresh."""
    if entry is None:
        return _ERROR_TTL_S
    return _SETTLED_TTL_S if entry.get("state") in ("MERGED", "CLOSED") else _TTL_S


def _watched(url: str, entry: dict | None) -> bool:
    """Whether *entry* is a live PR whose checks are worth probing (caller holds `_lock`).

    Checks still running, or — for `_BARE_WATCH_S` after a fetch first found
    it so — no checks yet: a page opened right after a push sees an empty
    rollup for the first seconds, and the probe is what notices the runs
    arriving. Needs a head to ask about, too: a warm start from the CLI's
    cache has none, and is left to the full fetch that replaces it within the
    minute.
    """
    if not isinstance(entry, dict) or entry.get("state") not in ("OPEN", "DRAFT"):
        return False
    if not isinstance(entry.get("head"), str):
        return False
    if _count(entry.get("checks"), "pending"):
        return True
    since = _bare.get(url)
    return since is not None and _now() - since < _BARE_WATCH_S


def _probe_due(url: str, entry: dict | None) -> bool:
    """Whether *url* is worth a probe now (caller holds `_lock`)."""
    if not _watched(url, entry):
        return False
    probed = _probes.get(url)
    return probed is None or _now() - probed[0] >= _PROBE_S


def invalidate(url: str) -> None:
    """Mark *url*'s status due, so the next `enrich` refetches it.

    The chip's refresh button, when a PR is already showing. The click only
    invalidates — the fetch belongs to the poll that follows, off the main
    thread like every other one — and the entry stays put rather than being
    dropped, so `enrich` keeps handing back the status it has while the refetch
    runs. Clicking refresh must not blank the chip on its way to updating it.
    """
    with _lock:
        stamped = _statuses.get(url)
        if stamped is not None:
            _statuses[url] = (_DUE, stamped[1])
        # And the no-checks-yet watch starts over with the fetch that follows:
        # the click says "look again", which is what that watch is.
        _bare.pop(url, None)


def _newest(entries: object) -> dict | None:
    """The most recently opened of gh's PRs for a branch, or None if none are
    usable. Ties (gh has second resolution) go to the higher number."""
    if not isinstance(entries, list):
        return None
    usable = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        number, url = item.get("number"), item.get("url")
        if not isinstance(number, int) or isinstance(number, bool):
            continue
        if not isinstance(url, str) or _FETCHABLE.match(url) is None:
            continue
        created = item.get("createdAt")
        usable.append(((created if isinstance(created, str) else ""), number, item))
    if not usable:
        return None
    usable.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    return usable[0][2]


def discover_pr(cwd: str | None, branch: str | None) -> PullRequest | None:
    """The PR gh reports for *branch*, asked from inside *cwd*, status included.

    What the footer's refresh button runs, every time and whatever the chip is
    showing: it asks the branch rather than the transcript, so it finds a PR
    nobody told Collins about and notices when the branch has moved on to a
    newer one. One call answers "is there one?", "which?" and "how is its CI
    doing?", and the status is remembered as a fetch of our own — which it is.

    A branch can carry several PRs (a merged one, then fresh work on the same
    name), so the most recently opened wins: that's the one still live.

    Never call on the main thread, and expect None often: no branch, no PR for
    it, or no gh to ask are all ordinary.
    """
    if not cwd or not branch or not _BRANCH.match(branch) or _gh_missing:
        return None
    found = _newest(
        gh_json(
            [
                "pr", "list",
                "--head", branch,
                "--state", "all",  # a merged PR still answers "which branch is this?"
                "--json", _GH_DISCOVER_FIELDS,
                "--limit", str(_DISCOVER_LIMIT),
            ],
            cwd=cwd,
        )
    )
    if found is None:
        return None
    number, url = found["number"], found["url"]
    with _lock:
        changed = _put(url, _entry(found))
    if changed:
        _notify(url)
    log.info("prstatus: branch %s -> #%s", branch, number)
    repository = _FETCHABLE.match(url).group(1)  # _newest only keeps matching URLs
    return enrich(PullRequest(number=number, url=url, repository=repository))


def enrich(pr: PullRequest | None) -> PullRequest | None:
    """Fill in *pr*'s title, state and check counts, refreshing them when due.

    Touches the filesystem and may spawn `gh` off a worker thread, so keep this
    off the main loop. Returns *pr* unchanged when no status is known yet — the
    chip still shows the number, just with nothing on its mark.

    A title the entry doesn't carry leaves the one *pr* already has: the CLI's
    own cache has no title field, so a warm start from it must not blank the
    title a `gh` reply (or the saved list) supplied.
    """
    if pr is None:
        return None
    return _applied(pr, _own_status(pr.url) or _cached_status(pr.url))


def absorb(url: str, data: object) -> None:
    """Keep a full ``gh pr view`` reply someone else fetched as our own status.

    The detail view (prdetail) asks for a superset of `_GH_FIELDS`, so its
    reply answers everything a status fetch would have asked. Folding it in
    stamps the TTL: opening the PR view updates the footer chip and sidebar
    mark for free, and the poll that follows doesn't refetch what the view
    just loaded. Anything that isn't a dict-shaped reply for a fetchable URL
    is ignored — this is a bonus, never an error path.
    """
    if not isinstance(data, dict) or not isinstance(url, str) or not _FETCHABLE.match(url):
        return
    with _lock:
        changed = _put(url, _entry(data))
    if changed:
        _notify(url)


def summarize(url: str, data: object) -> PullRequest | None:
    """A full ``gh pr view`` reply reduced to an enriched summary PullRequest.

    What prdetail hangs its detail record off: the same identity
    `parse_pr_url` builds and the same status shaping a fetch of our own gets,
    with the module's cache never read or written — `absorb` is the (separate)
    writing half, so this stays pure enough to drive with recorded fixtures.
    None when *url* isn't a PR page or *data* isn't a reply.
    """
    pr = parse_pr_url(url)
    if pr is None or not isinstance(data, dict):
        return None
    return _applied(pr, _entry(data))


def lookup_pr(args: tuple[str, ...], cwd: str | None = None) -> PullRequest | None:
    """One ``gh pr view`` by whatever names the PR — a URL, a number with
    ``--repo``, or a bare number asked from inside *cwd* — returning the PR
    gh answers with, status folded in and remembered as a fetch of our own.

    The one gh call doubles as verification: a number that belongs to an
    issue, a repository the user can't see, or a gh that isn't there all
    come back None rather than a PullRequest — which is what prattach leans
    on before putting a prompt's say-so on a session's row. The URL gh
    reports is the identity used, not the words that asked (a renamed
    repository answers under its new name), and it still has to pass the
    same `_FETCHABLE` gate every URL does. Never call on the main thread.
    """
    data = gh_json(["pr", "view", *args, "--json", "url," + _GH_FIELDS], cwd=cwd)
    if not isinstance(data, dict) or not isinstance(data.get("url"), str):
        return None
    url = data["url"]
    pr = summarize(url, data)
    if pr is not None:
        absorb(url, data)
    return pr


def known(pr: PullRequest) -> PullRequest:
    """*pr* with whatever status has already been fetched this run, if any.

    The main loop's own version of `enrich`: a dictionary lookup and nothing
    else — no file is read, no TTL is consulted and no `gh` is scheduled — so a
    widget can be rebuilt from it without either blocking or quietly starting
    subprocesses. What it hands back is therefore only ever as good as the last
    fetch someone else made (a tab's poll, a menu opening, a refresh sweep),
    which is exactly what the sidebar's marks want: the status the app already
    knows, shown wherever that session appears.
    """
    with _lock:
        stamped = _statuses.get(pr.url)
    return _applied(pr, stamped[1] if stamped else None)


def _applied(pr: PullRequest, entry: object) -> PullRequest:
    """*pr* with a fetched status entry folded into it, or unchanged without one."""
    if not isinstance(entry, dict):
        return pr
    state = entry.get("state")
    checks = entry.get("checks")
    mergeable = entry.get("mergeable")
    return replace(
        pr,
        title=_title(entry.get("title")) or pr.title,
        state=state if isinstance(state, str) and state else None,
        passed=_count(checks, "passed"),
        failed=_count(checks, "failed"),
        pending=_count(checks, "pending"),
        mergeable=mergeable if mergeable in _MERGEABLE_STATES else None,
        unresolved=entry.get("unresolved") is True,
        claude_replied=entry.get("claude_replied") is True,
        pushed_since=entry.get("pushed_since") is True,
        auto_merge=entry.get("auto_merge") is True,
    )


def resync(prs: Iterable[PullRequest]) -> list[PullRequest]:
    """*prs* with every title and check count fetched right now, in order.

    `enrich` is the polling path: it hands back what it has and only goes out
    to `gh` once a TTL is up. This is the on-demand one, for a list that is
    being opened rather than watched — a sidebar row's PR menu has no poll
    behind it, and what it saved last run may be days old. So each PR is
    fetched before the list comes back, and a fetch that fails leaves that PR
    exactly as it arrived (`enrich` reads the "no status" the failure recorded,
    and keeps what the saved record supplied).

    A merged PR is skipped unless its title is missing: nothing about one can
    change, so it isn't worth a subprocess. Merged, not settled — a closed PR
    is asked about like any other, because closing one is reversible and
    reopening it must not need a restart to show.

    Never call on the main thread — this waits on `gh`, several at a time.
    """
    prs = list(prs)
    due = [pr.url for pr in prs if _worth_fetching(pr)]
    due = [url for url in due if _FETCHABLE.match(url)]
    if due and not _gh_missing:
        with ThreadPoolExecutor(max_workers=min(_RESYNC_WORKERS, len(due))) as pool:
            list(pool.map(refresh, due))
    return [_after_fetching(pr) for pr in prs]


# -- a session's whole list as one mark --------------------------------------
#
# A footer has room for a chip per PR; a sidebar row has room for one mark, and
# it stands for everything the session has open. So the list is reduced the way
# a person reading the row would: the worst thing among them is what the mark
# says, and the all-clear has to be earned by every one of them.


def combined_state(prs: Iterable[PullRequest]) -> str | None:
    """The state a whole session's PRs read as, for one base icon.

    Least-settled first, because that is what the session still has to do: a
    draft anywhere means work in progress, an open PR anywhere means something
    is up for review, and a set with nothing live left reads as however it
    ended — merged if every one of them landed, closed if every one of them was
    abandoned. A mix of the two ended both ways and claims neither, and so does
    a list with a PR nothing has been fetched for: the caller's fallback (grey,
    i.e. "nothing known") is the honest answer to both.
    """
    states = {pr.state for pr in prs}
    if not states:
        return None
    if "DRAFT" in states:
        return "DRAFT"
    if "OPEN" in states:
        return "OPEN"
    if states == {"MERGED"}:
        return "MERGED"
    return "CLOSED" if states == {"CLOSED"} else None


def combined_badge(prs: Iterable[PullRequest]) -> str | None:
    """The one status worth acting on across a session's PRs, or None.

    Same slot and same marks as a single PR's `badge`, ranked by how loudly the
    session is asking for attention rather than by what blocks a given merge:
    anything broken (a failed check or a conflicting branch) outranks a
    conversation waiting on a reply, which outranks checks still running. That
    puts unanswered comments above pending runs — the opposite of the per-PR
    order, where a merge blocker is the question being asked; here the question
    is "does this session need me?", and a comment does while a running check
    does not.

    Settled PRs abstain entirely: nothing about a merged or closed one can
    change, and its base already says how it ended — a red build it carried on
    the way out is not something the row can ask for. The green check is the
    only mark that has to be earned by all of them — one live PR still running,
    still conflicting or with no checks at all is enough to withhold it,
    because a green mark on a row means "there is nothing here to do".
    """
    live = [pr for pr in prs if not pr.settled]
    if any(pr.failed for pr in live):
        return BADGE_FAILED
    if any(pr.conflicting for pr in live):
        return BADGE_CONFLICT
    if any(pr.awaiting_reply for pr in live):
        return BADGE_UNRESOLVED
    if any(pr.pending for pr in live):
        return BADGE_PENDING
    if live and all(pr.passed for pr in live):
        return BADGE_PASSED
    return None


def describe_all(prs: Iterable[PullRequest]) -> str:
    """Every PR behind one mark, a `describe` line each.

    What the row's tooltip says, since the mark itself has collapsed them all
    into a single verdict: the line count is the PR count, and the one that
    earned the badge is in there with the rest. Bounded, like everything else
    built out of repository text — a session that has opened dozens of PRs
    still gets a tooltip rather than a wall.

    A list too long to print keeps both of its ends: the oldest fill the top,
    as ever, and the newest gets the last line whatever the count, because it
    is the one the mark's right-click opens and the one the hint under this
    list names (see SessionRow._sync_pr_mark). The tally in between says how
    many were passed over on the way to it.
    """
    prs = list(prs)
    if len(prs) <= _MAX_TOOLTIP_PRS:
        return "\n".join(describe(pr) for pr in prs)
    lines = [describe(pr) for pr in prs[: _MAX_TOOLTIP_PRS - 1]]
    lines.append(_("and {n} more").format(n=len(prs) - _MAX_TOOLTIP_PRS))
    lines.append(describe(prs[-1]))
    return "\n".join(lines)


def sweep(targets: Iterable[tuple[str, list[PullRequest], str | None]]) -> dict[str, list[PullRequest]]:
    """Re-read every listed session's pull requests, branch lookup included.

    What the sidebar's refresh button runs over the whole list, so a panel full
    of rows tells the truth about CI and comments without each row's menu being
    opened one at a time. Each *target* is a session's ``(id, saved PRs, cwd)``,
    and each comes back with the same PRs enriched, plus any the branch lookup
    turned up — the same two halves the footer's own refresh button does for one
    tab, and in the same order: find first, then fetch, so a PR discovered here
    lands with its status already on it.

    The lookups are deduplicated by directory: sessions that share a worktree
    share a branch, and asking gh the same question once per row would be the
    expensive half of this. Status fetches are deduplicated by URL for the same
    reason — several sessions on one PR cost one call between them.

    Never call on the main thread: this is a `gh` call per directory and per
    unsettled PR, a few at a time. Every failure degrades to "nothing found"
    and leaves that session's list exactly as it arrived.
    """
    targets = [(session_id, list(prs), cwd) for session_id, prs, cwd in targets]

    # Which branch each distinct directory is on. Cheap enough to do serially:
    # current_branch is a couple of stat calls and a small read, no subprocess.
    branches: dict[str, str] = {}
    for _session_id, _prs, cwd in targets:
        if not cwd or cwd in branches:
            continue
        branch = current_branch(cwd)
        if branch:
            branches[cwd] = branch

    found: dict[str, PullRequest] = {}
    if branches and not _gh_missing:
        heads = list(branches.items())
        with ThreadPoolExecutor(max_workers=min(_SWEEP_WORKERS, len(heads))) as pool:
            for (cwd, _branch), pr in zip(heads, pool.map(_discover, heads), strict=True):
                if pr is not None:
                    found[cwd] = pr
        log.info("prstatus: swept %s branch(es), %s with a PR", len(branches), len(found))

    # A discovered PR is the newest thing that session knows about, exactly as
    # it is for a tab (see Session._collect_prs) — appended, never
    # replacing, so a session keeps the PRs it opened earlier.
    collected = {
        session_id: (
            [*prs, discovered]
            if (discovered := found.get(cwd or "")) is not None
            and all(pr.url != discovered.url for pr in prs)
            else prs
        )
        for session_id, prs, cwd in targets
    }

    # One fetch per URL, whatever it is worth to. A PR the lookup just found
    # came back with its status attached, so it is already current. Only a
    # merged one is skipped outright, as in `resync`: a closed PR still costs a
    # call, since it is the click that would show it reopened.
    due = {
        pr.url
        for prs in collected.values()
        for pr in prs
        if _worth_fetching(pr) and _FETCHABLE.match(pr.url)
    } - {pr.url for pr in found.values()}
    if due and not _gh_missing:
        with ThreadPoolExecutor(max_workers=min(_SWEEP_WORKERS, len(due))) as pool:
            list(pool.map(refresh, sorted(due)))
    return {
        session_id: [_after_fetching(pr) for pr in prs]
        for session_id, prs in collected.items()
    }


def _worth_fetching(pr: PullRequest) -> bool:
    """Whether asking `gh` about *pr* could tell us anything new.

    A merged PR that knows its title is the one thing nothing can change; a
    closed one is still asked about, because closing is reversible.
    """
    return not pr.merged or pr.title is None


def _after_fetching(pr: PullRequest) -> PullRequest:
    """*pr* with the status a just-finished round of fetching left for it.

    `enrich` for anything that was worth fetching — it reads what came back,
    and falls back to the CLI's cache when the fetch failed. `known` for the
    rest, which is a dictionary lookup and, unlike `enrich`, schedules nothing:
    a sweep that deliberately spent no call on a merged PR must not then start
    one in the background for it.
    """
    return (enrich(pr) or pr) if _worth_fetching(pr) else known(pr)


def _discover(target: tuple[str, str]) -> PullRequest | None:
    """One directory's branch lookup, for the sweep's pool. Never raises."""
    cwd, branch = target
    try:
        return discover_pr(cwd, branch)
    except Exception:
        log.debug("prstatus: branch lookup in %s failed", cwd, exc_info=True)
        return None


# -- the fetch cache over the service's API (PR-1.11) ---------------------------------


def status_entry(url: str) -> dict | None:
    """The fetch cache's entry for *url* as `pr-status` carries it (None:
    nothing fetched, or a fetch that failed)."""
    with _lock:
        stamped = _statuses.get(url)
    entry = stamped[1] if stamped else None
    return dict(entry) if isinstance(entry, dict) else None


def status_entries() -> dict[str, dict]:
    """Every status held, by URL, as `status_entry` gives one."""
    with _lock:
        held = {url: stamped[1] for url, stamped in _statuses.items()}
    return {url: dict(entry) for url, entry in held.items()
            if isinstance(entry, dict) and _FETCHABLE.match(url)}


def forget_statuses() -> None:
    """Drop every status held: a client changing services, whose old entries
    `known` would otherwise lay over the new service's records."""
    with _lock:
        _statuses.clear()
        _bare.clear()


def absorb_entry(url: str, entry: object, *, only_missing: bool = False) -> bool:
    """A `pr-status` event's entry, put in this process's cache (a client's
    copy of the service's; an entry that is already there changes nothing
    and tells nobody). Whether it
    changed anything.

    With *only_missing* (a ``pr.detail`` reply's `stack_statuses`, through
    `prdetail.fill_stack_statuses`) a URL that holds any stamp at all, an
    equal entry, a different one or a failed fetch's None, is left alone
    and the answer is False: the events keep a held entry current, and a
    reply's copy can be older than the event that landed first."""
    if not isinstance(url, str) or not _FETCHABLE.match(url) or not isinstance(entry, dict):
        return False
    with _lock:
        stamped = _statuses.get(url)
        if only_missing and url in _statuses:
            return False
        if stamped is not None and stamped[1] == entry:
            return False
        changed = _put(url, dict(entry))
    if changed:
        _notify(url)
    return changed
