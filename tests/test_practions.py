"""Tests for practions — which actions a pull request offers in the state it
is in, and the `gh` commands the ones that talk to GitHub turn into."""

import json
import os
import re
import subprocess

import pytest

from collins import practions, prstack, prstatus
from collins.practions import (
    AUTO_MERGE,
    CI_PROMPT,
    CLOSE,
    COMMENTS,
    DISABLE_AUTO_MERGE,
    FIX_ALL,
    FIX_ALL_PROMPT,
    FIX_CI,
    MERGE,
    MERGE_ARCHIVE,
    NEW_PR,
    NEW_PR_PROMPT,
    READY,
    READY_AUTO_MERGE,
    READY_MERGE,
    READY_MERGE_ARCHIVE,
    REBASE,
    REBASE_PROMPT,
    REVIEW,
    REVIEW_COMMENT,
    STACK_MERGE,
    STACK_MERGE_ARCHIVE,
    STACK_REBASE,
    STACK_REBASE_PROMPT,
    actions_for,
    checks_green,
    merge_method,
    perform,
)
from collins.prstack import PrStack, StackEntry
from collins.prstatus import PullRequest

URL = "https://github.com/episode6/collins/pull/55"


def _pr(**overrides) -> PullRequest:
    fields = {
        "number": 55,
        "url": URL,
        "repository": "episode6/collins",
        "title": "Give a PR its actions",
        "state": "OPEN",
        "passed": 3,
        "failed": 0,
        "pending": 0,
    }
    fields.update(overrides)
    return PullRequest(**fields)


# What a session that can't be typed into says for itself (see
# window._session_prompt_block); any non-empty sentence blocks the same way.
BLOCKED = "This session has no tab open."


def _actions(pr, takes_prompt=False, has_changes=False) -> list:
    return actions_for(pr, "" if takes_prompt else BLOCKED, lambda: has_changes)


def _keys(pr, takes_prompt=False, has_changes=False) -> list[str]:
    """Every action the menu shows, pressable or not."""
    return [action.key for action in _actions(pr, takes_prompt, has_changes)]


def _live_keys(pr, takes_prompt=False, has_changes=False) -> list[str]:
    """Only the ones that can be picked right now."""
    return [a.key for a in _actions(pr, takes_prompt, has_changes) if not a.blocked]


# -- what a PR offers -------------------------------------------------------


def test_a_draft_is_offered_the_way_out_of_draft():
    assert _keys(_pr(state="DRAFT")) == [READY, REVIEW]


def test_a_green_pr_is_offered_the_merge():
    assert _keys(_pr()) == [MERGE, REVIEW]


def test_a_pending_pr_is_offered_auto_merge_instead():
    """Merging now would be merging before the checks have spoken, so the offer
    is the one that waits for them."""
    assert _keys(_pr(passed=1, pending=2)) == [AUTO_MERGE, REVIEW]


def test_a_failing_pr_is_offered_auto_merge_too():
    assert AUTO_MERGE in _keys(_pr(passed=1, failed=1))


def test_a_pr_with_no_checks_at_all_counts_as_green():
    """A repository with nothing configured reports zeroes; there is nothing to
    wait for, so waiting would mean an auto-merge that never fires."""
    assert MERGE in _keys(_pr(passed=0, failed=0, pending=0))


def test_an_unfetched_pr_offers_nothing():
    """No gh, no network: better an empty menu than a Merge that was never
    going to work — the PR's page is a plain click away either way."""
    assert _keys(_pr(state=None, passed=None, failed=None, pending=None)) == []


def test_a_merged_pr_over_a_clean_tree_offers_nothing():
    """The work landed and nothing has happened since: the session is done."""
    assert _keys(_pr(state="MERGED"), takes_prompt=True) == []


def test_a_merged_pr_over_a_dirty_tree_is_offered_the_next_one():
    """The PR landed, the tree has moved on: that work wants a pull request of
    its own, and the agent is the one who opens it."""
    assert _keys(_pr(state="MERGED"), takes_prompt=True, has_changes=True) == [NEW_PR]


def test_opening_the_next_pr_needs_a_session_at_its_prompt():
    """It sends a prompt, like addressing CI does, so a session that is closed
    or mid-sentence is nowhere to send one — the offer stays in the menu and
    says so, rather than disappearing out of it."""
    actions = _actions(_pr(state="MERGED"), takes_prompt=False, has_changes=True)
    assert [a.key for a in actions] == [NEW_PR]
    assert actions[0].blocked == BLOCKED


def test_an_open_pr_is_never_offered_a_new_one():
    """Changes in the tree while a PR is still open belong on that PR."""
    assert NEW_PR not in _keys(_pr(), takes_prompt=True, has_changes=True)
    assert NEW_PR not in _keys(_pr(state="DRAFT"), takes_prompt=True, has_changes=True)


def test_a_closed_pr_offers_nothing():
    """Closed, not merged: whatever it was for was abandoned, so there is no
    "the next one" to offer."""
    assert _keys(_pr(state="CLOSED"), takes_prompt=True, has_changes=True) == []


def test_a_pr_github_is_holding_trades_its_merge_for_the_way_out():
    """Auto-merge is already on: asking for it again says nothing, so the one
    thing left to offer about landing this PR is calling it off."""
    keys = _keys(_pr(passed=1, pending=2, auto_merge=True))
    assert keys == [DISABLE_AUTO_MERGE, REVIEW]


def test_the_way_out_is_offered_however_the_checks_are_doing():
    """Auto-merge outranks what the checks say: a green PR GitHub is holding is
    one it is about to land by itself, not one to offer a second merge for."""
    assert _keys(_pr(auto_merge=True))[0] == DISABLE_AUTO_MERGE
    assert _keys(_pr(passed=1, failed=1, auto_merge=True))[0] == DISABLE_AUTO_MERGE


def test_a_settled_pr_is_never_offered_the_way_out():
    """GitHub keeps reporting the auto-merge request that landed a PR; there is
    nothing left to cancel."""
    assert DISABLE_AUTO_MERGE not in _keys(_pr(state="MERGED", auto_merge=True))
    assert DISABLE_AUTO_MERGE not in _keys(_pr(state="CLOSED", auto_merge=True))


def test_a_conflicting_pr_trades_its_merge_for_a_rebase():
    """Merging now would only relay GitHub's refusal, and auto-merge can't be
    enabled on a branch GitHub can't merge — resolving is what makes either
    offerable, so the rebase action stands where the merge would have."""
    keys = _keys(_pr(mergeable="CONFLICTING"), takes_prompt=True)
    assert MERGE not in keys
    assert AUTO_MERGE not in keys
    assert keys[0] == REBASE


def test_rebasing_needs_a_session_at_its_prompt():
    """It sends a prompt; a conflicted PR whose session is closed still shows
    the rebase — greyed out, saying why — and never the merge it stands in
    for, which GitHub would refuse whoever is at the terminal."""
    actions = _actions(_pr(mergeable="CONFLICTING"), takes_prompt=False)
    keys = [a.key for a in actions]
    assert REBASE in keys
    assert next(a for a in actions if a.key == REBASE).blocked == BLOCKED
    assert MERGE not in keys
    assert REBASE not in _live_keys(_pr(mergeable="CONFLICTING"), takes_prompt=False)


def test_a_conflicted_draft_still_offers_ready_before_the_rebase():
    keys = _keys(_pr(state="DRAFT", mergeable="CONFLICTING"), takes_prompt=True)
    assert keys[:2] == [READY, REBASE]


def test_rebase_is_only_offered_to_a_conflicted_live_pr():
    assert REBASE not in _keys(_pr(), takes_prompt=True)
    merged = _pr(state="MERGED", mergeable="CONFLICTING")
    assert REBASE not in _keys(merged, takes_prompt=True, has_changes=True)


def test_the_rebase_prompt_names_the_pr():
    actions = actions_for(_pr(mergeable="CONFLICTING"))
    action = next(a for a in actions if a.key == REBASE)
    assert action.prompt == "rebase PR #55 and resolve the conflicts"


def test_the_working_tree_is_only_consulted_when_it_could_matter():
    """It costs a `git status`, and only a merged PR's menu can use the answer;
    every other state must reach its menu without asking."""
    asked = []

    def has_changes():
        asked.append(True)
        return True

    actions_for(_pr(), "", has_changes)
    actions_for(_pr(state="DRAFT"), "", has_changes)
    actions_for(_pr(state="CLOSED"), "", has_changes)
    assert asked == []
    actions_for(_pr(state="MERGED"), "", has_changes)
    assert asked == [True]


def test_a_merged_pr_asks_about_the_tree_even_with_nowhere_to_send_a_prompt():
    """The row it decides on is shown either way now — greyed out when the
    session can't take a prompt — so the question can't wait on the session.
    A session with no tab at all answers "no changes" without a subprocess
    (see window._session_has_changes), so this stays cheap where it matters."""
    asked = []

    def has_changes():
        asked.append(True)
        return True

    actions_for(_pr(state="MERGED"), BLOCKED, has_changes)
    assert asked == [True]


def test_addressing_ci_is_offered_to_a_failing_pr_and_to_nothing_else():
    """A PR that is passing has nothing to say; a failing one always does, and
    whether its session can be typed into decides only whether the row can be
    picked."""
    failing = _pr(passed=1, failed=2)
    assert FIX_CI in _live_keys(failing, takes_prompt=True)
    assert FIX_CI in _keys(failing, takes_prompt=False)
    assert FIX_CI not in _live_keys(failing, takes_prompt=False)
    assert FIX_CI not in _keys(_pr(), takes_prompt=True)


def test_claude_having_the_last_word_takes_the_review_offer_away():
    """It has been asked and it has answered; a second `@claude review` posted
    under its own review is the menu repeating itself."""
    assert REVIEW not in _keys(_pr(unresolved=True, claude_replied=True))
    assert REVIEW not in _keys(_pr(state="DRAFT", claude_replied=True))


def test_the_review_offer_comes_back_once_someone_answers_claude():
    """Asking for another pass after a round of changes is exactly this: the
    newest comment is no longer Claude's, so the offer is there again."""
    assert REVIEW in _keys(_pr(unresolved=True))
    assert REVIEW in _keys(_pr())


def test_a_commit_after_claudes_review_puts_the_offer_back():
    """Nobody has to answer in words: the review is of code that is no longer
    on the branch, which is the round of changes worth another pass."""
    assert REVIEW in _keys(_pr(claude_replied=True, pushed_since=True))
    assert REVIEW in _keys(_pr(state="DRAFT", claude_replied=True, pushed_since=True))


def test_a_commit_nobody_has_reviewed_yet_changes_nothing():
    """A push with no review under it was already being offered one."""
    assert REVIEW in _keys(_pr(pushed_since=True))


def test_claude_answering_leaves_the_rest_of_the_menu_alone():
    """Only the review offer reads the newest comment's author — the merge, the
    CI errand and the reply are about the PR's state, which hasn't moved."""
    keys = _keys(_pr(passed=1, failed=1, unresolved=True, claude_replied=True),
                 takes_prompt=True)
    assert keys == [AUTO_MERGE, FIX_CI, COMMENTS]


def test_unresolved_comments_offer_the_agent_a_reply():
    commented = _pr(unresolved=True)
    assert COMMENTS in _live_keys(commented, takes_prompt=True)
    assert COMMENTS not in _keys(_pr(), takes_prompt=True)


def test_the_reply_is_offered_even_where_it_cannot_be_sent_yet():
    """The badge that sends someone to this menu is on the PR, not on the
    session, so the menu that opens under it always has the row the badge is
    about — greyed out, carrying the reason, when there is nowhere to send it.
    An offer that comes and goes with what a terminal is showing is one nobody
    can find twice."""
    actions = _actions(_pr(unresolved=True), takes_prompt=False)
    comments = next(a for a in actions if a.key == COMMENTS)
    assert comments.blocked == BLOCKED
    assert comments.prompt  # still knows what it would send, once it can


def test_the_comments_prompt_names_the_pr():
    actions = actions_for(_pr(unresolved=True))
    action = next(a for a in actions if a.key == COMMENTS)
    assert action.prompt == "Address unresolved comments on PR #55"


def test_addressing_comments_does_not_wait_on_ci():
    """The badge holds the triangle back until checks pass; the menu doesn't —
    answering a reviewer and fixing a red build are separate errands."""
    keys = _keys(_pr(passed=1, failed=1, unresolved=True), takes_prompt=True)
    assert FIX_CI in keys
    assert COMMENTS in keys


@pytest.mark.parametrize("state", ["MERGED", "CLOSED", None])
def test_only_a_live_pr_offers_the_reply(state):
    pr = _pr(state=state, unresolved=True)
    assert COMMENTS not in _keys(pr, takes_prompt=True, has_changes=True)


def test_only_merging_asks_first():
    """The two irreversible, everybody-can-see-it actions confirm; a comment
    and a prompt sent to a session don't."""
    asks = {a.key: a.confirm is not None for a in actions_for(_pr(passed=1, failed=1))}
    assert asks == {AUTO_MERGE: True, REVIEW: False, FIX_CI: False}
    assert {a.key: a.confirm is not None for a in actions_for(_pr())}[MERGE]


def test_the_merges_ask_until_the_setting_says_not_to():
    """What every surface asks before it runs an action (see confirmation):
    on, each merge puts its own dialog up; off, all three go straight ahead."""
    merges = [
        practions.merge_action(_pr(), auto=False),
        practions.merge_action(_pr(pending=1), auto=True),
        practions.merge_archive_action(_pr()),
    ]
    assert [a.key for a in merges] == [MERGE, AUTO_MERGE, MERGE_ARCHIVE]
    assert all(practions.confirmation(a) is a.confirm for a in merges)
    assert all(practions.confirmation(a, confirm_merges=False) is None for a in merges)


def test_closing_asks_whatever_the_merge_setting_says():
    """A preference about merging isn't consent to throw the work away: the
    one action that ends a PR unmerged keeps its dialog either way."""
    close = practions.close_action(_pr())
    assert practions.confirmation(close, confirm_merges=False) is close.confirm
    assert close.confirm is not None and close.confirm.destructive


def test_the_actions_that_never_asked_still_dont():
    """Turning the merge dialogs off doesn't turn any others on."""
    for action in actions_for(_pr(passed=1, failed=1)) + [practions.ready_action(_pr())]:
        if action.key not in practions.MERGES:
            assert practions.confirmation(action, confirm_merges=False) is action.confirm


def test_the_prompt_actions_are_the_ones_carrying_a_prompt():
    """What the menu dispatches on: an action with text to type goes to the
    session, and everything else goes to gh."""
    sending = {
        a.key: a.prompt
        for a in actions_for(_pr(passed=1, failed=1))
        + actions_for(_pr(state="MERGED"), "", lambda: True)
        if a.prompt
    }
    assert sending == {FIX_CI: "Address the ci error(s) on PR #55", NEW_PR: NEW_PR_PROMPT}


def test_only_the_prompt_actions_are_ever_blocked():
    """gh runs the rest from here whatever the session is doing: merging a PR
    and commenting on one need a token, not a terminal."""
    actions = _actions(_pr(state="DRAFT", unresolved=True), takes_prompt=False)
    assert {a.key for a in actions if a.blocked} == {COMMENTS}
    assert {a.key for a in actions if not a.blocked} == {READY, REVIEW}


def test_every_action_names_the_pr_in_its_tooltip():
    for action in actions_for(_pr(passed=1, failed=1)):
        assert action.label and action.tooltip


# -- what the page's own buttons offer ---------------------------------------


def _header(pr) -> list[str]:
    return [action.key for action in practions.header_actions(pr)]


def test_a_draft_is_offered_its_way_out_and_nothing_else():
    """Merging a draft is a thing GitHub refuses, auto-merge included."""
    assert _header(_pr(state="DRAFT")) == [READY]


def test_a_pending_pr_is_offered_auto_merge_and_not_the_merge_itself():
    """One merge at a time: while the checks are still running, the offer is
    the one that waits for them — never both, to be chosen between."""
    assert _header(_pr(passed=1, pending=2)) == [AUTO_MERGE]
    assert _header(_pr(passed=1, failed=1)) == [AUTO_MERGE]


def test_a_green_pr_has_nothing_left_to_wait_for():
    assert _header(_pr()) == [MERGE]


def test_the_button_switches_once_github_is_holding_the_pr():
    """The state the button reads back to the user: auto-merge is on, and the
    press that is left is the one that turns it off."""
    assert _header(_pr(passed=1, pending=2, auto_merge=True)) == [DISABLE_AUTO_MERGE]
    assert _header(_pr(auto_merge=True)) == [DISABLE_AUTO_MERGE]


def test_nothing_is_offered_where_the_menu_offers_no_merge_either():
    """A conflicting PR, a settled one, and one nothing has been fetched for:
    the bar goes away rather than showing buttons GitHub would refuse."""
    assert _header(_pr(mergeable="CONFLICTING")) == []
    assert _header(_pr(state="MERGED")) == []
    assert _header(_pr(state="CLOSED")) == []
    assert _header(_pr(state=None, passed=None, failed=None, pending=None)) == []


def test_the_page_shows_one_button_and_it_is_the_menu_s_own_answer():
    """The page never offers a choice the menu doesn't: whatever it shows is
    `actions_for`'s first item, so the two can't recommend different things
    about the same PR."""
    for pr in (
        _pr(state="DRAFT"),
        _pr(),
        _pr(passed=1, pending=2),
        _pr(passed=1, failed=1),
        _pr(passed=1, pending=2, auto_merge=True),
    ):
        assert _header(pr) == _keys(pr)[:1]


def test_the_page_button_has_a_word_to_wear():
    """It shares a line with the view switcher, so it carries a short label
    for the button and keeps the full sentence for its tooltip."""
    for pr in (
        _pr(state="DRAFT"),
        _pr(),
        _pr(passed=1, pending=2),
        _pr(pending=2, auto_merge=True),
    ):
        for action in practions.header_actions(pr):
            assert action.short and len(action.short) <= len(action.label)
            assert action.tooltip


def test_the_merge_still_asks_first_whichever_one_it_is():
    for pr in (_pr(pending=1), _pr()):
        (action,) = practions.header_actions(pr)
        assert action.confirm is not None


def test_calling_auto_merge_off_never_asks():
    """Nothing lands and nothing is lost — the PR goes back to sitting where it
    was, and the same button offers auto-merge again on the next fetch."""
    (action,) = practions.header_actions(_pr(pending=2, auto_merge=True))
    assert action.key == DISABLE_AUTO_MERGE
    assert action.confirm is None
    assert practions.confirmation(action) is None


def test_merging_past_unfinished_checks_says_so_when_it_asks():
    """The green wording would be a lie on a PR whose checks haven't spoken —
    and this is the press that most needs the question to be accurate."""
    green = practions.merge_action(_pr(), auto=False).confirm.body
    pending = practions.merge_action(_pr(pending=2), auto=False).confirm.body
    assert "have passed" in green
    assert green != pending
    assert "haven't all passed" in pending


# -- what that button keeps behind it ----------------------------------------


def _alternates(pr, can_archive=True) -> list[str]:
    return [action.key for action in practions.alternate_actions(pr, can_archive)]


def test_the_button_hides_the_two_courses_it_isnt_recommending():
    """A right-click on the merge offers the ways of not merging it: landing
    it and being done with the session, or closing it unmerged."""
    assert _alternates(_pr()) == [MERGE_ARCHIVE, CLOSE]


def test_closing_is_offered_until_there_is_nothing_left_to_close():
    """Every state but merged and closed — and not on a PR nothing has been
    fetched for, where a Close was never going to work either."""
    assert CLOSE in _alternates(_pr())
    assert CLOSE in _alternates(_pr(state="DRAFT"))
    assert CLOSE in _alternates(_pr(passed=1, failed=1))
    assert _alternates(_pr(state="MERGED")) == []
    assert _alternates(_pr(state="CLOSED")) == []
    assert _alternates(_pr(state=None, passed=None, failed=None, pending=None)) == []


def test_a_pr_with_no_button_at_all_can_still_be_closed():
    """A conflicting PR is offered no merge anywhere (see `_header`), which is
    the state closing it is most often the answer to."""
    conflicting = _pr(mergeable="CONFLICTING")
    assert _header(conflicting) == []
    assert _alternates(conflicting) == [CLOSE]


def test_merging_and_archiving_only_ever_stands_beside_the_merge_itself():
    """Never beside auto-merge: GitHub lands that one later and on its own, so
    a session archived now would be archived on a promise. Never on a draft,
    a settled PR, or a conflicting one, which offer no merge at all."""
    assert MERGE_ARCHIVE not in _alternates(_pr(passed=1, pending=2))
    assert MERGE_ARCHIVE not in _alternates(_pr(passed=1, failed=1))
    assert MERGE_ARCHIVE not in _alternates(_pr(state="DRAFT"))
    assert MERGE_ARCHIVE not in _alternates(_pr(mergeable="CONFLICTING"))


def test_the_merge_moves_behind_the_button_that_stopped_offering_it():
    """With auto-merge on, the button says "Disable Auto-Merge" — so "land it
    now" lives on the right-click rather than being unreachable without turning
    auto-merge off first."""
    assert _alternates(_pr(pending=2, auto_merge=True)) == [MERGE, MERGE_ARCHIVE, CLOSE]
    (merge, _archive, _close) = practions.alternate_actions(
        _pr(pending=2, auto_merge=True), True
    )
    assert merge.confirm is not None  # the immediate merge, dialog and all


def test_archiving_is_only_offered_where_a_session_is_there_to_archive():
    """The caller answers that: the PR page is docked inside the session it
    would put away, and nothing else showing these actions is."""
    assert _alternates(_pr(), can_archive=False) == [CLOSE]


def test_a_draft_keeps_the_shortcut_to_landed_behind_its_button():
    """Ready-and-merged as one pick, behind "Ready": the merge itself while
    the checks are green, auto-merge while they aren't — the same split the
    open PR's own button makes — and the archive only beside the merge that
    happens now, as everywhere."""
    assert _alternates(_pr(state="DRAFT")) == [READY_MERGE, READY_MERGE_ARCHIVE, CLOSE]
    assert _alternates(_pr(state="DRAFT", passed=1, pending=2)) == [
        READY_AUTO_MERGE,
        CLOSE,
    ]
    assert _alternates(_pr(state="DRAFT", passed=1, failed=1)) == [
        READY_AUTO_MERGE,
        CLOSE,
    ]
    assert _alternates(_pr(state="DRAFT"), can_archive=False) == [READY_MERGE, CLOSE]


def test_a_conflicting_draft_is_offered_no_shortcut():
    """GitHub refuses the merge ready or not, and can't hold a conflicting
    branch either — resolving is what brings the shortcut back."""
    assert _alternates(_pr(state="DRAFT", mergeable="CONFLICTING")) == [CLOSE]


def test_the_ready_merges_ask_like_the_merges_they_are():
    """The merge is the half that can't be taken back, so all three carry the
    merges' dialog — and follow the confirm_merges setting with them."""
    merges = [
        practions.ready_merge_action(_pr(state="DRAFT"), auto=False),
        practions.ready_merge_action(_pr(state="DRAFT", pending=1), auto=True),
        practions.ready_merge_archive_action(_pr(state="DRAFT")),
    ]
    assert [a.key for a in merges] == [READY_MERGE, READY_AUTO_MERGE, READY_MERGE_ARCHIVE]
    assert all(a.key in practions.MERGES for a in merges)
    assert all(practions.confirmation(a) is a.confirm for a in merges)
    assert all(practions.confirmation(a, confirm_merges=False) is None for a in merges)


def test_the_ready_merges_own_up_to_the_ready_when_they_ask():
    """The dialog describes both halves in the order perform keeps them."""
    for action in (
        practions.ready_merge_action(_pr(state="DRAFT"), auto=False),
        practions.ready_merge_action(_pr(state="DRAFT", pending=1), auto=True),
        practions.ready_merge_archive_action(_pr(state="DRAFT")),
    ):
        assert "ready for review first" in action.confirm.body


def test_every_draft_alternate_names_the_pr_and_wears_a_word():
    for action in practions.alternate_actions(_pr(state="DRAFT"), True):
        assert action.label and action.short
        assert "#55" in action.tooltip


def test_both_alternates_ask_first_and_only_one_asks_in_red():
    """Merging is final but isn't a loss; closing unmerged is the one action
    here that throws the work away."""
    merge_archive, close = practions.alternate_actions(_pr(), True)
    assert merge_archive.confirm is not None and not merge_archive.confirm.destructive
    assert close.confirm is not None and close.confirm.destructive


def test_merging_and_archiving_asks_about_the_checks_as_the_merge_does():
    """It is the same merge, so it inherits the same wording about where the
    checks got to — with what it does afterwards said as well."""
    question = practions.merge_archive_action(_pr()).confirm
    assert practions.merge_action(_pr(), auto=False).confirm.body in question.body
    assert "archived" in question.body


def test_every_alternate_names_the_pr_and_wears_a_word():
    for action in practions.alternate_actions(_pr(), True):
        assert action.label and action.short
        assert "#55" in action.tooltip


# -- what the Checks list offers under it ------------------------------------


def _repair(pr, takes_prompt=True):
    return practions.repair_action(pr, "" if takes_prompt else BLOCKED)


def test_failing_checks_ask_to_be_fixed():
    action = _repair(_pr(passed=1, failed=2))
    assert action.key == FIX_CI
    assert action.prompt == "Address the ci error(s) on PR #55"


def test_a_conflicting_branch_asks_to_be_rebased():
    """Green checks and all: the page lists the conflict as a failed check of
    its own, and a red row with nothing offered under it is the page pointing
    at a problem and shrugging."""
    action = _repair(_pr(mergeable="CONFLICTING"))
    assert action.key == REBASE
    assert action.prompt == "rebase PR #55 and resolve the conflicts"


def test_both_blockers_at_once_are_one_prompt_in_the_right_order():
    """Two buttons would leave the order to the user, and fixing CI after the
    rebase asks for the same work twice."""
    action = _repair(_pr(passed=1, failed=1, mergeable="CONFLICTING"))
    assert action.key == FIX_ALL
    assert action.prompt == FIX_ALL_PROMPT.format(number=55)
    assert action.prompt.index("ci error") < action.prompt.index("rebase")


def test_nothing_is_offered_where_nothing_blocks_the_merge():
    assert _repair(_pr()) is None
    assert _repair(_pr(passed=1, pending=2)) is None
    assert _repair(_pr(passed=None, failed=None, pending=None)) is None


@pytest.mark.parametrize("state", ["MERGED", "CLOSED"])
def test_a_settled_pr_has_nothing_left_to_repair(state):
    """What CI said on the way into a merged PR is history, and there is no
    branch left to rebase."""
    assert _repair(_pr(state=state, failed=2, mergeable="CONFLICTING")) is None


def test_a_conflicted_draft_is_still_asked_to_resolve():
    assert _repair(_pr(state="DRAFT", mergeable="CONFLICTING")).key == REBASE


def test_repairing_needs_a_session_at_its_prompt():
    """The offer stays put and comes back blocked, the menu rows' treatment:
    an offer that vanishes with what a terminal is showing is one nobody can
    find twice."""
    for pr in (_pr(failed=1), _pr(mergeable="CONFLICTING"),
               _pr(failed=1, mergeable="CONFLICTING")):
        assert _repair(pr, takes_prompt=False).blocked == BLOCKED
        assert _repair(pr, takes_prompt=True).blocked == ""


def test_every_repair_has_a_button_s_worth_of_label_and_a_full_tooltip():
    for pr in (_pr(failed=1), _pr(mergeable="CONFLICTING"),
               _pr(failed=1, mergeable="CONFLICTING")):
        action = _repair(pr)
        assert (action.short or action.label)
        assert action.prompt in action.tooltip


def test_the_repair_wording_is_the_three_the_page_promises():
    assert _repair(_pr(failed=1)).short == "Fix errors"
    assert _repair(_pr(mergeable="CONFLICTING")).short == "Resolve conflicts"
    both = _repair(_pr(failed=1, mergeable="CONFLICTING"))
    assert (both.short or both.label) == "Fix errors & resolve conflicts"


def test_the_repair_offer_agrees_with_the_menu_on_what_to_send():
    """Same PR, same work: the button under the checks and the menu row for
    one blocker send the very same prompt."""
    failing, conflicted = _pr(failed=1), _pr(mergeable="CONFLICTING")
    assert _repair(failing).prompt == next(
        a.prompt for a in actions_for(failing) if a.key == FIX_CI
    )
    assert _repair(conflicted).prompt == next(
        a.prompt for a in actions_for(conflicted) if a.key == REBASE
    )


def test_the_combined_prompt_is_never_in_the_menu():
    """The menu has room for both rows; only the page's single button folds
    them together."""
    both = _pr(failed=1, mergeable="CONFLICTING")
    keys = _keys(both, takes_prompt=True)
    assert FIX_ALL not in keys
    assert {REBASE, FIX_CI} <= set(keys)


def test_checks_green_is_unknown_status_pessimistic():
    assert checks_green(_pr()) is True
    assert checks_green(_pr(pending=1)) is False
    assert checks_green(_pr(passed=None, failed=None, pending=None)) is False


# -- what they run ----------------------------------------------------------


class _Calls(list):
    """The argv lists gh_run got, in order; `.stdins` is what each was fed."""

    def __init__(self) -> None:
        super().__init__()
        self.stdins: list[str | None] = []


@pytest.fixture
def gh(monkeypatch):
    """Stub gh_run; returns (calls, setter for what gh comes back with)."""
    calls = _Calls()
    reply: list[tuple[bool, str]] = [(True, "")]

    def fake(args, stdin=None):
        calls.append(args)
        calls.stdins.append(stdin)
        return reply[0]

    monkeypatch.setattr(practions, "gh_run", fake)
    monkeypatch.setattr(practions, "gh_json", lambda args, cwd=None: None)
    return calls, (lambda value: reply.__setitem__(0, value))


def test_ready_takes_the_pr_out_of_draft(gh):
    calls, _serve = gh
    assert perform(READY, _pr(state="DRAFT")) is None
    assert calls == [["pr", "ready", URL]]


def test_merge_names_a_method_and_auto_merge_adds_the_flag(gh):
    """gh refuses to pick a merge method off a terminal, so one is always
    named; auto-merge is the same command with --auto on the end."""
    calls, _serve = gh
    perform(MERGE, _pr())
    perform(AUTO_MERGE, _pr(pending=1))
    assert calls[0] == ["pr", "merge", URL, "--squash"]
    assert calls[1] == ["pr", "merge", URL, "--squash", "--auto"]


def test_calling_auto_merge_off_names_no_method(gh):
    """It cancels a merge request rather than making one, and gh refuses
    --disable-auto beside a method flag."""
    calls, _serve = gh
    assert perform(DISABLE_AUTO_MERGE, _pr(pending=1, auto_merge=True)) is None
    assert calls == [["pr", "merge", URL, "--disable-auto"]]


def test_merge_and_archive_is_the_plain_merge_as_far_as_gh_is_concerned(gh):
    """The archive half never reaches a subprocess: it is the app's own, and
    it happens only once this has come back without an error."""
    calls, _serve = gh
    assert perform(MERGE_ARCHIVE, _pr()) is None
    assert calls == [["pr", "merge", URL, "--squash"]]


def test_a_refused_merge_takes_the_archive_down_with_it(gh):
    """What the page waits on: a merge GitHub wouldn't do leaves the session
    exactly where it was."""
    _calls, serve = gh
    serve((False, "Pull request is not mergeable"))
    assert perform(MERGE_ARCHIVE, _pr()) == "Pull request is not mergeable"


def test_the_ready_merges_ready_first_then_merge(gh):
    """Two calls in a fixed order: GitHub refuses to merge (or hold) a draft,
    so it comes out of draft before the landing is asked for."""
    calls, _serve = gh
    assert perform(READY_MERGE, _pr(state="DRAFT")) is None
    assert calls == [["pr", "ready", URL], ["pr", "merge", URL, "--squash"]]


def test_ready_auto_merge_adds_the_flag_to_the_merge_half(gh):
    calls, _serve = gh
    assert perform(READY_AUTO_MERGE, _pr(state="DRAFT", pending=1)) is None
    assert calls == [["pr", "ready", URL], ["pr", "merge", URL, "--squash", "--auto"]]


def test_ready_merge_archive_is_the_ready_merge_as_far_as_gh_is_concerned(gh):
    """The archive half never reaches a subprocess here either: it is the
    app's own, and waits on both calls having worked."""
    calls, _serve = gh
    assert perform(READY_MERGE_ARCHIVE, _pr(state="DRAFT")) is None
    assert calls == [["pr", "ready", URL], ["pr", "merge", URL, "--squash"]]


def test_a_refused_ready_stops_the_merge_with_it(gh):
    """A draft that wouldn't come out of draft is left exactly as it was —
    the merge is never asked for."""
    calls, serve = gh
    serve((False, "could not mark the pull request ready"))
    assert (
        perform(READY_MERGE, _pr(state="DRAFT"))
        == "could not mark the pull request ready"
    )
    assert calls == [["pr", "ready", URL]]


def test_closing_closes_without_touching_the_branch(gh):
    calls, _serve = gh
    assert perform(CLOSE, _pr()) is None
    assert calls == [["pr", "close", URL]]


def test_review_asks_for_one_in_a_comment(gh):
    calls, _serve = gh
    perform(REVIEW, _pr())
    assert calls == [["pr", "comment", URL, "--body", REVIEW_COMMENT]]
    assert "@claude" in REVIEW_COMMENT


def test_a_failure_comes_back_as_the_reason(gh):
    _calls, serve = gh
    serve((False, "Pull request is not mergeable"))
    assert perform(MERGE, _pr()) == "Pull request is not mergeable"


def test_a_url_that_isnt_a_pr_never_reaches_gh(gh):
    """PR URLs come out of transcripts, i.e. out of repository content: one
    that doesn't look like a PR page is refused rather than put in an argv."""
    calls, _serve = gh
    assert perform(MERGE, _pr(url="--version")) is not None
    assert perform(READY, _pr(url="https://github.com/o/r/issues/9")) is not None
    assert calls == []


def test_a_comment_body_travels_by_stdin(gh):
    """The composer's text reaches gh as its input, never as an argv entry."""
    calls, _serve = gh
    assert practions.comment(_pr(), "Looks right to **me**.") is None
    assert calls == [["pr", "comment", URL, "--body-file", "-"]]
    assert calls.stdins == ["Looks right to **me**."]


def test_an_approval_without_words_is_the_flag_alone(gh):
    calls, _serve = gh
    assert practions.review(_pr(), practions.APPROVE) is None
    assert calls == [["pr", "review", URL, "--approve"]]
    assert calls.stdins == [None]


def test_a_review_body_travels_by_stdin_too(gh):
    calls, _serve = gh
    assert practions.review(_pr(), practions.REQUEST_CHANGES, "Not this way.") is None
    assert calls == [["pr", "review", URL, "--request-changes", "--body-file", "-"]]
    assert calls.stdins == ["Not this way."]


def test_a_verdict_practions_never_named_is_refused(gh):
    calls, _serve = gh
    assert practions.review(_pr(), "--approve") is not None
    assert calls == []


def test_the_write_calls_refuse_a_non_pr_url_as_perform_does(gh):
    calls, _serve = gh
    assert practions.comment(_pr(url="--version"), "hi") is not None
    assert practions.review(_pr(url="https://github.com/o/r/issues/9"), practions.APPROVE) is not None
    assert calls == []


def test_a_failed_post_comes_back_as_the_reason(gh):
    _calls, serve = gh
    serve((False, "Can not approve your own pull request"))
    assert practions.review(_pr(), practions.APPROVE) == "Can not approve your own pull request"


# -- the review-thread mutations ---------------------------------------------

THREAD = "PRRT_kwDOTjjqB85abc123"


def test_a_thread_reply_body_travels_by_stdin(gh):
    """The variable rides ``-F body=@-`` — gh reading it off stdin — so free
    text never becomes an argv entry, exactly as a comment's doesn't."""
    calls, _serve = gh
    assert practions.reply_in_thread(_pr(), THREAD, "Fixed in the next push.") is None
    (args,) = calls
    assert args[:2] == ["api", "graphql"]
    assert f"threadId={THREAD}" in args
    assert args[args.index("body=@-") - 1] == "-F"
    assert calls.stdins == ["Fixed in the next push."]
    query = next(arg for arg in args if arg.startswith("query="))
    assert "addPullRequestReviewThreadReply" in query


def test_resolving_and_unresolving_pick_their_mutations(gh):
    calls, _serve = gh
    assert practions.set_thread_resolved(_pr(), THREAD, True) is None
    assert practions.set_thread_resolved(_pr(), THREAD, False) is None
    first = next(arg for arg in calls[0] if arg.startswith("query="))
    second = next(arg for arg in calls[1] if arg.startswith("query="))
    assert "resolveReviewThread" in first and "unresolveReviewThread" not in first
    assert "unresolveReviewThread" in second
    assert f"threadId={THREAD}" in calls[0]
    assert calls.stdins == [None, None]


def test_a_thread_id_that_isnt_one_never_reaches_gh(gh):
    """Thread ids came out of a GraphQL reply; only what still looks like a
    node id may go back out into an argv entry (prdetail.THREAD_ID)."""
    calls, _serve = gh
    assert practions.reply_in_thread(_pr(), "not an id!", "hi") is not None
    assert practions.set_thread_resolved(_pr(), "two words", True) is not None
    assert practions.set_thread_resolved(_pr(), "", True) is not None
    assert calls == []


def test_the_thread_calls_refuse_a_non_pr_url_too(gh):
    calls, _serve = gh
    assert practions.reply_in_thread(_pr(url="--version"), THREAD, "hi") is not None
    assert practions.set_thread_resolved(_pr(url="--version"), THREAD, True) is not None
    assert calls == []


def test_a_failed_mutation_comes_back_as_the_reason(gh):
    _calls, serve = gh
    serve((False, "Resource not accessible by integration"))
    assert practions.set_thread_resolved(_pr(), THREAD, True) \
        == "Resource not accessible by integration"


def test_the_prompts_sent_to_a_session_are_left_in_english():
    """They are read by the agent CLI, not by a person."""
    assert CI_PROMPT == "Address the ci error(s) on PR #{number}"
    assert REBASE_PROMPT == "rebase PR #{number} and resolve the conflicts"
    assert FIX_ALL_PROMPT == (
        "Address the ci error(s) on PR #{number}, then rebase it and resolve "
        "the conflicts"
    )
    assert NEW_PR_PROMPT == "Open a pull request for your changes"


# -- which merge method ------------------------------------------------------


def _repo_reply(monkeypatch, reply):
    seen: list[list[str]] = []

    def fake(args, cwd=None):
        seen.append(args)
        return reply

    monkeypatch.setattr(practions, "gh_json", fake)
    return seen


def test_the_merge_method_is_the_first_the_repository_allows(monkeypatch):
    _repo_reply(monkeypatch, {"squashMergeAllowed": False, "mergeCommitAllowed": True})
    assert merge_method("episode6/collins") == "--merge"


def test_squash_wins_where_it_is_allowed(monkeypatch):
    seen = _repo_reply(
        monkeypatch, {"squashMergeAllowed": True, "mergeCommitAllowed": True, "rebaseMergeAllowed": True}
    )
    assert merge_method("episode6/collins") == "--squash"
    assert seen[0][:3] == ["repo", "view", "episode6/collins"]


def test_an_unanswered_repository_falls_back_to_squash(monkeypatch):
    """No gh, no network, or a reply in a shape we don't know: GitHub's own
    default for a new repository is the best guess left."""
    _repo_reply(monkeypatch, None)
    assert merge_method("episode6/collins") == "--squash"


# -- the stack's actions (see prstack) -----------------------------------------


def _entry(number: int, state: str = "OPEN") -> StackEntry:
    return StackEntry(
        number, f"https://github.com/episode6/collins/pull/{number}", f"PR {number}", state
    )


def _stack(*states, first=53, extension=True, base="main", hidden_below=0) -> PrStack:
    """A stack whose entries, bottom first, are in *states*; the page's PR
    (55) is the third."""
    entries = tuple(_entry(first + i, state) for i, state in enumerate(states))
    return PrStack(
        number=650,
        base=base,
        entries=entries,
        size=len(entries) + hidden_below,
        extension=extension,
        hidden_below=hidden_below,
    )


def _hidden(*states, **kwargs) -> PrStack:
    """`_stack` with three members below the ones it was given."""
    return _stack(*states, hidden_below=3, **kwargs)


def _stack_header(pr, stack, index=2) -> list[str]:
    return [action.key for action in practions.header_actions(pr, stack, index)]


def test_a_stacked_pr_over_an_open_one_is_offered_the_stack_merge():
    """A plain merge there would land the PR in the branch below it."""
    stack = _stack("OPEN", "OPEN", "OPEN", "OPEN")
    (action,) = practions.header_actions(_pr(), stack, 2)
    assert action.key == STACK_MERGE
    assert action.label == "Merge stack"
    assert "episode6/collins#55" in action.tooltip and "main" in action.tooltip


@pytest.mark.parametrize(
    "case,pr,stack,index,keys",
    [
        ("no stack", _pr(), None, -1, [MERGE]),
        ("the extension is missing", _pr(), _stack("OPEN", "OPEN", "OPEN", extension=False), 2, [MERGE]),
        ("the page's PR is a draft", _pr(state="DRAFT"), _stack("OPEN", "OPEN", "DRAFT"), 2, [READY]),
        ("the page's PR conflicts", _pr(mergeable="CONFLICTING"), _stack("OPEN", "OPEN", "OPEN"), 2, []),
        ("the bottom unmerged entry", _pr(number=53), _stack("OPEN", "OPEN", "OPEN"), 0, [MERGE]),
        ("an open PR below", _pr(), _stack("MERGED", "OPEN", "OPEN"), 2, [STACK_MERGE]),
        ("a draft below", _pr(), _stack("OPEN", "DRAFT", "OPEN"), 2, [MERGE]),
        ("a closed PR below", _pr(), _stack("CLOSED", "OPEN", "OPEN"), 2, [MERGE]),
        ("only merged PRs below", _pr(), _stack("MERGED", "MERGED", "OPEN"), 2, [MERGE]),
        ("no place in the stack", _pr(), _stack("OPEN", "OPEN", "OPEN"), -1, [MERGE]),
        ("a place past its end", _pr(), _stack("OPEN", "OPEN", "OPEN"), 3, [MERGE]),
        # Members hidden below the rail do not stand in the way, and count
        # as "one may be open" where no shown entry below is.
        ("members hidden below", _pr(), _hidden("OPEN", "OPEN", "OPEN"), 2, [STACK_MERGE]),
        ("hidden below, the lowest shown", _pr(number=53), _hidden("OPEN", "OPEN", "OPEN"), 0, [STACK_MERGE]),
        ("hidden below, merged ones below", _pr(), _hidden("MERGED", "MERGED", "OPEN"), 2, [STACK_MERGE]),
        ("hidden below, a draft shown below", _pr(), _hidden("OPEN", "DRAFT", "OPEN"), 2, [MERGE]),
        ("hidden below, a closed PR shown below", _pr(), _hidden("CLOSED", "OPEN", "OPEN"), 2, [MERGE]),
        ("hidden below, no extension", _pr(), _hidden("OPEN", "OPEN", "OPEN", extension=False), 2, [MERGE]),
        ("hidden below, a draft page", _pr(state="DRAFT"), _hidden("OPEN", "OPEN", "DRAFT"), 2, [READY]),
        ("hidden below, conflicting", _pr(mergeable="CONFLICTING"), _hidden("OPEN", "OPEN", "OPEN"), 2, []),
        ("the stack calls it merged", _pr(), _stack("OPEN", "OPEN", "MERGED"), 2, [MERGE]),
    ],
)
def test_the_stack_merge_takes_the_button_only_where_it_could_run(case, pr, stack, index, keys):
    """Everywhere else the button is the one a PR in no stack gets."""
    assert _stack_header(pr, stack, index) == keys, case
    if STACK_MERGE not in keys:
        assert keys == _header(pr), case


def test_the_stack_merge_follows_the_checks_no_more_than_the_page_can_see():
    """Pending checks and a held auto-merge are the page's own PR's; the
    stack merge is offered over them, and what the button said without a
    stack is one right-click away."""
    stack = _stack("OPEN", "OPEN", "OPEN")
    for pr, plain in (
        (_pr(), MERGE),
        (_pr(passed=1, pending=2), AUTO_MERGE),
        (_pr(pending=2, auto_merge=True), DISABLE_AUTO_MERGE),
    ):
        assert _stack_header(pr, stack) == [STACK_MERGE]
        alternates = [a.key for a in practions.alternate_actions(pr, False, stack, 2)]
        assert alternates[0] == plain
        assert alternates[1:] == [a.key for a in practions.alternate_actions(pr, False)]


def test_behind_the_stack_merge_the_archive_is_the_stacks():
    """"Merge and archive session" turns into "Merge stack and archive
    session" there: in the plain one's place, never beside it, and whatever
    the page's own checks say, the stack merge being a merge that happens
    now."""
    stack = _stack("OPEN", "OPEN", "OPEN")
    for pr, keys in (
        (_pr(), [MERGE, STACK_MERGE_ARCHIVE, CLOSE]),
        (_pr(passed=1, pending=2), [AUTO_MERGE, STACK_MERGE_ARCHIVE, CLOSE]),
        (_pr(passed=1, failed=1), [AUTO_MERGE, STACK_MERGE_ARCHIVE, CLOSE]),
        (_pr(pending=2, auto_merge=True), [DISABLE_AUTO_MERGE, MERGE, STACK_MERGE_ARCHIVE, CLOSE]),
    ):
        offered = [a.key for a in practions.alternate_actions(pr, True, stack, 2)]
        assert offered == keys
        # With no session to archive there is no archive row of either kind.
        bare = [a.key for a in practions.alternate_actions(pr, False, stack, 2)]
        assert bare == [key for key in keys if key != STACK_MERGE_ARCHIVE]
        assert MERGE_ARCHIVE not in offered and MERGE_ARCHIVE not in bare


def test_the_archive_row_behind_the_stack_merge_is_the_stack_merges_own_question():
    stack = _stack("OPEN", "OPEN", "OPEN")
    (row,) = [
        a for a in practions.alternate_actions(_pr(), True, stack, 2) if a.key == STACK_MERGE_ARCHIVE
    ]
    assert row == practions.stack_merge_archive_action(stack, 2, "episode6/collins")
    # It is the stack's merge: nothing about landing in the branch below.
    assert "Lands in" not in row.tooltip and "stacked on" not in row.confirm.body


def test_a_plain_merge_behind_the_stack_merge_says_where_it_lands():
    """Beside a button reading "Merge stack", every plain merge in the
    right-click names the pull request below and the base it does not
    reach: in its tooltip and, where it asks, in its question."""
    stack = _stack("OPEN", "MERGED", "OPEN")  # 55 sits on 53: 54 is merged
    by_key = {a.key: a for a in practions.alternate_actions(_pr(), True, stack, 2)}
    assert list(by_key) == [MERGE, STACK_MERGE_ARCHIVE, CLOSE]
    plain = {a.key: a for a in (*practions.header_actions(_pr()), *practions.alternate_actions(_pr(), True))}
    action = by_key[MERGE]
    assert action.label == plain[MERGE].label
    assert action.tooltip == plain[MERGE].tooltip + "\nLands in the branch of #53 below it, not in main"
    assert action.confirm.heading == plain[MERGE].confirm.heading
    assert action.confirm.label == plain[MERGE].confirm.label
    assert action.confirm.body == (
        "This pull request is stacked on #53: this merges it into that pull "
        "request's branch, not into main. " + plain[MERGE].confirm.body
    )
    assert by_key[CLOSE] == plain[CLOSE]


def test_a_plain_merge_over_hidden_members_says_where_it_may_land():
    """No shown entry below is open, so there is no number to name: the
    button was handed over for the members the page cannot see."""
    plain = practions.header_actions(_pr())[0]
    for stack, index in (
        (_stack("MERGED", "MERGED", "OPEN", hidden_below=2), 2),
        (_stack("OPEN", "OPEN", "OPEN", first=55, hidden_below=1), 0),
    ):
        merge = practions.alternate_actions(_pr(), True, stack, index)[0]
        assert merge.key == MERGE
        assert merge.tooltip == (
            plain.tooltip + "\nMay land in the branch of a pull request below it, not in main"
        )
        assert merge.confirm.body == (
            "This stack reaches further down than this page shows: if a pull request "
            "below this one is still open, this merges into that pull request's "
            "branch, not into main. " + plain.confirm.body
        )
        assert "#" not in merge.confirm.body.split(plain.confirm.body)[0]
    # A shown open one below is named as ever, hidden members or not.
    named = practions.alternate_actions(_pr(), True, _stack("OPEN", "OPEN", "OPEN", hidden_below=2), 2)[0]
    assert named.tooltip.endswith("\nLands in the branch of #54 below it, not in main")


def test_auto_merge_behind_the_stack_merge_says_where_it_lands_too():
    stack = _stack("OPEN", "OPEN", "OPEN", base="")
    pending = _pr(passed=1, pending=2)
    auto = practions.alternate_actions(pending, True, stack, 2)[0]
    assert auto.key == AUTO_MERGE
    assert auto.tooltip.endswith("\nLands in the branch of #54 below it, not in the base branch")
    assert auto.confirm.body.startswith("This pull request is stacked on #54:")
    # The way out of a held auto-merge lands nothing and asks nothing.
    held = _pr(pending=2, auto_merge=True)
    out, now, *_rest = practions.alternate_actions(held, True, stack, 2)
    assert out.key == DISABLE_AUTO_MERGE and out == practions.header_actions(held)[0]
    assert now.key == MERGE and "stacked on #54" in now.confirm.body


def test_the_alternates_are_untouched_where_the_stack_merge_is_not_the_button():
    stack = _stack("OPEN", "DRAFT", "OPEN")
    for pr in (_pr(), _pr(mergeable="CONFLICTING")):
        assert practions.alternate_actions(pr, True, stack, 2) == practions.alternate_actions(pr, True)
    # A draft's are too, but for the one row a draft in a stack never gets.
    draft = _pr(state="DRAFT")
    assert practions.alternate_actions(draft, True, stack, 2) == [
        a for a in practions.alternate_actions(draft, True) if a.key != READY_MERGE_ARCHIVE
    ]
    assert [a.key for a in practions.alternate_actions(_pr(), True)] == _alternates(_pr())


def test_the_stack_merge_names_what_it_lands_when_it_asks():
    """Its open pull requests up to the chosen one, and where they go: the
    merged ones below are not merged again."""
    action = practions.stack_merge_action(_stack("MERGED", "OPEN", "OPEN", "OPEN"), 2, "episode6/collins")
    assert action.key == STACK_MERGE
    assert action.prompt == "" and action.blocked == ""
    confirm = action.confirm
    assert confirm.heading == "Merge 2 pull requests?"
    assert "#54, #55 into main" in confirm.body
    assert "#53" not in confirm.body and "#56" not in confirm.body
    assert "all-or-nothing" in confirm.body and "branch protection" in confirm.body
    assert confirm.destructive is False


def test_a_span_of_one_gets_a_heading_of_its_own():
    """No plural form to pick: the one pull request is named instead."""
    action = practions.stack_merge_action(_stack("MERGED", "MERGED", "OPEN"), 2, "episode6/collins")
    assert action.confirm.heading == "Merge #55 into main?"
    assert "Merges #55 into main" in action.confirm.body


NO_HIDDEN_BODY = (
    "Merges #54, #55 into main in one all-or-nothing operation, using the "
    "repository's merge method. GitHub applies branch protection when the "
    "merge runs."
)


def test_a_whole_stacks_question_is_what_it_was():
    action = practions.stack_merge_action(_stack("MERGED", "OPEN", "OPEN", "OPEN"), 2, "episode6/collins")
    assert action.confirm.body == NO_HIDDEN_BODY
    assert action.confirm.label == "Merge"


@pytest.mark.parametrize(
    "hidden,more",
    [
        (1, "1 more pull request sits below the ones this page shows; it cannot name it."),
        (3, "3 more pull requests sit below the ones this page shows; it cannot name them."),
    ],
)
def test_over_hidden_members_the_question_says_more_may_land(hidden, more):
    """The merge lands whichever of the members below the shown ones are
    still open, and the page has neither their numbers nor their states:
    the question names what it can, says how many more there are, and
    counts nothing in its heading."""
    stack = _stack("MERGED", "OPEN", "OPEN", "OPEN", hidden_below=hidden)
    confirm = practions.stack_merge_action(stack, 2, "episode6/collins").confirm
    assert confirm.heading == "Merge the stack up to #55?"
    assert confirm.body == (
        "Merges #54, #55 and every open pull request lower in the stack into main "
        "in one all-or-nothing operation, using the repository's merge method. "
        + more
        + " GitHub applies branch protection when the merge runs."
    )
    # Only the shown span is named: no number is made up for the rest.
    assert re.findall(r"#\d+", confirm.body) == ["#54", "#55"]
    assert confirm.label == "Merge" and confirm.destructive is False


def test_over_hidden_members_a_shown_span_of_one_is_not_called_the_whole_merge():
    """"Merge #55 into main?" would be false there: more may land."""
    stack = _stack("MERGED", "MERGED", "OPEN", hidden_below=2, base="")
    confirm = practions.stack_merge_action(stack, 2, "episode6/collins").confirm
    assert confirm.heading == "Merge the stack up to #55?"
    assert confirm.body.startswith(
        "Merges #55 and every open pull request lower in the stack into the base branch "
    )
    assert "2 more pull requests sit below" in confirm.body


def test_the_stack_merge_and_archive_asks_the_stack_merges_question_and_says_the_archive():
    cases = (
        (_stack("MERGED", "OPEN", "OPEN"), "Merge 2 pull requests and archive this session?"),
        (_stack("MERGED", "MERGED", "OPEN"), "Merge #55 into main and archive this session?"),
        # Merged and closed ones above are nothing left open: still the top.
        (
            _stack("MERGED", "OPEN", "OPEN", "MERGED", "CLOSED"),
            "Merge 2 pull requests and archive this session?",
        ),
        (
            _stack("MERGED", "OPEN", "OPEN", hidden_below=3),
            "Merge the stack up to #55 and archive this session?",
        ),
    )
    archive = practions.merge_archive_action(_pr()).confirm.body.split(". ")[-1]
    assert archive.startswith("The session is archived once the merge lands")
    for stack, heading in cases:
        merge = practions.stack_merge_action(stack, 2, "episode6/collins")
        action = practions.stack_merge_archive_action(stack, 2, "episode6/collins")
        assert action.key == STACK_MERGE_ARCHIVE
        assert action.label == "Merge stack and archive session"
        assert action.short == "Merge & archive"
        assert action.tooltip == merge.tooltip + ", then archive this session"
        assert action.prompt == "" and action.blocked == ""
        assert action.confirm.heading == heading
        assert action.confirm.body == merge.confirm.body + " " + archive
        assert action.confirm.label == "Merge & archive"
        assert action.confirm.destructive is False
        assert action.confirm.always is False
        assert practions.confirmation(action, confirm_merges=False) is None


def test_the_stack_merge_and_archive_confirms_as_a_merge_and_archives_after():
    action = practions.stack_merge_archive_action(_stack("OPEN", "OPEN"), 1, "episode6/collins")
    assert practions.confirmation(action, confirm_merges=True) is action.confirm
    assert practions.confirmation(action, confirm_merges=False) is None
    assert STACK_MERGE_ARCHIVE in practions.MERGE_LIKE
    assert STACK_MERGE_ARCHIVE in practions.MERGE_ARCHIVES
    assert practions.STACK_MERGES == (STACK_MERGE, STACK_MERGE_ARCHIVE)
    # Not a `gh pr merge`, and not one whose landing place needs saying.
    assert STACK_MERGE_ARCHIVE not in practions.MERGES
    assert STACK_MERGE not in practions.MERGE_ARCHIVES


# -- archiving from the middle of a stack ------------------------------------

ARCHIVED_UNMERGED = "The session is archived with the rest of the stack unmerged."


def _above(*states, size=None, hidden_below=0) -> PrStack:
    """`_stack`, with *size* saying how many members GitHub counts: what is
    over the entries and the ones hidden below is hidden above."""
    stack = _stack(*states, hidden_below=hidden_below)
    return stack if size is None else prstack.PrStack(
        stack.number, stack.base, stack.entries, size, stack.extension, stack.hidden_below
    )


@pytest.mark.parametrize(
    "case,stack,warning",
    [
        (
            "one open above",
            _above("MERGED", "OPEN", "OPEN", "OPEN"),
            "#56 above it stays open after this merge. " + ARCHIVED_UNMERGED,
        ),
        (
            "two open above",
            _above("MERGED", "OPEN", "OPEN", "OPEN", "OPEN"),
            "#56, #57 above it stay open after this merge. " + ARCHIVED_UNMERGED,
        ),
        (
            "a draft above is open work too",
            _above("MERGED", "OPEN", "OPEN", "DRAFT"),
            "#56 above it stays open after this merge. " + ARCHIVED_UNMERGED,
        ),
        (
            "merged and closed ones above are not named",
            _above("MERGED", "OPEN", "OPEN", "CLOSED", "OPEN", "MERGED", "DRAFT"),
            "#57, #59 above it stay open after this merge. " + ARCHIVED_UNMERGED,
        ),
        (
            "one hidden above, nothing shown",
            _above("MERGED", "OPEN", "OPEN", size=4),
            "1 more pull request sits above the ones this page shows; it cannot name it. "
            + ARCHIVED_UNMERGED,
        ),
        (
            "three hidden above, nothing open shown",
            _above("MERGED", "OPEN", "OPEN", "MERGED", size=7),
            "3 more pull requests sit above the ones this page shows; it cannot name them. "
            + ARCHIVED_UNMERGED,
        ),
        (
            "shown and hidden above",
            _above("MERGED", "OPEN", "OPEN", "OPEN", "DRAFT", size=6),
            "#56, #57 above it stay open after this merge. 1 more pull request sits "
            "above the ones this page shows; it cannot name it. " + ARCHIVED_UNMERGED,
        ),
        (
            "hidden at both ends",
            _above("MERGED", "OPEN", "OPEN", "OPEN", size=9, hidden_below=3),
            "#56 above it stays open after this merge. 2 more pull requests sit above "
            "the ones this page shows; it cannot name them. " + ARCHIVED_UNMERGED,
        ),
    ],
)
def test_archiving_from_the_middle_of_a_stack_warns_of_what_stays_open(case, stack, warning):
    """Not the top: an open or draft pull request above, or members above
    the ones the page shows. The question is another one, led by what the
    merge leaves open, and ends in the question the top of the stack asks."""
    action = practions.stack_merge_archive_action(stack, 2, "episode6/collins")
    merge = practions.stack_merge_action(stack, 2, "episode6/collins")
    archive = practions.merge_archive_action(_pr()).confirm.body.split(". ")[-1]
    confirm = action.confirm
    assert confirm.heading == "#55 is not the top of its stack", case
    assert confirm.body == f"{warning} {merge.confirm.body} {archive}", case
    assert confirm.label == "Merge & archive anyway", case
    assert confirm.destructive is False and confirm.always is True, case
    # Only shown pull requests are named: the ones above that stay open,
    # then the merge's own span. No number is made up for a hidden one.
    named = [f"#{e.number}" for e in prstack.open_above(stack, 2)]
    assert re.findall(r"#\d+", confirm.body) == [*named, "#54", "#55"], case
    # Everything else about the action is the top's.
    top = practions.stack_merge_archive_action(_stack("MERGED", "OPEN", "OPEN"), 2, "episode6/collins")
    assert (action.key, action.label, action.tooltip, action.short) == (
        top.key, top.label, top.tooltip, top.short,
    ), case


def test_the_warning_is_asked_whatever_the_merges_setting_says():
    """Turning the merges' dialog off is consent to merging with one click,
    not to archiving a session over the open half of its stack."""
    middle = practions.stack_merge_archive_action(
        _stack("OPEN", "OPEN", "OPEN", "OPEN"), 2, "episode6/collins"
    )
    assert practions.confirmation(middle, confirm_merges=True) is middle.confirm
    assert practions.confirmation(middle, confirm_merges=False) is middle.confirm
    assert practions.confirmation(middle) is middle.confirm
    # At the top it follows the setting, as every merge does.
    top = practions.stack_merge_archive_action(_stack("OPEN", "OPEN", "OPEN"), 2, "episode6/collins")
    assert practions.confirmation(top, confirm_merges=False) is None
    # And the flag alone never makes a merge ask that carries no question.
    bare = practions.Action(STACK_MERGE_ARCHIVE, "x")
    assert practions.confirmation(bare, confirm_merges=False) is None


def test_the_plain_stack_merge_from_the_middle_is_what_it_was():
    """Merging the lower part of a stack archives nothing and warns of
    nothing: the same question, silenced by the setting like any merge."""
    stack = _above("MERGED", "OPEN", "OPEN", "OPEN", "DRAFT", size=6)
    action = practions.stack_merge_action(stack, 2, "episode6/collins")
    assert action.confirm.heading == "Merge 2 pull requests?"
    assert action.confirm.body == NO_HIDDEN_BODY
    assert action.confirm.label == "Merge" and action.confirm.always is False
    assert practions.confirmation(action, confirm_merges=False) is None


def test_the_right_clicks_archive_row_carries_the_warning_from_the_middle():
    stack = _stack("OPEN", "OPEN", "OPEN", "OPEN")
    (row,) = [
        a for a in practions.alternate_actions(_pr(), True, stack, 2) if a.key == STACK_MERGE_ARCHIVE
    ]
    assert row.confirm.heading == "#55 is not the top of its stack"
    assert row.confirm.always is True
    # No other row of that right-click asks past the setting.
    others = [a for a in practions.alternate_actions(_pr(), True, stack, 2) if a.key != row.key]
    assert len(others) == 2 and all(a.confirm is None or a.confirm.always is False for a in others)


def _plain_archive(pr, stack, index):
    (row,) = [a for a in practions.alternate_actions(pr, True, stack, index) if a.key == MERGE_ARCHIVE]
    return row


@pytest.mark.parametrize(
    "case,pr,stack,index,warning",
    [
        (
            "the bottom of its stack, two open above",
            _pr(),
            _stack("OPEN", "OPEN", "OPEN", first=55),
            0,
            "#56, #57 above it stay open after this merge. " + ARCHIVED_UNMERGED,
        ),
        (
            "everything below merged, one draft above",
            _pr(),
            _stack("MERGED", "MERGED", "OPEN", "DRAFT"),
            2,
            "#56 above it stays open after this merge. " + ARCHIVED_UNMERGED,
        ),
        (
            "no extension, in the middle",
            _pr(),
            _stack("OPEN", "OPEN", "OPEN", "OPEN", extension=False),
            2,
            "#56 above it stays open after this merge. " + ARCHIVED_UNMERGED,
        ),
        (
            "a draft below, open above",
            _pr(),
            _stack("OPEN", "DRAFT", "OPEN", "OPEN"),
            2,
            "#56 above it stays open after this merge. " + ARCHIVED_UNMERGED,
        ),
        (
            "members hidden above only",
            _pr(),
            _above("MERGED", "MERGED", "OPEN", size=5),
            2,
            "2 more pull requests sit above the ones this page shows; it cannot name them. "
            + ARCHIVED_UNMERGED,
        ),
        (
            "behind a held auto-merge",
            _pr(pending=2, auto_merge=True),
            _stack("OPEN", "OPEN", "OPEN", first=55),
            0,
            "#56, #57 above it stay open after this merge. " + ARCHIVED_UNMERGED,
        ),
    ],
)
def test_the_plain_merge_and_archive_warns_off_the_top_of_a_stack_too(case, pr, stack, index, warning):
    """Where the header kept the plain merge, its merge-and-archive lands
    one pull request and archives the session over the rest: the same
    warning as the stack's, then the plain question's own body."""
    assert STACK_MERGE not in _stack_header(pr, stack, index), case
    plain = practions.merge_archive_action(pr)
    row = _plain_archive(pr, stack, index)
    assert row.confirm.heading == "#55 is not the top of its stack", case
    assert row.confirm.body == f"{warning} {plain.confirm.body}", case
    assert row.confirm.label == "Merge & archive anyway", case
    assert row.confirm.always is True and row.confirm.destructive is False, case
    assert (row.label, row.tooltip, row.short) == (plain.label, plain.tooltip, plain.short), case
    # Asked whatever the merges' setting says.
    assert practions.confirmation(row, confirm_merges=False) is row.confirm, case
    assert practions.confirmation(row, confirm_merges=True) is row.confirm, case
    # The merge without the archive beside it warns of nothing.
    others = [a for a in practions.alternate_actions(pr, True, stack, index) if a.key != MERGE_ARCHIVE]
    assert all(a.confirm is None or a.confirm.always is False for a in others), case


@pytest.mark.parametrize(
    "case,stack,index",
    [
        ("in no stack", None, -1),
        ("the top of its stack", _stack("MERGED", "MERGED", "OPEN"), 2),
        ("the top, no extension", _stack("OPEN", "OPEN", "OPEN", extension=False), 2),
        ("only merged and closed above", _stack("MERGED", "MERGED", "OPEN", "CLOSED", "MERGED"), 2),
        ("an index the page could not find", _stack("OPEN", "OPEN", "OPEN", first=55), -1),
        ("an index past the stack", _stack("MERGED", "MERGED", "OPEN"), 7),
    ],
)
def test_the_plain_merge_and_archive_is_what_it_was_at_the_top_and_unstacked(case, stack, index):
    plain = practions.merge_archive_action(_pr())
    row = _plain_archive(_pr(), stack, index)
    assert row == plain, case
    assert practions.confirmation(row, confirm_merges=True) is row.confirm, case
    assert practions.confirmation(row, confirm_merges=False) is None, case


# -- a draft in a stack --------------------------------------------------------


@pytest.mark.parametrize(
    "case,stack,index",
    [
        ("the bottom of its stack", _stack("DRAFT", "OPEN", "OPEN", first=55), 0),
        ("the middle of its stack", _stack("OPEN", "OPEN", "DRAFT", "OPEN"), 2),
        ("the top of its stack", _stack("OPEN", "OPEN", "DRAFT"), 2),
        ("everything below merged", _stack("MERGED", "MERGED", "DRAFT"), 2),
        ("no extension", _stack("OPEN", "OPEN", "DRAFT", extension=False), 2),
        ("members hidden below", _stack("OPEN", "OPEN", "DRAFT", hidden_below=2), 2),
        ("an index the page could not find", _stack("OPEN", "OPEN", "DRAFT"), -1),
    ],
)
def test_a_draft_in_a_stack_is_not_offered_ready_merge_and_archive(case, stack, index):
    """Any draft whose page knows a stack, wherever it sits in it. The
    other shortcuts past "Ready" stay, in their order."""
    draft = _pr(state="DRAFT")
    offered = [a.key for a in practions.alternate_actions(draft, True, stack, index)]
    assert offered == [READY_MERGE, CLOSE], case
    pending = _pr(state="DRAFT", passed=1, pending=2)
    assert [a.key for a in practions.alternate_actions(pending, True, stack, index)] == [
        READY_AUTO_MERGE,
        CLOSE,
    ], case
    # What is left is exactly what a draft in no stack is offered there.
    plain = [a for a in practions.alternate_actions(draft, True) if a.key != READY_MERGE_ARCHIVE]
    assert practions.alternate_actions(draft, True, stack, index) == plain, case
    # The button itself is Ready either way.
    assert _stack_header(draft, stack, index) == [READY], case


def test_a_draft_in_no_stack_keeps_ready_merge_and_archive():
    draft = _pr(state="DRAFT")
    assert [a.key for a in practions.alternate_actions(draft, True)] == [
        READY_MERGE,
        READY_MERGE_ARCHIVE,
        CLOSE,
    ]
    assert [a.key for a in practions.alternate_actions(draft, True, None, -1)] == [
        READY_MERGE,
        READY_MERGE_ARCHIVE,
        CLOSE,
    ]


def test_a_stack_with_no_base_name_still_asks_a_whole_question():
    action = practions.stack_merge_action(_stack("OPEN", "OPEN", base=""), 1, "episode6/collins")
    assert "into the base branch" in action.confirm.body


def test_the_stack_merge_asks_until_the_setting_says_not_to():
    """It confirms as a merge: the confirm_merges setting covers it."""
    action = practions.stack_merge_action(_stack("OPEN", "OPEN"), 1, "episode6/collins")
    assert practions.confirmation(action, confirm_merges=True) is action.confirm
    assert practions.confirmation(action) is action.confirm
    assert practions.confirmation(action, confirm_merges=False) is None
    assert STACK_MERGE in practions.MERGE_LIKE and STACK_MERGE not in practions.MERGES
    assert set(practions.MERGES) < set(practions.MERGE_LIKE)


def test_rebasing_a_stack_is_a_prompt_for_the_session():
    action = practions.stack_rebase_action(_pr())
    assert action.key == STACK_REBASE
    assert action.label == "Rebase stack"
    assert action.prompt == STACK_REBASE_PROMPT.format(number=55)
    assert "PR #55" in action.prompt and "gh stack rebase" in action.prompt
    assert action.confirm is None and action.blocked == ""
    assert practions.stack_rebase_action(_pr(), BLOCKED).blocked == BLOCKED


def test_rebasing_a_stack_never_reaches_gh(gh):
    calls, _serve = gh
    assert perform(STACK_REBASE, _pr()) is not None
    assert calls == []


CONFLICT = (
    "Merging #11, #12 into main via squash...\n"
    "✗ merge failed: Pull request cannot be merged because it has a merge conflict.\n"
    "Stack merges are atomic, so nothing was merged."
)


class _Gh:
    """A stubbed gh under `prstatus.subprocess.run`: every run recorded with
    its keywords and what its cwd held, the stack merge answered as staged."""

    def __init__(self) -> None:
        self.runs: list[tuple[list[str], dict]] = []
        self.cwds: list[tuple[bool, list[str]]] = []
        self.repo = {"squashMergeAllowed": True}
        self.merge: object = subprocess.CompletedProcess([], 0, stdout="", stderr="")

    def run(self, argv, **kw):
        self.runs.append((argv, kw))
        if argv[1:3] == ["repo", "view"]:
            return subprocess.CompletedProcess([], 0, stdout=json.dumps(self.repo), stderr="")
        cwd = kw.get("cwd")
        self.cwds.append((os.path.isdir(cwd), os.listdir(cwd)) if cwd else (False, []))
        if isinstance(self.merge, BaseException):
            raise self.merge
        return self.merge

    @property
    def merges(self) -> list[tuple[list[str], dict]]:
        return [(argv, kw) for argv, kw in self.runs if argv[1:3] == ["stack", "merge"]]


@pytest.fixture
def stack_gh(monkeypatch):
    """Never a real gh: the subprocess, the PATH lookup and the extension
    check are all stubbed."""
    gh = _Gh()
    monkeypatch.setattr(prstatus.shutil, "which", lambda _: "/usr/bin/gh")
    monkeypatch.setattr(prstatus.subprocess, "run", gh.run)
    monkeypatch.setattr(prstack, "extension_installed", lambda: True)
    monkeypatch.delenv("GH_REPO", raising=False)
    return gh


def test_a_stack_merge_runs_pinned_to_the_urls_repository(stack_gh):
    """The number, the repository and the host all come off the URL, never
    off the record's fields, which nothing checked against it."""
    stack_gh.repo = {"squashMergeAllowed": False, "mergeCommitAllowed": True}
    pr = _pr(number=999, repository="someone/else")
    assert perform(STACK_MERGE, pr) is None
    ((argv, kwargs),) = stack_gh.merges
    assert argv == ["/usr/bin/gh", "stack", "merge", "55", "--yes", "--merge"]
    assert kwargs["env"]["GH_REPO"] == "github.com/episode6/collins"
    assert kwargs["input"] == ""
    assert kwargs["timeout"] == 180
    assert "shell" not in kwargs
    assert "GH_REPO" not in os.environ


def test_the_archive_merge_is_the_stack_merge_as_far_as_gh_is_concerned(stack_gh):
    """The archive is the app's, after this came back None: gh is run the
    very same way, pin, directory, stdin and bound included."""
    assert perform(STACK_MERGE, _pr()) is None
    assert perform(STACK_MERGE_ARCHIVE, _pr()) is None
    (plain_argv, plain), (argv, kwargs) = stack_gh.merges
    assert argv == plain_argv == ["/usr/bin/gh", "stack", "merge", "55", "--yes", "--squash"]
    assert kwargs["env"]["GH_REPO"] == plain["env"]["GH_REPO"] == "github.com/episode6/collins"
    assert kwargs["input"] == "" and kwargs["timeout"] == 180
    assert stack_gh.cwds == [(True, []), (True, [])]
    assert not os.path.exists(kwargs["cwd"]) and kwargs["cwd"] != plain["cwd"]
    assert kwargs["env"]["GIT_CEILING_DIRECTORIES"] == os.path.realpath(os.path.dirname(kwargs["cwd"]))
    assert "GH_REPO" not in os.environ


def test_a_refused_archive_merge_comes_back_as_the_refusal(stack_gh):
    stack_gh.merge = subprocess.CompletedProcess([], 3, stdout="", stderr=CONFLICT + "\n")
    assert perform(STACK_MERGE_ARCHIVE, _pr()) == CONFLICT


def test_a_stack_merge_names_the_urls_own_host(stack_gh):
    pr = _pr(url="https://ghe.example.com/owner/name/pull/7")
    assert perform(STACK_MERGE, pr) is None
    ((argv, kwargs),) = stack_gh.merges
    assert argv[3] == "7"
    assert kwargs["env"]["GH_REPO"] == "ghe.example.com/owner/name"


def test_a_stack_merge_overrules_an_inherited_gh_repo(stack_gh, monkeypatch):
    monkeypatch.setenv("GH_REPO", "someone/else")
    monkeypatch.setenv("GH_HOST", "other.example.com")
    assert perform(STACK_MERGE, _pr()) is None
    ((_argv, kwargs),) = stack_gh.merges
    assert kwargs["env"]["GH_REPO"] == "github.com/episode6/collins"
    assert os.environ["GH_REPO"] == "someone/else"


def test_a_stack_merge_runs_in_an_empty_directory_of_its_own(stack_gh):
    """Not the service's cwd, which may be a checkout: there the extension
    writes lock files into its .git and waits on a session's rebase."""
    assert perform(STACK_MERGE, _pr()) is None
    ((_argv, kwargs),) = stack_gh.merges
    cwd = kwargs["cwd"]
    assert stack_gh.cwds == [(True, [])]  # there, and empty, while gh ran
    assert not os.path.exists(cwd)  # and gone afterwards
    assert os.path.basename(cwd).startswith("collins-gh-")
    ceiling = kwargs["env"]["GIT_CEILING_DIRECTORIES"]
    assert ceiling == os.path.realpath(os.path.dirname(cwd))
    assert os.path.realpath(cwd) != os.path.realpath(os.getcwd())


def test_a_stack_merge_that_cant_make_its_directory_says_so(stack_gh, monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("no space left on device")

    monkeypatch.setattr(practions.tempfile, "TemporaryDirectory", refuse)
    assert perform(STACK_MERGE, _pr()) == "Collins couldn't run gh."
    assert stack_gh.merges == []


def test_a_refused_stack_merge_comes_back_in_ghs_own_words(stack_gh):
    """The extension's lines as they are, its mark and progress line
    included: nobody promised to keep that output, so nothing parses it."""
    stack_gh.merge = subprocess.CompletedProcess([], 3, stdout="", stderr=CONFLICT + "\n")
    assert perform(STACK_MERGE, _pr()) == CONFLICT


def test_a_stack_merge_that_runs_out_of_time_says_it_may_still_land(stack_gh):
    stack_gh.merge = subprocess.TimeoutExpired("gh", 180)
    message = perform(STACK_MERGE, _pr())
    assert message == (
        "The stack merge did not finish within 3 minutes. GitHub may still complete it."
    )


def test_a_stack_merge_without_the_extension_says_how_to_get_it(stack_gh, monkeypatch):
    monkeypatch.setattr(prstack, "extension_installed", lambda: False)
    message = perform(STACK_MERGE, _pr())
    assert message == (
        "Merging a stack needs the gh stack extension: gh extension install github/gh-stack"
    )
    assert stack_gh.runs == []


def test_a_stack_merge_on_a_url_that_isnt_a_pr_runs_nothing(stack_gh, monkeypatch):
    asked = []
    monkeypatch.setattr(prstack, "extension_installed", lambda: asked.append(1) or True)
    assert perform(STACK_MERGE, _pr(url="--version")) is not None
    assert perform(STACK_MERGE, _pr(url="https://github.com/o/r/issues/9")) is not None
    assert stack_gh.runs == [] and asked == []


def test_a_stack_merge_on_a_number_no_pr_has_runs_nothing(stack_gh):
    """`int()` raises on a number thousands of digits long; `perform` never
    does."""
    url = "https://github.com/o/r/pull/" + "9" * 5000
    assert "doesn't look like a pull request" in perform(STACK_MERGE, _pr(url=url))
    assert stack_gh.runs == []


def test_the_client_waits_longer_than_gh_may_run():
    assert practions.STACK_MERGE_CALL_TIMEOUT_S > practions._STACK_MERGE_TIMEOUT_S
    assert practions.STACK_MERGE_CALL_TIMEOUT_S == 210
