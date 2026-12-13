# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The GitHub stack a pull request is in, read over plain GraphQL.

A stack (``gh stack``, GitHub's stacked pull requests) is a chain of PRs, each
based on the branch of the one below it, the bottom one on a base branch such
as ``main``. GitHub's GraphQL schema answers which stack a PR is in
(``PullRequest.stack``) with no extension installed, so reading one costs a
single ``gh api graphql`` call; only acting on one (merging, rebasing) needs
the ``gh stack`` extension, which is why a stack also carries whether that is
installed on the service's machine.

`fetch` is the service's read (one call, worker threads only) and answers a
three-way question: ``(True, stack)``, ``(True, None)`` when GitHub said the PR
is in no stack, and ``(False, None)`` when the question could not be answered
at all (no gh, offline, a GitHub that has no such field). The page keeps what
it shows on the last of these: an unanswered question is not "no stack".

Everything in a reply is repository content, i.e. untrusted: an entry is kept
only when it is a PR of the page's own repository on the page's own host, its
title is bounded, its state is one of four words, and the list is capped
(`MAX_ENTRIES`) around the page's own PR. `from_record` holds a record that
crossed the wire to the same gates, being the client's only defence against a
server it did not write.

GTK-free on purpose, like prstatus and prdetail: the rail (a widget) reads
these records and never fetches.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace

from . import prstatus
from .prstatus import PullRequest

log = logging.getLogger(__name__)

# Entries kept per stack. GitHub's own cap on a stack's size is unknown; the
# query asks for 100, and the rail shows the rest as a "+N".
MAX_ENTRIES = 50

# What a stack's `size` may claim at most, so a hostile reply can't put an
# absurd count in a label.
_MAX_SIZE = 10_000

# A PR number GitHub could plausibly have minted.
_MAX_NUMBER = 10**9

# A base branch name worth showing: git's own limit is longer, a label's isn't.
_MAX_BASE = 255

_STATES = frozenset({"OPEN", "DRAFT", "MERGED", "CLOSED"})
_GRAPHQL_STATES = frozenset({"OPEN", "MERGED", "CLOSED"})

# How long a "gh stack isn't installed" answer stands before it is asked again.
_EXTENSION_RETRY_S = 60.0

# Deliberately no mergeability: a merged entry reports CONFLICTING, and the
# rail's marks come from the status cache instead. Variables rather than
# string-building, as for prdetail's thread query.
_QUERY = """\
query($owner:String!,$name:String!,$number:Int!){
  repository(owner:$owner,name:$name){
    pullRequest(number:$number){
      stack{
        number baseRefName size
        entries(first:100){
          nodes{ position pullRequest{ number title url state isDraft } }
        }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class StackEntry:
    """One pull request of a stack."""

    number: int
    url: str
    title: str  # "" when GitHub named none
    state: str  # OPEN / DRAFT / MERGED / CLOSED


@dataclass(frozen=True)
class PrStack:
    """The stack a page's PR is in, as far as the page needs it."""

    number: int  # the stack's number in its repository
    base: str  # the branch the stack merges into; "" when it isn't one
    entries: tuple[StackEntry, ...]  # position ascending: [0] is nearest the base
    size: int  # GitHub's size; >= len(entries) + hidden_below
    extension: bool  # gh stack is installed on the service's machine
    # Stack members below entries[0] that are not in entries: GitHub's
    # position of the lowest one kept, less one, whoever left the rest out
    # (this module's cut to the top window, GitHub's own first:100, a gate
    # that dropped the bottom entry). What the rail's lower "+N" counts.
    hidden_below: int = 0


def hidden_above(stack: PrStack) -> int:
    """The members of *stack* not shown that are not below: what the rail's
    upper "+N" counts. An entry a gate dropped from the middle is counted
    here too, since nothing says where it was. Never negative."""
    return max(0, stack.size - len(stack.entries) - stack.hidden_below)


def fetch(url: str) -> tuple[bool, PrStack | None]:
    """The stack *url* is in, asked of GitHub right now.

    ``(known, stack)``: see the module docstring for the three answers.
    `extension` is left False here; the caller that wants it asks
    `extension_installed`. Never call on the main thread.
    """
    pr = prstatus.parse_pr_url(url)
    if pr is None:
        return False, None
    owner, _slash, name = pr.repository.partition("/")
    # owner/name as -f (raw strings), the number as -F so gh types it as the
    # Int the query declares: prdetail.fetch_threads' argv shape exactly.
    data = prstatus.gh_json(
        [
            "api", "graphql",
            "-f", f"query={_QUERY}",
            "-f", f"owner={owner}",
            "-f", f"name={name}",
            "-F", f"number={pr.number}",
        ],
        timeout=prstatus._GH_ACTION_TIMEOUT_S,
    )
    known, stack = parse(url, data)
    if not known:
        log.info("prstack: no stack answer for %s", url)
    return known, stack


def parse(url: str, data: object, extension: bool = False) -> tuple[bool, PrStack | None]:
    """One GraphQL reply to `_QUERY` for the page at *url*, as `fetch` answers.

    Pure, so recorded replies drive it in tests.
    """
    if prstatus.repository_for(url) is None:
        return False, None
    node: object = data
    for key in ("data", "repository", "pullRequest"):
        if not isinstance(node, dict):
            return False, None
        node = node.get(key)
    if not isinstance(node, dict):
        return False, None
    if "stack" not in node:
        return False, None
    raw = node.get("stack")
    if raw is None:
        return True, None
    if not isinstance(raw, dict):
        return False, None
    number = _positive(raw.get("number"))
    if number is None:
        return False, None
    connection = raw.get("entries")
    nodes = connection.get("nodes") if isinstance(connection, dict) else None
    if not isinstance(nodes, list):
        return False, None
    # Each entry keeps its position beside it through the sort, the dedupe
    # and the cut: the lowest one kept is what hidden_below is counted from.
    placed: list[tuple[int, StackEntry]] = []
    for item in nodes:
        if not isinstance(item, dict):
            continue
        position = _positive(item.get("position"), limit=None)
        entry = _graphql_entry(url, item.get("pullRequest"))
        if position is None or entry is None:
            continue
        placed.append((position, entry))
    placed.sort(key=lambda pair: pair[0])
    deduped: list[tuple[int, StackEntry]] = []
    seen: set[str] = set()
    for position, entry in placed:
        key = entry.url.casefold()
        if key in seen:
            continue
        seen.add(key)
        deduped.append((position, entry))
    kept = _window(deduped, url)
    if kept is None:
        return True, None
    entries = tuple(entry for _position, entry in kept)
    size = _size(raw.get("size"), len(entries))
    return True, PrStack(
        number=number,
        base=_base(raw.get("baseRefName")),
        entries=entries,
        size=size,
        extension=extension,
        # Positions run 1..size from the base, merged entries keeping theirs,
        # so p - 1 members sit below the lowest kept one; the min keeps
        # size >= len(entries) + hidden_below whatever a reply claims.
        hidden_below=min(kept[0][0] - 1, size - len(entries)),
    )


def to_record(stack: PrStack) -> dict:
    """*stack* as `pr.detail`'s reply carries it."""
    return {
        "number": stack.number,
        "base": stack.base,
        "size": stack.size,
        "extension": stack.extension,
        "hidden_below": stack.hidden_below,
        "entries": [
            {"number": e.number, "url": e.url, "title": e.title, "state": e.state}
            for e in stack.entries
        ],
    }


def from_record(url: str, record: object) -> PrStack | None:
    """The stack a record from the wire describes for the page at *url*, or
    None for anything that fails the gates `parse` holds a reply to.

    Stricter than `parse` in one way: a record is what a server already
    parsed, and its order is all the client has (a merge span and
    `hidden_below` are counted from an index into it), so a malformed entry,
    a duplicate, a list over `MAX_ENTRIES`, or a ``size`` or
    ``hidden_below`` that is not an int (an absent one included) rejects
    the whole record rather than being dropped or defaulted. Both ints are
    clamped as `parse` clamps them.
    """
    if prstatus.repository_for(url) is None or not isinstance(record, dict):
        return None
    number = _positive(record.get("number"))
    raw_entries = record.get("entries")
    if number is None or not isinstance(raw_entries, list):
        return None
    if not 2 <= len(raw_entries) <= MAX_ENTRIES:
        return None
    size = record.get("size")
    hidden_below = record.get("hidden_below")
    if not _is_int(size) or not _is_int(hidden_below):
        return None
    base = record.get("base")
    if not isinstance(base, str):
        return None
    entries: list[StackEntry] = []
    seen: set[str] = set()
    for raw in raw_entries:
        entry = _record_entry(url, raw)
        if entry is None or entry.url.casefold() in seen:
            return None
        seen.add(entry.url.casefold())
        entries.append(entry)
    if not any(_same_pr(entry.url, url) for entry in entries):
        return None
    size = _size(size, len(entries))
    return PrStack(
        number=number,
        base=_base(base),
        entries=tuple(entries),
        size=size,
        extension=record.get("extension") is True,
        hidden_below=min(max(hidden_below, 0), size - len(entries)),
    )


_extension: bool | None = None
_extension_asked = float("-inf")


def extension_installed() -> bool:
    """Whether ``gh stack`` is installed on this machine.

    A yes is kept for the process's life (an extension is seldom removed
    under a running service); a no is asked again at most once a minute, so
    installing it takes effect on a later page load without a restart. Runs
    gh on its short poll budget, and a gh that times out counts as "not
    installed" for that minute like any other failure. Worker threads only.
    Two workers may both ask at once, which costs a second ``gh stack
    --version`` and nothing else.
    """
    global _extension, _extension_asked
    if _extension is True:
        return True
    now = time.monotonic()
    if _extension is False and now - _extension_asked < _EXTENSION_RETRY_S:
        return False
    answer = prstatus.gh_succeeds(["stack", "--version"])
    _extension, _extension_asked = answer, now
    return answer


def index_of(stack: PrStack, url: str) -> int:
    """Where the PR at *url* sits in *stack*'s entries, -1 when it isn't there."""
    for index, entry in enumerate(stack.entries):
        if _same_pr(entry.url, url):
            return index
    return -1


def mergeable_through(stack: PrStack, index: int) -> bool:
    """Whether a stack merge up to and including entry *index* could run,
    as far as the kept entries say.

    The entry itself is open and nothing below it among the kept entries is
    a draft or closed (the extension merges all or nothing, and only open,
    non-draft PRs). Members hidden below the kept entries
    (`PrStack.hidden_below`) are not this function's to judge: what they are
    cannot be seen, so a draft or a closed one there is the extension's
    refusal when the merge runs, as a conflict lower in the span is.
    """
    if not 0 <= index < len(stack.entries):
        return False
    if stack.entries[index].state != "OPEN":
        return False
    return not any(entry.state in ("DRAFT", "CLOSED") for entry in stack.entries[:index])


def merge_span(stack: PrStack, index: int) -> tuple[StackEntry, ...]:
    """The PRs among the kept entries that a stack merge up to entry *index*
    would merge: its open ones.

    The whole of what the merge lands only when `stack.hidden_below` is 0.
    With members hidden below, the merge also lands whichever of those are
    still open, and nothing here can name or count them: whoever states the
    merge's reach reads `hidden_below` beside this (see
    practions.stack_merge_action).
    """
    if not 0 <= index < len(stack.entries):
        return ()
    return tuple(e for e in stack.entries[: index + 1] if e.state == "OPEN")


def open_above(stack: PrStack, index: int) -> tuple[StackEntry, ...]:
    """The shown entries above *index* that are still open or a draft,
    bottom first: what a merge up to *index* leaves unmerged, as far as the
    page can see. Merged and closed ones are not work left open. It says
    nothing of the members above the shown ones (`hidden_above`)."""
    return tuple(
        entry for entry in stack.entries[index + 1 :] if entry.state in ("OPEN", "DRAFT")
    )


def entry_pr(entry: StackEntry, repository: str) -> PullRequest:
    """*entry* as the seed `prstatus.known` fills from the status cache."""
    return PullRequest(
        number=entry.number,
        url=entry.url,
        repository=repository,
        title=entry.title or None,
        state=entry.state,
    )


def status_line(pr: PullRequest) -> str:
    """`prstatus.describe` without the title and the repository: what the
    rail's node tooltip and popover say under the title, e.g. ``#56 · Open
    pull request · 1 passed, 2 failed``, or a bare ``#56`` for a PR with no
    state. The title is the popover's heading and the tooltip's first line,
    and a stack is the page's one repository, so neither is said again."""
    return prstatus.describe(replace(pr, title=None, repository=None))


# -- gates ---------------------------------------------------------------------


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _positive(value: object, limit: int | None = _MAX_NUMBER) -> int | None:
    if _is_int(value) and value >= 1 and (limit is None or value <= limit):
        return value
    return None


def _host(url: str) -> str:
    match = prstatus._HOST.match(url)
    return match.group(1).casefold() if match else ""


def _same_repository(url: str, page_url: str) -> bool:
    """Whether *url* is a PR page on *page_url*'s host and repository, the
    way GitHub compares them (ignoring case)."""
    repository = prstatus.repository_for(url)
    page_repository = prstatus.repository_for(page_url)
    return (
        repository is not None
        and page_repository is not None
        and repository.casefold() == page_repository.casefold()
        and _host(url) == _host(page_url)
    )


def _same_pr(url: str, page_url: str) -> bool:
    return url.casefold() == page_url.casefold()


def _names_number(url: str, number: int) -> bool:
    """Whether *url* is wholly a PR page whose number is *number*, spelled
    the one way: compared as text, so a number too long for ``int()``, a
    leading zero, digits from another script and a trailing newline (which
    `_FETCHABLE`'s ``$`` lets ``match`` through) all fail it."""
    match = prstatus._FETCHABLE.fullmatch(url)
    return match is not None and match.group(2) == str(number)


def _entry(page_url: str, number: object, url: object, title: object, state: str) -> StackEntry | None:
    """An entry that passed every gate, or None."""
    number = _positive(number)
    if number is None or not isinstance(url, str) or not _same_repository(url, page_url):
        return None
    # The number the URL names and the one GitHub sent must agree: the rail
    # labels a node with one and opens the other.
    if not _names_number(url, number) or state not in _STATES:
        return None
    return StackEntry(number=number, url=url, title=prstatus._title(title) or "", state=state)


def _graphql_entry(page_url: str, pr: object) -> StackEntry | None:
    if not isinstance(pr, dict):
        return None
    state = pr.get("state")
    if state not in _GRAPHQL_STATES:
        return None
    if state == "OPEN" and pr.get("isDraft") is True:
        state = "DRAFT"
    return _entry(page_url, pr.get("number"), pr.get("url"), pr.get("title"), state)


def _record_entry(page_url: str, raw: object) -> StackEntry | None:
    if not isinstance(raw, dict):
        return None
    title = raw.get("title")
    if not isinstance(title, str):
        return None
    state = raw.get("state")
    return _entry(page_url, raw.get("number"), raw.get("url"), title,
                  state if isinstance(state, str) else "")


def _window(
    placed: list[tuple[int, StackEntry]], page_url: str
) -> list[tuple[int, StackEntry]] | None:
    """*placed* cut to `MAX_ENTRIES` around the page's own PR, or None when
    the page's PR isn't among them or fewer than two survive. Either window
    holds the page's PR: the query asks for at most 100 entries, so an index
    past the bottom window is inside the top one."""
    index = next((i for i, (_p, e) in enumerate(placed) if _same_pr(e.url, page_url)), -1)
    if index < 0:
        return None
    if len(placed) > MAX_ENTRIES:
        placed = placed[:MAX_ENTRIES] if index < MAX_ENTRIES else placed[-MAX_ENTRIES:]
    return placed if len(placed) >= 2 else None


def _base(value: object) -> str:
    if isinstance(value, str) and len(value) <= _MAX_BASE and prstatus._BRANCH.fullmatch(value):
        return value
    return ""


def _size(value: object, kept: int) -> int:
    size = value if _is_int(value) else kept
    return max(kept, min(size, _MAX_SIZE))
