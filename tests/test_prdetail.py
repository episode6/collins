"""Tests for prdetail — the on-demand full-PR fetch behind the native PR view:
one recorded `gh pr view --json` reply parsed into frozen records, the unified
diff split per file, and the degradations (no diff, junk fields, hostile
strings) that keep a load from failing whole."""

import json
import subprocess

import pytest

from collins import prdetail, prstack, prstatus
from collins.prdetail import (
    PrComment,
    PrReview,
    PrThread,
    fetch,
    fetch_threads,
    file_threads,
    parse_detail,
    split_unified_diff,
)

URL = "https://github.com/episode6/collins/pull/263"


@pytest.fixture(autouse=True)
def clean_status_cache(monkeypatch):
    """fetch() absorbs into prstatus's module cache and remembers the signed-in
    login there for the run, as prstatus does that it found no gh, after which
    nobody is asked who is signed in; keep tests independent of all three."""
    prstatus._statuses.clear()
    prstatus._inflight.clear()
    prstatus._viewer = ""
    monkeypatch.setattr(prstatus, "_gh_missing", False)
    yield
    prstatus._statuses.clear()
    prstatus._inflight.clear()
    prstatus._viewer = ""


# Shaped like real `gh pr view --json` output (recorded off episode6/collins
# PRs 55 and 263, 2026-08-09), trimmed to the fields Collins asks for.
def _reply(**overrides):
    data = {
        "number": 263,
        "url": URL,
        "title": "Every panel tab is its own drag handle",
        "state": "OPEN",
        "isDraft": False,
        "body": "The strip's tabs now drag.\n\n## What it does\n- things",
        "author": {"id": "MDQ6VXNlcjU2ODkzMA==", "is_bot": False,
                   "login": "ghackett", "name": "Geoff Hackett"},
        "createdAt": "2026-08-09T22:11:04Z",
        "baseRefName": "main",
        "headRefName": "collins/tab-drag-handles",
        "baseRefOid": "5f2397053bd8c9661eed7b5928c753a91dd20a94",
        "headRefOid": "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
        "headRepository": {"name": "collins"},
        "headRepositoryOwner": {"login": "episode6"},
        "additions": 581,
        "deletions": 32,
        "changedFiles": 2,
        "labels": [{"id": "L1", "name": "enhancement", "color": "a2eeef",
                    "description": ""}],
        "comments": [_comment()],
        "reviews": [_review()],
        "statusCheckRollup": [
            {"__typename": "CheckRun", "name": "lint", "status": "COMPLETED",
             "conclusion": "SUCCESS", "workflowName": "CI",
             "startedAt": "2026-08-09T22:12:00Z",
             "completedAt": "2026-08-09T22:13:00Z",
             "detailsUrl": "https://github.com/episode6/collins/actions/runs/1/job/2"},
            {"__typename": "CheckRun", "name": "test", "status": "IN_PROGRESS",
             "conclusion": None, "workflowName": "CI",
             "startedAt": "2026-08-09T22:12:00Z", "completedAt": None,
             "detailsUrl": "https://github.com/episode6/collins/actions/runs/1/job/3"},
            {"__typename": "StatusContext", "context": "ci/external",
             "state": "FAILURE", "targetUrl": "https://ci.example.com/build/9"},
        ],
        "mergeable": "MERGEABLE",
        "files": [
            {"path": "collins/paneldnd.py", "additions": 500, "deletions": 30,
             "changeType": "MODIFIED"},
            {"path": "data/icon.png", "additions": 0, "deletions": 0,
             "changeType": "ADDED"},
        ],
    }
    data.update(overrides)
    return data


def _comment(**overrides):
    comment = {
        "id": "IC_kwDOTjjqB88AAAABOAQ16A",
        "author": {"login": "reviewer"},
        "authorAssociation": "MEMBER",
        "body": "Looks close; one nit.",
        "createdAt": "2026-08-09T23:00:00Z",
        "includesCreatedEdit": False,
        "isMinimized": False,
        "minimizedReason": "",
        "reactionGroups": [],
        "url": f"{URL}#issuecomment-5234767336",
        "viewerDidAuthor": False,
    }
    comment.update(overrides)
    return comment


def _review(**overrides):
    review = {
        "id": "PRR_kwDOTjjqB86ymDBK",
        "author": {"login": "reviewer"},
        "authorAssociation": "MEMBER",
        "body": "Ship it.",
        "submittedAt": "2026-08-09T23:30:00Z",
        "includesCreatedEdit": False,
        "reactionGroups": [],
        "state": "APPROVED",
    }
    review.update(overrides)
    return review


DIFF = """\
diff --git a/collins/paneldnd.py b/collins/paneldnd.py
index f1d0a187..bc060321 100644
--- a/collins/paneldnd.py
+++ b/collins/paneldnd.py
@@ -1,3 +1,4 @@
 import logging
+import re

 log = logging.getLogger(__name__)
"""


# -- parsing the view reply ---------------------------------------------------


def test_the_summary_gets_the_full_status_shaping():
    detail = parse_detail(URL, _reply(), DIFF)
    pr = detail.summary
    assert (pr.number, pr.repository) == (263, "episode6/collins")
    assert pr.title == "Every panel tab is its own drag handle"
    assert pr.state == "OPEN"
    assert (pr.passed, pr.failed, pr.pending) == (1, 1, 1)
    assert pr.mergeable == "MERGEABLE"
    assert pr.unresolved is True  # the newest comment is someone else's


def test_the_view_reply_asks_for_auto_merge_too():
    """Nothing on the page renders it, but the reply is absorbed as a status
    fetch — a field the summary layer reads and this one doesn't ask for comes
    back as "not enabled" and overwrites what the last real fetch knew."""
    assert "autoMergeRequest" in prdetail._GH_DETAIL_FIELDS
    detail = parse_detail(URL, _reply(), DIFF)
    assert detail.summary.auto_merge is False  # the recorded reply has none on
    with_auto = _reply(autoMergeRequest={"enabledBy": {"login": "ghackett"}})
    assert parse_detail(URL, with_auto, DIFF).summary.auto_merging is True


def test_the_header_fields_arrive_whole():
    detail = parse_detail(URL, _reply(), DIFF)
    assert detail.body.startswith("The strip's tabs now drag.")
    assert detail.author == "ghackett"
    assert detail.created_at == "2026-08-09T22:11:04Z"
    assert (detail.base_ref, detail.head_ref) == ("main", "collins/tab-drag-handles")
    assert (detail.additions, detail.deletions, detail.changed_files) == (581, 32, 2)
    assert detail.labels == ("enhancement",)


def test_a_pr_is_the_viewers_own_when_the_logins_match():
    """What takes the review verdicts off the page: GitHub refuses a review of
    your own pull request, and logins compare case-insensitively — gh spells
    an author back the way the account was registered."""
    assert parse_detail(URL, _reply(), DIFF, viewer="ghackett").viewer_is_author
    assert parse_detail(URL, _reply(), DIFF, viewer="GHackett").viewer_is_author
    assert not parse_detail(URL, _reply(), DIFF, viewer="someone-else").viewer_is_author


def test_an_unanswerable_author_reads_as_somebody_elses():
    """No gh, offline, signed out, or a reply that never named an author: all
    of them leave the page as it was before anyone asked."""
    assert not parse_detail(URL, _reply(), DIFF).viewer_is_author  # no viewer
    assert not parse_detail(URL, _reply(author=None), DIFF, viewer="").viewer_is_author
    assert not parse_detail(
        URL, _reply(author=None), DIFF, viewer="ghackett"
    ).viewer_is_author


def test_checks_cover_both_of_ghs_shapes():
    checks = parse_detail(URL, _reply(), DIFF).checks
    assert [(c.name, c.state) for c in checks] == [
        ("lint", prstatus.BADGE_PASSED),
        ("test", prstatus.BADGE_PENDING),
        ("ci/external", prstatus.BADGE_FAILED),
    ]
    assert checks[0].url.endswith("/job/2")
    assert checks[2].url == "https://ci.example.com/build/9"


def test_a_conflicting_branch_joins_the_checks_as_its_own_row():
    """It blocks the merge exactly as a failed check does, and the Checks list
    is where the page enumerates the blockers — it leads them, carries the
    conflict badge, and has no run to open."""
    checks = parse_detail(URL, _reply(mergeable="CONFLICTING"), DIFF).checks
    assert (checks[0].state, checks[0].url) == (prstatus.BADGE_CONFLICT, "")
    assert checks[0].name
    assert [c.name for c in checks[1:]] == ["lint", "test", "ci/external"]


def test_a_conflicting_pr_with_no_ci_at_all_still_has_a_checks_list():
    reply = _reply(mergeable="CONFLICTING", statusCheckRollup=[])
    assert [c.state for c in parse_detail(URL, reply, DIFF).checks] == [
        prstatus.BADGE_CONFLICT
    ]


def test_a_mergeable_branch_adds_no_row():
    assert not [
        c
        for c in parse_detail(URL, _reply(), DIFF).checks
        if c.state == prstatus.BADGE_CONFLICT
    ]


@pytest.mark.parametrize("state", ["MERGED", "CLOSED"])
def test_a_settled_pr_never_grows_the_conflict_row(state):
    """Whatever gh still reports for it, a PR that is over isn't going
    anywhere — the summary's own rule (PullRequest.conflicting)."""
    reply = _reply(state=state, mergeable="CONFLICTING")
    assert [c.name for c in parse_detail(URL, reply, DIFF).checks] == [
        "lint", "test", "ci/external"
    ]


def _check(name, state):
    return prdetail.PrCheck(name=name, state=state, url="")


def test_urgency_puts_the_blockers_first_then_what_is_still_running():
    """What the view orders a capped list by: a row that blocks the merge,
    then one still to report, then one with nothing left to say."""
    checks = [
        _check("lint", prstatus.BADGE_PASSED),
        _check("test", prstatus.BADGE_PENDING),
        _check("build", prstatus.BADGE_FAILED),
        _check("docs", prstatus.BADGE_PASSED),
    ]
    assert [c.name for c in prdetail.by_urgency(checks)] == [
        "build", "test", "lint", "docs"
    ]


def test_urgency_keeps_the_repositorys_order_within_a_rung():
    """Stable, so two failures stay in the order gh reported them — and the
    conflict row, which `_checks` puts first, stays first among them."""
    checks = parse_detail(
        URL,
        _reply(mergeable="CONFLICTING", statusCheckRollup=[
            {"name": "a", "conclusion": "SUCCESS"},
            {"name": "b", "conclusion": "FAILURE"},
            {"name": "c", "conclusion": "FAILURE"},
        ]),
        None,
    ).checks
    ordered = prdetail.by_urgency(checks)
    assert [c.state for c in ordered[:3]] == [
        prstatus.BADGE_CONFLICT, prstatus.BADGE_FAILED, prstatus.BADGE_FAILED
    ]
    assert [c.name for c in ordered[1:]] == ["b", "c", "a"]


def test_urgency_never_drops_or_invents_a_row():
    checks = parse_detail(URL, _reply(mergeable="CONFLICTING"), DIFF).checks
    assert sorted(prdetail.by_urgency(checks), key=lambda c: c.name) == sorted(
        checks, key=lambda c: c.name
    )


def test_an_unknown_verdict_sorts_with_the_quiet_ones():
    """A state gh grows later must not jump the queue ahead of a failure."""
    checks = [_check("new", "something-else"), _check("test", prstatus.BADGE_FAILED)]
    assert [c.name for c in prdetail.by_urgency(checks)] == ["test", "new"]


def test_a_check_url_must_be_http():
    """targetUrl is repository-controlled; nothing else may reach a browser."""
    rollup = [{"__typename": "StatusContext", "context": "ci/evil",
               "state": "SUCCESS", "targetUrl": "javascript:alert(1)"}]
    checks = parse_detail(URL, _reply(statusCheckRollup=rollup), None).checks
    assert [(c.name, c.url) for c in checks] == [("ci/evil", "")]


def test_a_nameless_check_is_dropped():
    rollup = [{"state": "SUCCESS"}, {"name": "lint", "conclusion": "SUCCESS"}]
    checks = parse_detail(URL, _reply(statusCheckRollup=rollup), None).checks
    assert [c.name for c in checks] == ["lint"]


def test_the_timeline_merges_comments_and_reviews_by_time():
    reply = _reply(
        comments=[_comment(createdAt="2026-08-09T23:59:00Z", body="Late word."),
                  _comment()],
        reviews=[_review()],
    )
    timeline = parse_detail(URL, reply, None).timeline
    assert [type(entry) for entry in timeline] == [PrComment, PrReview, PrComment]
    assert timeline[0].body == "Looks close; one nit."
    assert timeline[1].state == "APPROVED"
    assert timeline[2].body == "Late word."


def test_a_comment_carries_its_author_stamp_and_link():
    comment = parse_detail(URL, _reply(), None).timeline[0]
    assert comment.author == "reviewer"
    assert comment.created_at == "2026-08-09T23:00:00Z"
    assert comment.url == f"{URL}#issuecomment-5234767336"


def test_minimized_and_empty_comments_are_dropped():
    reply = _reply(
        comments=[_comment(isMinimized=True), _comment(body=""), "junk", None],
        reviews=[],
    )
    assert parse_detail(URL, reply, None).timeline == ()


def test_review_shells_and_pending_reviews_are_dropped():
    """A bodiless COMMENTED review is the shell inline comments hang off (v2's
    GraphQL work); a PENDING one is an unsubmitted draft. Neither is a card."""
    reply = _reply(comments=[], reviews=[
        _review(state="COMMENTED", body=""),
        _review(state="PENDING", submittedAt=None),
        _review(state="CHANGES_REQUESTED", body="Not yet."),
    ])
    timeline = parse_detail(URL, reply, None).timeline
    assert [(r.state, r.body) for r in timeline] == [("CHANGES_REQUESTED", "Not yet.")]


def test_a_worded_commented_review_is_kept():
    reply = _reply(comments=[], reviews=[_review(state="COMMENTED", body="Hm.")])
    assert isinstance(parse_detail(URL, reply, None).timeline[0], PrReview)


def test_files_join_their_patches_by_path():
    files = parse_detail(URL, _reply(), DIFF).files
    assert [f.path for f in files] == ["collins/paneldnd.py", "data/icon.png"]
    assert files[0].patch.startswith("diff --git a/collins/paneldnd.py")
    assert (files[0].additions, files[0].deletions) == (500, 30)
    assert files[1].patch is None  # not in the diff (binary)


def test_files_carry_ghs_word_for_what_happened_to_them():
    """What the Files view reads to know which sides of an image exist."""
    files = parse_detail(URL, _reply(), DIFF).files
    assert [f.change_type for f in files] == ["MODIFIED", "ADDED"]


def test_the_commits_the_diff_runs_between_arrive_with_it():
    """A blob is only ever fetched by commit: a branch moves under an open
    page, and a preview must show the diff the page is showing."""
    detail = parse_detail(URL, _reply(), DIFF)
    assert detail.base_oid == "5f2397053bd8c9661eed7b5928c753a91dd20a94"
    assert detail.head_oid == "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
    assert detail.head_repository == "episode6/collins"


def test_a_ref_that_isnt_a_commit_is_no_ref_at_all():
    """The one thing that must never reach a blob fetch is a repository's own
    idea of a "ref"."""
    reply = _reply(baseRefOid="main", headRefOid=";rm -rf /", headRepository=7)
    detail = parse_detail(URL, reply, DIFF)
    assert (detail.base_oid, detail.head_oid, detail.head_repository) == ("", "", "")


def test_an_oid_is_kept_lowercase():
    detail = parse_detail(URL, _reply(headRefOid="A" * 40), DIFF)
    assert detail.head_oid == "a" * 40


def test_a_fork_names_its_own_repository():
    reply = _reply(headRepositoryOwner={"login": "contributor"})
    assert parse_detail(URL, reply, DIFF).head_repository == "contributor/collins"


def test_no_diff_still_loads_stat_only_files():
    files = parse_detail(URL, _reply(), None).files
    assert [f.patch for f in files] == [None, None]
    assert [f.path for f in files] == ["collins/paneldnd.py", "data/icon.png"]


def test_junk_fields_degrade_to_empty_not_fatal():
    reply = _reply(body=7, author="not-a-dict", createdAt=None, labels="nope",
                   comments={"a": 1}, reviews=None, statusCheckRollup="x",
                   files=None, additions="many", deletions=-3, changedFiles=True,
                   baseRefName=[], headRefName=9, baseRefOid=None, headRefOid=[],
                   headRepository=None, headRepositoryOwner="nope")
    detail = parse_detail(URL, reply, DIFF)
    assert detail.body == ""
    assert detail.author == ""
    assert detail.created_at == ""
    assert (detail.base_ref, detail.head_ref) == ("", "")
    assert (detail.base_oid, detail.head_oid, detail.head_repository) == ("", "", "")
    assert (detail.additions, detail.deletions, detail.changed_files) == (0, 0, 0)
    assert detail.labels == ()
    assert detail.checks == ()
    assert detail.timeline == ()
    assert detail.files == ()


def test_parse_needs_a_pr_page_url():
    assert parse_detail("https://github.com/episode6", _reply(), DIFF) is None
    assert parse_detail(URL, "not a reply", DIFF) is None


def test_repository_strings_stay_bounded():
    reply = _reply(body="b" * (prdetail._MAX_BODY + 5),
                   headRefName="h" * 999,
                   labels=[{"name": "l" * 999}],
                   files=[{"path": "p" * 9999, "additions": 1, "deletions": 0}])
    detail = parse_detail(URL, reply, None)
    assert len(detail.body) == prdetail._MAX_BODY
    assert len(detail.head_ref) == prdetail._MAX_LINE
    assert len(detail.labels[0]) == prdetail._MAX_LINE
    assert len(detail.files[0].path) == prdetail._MAX_PATH


# -- review threads -----------------------------------------------------------


def _thread_node(**overrides):
    node = {
        "id": "PRRT_kwDOTjjqB85abc123",
        "isResolved": False,
        "isOutdated": False,
        "path": "collins/paneldnd.py",
        "line": 12,
        "comments": {"nodes": [_thread_comment()]},
    }
    node.update(overrides)
    return node


def _thread_comment(**overrides):
    comment = {
        "author": {"login": "reviewer"},
        "createdAt": "2026-08-09T23:10:00Z",
        "body": "Inline nit.",
        "url": f"{URL}#discussion_r100",
        "isMinimized": False,
    }
    comment.update(overrides)
    return comment


def _threads_reply(nodes, has_next=False, cursor=None):
    return {"data": {"repository": {"pullRequest": {"reviewThreads": {
        "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
        "nodes": nodes,
    }}}}}


def _bare_thread(id, path, line, created, resolved=False):
    return PrThread(
        id=id, path=path, line=line, is_resolved=resolved, is_outdated=False,
        comments=(PrComment("reviewer", created, "hm", ""),),
    )


@pytest.fixture
def graphql(monkeypatch):
    """Stub gh_json with a queue of GraphQL replies; returns (push, calls)."""
    calls = []
    replies = []

    def gh_json(args, cwd=None, timeout=None):
        calls.append(args)
        return replies.pop(0) if replies else None

    monkeypatch.setattr(prstatus, "gh_json", gh_json)
    return replies.append, calls


def test_threads_parse_whole(graphql):
    push, _calls = graphql
    push(_threads_reply([_thread_node()]))
    (thread,) = fetch_threads(URL)
    assert thread.id == "PRRT_kwDOTjjqB85abc123"
    assert (thread.path, thread.line) == ("collins/paneldnd.py", 12)
    assert (thread.is_resolved, thread.is_outdated) == (False, False)
    (comment,) = thread.comments
    assert (comment.author, comment.body) == ("reviewer", "Inline nit.")
    assert comment.url == f"{URL}#discussion_r100"
    assert thread.created_at == "2026-08-09T23:10:00Z"


def test_threads_travel_as_typed_variables(graphql):
    """Nothing is spliced into query text: the repository rides -f (raw
    strings) and the number -F, gh typing it as the Int the query wants."""
    push, calls = graphql
    push(_threads_reply([]))
    fetch_threads(URL)
    (args,) = calls
    assert args[:2] == ["api", "graphql"]
    assert "owner=episode6" in args and "name=collins" in args
    assert args[args.index("owner=episode6") - 1] == "-f"
    assert args[args.index("number=263") - 1] == "-F"
    assert not any(arg.startswith("cursor=") for arg in args)


def test_threads_paginate_with_the_reply_cursor(graphql):
    push, calls = graphql
    push(_threads_reply([_thread_node()], has_next=True, cursor="CUR1"))
    push(_threads_reply([_thread_node(id="PRRT_second")]))
    threads = fetch_threads(URL)
    assert [t.id for t in threads] == ["PRRT_kwDOTjjqB85abc123", "PRRT_second"]
    assert "cursor=CUR1" in calls[1]


def test_threads_stop_at_the_cap(graphql, monkeypatch):
    monkeypatch.setattr(prdetail, "_MAX_THREADS", 2)
    push, calls = graphql
    push(_threads_reply(
        [_thread_node(id="PRRT_a"), _thread_node(id="PRRT_b")],
        has_next=True, cursor="CUR",
    ))
    assert len(fetch_threads(URL)) == 2
    assert len(calls) == 1  # the cap made the next page not worth asking for


def test_a_failed_later_page_keeps_the_earlier_ones(graphql):
    push, _calls = graphql
    push(_threads_reply([_thread_node()], has_next=True, cursor="CUR"))
    push("not a reply")
    assert len(fetch_threads(URL)) == 1


def test_a_failed_first_page_is_no_threads(graphql):
    push, _calls = graphql
    push(None)
    assert fetch_threads(URL) == ()


def test_threads_need_a_pr_page_url(graphql):
    _push, calls = graphql
    assert fetch_threads("https://example.com/pull/1?x=--version") == ()
    assert calls == []


def test_a_cursor_that_doesnt_look_like_one_reads_as_the_last_page(graphql):
    push, calls = graphql
    push(_threads_reply([_thread_node()], has_next=True, cursor="x" * 600))
    assert len(fetch_threads(URL)) == 1
    assert len(calls) == 1


def test_junk_thread_nodes_are_dropped(graphql):
    """No id the mutations could name, no path to anchor under, or nothing
    left to show once minimized and empty comments are skipped: not a card."""
    push, _calls = graphql
    push(_threads_reply([
        "junk",
        None,
        _thread_node(id="not a node id"),
        _thread_node(path=""),
        _thread_node(comments={"nodes": [
            _thread_comment(isMinimized=True), _thread_comment(body="")]}),
        _thread_node(id="PRRT_ok"),
    ]))
    (thread,) = fetch_threads(URL)
    assert thread.id == "PRRT_ok"


def test_a_thread_line_must_be_a_positive_int(graphql):
    push, _calls = graphql
    push(_threads_reply([
        _thread_node(id="PRRT_a", line=None),
        _thread_node(id="PRRT_b", line=True),
        _thread_node(id="PRRT_c", line=-4),
        _thread_node(id="PRRT_d", line="7"),
    ]))
    assert [t.line for t in fetch_threads(URL)] == [None] * 4


def test_a_thread_comment_url_must_be_http(graphql):
    push, _calls = graphql
    push(_threads_reply([_thread_node(comments={"nodes": [
        _thread_comment(url="javascript:alert(1)")]})]))
    (thread,) = fetch_threads(URL)
    assert thread.comments[0].url == ""


def test_threads_anchor_in_the_timeline_by_first_comment():
    threads = (_bare_thread("PRRT_a", "x.py", 1, "2026-08-09T23:15:00Z"),)
    reply = _reply(comments=[_comment()], reviews=[_review()])  # 23:00, 23:30
    timeline = parse_detail(URL, reply, None, threads).timeline
    assert [type(entry) for entry in timeline] == [PrComment, PrThread, PrReview]
    assert parse_detail(URL, reply, None, threads).threads == threads


def test_file_threads_order_by_line_unanchored_last():
    threads = [
        _bare_thread("PRRT_none", "a.py", None, "2026-08-09T23:00:00Z"),
        _bare_thread("PRRT_late", "a.py", 9, "2026-08-09T23:00:00Z"),
        _bare_thread("PRRT_early", "a.py", 2, "2026-08-09T23:00:00Z"),
        _bare_thread("PRRT_other", "b.py", 1, "2026-08-09T23:00:00Z"),
        _bare_thread("PRRT_tie", "a.py", 2, "2026-08-08T23:00:00Z"),
    ]
    assert [t.id for t in file_threads(threads, "a.py")] == [
        "PRRT_tie", "PRRT_early", "PRRT_late", "PRRT_none"]


# -- splitting the unified diff -----------------------------------------------


def test_one_stanza_keeps_its_header_lines():
    split = split_unified_diff(DIFF)
    assert [path for path, _patch in split] == ["collins/paneldnd.py"]
    patch = split[0][1]
    assert patch == DIFF  # header, index line, hunks — the widget renders it all


def test_stanzas_split_in_order():
    text = DIFF + "diff --git a/second.py b/second.py\n" \
                  "--- a/second.py\n+++ b/second.py\n@@ -1 +1 @@\n-x\n+y\n"
    assert [path for path, _ in split_unified_diff(text)] == [
        "collins/paneldnd.py", "second.py"]


def test_an_added_file_reads_its_new_name():
    text = ("diff --git a/new.py b/new.py\nnew file mode 100644\n"
            "index 0000000..1111111\n--- /dev/null\n+++ b/new.py\n"
            "@@ -0,0 +1 @@\n+hello\n")
    assert [path for path, _ in split_unified_diff(text)] == ["new.py"]


def test_a_deleted_file_keeps_its_old_name():
    text = ("diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n"
            "index 1111111..0000000\n--- a/gone.py\n+++ /dev/null\n"
            "@@ -1 +0,0 @@\n-bye\n")
    assert [path for path, _ in split_unified_diff(text)] == ["gone.py"]


def test_a_pure_rename_reads_its_rename_to_line():
    text = ("diff --git a/old/name.py b/new/name.py\n"
            "similarity index 100%\nrename from old/name.py\n"
            "rename to new/name.py\n")
    assert [path for path, _ in split_unified_diff(text)] == ["new/name.py"]


def test_a_rename_with_edits_still_reads_the_new_name():
    text = ("diff --git a/old.py b/new.py\nsimilarity index 90%\n"
            "rename from old.py\nrename to new.py\n"
            "index 1111111..2222222 100644\n--- a/old.py\n+++ b/new.py\n"
            "@@ -1 +1 @@\n-a\n+b\n")
    assert [path for path, _ in split_unified_diff(text)] == ["new.py"]


def test_a_binary_file_reads_the_header_line():
    text = ("diff --git a/data/icon.png b/data/icon.png\n"
            "index 1111111..2222222 100644\n"
            "Binary files a/data/icon.png and b/data/icon.png differ\n")
    assert [path for path, _ in split_unified_diff(text)] == ["data/icon.png"]


def test_a_binary_path_with_spaces_splits_where_the_halves_agree():
    text = ("diff --git a/my images/pic 1.png b/my images/pic 1.png\n"
            "Binary files a/my images/pic 1.png and b/my images/pic 1.png differ\n")
    assert [path for path, _ in split_unified_diff(text)] == ["my images/pic 1.png"]


def test_quoted_paths_unquote_escapes_and_octal_utf8():
    # git spells é as its UTF-8 bytes, \303\251, and quotes the whole name.
    text = ('diff --git "a/caf\\303\\251 menu.txt" "b/caf\\303\\251 menu.txt"\n'
            'index 1111111..2222222 100644\n'
            '--- "a/caf\\303\\251 menu.txt"\n'
            '+++ "b/caf\\303\\251 menu.txt"\n'
            "@@ -1 +1 @@\n-a\n+b\n")
    assert [path for path, _ in split_unified_diff(text)] == ["café menu.txt"]


def test_a_quoted_binary_header_unquotes_too():
    text = ('diff --git "a/tab\\there.png" "b/tab\\there.png"\n'
            "Binary files differ\n")
    assert [path for path, _ in split_unified_diff(text)] == ["tab\there.png"]


def test_an_out_of_range_octal_escape_stays_literal():
    # \777 names no byte; a repository writing it doesn't get a crash for it.
    text = ('diff --git "a/x\\777y" "b/x\\777y"\nBinary files differ\n')
    assert split_unified_diff(text)[0][0] == "x\\777y"


def test_preamble_and_empty_input_produce_nothing():
    assert split_unified_diff("") == []
    assert split_unified_diff("hello\nno diff here\n") == []


# -- the fetch itself ---------------------------------------------------------


@pytest.fixture
def gh(monkeypatch):
    """Stub the transport calls; returns (set_view, set_diff, calls). The
    thread fetch answers "no reply" here — degrading to a threadless load,
    which has its own tests above — so these stay about the view+diff pair."""
    calls = []
    view = {"value": None}
    diff = {"value": None}

    def gh_json(args, cwd=None, timeout=None):
        calls.append(args)
        return None if args[0] == "api" else view["value"]

    def gh_text(args, max_bytes=None):
        calls.append(args)
        return diff["value"]

    monkeypatch.setattr(prstatus, "gh_json", gh_json)
    monkeypatch.setattr(prstatus, "gh_text", gh_text)
    return (lambda value: view.update(value=value),
            lambda value: diff.update(value=value), calls)


def test_fetch_asks_gh_three_times_and_parses(gh):
    set_view, set_diff, calls = gh
    set_view(_reply())
    set_diff(DIFF)
    detail = fetch(URL)
    assert detail.summary.number == 263
    assert detail.files[0].patch is not None
    assert calls[0][:3] == ["pr", "view", URL]
    assert calls[1][:2] == ["api", "graphql"]  # the review threads
    assert calls[2] == ["pr", "diff", URL]


def test_fetch_hands_threads_to_the_detail(monkeypatch):
    def gh_json(args, cwd=None, timeout=None):
        return _threads_reply([_thread_node()]) if args[0] == "api" else _reply()

    monkeypatch.setattr(prstatus, "gh_json", gh_json)
    monkeypatch.setattr(prstatus, "gh_text", lambda args, max_bytes=None: DIFF)
    detail = fetch(URL)
    assert [t.id for t in detail.threads] == ["PRRT_kwDOTjjqB85abc123"]
    assert any(isinstance(entry, PrThread) for entry in detail.timeline)


def test_fetch_asks_who_is_signed_in_and_hands_it_to_the_detail(monkeypatch):
    """The fourth call, and the only one whose answer outlives the load: the
    login is remembered for the run, so a second page doesn't ask again."""
    calls = []

    def gh_json(args, cwd=None, timeout=None):
        calls.append(args)
        if args[:2] == ["api", "user"]:
            return {"login": "ghackett"}
        return None if args[0] == "api" else _reply()

    monkeypatch.setattr(prstatus, "gh_json", gh_json)
    monkeypatch.setattr(prstatus, "gh_text", lambda args, max_bytes=None: DIFF)
    assert fetch(URL).viewer_is_author is True
    assert ["api", "user"] in calls
    calls.clear()
    assert fetch(URL).viewer_is_author is True
    assert ["api", "user"] not in calls


def test_fetch_survives_not_knowing_who_is_signed_in(gh):
    """The gh fixture answers nothing to every `api` call, this one included:
    the load lands whole, the PR simply reads as somebody else's."""
    set_view, _set_diff, _calls = gh
    set_view(_reply())
    detail = fetch(URL)
    assert detail is not None
    assert detail.viewer_is_author is False


def test_fetch_absorbs_into_the_summary_cache(gh):
    """Opening the view updates the chip and mark for free: the reply lands in
    prstatus as a fetch of our own."""
    set_view, _set_diff, _calls = gh
    set_view(_reply())
    fetch(URL)
    pr = prstatus.known(prstatus.parse_pr_url(URL))
    assert pr.title == "Every panel tab is its own drag handle"
    assert (pr.passed, pr.failed, pr.pending) == (1, 1, 1)


def test_fetch_refuses_a_non_pr_url(gh):
    _set_view, _set_diff, calls = gh
    assert fetch("https://example.com/pull/1?x=--version") is None
    assert calls == []  # nothing that isn't a PR page ever reaches argv


def test_fetch_fails_whole_only_with_the_view_reply(gh):
    set_view, _set_diff, _calls = gh
    set_view(None)
    assert fetch(URL) is None


def test_fetch_survives_a_dead_or_oversized_diff(gh):
    """gh_text answers None for a failed call and an over-cap reply alike; the
    load degrades to stat-only files either way."""
    set_view, set_diff, _calls = gh
    set_view(_reply())
    set_diff(None)
    detail = fetch(URL)
    assert detail is not None
    assert [f.patch for f in detail.files] == [None, None]


def test_fetch_runs_every_call_on_the_action_budget(monkeypatch):
    """All the way down to subprocess.run: a load someone is waiting on gets
    the action timeout for the heavy view reply, the thread query and the
    diff alike, not the poll's short one. The who-am-I call rides along on the
    poll budget — it is one line of reply, and a load survives losing it."""
    seen = []

    def run(argv, **kwargs):
        seen.append((argv, kwargs))
        stdout = "" if "diff" in argv else json.dumps(_reply())
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    monkeypatch.setattr(prstatus.shutil, "which", lambda _: "/usr/bin/gh")
    monkeypatch.setattr(prstatus.subprocess, "run", run)
    assert fetch(URL) is not None
    assert [kwargs["timeout"] for _argv, kwargs in seen][:3] \
        == [prstatus._GH_ACTION_TIMEOUT_S] * 3


# -- the stack it is in ---------------------------------------------------------


def _stack_reply(states):
    """A GraphQL stack reply whose entries are 261.. in position order, 263
    (the page's own PR) among them, each in the state given."""
    nodes = [
        {"position": i + 1, "pullRequest": {
            "number": 261 + i,
            "title": f"PR {261 + i}",
            "url": f"https://github.com/episode6/collins/pull/{261 + i}",
            "state": "OPEN" if state == "DRAFT" else state,
            "isDraft": state == "DRAFT",
        }}
        for i, state in enumerate(states)
    ]
    return {"data": {"repository": {"pullRequest": {"stack": {
        "number": 300, "baseRefName": "main", "size": len(nodes), "entries": {"nodes": nodes},
    }}}}}


def _stacked_detail(known=True, stack="present"):
    value = None
    if stack == "present":
        _known, value = prstack.parse(URL, _stack_reply(["MERGED", "OPEN", "OPEN", "DRAFT"]),
                                      extension=True)
    return parse_detail(URL, _reply(), DIFF, stack=(known, value))


def test_a_detail_with_no_stack_answer_reads_as_unknown():
    detail = parse_detail(URL, _reply(), DIFF)
    assert (detail.stack_known, detail.stack) == (False, None)


def test_the_record_omits_an_unknown_stack():
    record = prdetail.detail_record(_stacked_detail(known=False, stack=None))
    assert "stack" not in record
    detail = prdetail.detail_from_record(record)
    assert (detail.stack_known, detail.stack) == (False, None)


def test_the_record_writes_null_for_a_pr_in_no_stack():
    record = prdetail.detail_record(_stacked_detail(stack=None))
    assert record["stack"] is None
    detail = prdetail.detail_from_record(json.loads(json.dumps(record)))
    assert (detail.stack_known, detail.stack) == (True, None)


def test_the_record_carries_a_stack_the_round_trip_whole():
    detail = _stacked_detail()
    assert detail.stack_known and [e.number for e in detail.stack.entries] == [261, 262, 263, 264]
    record = json.loads(json.dumps(prdetail.detail_record(detail)))
    assert record["stack"]["number"] == 300
    assert prdetail.detail_from_record(record) == detail


@pytest.mark.parametrize("raw", [{"number": 300}, [], "300", 7, {"entries": []}])
def test_a_stack_record_that_fails_its_gates_reads_as_unknown(raw):
    record = prdetail.detail_record(_stacked_detail())
    record["stack"] = raw
    detail = prdetail.detail_from_record(record)
    assert (detail.stack_known, detail.stack) == (False, None)


def test_a_stack_record_is_held_to_the_pages_own_url():
    """The gate is the summary's URL: a stack that doesn't hold the page's own
    PR, as a foreign server might send, is no answer."""
    record = prdetail.detail_record(_stacked_detail())
    record["stack"]["entries"] = [e for e in record["stack"]["entries"] if e["number"] != 263]
    assert prdetail.detail_from_record(record).stack_known is False


@pytest.fixture
def stacked(monkeypatch):
    """Stub gh for a whole load whose PR is in a stack; returns (set_states,
    enriched, extension_calls)."""
    states = {"value": ["MERGED", "OPEN", "OPEN", "DRAFT", "CLOSED", "OPEN"]}
    enriched = []
    extension_calls = []

    def gh_json(args, cwd=None, timeout=None):
        if args[:2] == ["api", "graphql"] and any("stack{" in a for a in args):
            return _stack_reply(states["value"])
        return None if args[0] == "api" else _reply()

    def gh_succeeds(args):
        extension_calls.append(args)
        return True

    monkeypatch.setattr(prstatus, "gh_json", gh_json)
    monkeypatch.setattr(prstatus, "gh_text", lambda args, max_bytes=None: DIFF)
    monkeypatch.setattr(prstatus, "gh_succeeds", gh_succeeds)
    monkeypatch.setattr(prstatus, "enrich", lambda pr: enriched.append(pr) or pr)
    monkeypatch.setattr(prstack, "_extension", None)
    monkeypatch.setattr(prstack, "_extension_asked", float("-inf"))
    return (lambda value: states.update(value=value)), enriched, extension_calls


def test_fetch_carries_the_stack_and_whether_the_extension_is_there(stacked):
    _set_states, _enriched, extension_calls = stacked
    detail = fetch(URL)
    assert detail.stack_known is True
    assert detail.stack.number == 300
    assert detail.stack.extension is True
    assert extension_calls == [["stack", "--version"]]


def test_fetch_enriches_only_the_live_neighbours(stacked):
    """Entries are 261..266: 263 is the page's own (open, yet never fetched
    here: the view reply just did), 261 merged and 265 closed cost nothing."""
    _set_states, enriched, _calls = stacked
    fetch(URL)
    assert [pr.number for pr in enriched] == [262, 264, 266]
    assert all(pr.url != URL for pr in enriched)
    assert [pr.state for pr in enriched] == ["OPEN", "DRAFT", "OPEN"]
    assert {pr.repository for pr in enriched} == {"episode6/collins"}


def test_fetch_of_a_pr_in_no_stack_enriches_nothing(stacked, monkeypatch):
    _set_states, enriched, extension_calls = stacked
    monkeypatch.setattr(
        prstatus, "gh_json",
        lambda args, cwd=None, timeout=None: (
            {"data": {"repository": {"pullRequest": {"stack": None}}}}
            if any("stack{" in a for a in args) else None if args[0] == "api" else _reply()
        ),
    )
    detail = fetch(URL)
    assert (detail.stack_known, detail.stack) == (True, None)
    assert enriched == [] and extension_calls == []


def test_fetch_survives_an_unanswered_stack_question(gh):
    """The gh fixture answers nothing to every `api` call, the stack query
    included: the load lands whole and the stack is unknown, not absent."""
    set_view, _set_diff, _calls = gh
    set_view(_reply())
    detail = fetch(URL)
    assert detail is not None
    assert (detail.stack_known, detail.stack) == (False, None)


# -- the neighbour rule, on the real status cache (fourth amendment) ------------


def _pull(number):
    return f"https://github.com/episode6/collins/pull/{number}"


@pytest.fixture
def cached_stack(monkeypatch, tmp_path):
    """Stub gh for a stacked load as `stacked` does, but leave
    `prstatus.enrich` real over the real status cache, its scheduling
    collected the way tests/test_prstatus.py's autouse fixture does; returns
    (set_states, scheduled)."""
    states = {"value": ["MERGED", "OPEN", "OPEN", "DRAFT", "CLOSED", "OPEN"]}
    scheduled = []

    def gh_json(args, cwd=None, timeout=None):
        if args[:2] == ["api", "graphql"] and any("stack{" in a for a in args):
            return _stack_reply(states["value"])
        return None if args[0] == "api" else _reply()

    monkeypatch.setattr(prstatus, "gh_json", gh_json)
    monkeypatch.setattr(prstatus, "gh_text", lambda args, max_bytes=None: DIFF)
    monkeypatch.setattr(prstatus, "gh_succeeds", lambda args: True)
    monkeypatch.setattr(prstatus, "_schedule", scheduled.append)
    monkeypatch.setattr(prstatus, "_schedule_probe", lambda url: None)
    monkeypatch.setattr(prstatus, "_gh_missing", False)
    monkeypatch.setattr(prstatus, "PR_STATUS_CACHE", tmp_path / "none.json")
    monkeypatch.setattr(prstack, "_extension", None)
    monkeypatch.setattr(prstack, "_extension_asked", float("-inf"))
    prstatus._statuses.clear()
    prstatus._inflight.clear()
    prstatus._bare.clear()
    yield (lambda value: states.update(value=value)), scheduled
    prstatus._statuses.clear()
    prstatus._inflight.clear()
    prstatus._bare.clear()


_NOTHING = object()


@pytest.mark.parametrize(
    ("stack_state", "cached", "fetched"),
    [
        ("MERGED", {"state": "OPEN"}, True),  # the bug: merged, cached open
        ("CLOSED", {"state": "DRAFT"}, True),
        ("MERGED", {"state": "MERGED"}, False),
        ("MERGED", _NOTHING, False),
        ("CLOSED", {"state": None}, False),
        ("OPEN", {"state": "CLOSED"}, True),  # the settled TTL would hold it ten minutes
        ("OPEN", {"state": "DRAFT"}, True),
        ("DRAFT", {"state": "OPEN"}, True),
        ("OPEN", {"state": "OPEN"}, False),  # agreeing: the TTL is respected
    ],
)
def test_a_neighbour_the_cache_disagrees_about_is_fetched_again(cached_stack, stack_state,
                                                                cached, fetched):
    """Entries are 261..266, the page's own 263; every other neighbour is
    merged and unheard of, so 262 is the only one that can be scheduled."""
    set_states, scheduled = cached_stack
    set_states(["MERGED", stack_state, "OPEN", "MERGED", "MERGED", "MERGED"])
    if cached is not _NOTHING:
        prstatus.absorb_entry(_pull(262), cached)  # freshly stamped
    fetch(URL)
    assert scheduled == ([_pull(262)] if fetched else [])


def test_an_agreeing_neighbour_invalidated_is_fetched(cached_stack):
    set_states, scheduled = cached_stack
    set_states(["MERGED", "OPEN", "OPEN", "MERGED", "MERGED", "MERGED"])
    prstatus.absorb_entry(_pull(262), {"state": "OPEN"})
    prstatus.invalidate(_pull(262))
    fetch(URL)
    assert scheduled == [_pull(262)]


def test_the_pages_own_pr_is_never_scheduled_by_the_neighbour_rule(cached_stack):
    _set_states, scheduled = cached_stack
    _known, stack = prstack.parse(URL, _stack_reply(["MERGED"] * 2 + ["OPEN"] + ["MERGED"] * 3))
    prstatus.absorb_entry(URL, {"state": "MERGED"})
    prdetail._enrich_neighbours(URL, stack)
    assert scheduled == []


def test_a_neighbour_already_in_flight_is_not_scheduled_twice(cached_stack):
    set_states, scheduled = cached_stack
    set_states(["MERGED", "MERGED", "OPEN", "MERGED", "MERGED", "MERGED"])
    prstatus.absorb_entry(_pull(262), {"state": "OPEN"})
    prstatus._inflight.add(_pull(262))
    fetch(URL)
    assert scheduled == []


# -- the stack's statuses in the detail (fourth amendment) ----------------------


MIXED_URL = "https://github.com/Episode6/Collins/pull/263"


def test_stack_statuses_keys_the_page_as_asked_and_leaves_out_disagreements():
    """The page asked for under a mixed-case URL against lowercase entries:
    its own entry is keyed by the URL as asked; an agreeing neighbour by its
    entry's URL; one whose cached state is not the stack's is left out, as is
    every entry the cache holds nothing for."""
    _known, stack = prstack.parse(MIXED_URL, _stack_reply(["MERGED", "OPEN", "OPEN", "DRAFT"]))
    assert prstack.index_of(stack, MIXED_URL) == 2
    prstatus.absorb_entry(MIXED_URL, {"state": "OPEN", "title": "own"})
    prstatus.absorb_entry(_pull(262), {"state": "OPEN", "checks": {"passed": 1}})
    prstatus.absorb_entry(_pull(264), {"state": "OPEN"})  # the stack says DRAFT
    statuses = prdetail.stack_statuses(MIXED_URL, stack)
    assert statuses == {
        MIXED_URL: prstatus.status_entry(MIXED_URL),
        _pull(262): prstatus.status_entry(_pull(262)),
    }


def _four_stack():
    _known, stack = prstack.parse(URL, _stack_reply(["MERGED", "OPEN", "OPEN", "DRAFT"]))
    return stack


def test_fill_stack_statuses_fills_an_empty_cache_for_the_stacks_keys_only():
    stack = _four_stack()
    statuses = {_pull(n): {"state": "OPEN", "title": f"PR {n}"} for n in (261, 262, 263, 264)}
    statuses[_pull(999)] = {"state": "OPEN"}
    prdetail.fill_stack_statuses({"stack_statuses": statuses}, URL, stack)
    for n in (261, 262, 263, 264):
        assert prstatus.status_entry(_pull(n)) == statuses[_pull(n)]
    assert prstatus.status_entry(_pull(999)) is None


def test_fill_stack_statuses_leaves_a_held_entry_as_it_was():
    stack = _four_stack()
    prstatus.absorb_entry(_pull(262), {"state": "MERGED"})
    prdetail.fill_stack_statuses({"stack_statuses": {_pull(262): {"state": "OPEN"}}}, URL, stack)
    assert prstatus.status_entry(_pull(262)) == {"state": "MERGED"}


@pytest.mark.parametrize(
    "record",
    [
        {"stack_statuses": [{"state": "OPEN"}]},
        {"stack_statuses": {_pull(262): "OPEN"}},
        {},
        [{"stack_statuses": {_pull(262): {"state": "OPEN"}}}],
        None,
        "stack_statuses",
    ],
)
def test_fill_stack_statuses_ignores_what_is_not_its_shape(record):
    stack = _four_stack()
    prdetail.fill_stack_statuses(record, URL, stack)
    assert prstatus._statuses == {}
