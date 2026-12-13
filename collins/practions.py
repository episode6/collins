# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What Collins can *do* to a pull request, and the `gh` calls that do it.

prstatus reads a PR; this decides what is worth offering to change about one
and carries it out. Both halves live here rather than beside the widgets so
they stay testable without a Gtk namespace (CI installs PyGObject but no GTK),
and so the footer's chips and the sidebar's menu can't drift apart on what a
PR offers.

Which actions a PR offers is a question about its state, and the answer is
deliberately narrow: a draft is asked to come out of draft, an open PR is
merged now or told to merge itself when its checks go green (and one already
told to is offered the way back out of it), and anything the
repository's own Claude workflow can be asked for goes through a comment
(`@claude review`) rather than an API Collins would have to hold a token for —
and only while Claude isn't the one who commented last on code that hasn't
moved since, as a review it has already given isn't one to ask for again.

The same answers dress three more surfaces, all on the native PR page.
`header_actions` is the handful of them that change the pull request itself,
which the page draws as buttons on its view switcher's row rather than burying
a merge two clicks deep. `repair_action` is the other one: whatever single
prompt would clear what is blocking the merge, drawn under the page's Checks
list where those blockers are enumerated. Both speak in the actions' `short`
wording, which is all a button has room to say.

`alternate_actions` is the third: what a right-click on that button offers
*instead* of what it says. The button is the one course Collins recommends,
and the things it deliberately doesn't recommend live behind it — closing
a pull request rather than landing it, landing one whose session is then
done with (MERGE_ARCHIVE, the merge plus the archive of the session that
opened it, which is the app's own business and happens only once the merge
really lands), and, on a draft, skipping straight from "Ready" to landed
(the READY_MERGES, the ready and the merge as one pick). All are one press
away from the button that already means "finish with this PR", and none
belongs on the row itself: a Close beside a Merge is an accident waiting for
a stray click.

Five of them aren't about GitHub at all: FIX_CI, REBASE, FIX_ALL, COMMENTS and
NEW_PR send a prompt to the session that opened the PR and let the agent do the
work.
All need a session sitting at an empty prompt, and NEW_PR needs uncommitted
work to open a pull request *for* — neither is a property of the PR, so the
caller answers both.
A session that can't take a prompt right now doesn't take the action away with
it, though: it comes back `blocked`, for the menu to show greyed out with the
reason on it. What a PR offers is a question about the PR, and a badge saying
"someone is waiting on a reply" over a menu with nothing about comments in it
is the app disagreeing with itself.
Note that nothing here opens the PR's page: the menu carries its own "Open on
GitHub" row ahead of these actions, built beside the widgets (prmenu) because
opening a browser is Gtk's business and this module stays importable without
one — and a right-click on the chip or the list row goes straight there too.

Two more belong to the stack a pull request is in (see prstack), and both
need the `gh stack` extension on the service's machine. STACK_MERGE lands every
open pull request of the stack up to a chosen one in a single all-or-nothing
`gh stack merge`: the rail's popovers offer it per node, and it takes the
page's own button over where an open pull request sits below the page's (a
plain merge there would land the page's PR in the branch under it, not in the
base), or where the stack reaches further down than the page was shown, since
one may sit there. Behind that button the merge-and-archive is the stack's too
(STACK_MERGE_ARCHIVE: the stack merge, then the session archived once it has
landed), in place of the plain one; from a pull request that is not the top
of its stack that one warns of what stays open above, and asks even with the
merges' dialog turned off; the plain merge-and-archive of a stacked pull
request does the same. A draft in a stack is offered no
ready-merge-and-archive at all. STACK_REBASE is a prompt like REBASE:
rebasing rewrites local branches and can stop on a conflict, which is the
session's work.

Every call out is `gh`, off the main thread, and reports back as "worked" or a
sentence explaining why not (see prstatus.gh_run) — nothing here raises at the
UI.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace

from . import prstack, prstatus
from .i18n import _
from .prdetail import THREAD_ID
from .prstatus import PullRequest, gh_json, gh_run, repository_for

# The actions themselves. Menu order is the order they are built in.
READY = "ready"
MERGE = "merge"
AUTO_MERGE = "auto-merge"
# Call auto-merge off again. Stands exactly where the merge offer would have
# been — a PR GitHub is already holding has no second merge to ask for, so the
# one thing left to say about landing it is "don't".
DISABLE_AUTO_MERGE = "disable-auto-merge"
# The merge again, with the session that opened the PR archived behind it.
# Never in the PR list's menu and never a button: only the page's alternates
# (`alternate_actions`), since archiving is about a session and that menu is
# opened from the session the page is docked in. `perform` merges and stops
# there — the archive is the app's, and waits on this having worked.
MERGE_ARCHIVE = "merge-archive"
# The draft's shortcuts past its own button: out of draft and landed, as one
# pick. GitHub refuses to merge (or hold) a draft, so each is two gh calls in
# a fixed order — ready first, and a ready that failed stops the whole thing
# there. Alternates only, behind the "Ready" button: the button recommends the
# one step that is a draft's to take, and skipping straight to the end isn't a
# recommendation. Which of the two landings is offered follows the checks
# exactly as an open PR's button does (`_landing_action`): the merge itself
# when they are green, auto-merge while they aren't in.
READY_MERGE = "ready-merge"
READY_AUTO_MERGE = "ready-auto-merge"
# And the archive behind it, as MERGE_ARCHIVE's draft twin: only ever beside
# the ready-merge that happens now, and the archive is likewise the app's,
# waiting on `perform` having worked.
READY_MERGE_ARCHIVE = "ready-merge-archive"
# Close without merging. Alternates only, for the same reason: it is the one
# thing a PR offers that undoes the work rather than landing it.
CLOSE = "close"
REBASE = "rebase"
REVIEW = "review"
FIX_CI = "fix-ci"
COMMENTS = "comments"
NEW_PR = "new-pr"
# Both merge blockers at once, as one prompt. Never in the menu — which keeps
# offering the two separately, since a menu has room for both rows — only on
# the page's Checks list, where one button is the whole offer (`repair_action`).
FIX_ALL = "fix-all"
# The stack's two (see prstack). STACK_MERGE is `gh stack merge <n>`: every
# open pull request of the stack up to and including that one, into the
# stack's base, all or nothing. STACK_REBASE never reaches `perform`: it is a
# prompt, like REBASE.
STACK_MERGE = "stack-merge"
STACK_REBASE = "stack-rebase"
# The stack merge with the session that opened the PR archived behind it:
# MERGE_ARCHIVE's twin for a stacked pull request, and like it alternates
# only (the right-click of a "Merge stack" button), the same `gh stack merge`
# as far as GitHub is concerned, the archive the app's and after it.
STACK_MERGE_ARCHIVE = "stack-merge-archive"

# What the prompt-sending actions type into the session. Read by the agent
# CLI, not by a person, so they stay in English (and untranslated) whatever the
# app's language is. Three of them name their PR: a session can have opened
# several, and a bare "the ci error(s)" would leave the agent to guess whose.
CI_PROMPT = "Address the ci error(s) on PR #{number}"
REBASE_PROMPT = "rebase PR #{number} and resolve the conflicts"
# Failures first, the rebase after: fixing CI is a commit on the branch, and
# asking for it on the far side of a rebase is asking for the same work twice.
FIX_ALL_PROMPT = (
    "Address the ci error(s) on PR #{number}, then rebase it and resolve the conflicts"
)
COMMENTS_PROMPT = "Address unresolved comments on PR #{number}"
NEW_PR_PROMPT = "Open a pull request for your changes"
STACK_REBASE_PROMPT = (
    "Rebase the stack that PR #{number} is in with `gh stack rebase`, "
    "resolve any conflicts, and push it with `gh stack push`"
)
# What asking for a review looks like on the PR: the mention the
# `anthropics/claude-code-action` workflow triggers on. A repository without
# that workflow gets a comment and nothing else, which is why the item says
# "ask" rather than promising a review.
REVIEW_COMMENT = "@claude review"

# gh won't pick a merge method for us off a terminal, and a repository that
# forbids the method we name refuses the merge — so the repository is asked
# what it allows, and the first of these it says yes to is used.
_MERGE_METHODS = (
    ("squashMergeAllowed", "--squash"),
    ("mergeCommitAllowed", "--merge"),
    ("rebaseMergeAllowed", "--rebase"),
)
_DEFAULT_MERGE_METHOD = "--squash"  # GitHub's own default for a new repository

# How long `gh stack merge` may run. GitHub does the merge asynchronously and
# the extension polls it about once a second: one measured 7 to 8 s, and a
# merge queue or a long span is slower.
_STACK_MERGE_TIMEOUT_S = 180
# What a client waits for pr.action's reply to a stack merge: gh's own bound,
# the two short gh calls in front of it, and a margin. The link's default
# (10 s) would report a failure for a merge that then lands.
STACK_MERGE_CALL_TIMEOUT_S = _STACK_MERGE_TIMEOUT_S + 30

# The states in which a PR is still something you can act on. Public because
# the composer (prview) asks it too: review verdicts are only offered while a
# PR is one of these — GitHub refuses an approval on a merged pull request.
LIVE = ("OPEN", "DRAFT")


@dataclass(frozen=True)
class Confirm:
    """The dialog an action puts up before it goes ahead.

    *destructive* dresses the confirming button as a warning rather than as
    the suggested course (see dialogs.confirm_dialog). Merging isn't a loss,
    however final it is; closing a pull request unmerged is the one action
    here that throws work away, so it is the one that asks in red.

    Carried on the action either way — whether it is actually put up is
    `confirmation`'s answer, since the merges' dialog can be turned off.

    *always* is a merge's question that is asked even then: one that warns
    of something the merge itself is not, which a preference about merging
    never covered (see `stack_merge_archive_action`, from the middle of a
    stack).
    """

    heading: str
    body: str
    label: str
    destructive: bool = False
    always: bool = False


@dataclass(frozen=True)
class Action:
    """One item in a PR's menu: what it says, and what picking it means.

    An action with a *prompt* is one the agent carries out rather than `gh`:
    picking it types that text into the session and sends it. Carrying the
    text on the action is what keeps the menu from having to know which of
    them is which (see prmenu._on_action_clicked).

    *blocked* is why picking it wouldn't work right now — an empty string when
    it would. The menu shows a blocked action as an unpressable row carrying
    that sentence, rather than leaving it out: an offer that comes and goes
    with what a terminal happens to be showing is one nobody can find twice.

    *short* is the same action in a word or two, for the `header_actions`
    buttons that sit on the PR page's switcher row: a menu row has a line to
    explain itself in, a button beside a view switcher has none to spare, and
    what the full label was saying is on the tooltip either way. Empty where
    the label is already short enough to be a button.
    """

    key: str
    label: str
    tooltip: str = ""
    confirm: Confirm | None = None
    prompt: str = ""
    blocked: str = ""
    short: str = ""


# The ways of landing a pull request: now, when GitHub says the checks are
# done, and now-with-the-session-put-away — plus the draft's three, which are
# the same landings with the ready in front. What the confirm_merges setting
# is about — see `confirmation` — and what wears the merge green, both on the
# button (prview's _ActionBar) and, through the class below, in the dialog it
# asks through.
MERGES = (
    MERGE,
    AUTO_MERGE,
    MERGE_ARCHIVE,
    READY_MERGE,
    READY_AUTO_MERGE,
    READY_MERGE_ARCHIVE,
)
# The subset that starts with `gh pr ready` — what `perform` dispatches on.
READY_MERGES = (READY_MERGE, READY_AUTO_MERGE, READY_MERGE_ARCHIVE)
# What `perform` runs through `gh stack merge` instead: the stack's merge,
# and the same with the archive behind it.
STACK_MERGES = (STACK_MERGE, STACK_MERGE_ARCHIVE)
# What the app archives a session after, once the merge has landed (see
# prview._ActionBar._landed): of either kind.
MERGE_ARCHIVES = (MERGE_ARCHIVE, READY_MERGE_ARCHIVE, STACK_MERGE_ARCHIVE)
# Everything that confirms as a merge and wears the merge green: the plain
# ones and the stack's. MERGES stays what `perform` runs through
# `gh pr merge`, and what a stacked page says the landing place of
# (`_lands_below`).
MERGE_LIKE = (*MERGES, *STACK_MERGES)
# The CSS class a merge's confirmation dialog wears, which paints its
# confirming button in the same GitHub green the button that opened it is drawn
# in (see app.py's _SCHEME_CSS). Named here, beside the keys that ask for it, so
# both askers — the chips' menu and the PR page — dress the question the same
# way.
MERGE_CONFIRM_CSS = "pr-merge-confirm"


def confirmation(action: Action, confirm_merges: bool = True) -> Confirm | None:
    """The dialog to put up before *action* runs, or None to just run it.

    What every surface offering an action asks, rather than reading
    `Action.confirm` itself: the merges ask by default and stop asking when
    the setting is turned off, and one answer to "does this one ask?" keeps
    the page's button and the menus' rows agreeing about it.

    Only the merges follow the setting. Closing a pull request unmerged is the
    one action here that ends it by throwing the work away rather than landing
    it, and a preference about merging isn't consent to that. Nor is it
    consent to what a `Confirm.always` question warns of: that one is put up
    whatever the setting says.
    """
    confirm = action.confirm
    if action.key in MERGE_LIKE and not confirm_merges:
        return confirm if confirm is not None and confirm.always else None
    return confirm


def checks_green(pr: PullRequest) -> bool:
    """Whether *pr*'s checks have all run and all passed.

    What decides between merging now and asking GitHub to merge when the
    checks are done. A PR whose status hasn't been fetched at all is treated
    as not green: auto-merge is the safe half of that guess, since it waits
    for a verdict Collins doesn't have.

    A repository with no checks configured reports zeroes, which is green —
    there is nothing to wait for.
    """
    if pr.passed is None and pr.failed is None and pr.pending is None:
        return False
    return not pr.failed and not pr.pending


def actions_for(
    pr: PullRequest,
    prompt_block: str = "",
    has_changes: Callable[[], bool] = lambda: False,
) -> list[Action]:
    """The menu for *pr*: every action that makes sense for the state it is in.

    Two of the three arguments are about the session rather than the PR.
    *prompt_block* is why a prompt can't be sent to it right now — no tab open,
    or an input that isn't empty (see Provider.takes_prompt) — and the empty
    string when one can. It doesn't decide *whether* the prompt-sending actions
    are offered, only whether they are pressable: they are carried on the
    actions themselves as `blocked`, and the menu greys those rows out with the
    reason. *has_changes* is whether the session's working tree has uncommitted
    work in it, asked as a callable rather than a value because answering costs
    a `git status` (see gitinfo.has_changes) and only one PR state can use the
    answer.

    Everything here needs a state, and an unfetched PR (no gh, no network) has
    none: better an empty list than a "Merge" that was never going to work.
    Empty is fine for the menu — it puts its own "Open on GitHub" row ahead of
    whatever this returns, so even a PR with nothing left to do opens onto a
    menu that does something.
    """
    actions: list[Action] = []
    if pr.state == "DRAFT":
        actions.append(ready_action(pr))
    elif pr.state == "OPEN" and not pr.conflicting:
        # A conflicting PR gets no merge item at all: merging now would only
        # come back with GitHub's refusal, and auto-merge can't be enabled on
        # a branch GitHub can't merge. The rebase action below stands where
        # the merge would have — resolving is what makes merging offerable.
        actions.append(_landing_action(pr))
    if pr.state in LIVE and pr.conflicting:
        actions.append(rebase_action(pr, prompt_block))
    if pr.state in LIVE:
        if not pr.claude_had_the_last_word:
            # Not offered when Claude wrote the newest comment and nothing has
            # been pushed since: it has already been asked and has already
            # answered, so a second `@claude review` posted directly under its
            # own review is the one item in this menu that would visibly repeat
            # itself. A reply from anyone else — ours included — puts the offer
            # back, and so does a commit: a review of code that has since
            # changed is exactly the one worth asking for again.
            actions.append(review_action(pr))
        if pr.failed:
            actions.append(fix_ci_action(pr, prompt_block))
        if pr.awaiting_reply:
            # Offered whenever someone else has the last word, not only when
            # the chip badges it — answering a reviewer doesn't wait on CI.
            comments_prompt = COMMENTS_PROMPT.format(number=pr.number)
            actions.append(
                Action(
                    COMMENTS,
                    _("Address unresolved comments"),
                    _("Send “{prompt}” to this session").format(prompt=comments_prompt),
                    prompt=comments_prompt,
                    blocked=prompt_block,
                )
            )
    elif pr.merged and has_changes():
        # The PR landed and the tree has moved on since: the work in it is
        # what the next pull request is for, so the offer is to open that one.
        # Asked last, after the cheap condition, because it is the one that
        # costs a subprocess — and unlike the three above it stays a condition
        # rather than a blocked row: uncommitted work is a fact about the tree,
        # not about whether the session can be typed into, and there is nothing
        # to offer to open a pull request for without it.
        actions.append(
            Action(
                NEW_PR,
                # "Open *a* pull request", not "Open pull request": the latter
                # is already a msgid, and it is prstatus' name for the state a
                # PR is *in* (translated as an adjective — "Offener Pull
                # Request"). One msgid can't be both, and this one is a verb.
                _("Open a pull request"),
                _("Send “{prompt}” to this session").format(prompt=NEW_PR_PROMPT),
                prompt=NEW_PR_PROMPT,
                blocked=prompt_block,
            )
        )
    return actions


def header_actions(
    pr: PullRequest, stack: prstack.PrStack | None = None, index: int = -1
) -> list[Action]:
    """The state-changing actions the PR page puts beside its view switcher.

    `actions_for`'s first item, and only that: the action that moves the pull
    request itself along — out of draft, or into the base branch. Everything
    else the menu offers is either a prompt for the session or a comment,
    which is what the page's composer is for.

    One at a time, always: a draft is asked to come out of draft, and an open
    PR is offered the single merge that fits the state its checks are in —
    auto-merge while they are still running, the merge itself once they are
    green, and the way back out of auto-merge once GitHub is already holding
    the PR. The same answer the menu gives, drawn as a button, so the page and
    the menu can't recommend different things about the same PR; and since it
    is the one Collins recommends, it is the one that wears the accent.

    *stack* and *index* are the stack the page's PR is in and its place in
    it (`prstack.index_of`), when the page knows one. Where the merge would
    be offered and an open pull request sits below this one, or members of
    the stack are hidden below the ones the page was given and one may, the
    one action is the stack merge instead (`_stack_takes_the_button`): a
    plain `gh pr merge` on a stacked PR lands it in the branch below it,
    which is not what a merge button on that page should do. Everything
    else is as without a stack; the menus never pass one.
    """
    if pr.state == "DRAFT":
        return [ready_action(pr)]
    if pr.state == "OPEN" and not pr.conflicting:
        # Same gate as the menu's: GitHub refuses a merge on a branch it can't
        # merge, and a draft can't be auto-merged either.
        if stack is not None and _stack_takes_the_button(stack, index):
            return [stack_merge_action(stack, index, pr.repository or "")]
        return [_landing_action(pr)]
    return []


def _stack_takes_the_button(stack: prstack.PrStack, index: int) -> bool:
    """Whether the page's merge button is the stack merge, for a PR at
    *index* of *stack* that is otherwise offered a merge.

    The extension is there to run it, the merge up to here could run
    (`prstack.mergeable_through`: this entry open, no draft or closed one
    among the entries below it), and at least one pull request below is
    still open. With only merged ones below, this PR is the bottom of what
    is left and the plain merge is the right one: GitHub has retargeted it
    to the base.

    Members hidden below the rail (`PrStack.hidden_below`) count as "may be
    open", whatever the shown entries below say: the page cannot see them,
    the stack merge is right whether or not one is open (with none, it
    lands this PR's span in the base, as the plain merge would), and the
    plain merge is right only if none is.
    """
    return (
        stack.extension
        and index >= 0
        and prstack.mergeable_through(stack, index)
        and (
            stack.hidden_below > 0
            or any(entry.state == "OPEN" for entry in stack.entries[:index])
        )
    )


def _landing_action(pr: PullRequest) -> Action:
    """The one thing left to say about landing *pr*, for an open PR that can.

    Three states, one offer: GitHub is already holding it, so the offer is to
    call that off; its checks aren't in yet, so the offer is to have GitHub
    land it when they are; or they are green, so the offer is the merge itself.
    Written once and read by both the menu and the page's button, which is what
    keeps the two from disagreeing about the same pull request.
    """
    if pr.auto_merging:
        return disable_auto_merge_action(pr)
    return merge_action(pr, auto=not checks_green(pr))


def alternate_actions(
    pr: PullRequest,
    can_archive: bool = False,
    stack: prstack.PrStack | None = None,
    index: int = -1,
) -> list[Action]:
    """The other courses `header_actions`' button deliberately doesn't take.

    What the PR page hangs off a right-click on that button: the actions worth
    having a click away but not worth a button of their own, because the button
    says the one thing Collins recommends and these two are the ways of *not*
    doing it — merging and being done with the session behind it, or closing
    the pull request unmerged.

    A pull request GitHub is already holding gets one more: the immediate merge
    itself, which its button has stopped offering (see `_landing_action`).
    Waiting for the checks is the course Collins recommends there — it is the
    one that was asked for — but "land it now" must stay reachable without
    turning auto-merge off first and pressing merge afterwards.

    A draft gets the shortcut past its own button: its "Ready" recommends the
    one step that is a draft's to take, and behind it lives ready-and-landed
    as one pick (READY_MERGES) — the merge when the checks are green,
    auto-merge while they aren't, and neither on a conflicting branch, whose
    merge GitHub would refuse ready or not. A draft whose page knows a stack
    (*stack* is not None, whatever else is true of it) keeps those and loses
    the archive form, "Mark ready, merge & archive session": any draft in a
    stack, the bottom one included. "Knows" is the word: until the page's
    first detail has landed, and for as long as the stack question goes
    unanswered, *stack* is None and the row is offered as for any draft.

    "Merge and archive" is only ever offered beside a merge that happens now.
    On auto-merge there is nothing to wait for in the app — GitHub lands the PR
    minutes or hours later, on its own — and a session archived now would be
    archived on a promise rather than on a merge. *can_archive* is the caller's
    answer to "is there a session here to archive at all?" (see
    prmenu.ActionHost.archive): the PR page docked beside a session has one, a
    chip's menu is answering for a PR whose page isn't open, and the record
    behind a sidebar row may have no tab at all.

    Closing is offered for as long as there is something to close — every state
    but merged and closed, which is exactly `LIVE`. An unfetched PR offers
    nothing, as everywhere else here: a Close that was never going to work is
    worse than a menu with one row in it.

    Where the stack merge has taken the button (*stack* and *index* as
    `header_actions` takes them), what the button would have said without a
    stack leads the list: the plain merge, auto-merge or the way out of it,
    one right-click away. The rest is worked out from that plain button, as
    for a PR in no stack, but for the archive: there "Merge and archive
    session" is the stack's (`stack_merge_archive_action`), in the plain
    one's place and never beside it, since the plain one would archive the
    session on a merge into the branch below. It is offered whatever the
    page's own checks say: the stack merge on the button is itself a merge
    that happens now. Every plain merge in that list says where it lands
    (`_lands_below`): beside a button reading "Merge stack", a "Merge" that
    named no destination would read as the same merge without the stack.

    Either archive row warns of open pull requests above the page's
    (`_not_the_top`): the stack's, and the plain "Merge and archive
    session" of a stacked pull request whose button stayed the plain merge
    (the bottom of what is left of its stack, no `gh stack` extension, a
    draft or closed one below), whenever *stack* and a real *index* are
    handed in. Every merge-and-archive a stacked page offers is one of
    the two (there is none on auto-merge, and none on a stacked draft), so
    none archives a session over the open part of its stack unasked. The
    merges without an archive never warn.
    """
    actions: list[Action] = []
    plain = header_actions(pr)
    keys = {action.key for action in plain}
    stacked = stack is not None and any(
        action.key == STACK_MERGE for action in header_actions(pr, stack, index)
    )
    if stacked:
        actions.extend(plain)
    if DISABLE_AUTO_MERGE in keys:
        actions.append(merge_action(pr, auto=False))
    if stacked:
        # The archive behind a "Merge stack" button follows that button's
        # merge, not the plain one's.
        if can_archive:
            actions.append(stack_merge_archive_action(stack, index, pr.repository or ""))
    elif can_archive and (keys & {MERGE, DISABLE_AUTO_MERGE}):
        # Beside either merge-now: the button's own when the checks are
        # green, or the alternate just added when GitHub is holding the PR
        # instead. On a page that knows its place in a stack, it warns of
        # what the merge leaves open above, as the stack's own does.
        archive = merge_archive_action(pr)
        if stack is not None and 0 <= index < len(stack.entries):
            archive = _not_the_top(archive, stack, index)
        actions.append(archive)
    if READY in keys and not pr.conflicting:
        green = checks_green(pr)
        actions.append(ready_merge_action(pr, auto=not green))
        # Same rule as above: only beside the landing that happens now. And
        # never for a draft in a stack, wherever it sits in it: the merge
        # behind it is a plain one, and the session is the stack's.
        if can_archive and green and stack is None:
            actions.append(ready_merge_archive_action(pr))
    if pr.state in LIVE:
        actions.append(close_action(pr))
    if stacked:
        actions = [_lands_below(action, stack, index) for action in actions]
    return actions


def _lands_below(action: Action, stack: prstack.PrStack, index: int) -> Action:
    """*action* as the right-click of a "Merge stack" button offers it: a
    plain merge of a stacked pull request, which GitHub lands in the branch
    of the pull request below it and not in the stack's base. Its tooltip
    and its question say so, naming the one below; anything that is not a
    merge is returned as it is.

    The pull request below is the nearest open one among the stack's
    entries: `header_actions` only hands the button over where everything
    shown below is open or merged, and GitHub retargets a PR past the
    merged ones under it. Where none of them is open, the button was handed
    over for the members hidden below the rail (`PrStack.hidden_below`),
    one of which may be: the words then say "may", and name no number.
    """
    if action.key not in MERGES:
        return action
    below = next(
        (entry for entry in reversed(stack.entries[:index]) if entry.state == "OPEN"), None
    )
    base = stack.base or _("the base branch")
    if below is not None:
        tooltip = _("Lands in the branch of #{number} below it, not in {base}").format(
            number=below.number, base=base
        )
        note = _(
            "This pull request is stacked on #{number}: this merges it into "
            "that pull request's branch, not into {base}."
        ).format(number=below.number, base=base)
    elif stack.hidden_below > 0:
        tooltip = _(
            "May land in the branch of a pull request below it, not in {base}"
        ).format(base=base)
        note = _(
            "This stack reaches further down than this page shows: if a pull "
            "request below this one is still open, this merges into that pull "
            "request's branch, not into {base}."
        ).format(base=base)
    else:
        return action
    confirm = action.confirm
    if confirm is not None:
        confirm = replace(confirm, body=f"{note} {confirm.body}")
    return replace(action, tooltip=f"{action.tooltip}\n{tooltip}", confirm=confirm)


def repair_action(pr: PullRequest, prompt_block: str = "") -> Action | None:
    """The one prompt that would clear what is blocking *pr*'s merge, or None.

    What the PR page hangs under its Checks list — the one place on the page
    where the merge blockers are enumerated, and so the place to offer doing
    something about them. Which of the two blockers a PR has decides the
    wording: failed checks ask to be fixed, a conflicting branch asks to be
    rebased, and a PR carrying both gets a single button asking for both in
    one prompt rather than two the user would have to press in the right
    order (see FIX_ALL_PROMPT).

    A conflict alone counts, even with every check green: the page lists it
    as a failed check of its own (see prdetail's synthetic row), and a red row
    in that list with nothing offered under it is the page pointing at a
    problem and shrugging.

    None where there is nothing to repair, and on any settled PR: what CI said
    on the way into a merged pull request is history, and there is no branch
    left to rebase. *prompt_block* rides back as `blocked` exactly as it does
    on the menu's rows — the offer stays put and the button greys out with the
    reason on it, rather than coming and going with what a terminal happens to
    be showing.
    """
    if pr.state not in LIVE:
        return None
    if pr.failed and pr.conflicting:
        prompt = FIX_ALL_PROMPT.format(number=pr.number)
        return Action(
            FIX_ALL,
            _("Fix errors & resolve conflicts"),
            _("Send “{prompt}” to this session").format(prompt=prompt),
            prompt=prompt,
            blocked=prompt_block,
        )
    if pr.conflicting:
        return rebase_action(pr, prompt_block)
    if pr.failed:
        return fix_ci_action(pr, prompt_block)
    return None


def fix_ci_action(pr: PullRequest, prompt_block: str = "") -> Action:
    """Ask the session to fix whatever *pr*'s checks are failing on."""
    prompt = CI_PROMPT.format(number=pr.number)
    return Action(
        FIX_CI,
        _("Address the CI errors"),
        _("Send “{prompt}” to this session").format(prompt=prompt),
        prompt=prompt,
        blocked=prompt_block,
        short=_("Fix errors"),
    )


def rebase_action(pr: PullRequest, prompt_block: str = "") -> Action:
    """Ask the session to rebase *pr* onto its base and resolve the conflicts."""
    prompt = REBASE_PROMPT.format(number=pr.number)
    return Action(
        REBASE,
        _("Rebase / resolve conflicts"),
        _("Send “{prompt}” to this session").format(prompt=prompt),
        prompt=prompt,
        blocked=prompt_block,
        short=_("Resolve conflicts"),
    )


def stack_merge_action(stack: prstack.PrStack, index: int, repository: str) -> Action:
    """Merge *stack* up to and including its entry *index*, all or nothing.

    Build it only where `prstack.mergeable_through(stack, index)` is True.
    It asks like the merges do, and stops asking with them (`confirmation`
    reads MERGE_LIKE), and the question says what the merge lands
    (`_stack_merge_heading`, `_stack_merge_body`): the pull requests of
    `prstack.merge_span` by number, and, where members of the stack sit
    below the ones the page was given, that more may land and how many
    there are.

    The pull request the merge is asked *for* is not carried: whoever runs
    the action hands `perform` the entry's PullRequest, as for every other
    action. *repository* is ``owner/name``, for the tooltip's slug.
    """
    return Action(
        STACK_MERGE,
        _("Merge stack"),
        _("Merge the stack up to {slug} into {base}").format(
            slug=_stack_slug(stack, index, repository), base=_stack_base(stack)
        ),
        Confirm(
            _stack_merge_heading(stack, index, archive=False),
            _stack_merge_body(stack, index),
            _("Merge"),
        ),
    )


def stack_merge_archive_action(
    stack: prstack.PrStack, index: int, repository: str
) -> Action:
    """`stack_merge_action`, then archive the session that opened the PR.

    What "Merge and archive session" is behind a "Merge stack" button (see
    `alternate_actions`): the same `gh stack merge` and the same question,
    with the archive said in it. The halves keep `merge_archive_action`'s
    order and its rule: `perform` only merges, and the archive is the app's,
    run once that has come back without an error. A stack merge GitHub
    refused (a conflict, a draft below, branch protection) merged nothing
    and archives nothing.

    From a pull request that is not the top of its stack the question is
    another one (`_not_the_top`, `_above_warning`): the merge stops at this entry, the ones
    above it stay open, and the session that as a rule opened them too is
    put away. It says so, names the ones it can, and is asked even with
    the merges' dialog turned off (`Confirm.always`): that setting is about
    merging, and this is about archiving over open work. The plain stack
    merge from the same place archives nothing and asks as ever.
    """
    body = (
        _stack_merge_body(stack, index)
        + " "
        + _(
            "The session is archived once the merge lands — you can bring it "
            "back with Undo, or from “Show archived”."
        )
    )
    return _not_the_top(
        Action(
            STACK_MERGE_ARCHIVE,
            _("Merge stack and archive session"),
            _("Merge the stack up to {slug} into {base}, then archive this session").format(
                slug=_stack_slug(stack, index, repository), base=_stack_base(stack)
            ),
            Confirm(
                _stack_merge_heading(stack, index, archive=True), body, _("Merge & archive")
            ),
            short=_("Merge & archive"),
        ),
        stack,
        index,
    )


def _not_the_top(action: Action, stack: prstack.PrStack, index: int) -> Action:
    """A merge-and-archive *action* as a page at *index* of *stack* asks it:
    itself at the top of the stack, and from anywhere else with its
    question turned into the warning (`_above_warning`): a heading that
    says the pull request is not the top, what stays open above, then the
    action's own body, a button that says "anyway", and `Confirm.always`.

    One place for both archives a stacked page offers, the stack's and the
    plain one (`alternate_actions`), so the two ask in the same words.
    """
    confirm = action.confirm
    warning = _above_warning(stack, index)
    if confirm is None or not warning:
        return action
    return replace(
        action,
        confirm=replace(
            confirm,
            heading=_("#{number} is not the top of its stack").format(
                number=stack.entries[index].number
            ),
            body=f"{warning} {confirm.body}",
            label=_("Merge & archive anyway"),
            always=True,
        ),
    )


def _above_warning(stack: prstack.PrStack, index: int) -> str:
    """What a merge up to entry *index* leaves open above it, for the
    archive's question; "" at the top of the stack.

    Not the top is an open or draft pull request among the shown entries
    above (`prstack.open_above`: merged and closed ones are nothing left
    open), or members above the ones the page was given
    (`prstack.hidden_above`), whose states it cannot see and one of which
    may be open. The shown ones are named; the hidden ones are counted and
    no number is made up for them. One string per count, there being no
    plural forms here.

    `hidden_above` is everything not shown that is not below, so an entry
    a gate dropped from the middle of the stack is counted there too
    (nothing says where it was). A pull request that really is the top of
    such a stack is told it is not: a reply GitHub does not send, and the
    wrong answer in the safe direction, one question too many.
    """
    above = prstack.open_above(stack, index)
    hidden = prstack.hidden_above(stack)
    if not above and hidden <= 0:
        return ""
    sentences: list[str] = []
    if len(above) == 1:
        sentences.append(
            _("#{number} above it stays open after this merge.").format(number=above[0].number)
        )
    elif above:
        sentences.append(
            _("{numbers} above it stay open after this merge.").format(
                numbers=", ".join(f"#{entry.number}" for entry in above)
            )
        )
    if hidden == 1:
        sentences.append(
            _("1 more pull request sits above the ones this page shows; it cannot name it.")
        )
    elif hidden > 1:
        sentences.append(
            _(
                "{n} more pull requests sit above the ones this page shows; it cannot name them."
            ).format(n=hidden)
        )
    sentences.append(_("The session is archived with the rest of the stack unmerged."))
    return " ".join(sentences)


def _stack_base(stack: prstack.PrStack) -> str:
    return stack.base or _("the base branch")


def _stack_slug(stack: prstack.PrStack, index: int, repository: str) -> str:
    number = stack.entries[index].number
    return f"{repository}#{number}" if repository else f"#{number}"


def _stack_merge_heading(stack: prstack.PrStack, index: int, archive: bool) -> str:
    """A stack merge's question, in a line. It counts the pull requests only
    where the page can: with members hidden below the ones it was given,
    how many land is GitHub's to know, and the heading names where the
    merge stops instead. A span of one gets a heading of its own, there
    being no plural form to pick here."""
    if stack.hidden_below > 0:
        heading = (
            _("Merge the stack up to #{number} and archive this session?")
            if archive
            else _("Merge the stack up to #{number}?")
        )
        return heading.format(number=stack.entries[index].number)
    span = prstack.merge_span(stack, index)
    if len(span) == 1:
        heading = (
            _("Merge #{number} into {base} and archive this session?")
            if archive
            else _("Merge #{number} into {base}?")
        )
        return heading.format(number=span[0].number, base=_stack_base(stack))
    heading = (
        _("Merge {n} pull requests and archive this session?")
        if archive
        else _("Merge {n} pull requests?")
    )
    return heading.format(n=len(span))


def _stack_merge_body(stack: prstack.PrStack, index: int) -> str:
    """What a stack merge up to entry *index* lands, for its question.

    `prstack.merge_span` by number: the whole of it when the page was given
    the stack down to its bottom. When it was not (`hidden_below`), the
    merge also lands whichever of the members below are still open, and
    the page knows neither their numbers nor their states: the sentence
    widens to "every open pull request lower in the stack", and a second
    one says how many sit there, claiming nothing else about them (they
    may all be merged already). One string per count, there being no
    plural forms here.
    """
    numbers = ", ".join(f"#{entry.number}" for entry in prstack.merge_span(stack, index))
    base = _stack_base(stack)
    if stack.hidden_below <= 0:
        return _(
            "Merges {numbers} into {base} in one all-or-nothing operation, "
            "using the repository's merge method. GitHub applies branch "
            "protection when the merge runs."
        ).format(numbers=numbers, base=base)
    if stack.hidden_below == 1:
        more = _("1 more pull request sits below the ones this page shows; it cannot name it.")
    else:
        more = _(
            "{n} more pull requests sit below the ones this page shows; it cannot name them."
        ).format(n=stack.hidden_below)
    return " ".join(
        (
            _(
                "Merges {numbers} and every open pull request lower in the stack "
                "into {base} in one all-or-nothing operation, using the "
                "repository's merge method."
            ).format(numbers=numbers, base=base),
            more,
            _("GitHub applies branch protection when the merge runs."),
        )
    )


def stack_rebase_action(pr: PullRequest, prompt_block: str = "") -> Action:
    """Ask the session to rebase the stack *pr* is in, and push it.

    A prompt, like `rebase_action`: `gh stack rebase` rewrites local branches
    and can stop on a conflict, which is work for the session that has the
    checkout. Any PR of the stack names it."""
    prompt = STACK_REBASE_PROMPT.format(number=pr.number)
    return Action(
        STACK_REBASE,
        _("Rebase stack"),
        _("Send “{prompt}” to this session").format(prompt=prompt),
        prompt=prompt,
        blocked=prompt_block,
    )


def ready_action(pr: PullRequest) -> Action:
    """Take *pr* out of draft. No confirmation: a draft marked ready by
    mistake goes straight back to being one."""
    return Action(
        READY,
        _("Mark ready for review"),
        _("Take {slug} out of draft").format(slug=pr.slug),
        short=_("Ready"),
    )


def review_action(pr: PullRequest) -> Action:
    """Ask the repository's Claude workflow for a review of *pr*, by saying
    so in a comment — the only surface such a review has."""
    return Action(
        REVIEW,
        _("Ask Claude for a review"),
        _("Comment “{comment}” on {slug}").format(comment=REVIEW_COMMENT, slug=pr.slug),
    )


def merge_action(pr: PullRequest, auto: bool) -> Action:
    """Merge *pr* now, or when its checks say so — both ask before they go
    ahead.

    Merging is the one thing in this menu that can't be taken back and that
    everybody watching the repository sees, and auto-merge is the same act on
    a delay, so neither happens on a single stray click — unless the
    confirm_merges setting says the asking is in the way (see
    `confirmation`). The immediate merge's question says which of the two
    situations it is being asked in: the checks are in and green, or they
    aren't — the second is a real thing to offer (a branch with no required
    checks merges fine), but not one to ask about in the first one's words.
    """
    if auto:
        return Action(
            AUTO_MERGE,
            _("Merge when checks pass"),
            _("Turn on auto-merge for {slug}").format(slug=pr.slug),
            Confirm(
                _("Merge {slug} when its checks pass?").format(slug=pr.slug),
                _(
                    "GitHub merges it as soon as every required check has passed. "
                    "You can still cancel auto-merge on the pull request page."
                ),
                _("Enable auto-merge"),
            ),
            short=_("Auto-Merge"),
        )
    return Action(
        MERGE,
        _("Merge pull request"),
        _("Merge {slug} now").format(slug=pr.slug),
        Confirm(_("Merge {slug}?").format(slug=pr.slug), _merge_body(pr), _("Merge")),
        short=_("Merge"),
    )


def disable_auto_merge_action(pr: PullRequest) -> Action:
    """Tell GitHub to stop waiting to merge *pr* by itself.

    No confirmation, unlike the merges it stands in for: nothing lands and
    nothing is thrown away — the pull request goes back to sitting where it
    was, and the same button offers auto-merge again on the next fetch. It is
    the undo, so it wears neither the merge green nor the accent (see prview's
    _ActionBar).
    """
    return Action(
        DISABLE_AUTO_MERGE,
        _("Disable auto-merge"),
        _("Stop GitHub from merging {slug} when its checks pass").format(slug=pr.slug),
        short=_("Disable Auto-Merge"),
    )


def _merge_body(pr: PullRequest) -> str:
    """What an immediate merge's question says about where *pr*'s checks got
    to. A branch with no required checks merges fine, so merging past
    unfinished ones is a real thing to offer — just not one to ask about in
    the all-clear's words."""
    if checks_green(pr):
        return _("Its checks have passed. This merges the pull request on GitHub now.")
    return _(
        "Its checks haven't all passed. This merges the pull request on GitHub "
        "now, if the repository lets it."
    )


def merge_archive_action(pr: PullRequest) -> Action:
    """Merge *pr* now, then archive the session that opened it.

    The end of a piece of work as one action: the pull request lands and the
    session that produced it leaves the sidebar. The two halves are strictly
    ordered and the caller keeps that order — `perform` only merges, and the
    archive is the app's own, run once this has come back without an error.
    A merge GitHub refused leaves the session exactly where it was, which is
    the whole point of not archiving first.
    """
    return Action(
        MERGE_ARCHIVE,
        _("Merge and archive session"),
        _("Merge {slug} now, then archive this session").format(slug=pr.slug),
        Confirm(
            _("Merge {slug} and archive this session?").format(slug=pr.slug),
            _merge_body(pr)
            + " "
            + _(
                "The session is archived once the merge lands — you can bring it "
                "back with Undo, or from “Show archived”."
            ),
            _("Merge & archive"),
        ),
        short=_("Merge & archive"),
    )


def ready_merge_action(pr: PullRequest, auto: bool) -> Action:
    """Take *pr* out of draft and land it, as one pick.

    The draft's shortcut past its own button (see `alternate_actions`): two gh
    calls in a fixed order, the ready first, because GitHub refuses to merge —
    or to hold — a draft. Which landing follows is *auto*'s answer, exactly as
    `merge_action`'s: the merge itself when the caller found the checks green,
    auto-merge while they aren't in. Both ask first with the merges' own
    dialog, its body saying the ready comes first — the merge is the half that
    can't be taken back, and the question must own up to the whole of it.
    """
    if auto:
        return Action(
            READY_AUTO_MERGE,
            _("Mark ready & merge when checks pass"),
            _("Take {slug} out of draft, then turn on auto-merge").format(slug=pr.slug),
            Confirm(
                _("Mark {slug} ready and merge it when its checks pass?").format(
                    slug=pr.slug
                ),
                _ready_first_body(
                    _(
                        "GitHub merges it as soon as every required check has "
                        "passed. You can still cancel auto-merge on the pull "
                        "request page."
                    )
                ),
                _("Ready & auto-merge"),
            ),
            short=_("Ready & Auto-Merge"),
        )
    return Action(
        READY_MERGE,
        _("Mark ready & merge"),
        _("Take {slug} out of draft, then merge it now").format(slug=pr.slug),
        Confirm(
            _("Mark {slug} ready and merge it?").format(slug=pr.slug),
            _ready_first_body(_merge_body(pr)),
            _("Ready & merge"),
        ),
        short=_("Ready & Merge"),
    )


def ready_merge_archive_action(pr: PullRequest) -> Action:
    """Take *pr* out of draft, merge it, then archive the session behind it.

    MERGE_ARCHIVE with the ready in front: the whole end of a piece of work
    from a draft, as one pick. The halves keep their strict order — `perform`
    readies and merges and stops there, and the archive is the app's own, run
    once that has come back without an error. A ready or a merge GitHub
    refused leaves the session exactly where it was.
    """
    return Action(
        READY_MERGE_ARCHIVE,
        _("Mark ready, merge & archive session"),
        _("Take {slug} out of draft, merge it now, then archive this session").format(
            slug=pr.slug
        ),
        Confirm(
            _("Mark {slug} ready, merge it and archive this session?").format(
                slug=pr.slug
            ),
            _ready_first_body(_merge_body(pr))
            + " "
            + _(
                "The session is archived once the merge lands — you can bring it "
                "back with Undo, or from “Show archived”."
            ),
            _("Ready, merge & archive"),
        ),
        short=_("Ready, merge & archive"),
    )


def _ready_first_body(merge_body: str) -> str:
    """What the ready-merges' dialogs say happens: the ready, then whichever
    landing *merge_body* describes — the order `perform` keeps."""
    return _("The pull request is marked ready for review first.") + " " + merge_body


def close_action(pr: PullRequest) -> Action:
    """Close *pr* without merging it.

    The one action here that ends a pull request by throwing its work away
    rather than landing it, so it asks in red (see Confirm.destructive) — and
    says in the asking that GitHub keeps the branch and the conversation, since
    "close" reads as "delete" to anyone who hasn't reopened one before.
    """
    return Action(
        CLOSE,
        _("Close pull request"),
        _("Close {slug} without merging").format(slug=pr.slug),
        Confirm(
            _("Close {slug}?").format(slug=pr.slug),
            _(
                "The pull request is closed without merging. Its branch and its "
                "comments stay, and it can be reopened on GitHub."
            ),
            _("Close"),
            destructive=True,
        ),
        short=_("Close"),
    )


def perform(key: str, pr: PullRequest) -> str | None:
    """Carry out action *key* on *pr*. None when it worked, else why it didn't.

    Only the actions that talk to GitHub land here; the ones carrying a prompt
    are the caller's, since sending one never leaves the app.

    Never call on the main thread — every branch waits on `gh`.
    """
    repository = repository_for(pr.url)
    if repository is None:  # not a PR page: never hand it to a subprocess
        return _("{url} doesn't look like a pull request.").format(url=pr.url)
    if key == READY:
        return _run(["pr", "ready", pr.url])
    if key in MERGES:
        # The ready-merges are two calls in a fixed order: GitHub refuses to
        # merge (or hold) a draft, so it comes out of draft first — and a
        # ready that failed stops the whole thing there, the draft untouched.
        if key in READY_MERGES:
            error = _run(["pr", "ready", pr.url])
            if error:
                return error
        # The archive-merges are the plain merge as far as GitHub is
        # concerned; the archive that follows is the app's, and only happens
        # if this returns None (see merge_archive_action).
        args = ["pr", "merge", pr.url, merge_method(repository)]
        if key in (AUTO_MERGE, READY_AUTO_MERGE):
            args.append("--auto")
        return _run(args)
    if key == DISABLE_AUTO_MERGE:
        # No merge method here: this cancels the request rather than making
        # one, and gh refuses the two flags together.
        return _run(["pr", "merge", pr.url, "--disable-auto"])
    if key == CLOSE:
        return _run(["pr", "close", pr.url])
    if key == REVIEW:
        return _run(["pr", "comment", pr.url, "--body", REVIEW_COMMENT])
    if key in STACK_MERGES:
        # The archive-merge is the stack merge as far as GitHub is
        # concerned, as above: the archive is the app's, and only happens
        # if this returns None.
        return _stack_merge(pr.url, repository)
    return _("Collins doesn't know how to do that.")  # unreachable; never a crash


def _stack_merge(url: str, repository: str) -> str | None:
    """`gh stack merge` up to the pull request at *url*, which `perform` has
    already held to `_FETCHABLE`. None when it worked, else why it didn't.

    Everything gh is told comes off the URL: the number (never a record's
    `number` field, which nothing checks against its URL), the repository
    and the host. The command names its pull request by number, not by URL,
    so which repository that number is in has to be said some other way,
    and gh's own way of working it out (a ``GH_REPO``, a remote marked by
    `gh repo set-default`, ``upstream`` before ``origin``) is not Collins'.
    So:

    - ``GH_REPO``, host-qualified, is the one thing that decides it. It
      beats every remote and an inherited ``GH_REPO`` or ``GH_HOST``.
    - The cwd is an empty temporary directory, never the service's own
      (a checkout, when the service runs out of one). Inside a checkout the
      extension writes lock files into its `.git` and gives up after five
      seconds when a session's `gh stack rebase` holds them; outside one it
      writes nothing, takes no lock, and needs none (the merge changes
      nothing local).
    - ``GIT_CEILING_DIRECTORIES`` keeps that true wherever the temporary
      directory is, a ``TMPDIR`` inside a checkout included.
    - An empty pipe on stdin: with stdout and stderr captured, gh has no
      terminal on any stream whatever started the service, and `--yes`
      answers its one question.

    gh's complaint comes back as it is (`gh_run` strips and caps it): the
    extension's own lines, its mark and progress line included. Nobody
    promised to keep that output, so it is not parsed.
    """
    if not prstack.extension_installed():
        return _(
            "Merging a stack needs the gh stack extension: "
            "gh extension install github/gh-stack"
        )
    try:
        pr = prstatus.parse_pr_url(url)
    except ValueError:  # a number too long for int(): no pull request's
        pr = None
    host = prstatus._HOST.match(url)
    if pr is None or host is None:  # perform's gate already said otherwise
        return _("{url} doesn't look like a pull request.").format(url=url)
    method = merge_method(repository)
    try:
        with tempfile.TemporaryDirectory(
            prefix="collins-gh-", ignore_cleanup_errors=True
        ) as scratch:
            ok, message = gh_run(
                ["stack", "merge", str(pr.number), "--yes", method],
                stdin="",
                cwd=scratch,
                timeout=_STACK_MERGE_TIMEOUT_S,
                env={
                    "GH_REPO": f"{host.group(1)}/{repository}",
                    "GIT_CEILING_DIRECTORIES": os.path.dirname(os.path.realpath(scratch)),
                },
                timeout_message=_(
                    "The stack merge did not finish within {minutes} minutes. "
                    "GitHub may still complete it."
                ).format(minutes=_STACK_MERGE_TIMEOUT_S // 60),
            )
    except OSError:  # no temporary directory to run it in
        return _("Collins couldn't run gh.")
    return None if ok else message


# The composer's two review verdicts (see prview): named rather than gh flags
# so a widget never builds argv, and so a typo'd verdict is refused here
# instead of handed to a subprocess.
APPROVE = "approve"
REQUEST_CHANGES = "request-changes"
_VERDICT_FLAGS = {APPROVE: "--approve", REQUEST_CHANGES: "--request-changes"}


def comment(pr: PullRequest, body: str) -> str | None:
    """Post *body* on *pr* as an issue comment. None when it worked, else why not.

    The body is free text typed in the app, so it travels to gh as stdin
    (``--body-file -``), never as an argv entry — the shape of a command must
    not depend on what somebody wrote in a text box. Never call on the main
    thread.
    """
    return _refused(pr) or _run(["pr", "comment", pr.url, "--body-file", "-"], stdin=body)


def review(pr: PullRequest, verdict: str, body: str = "") -> str | None:
    """Submit a review of *pr*: APPROVE or REQUEST_CHANGES, with *body* if any.

    None when it worked, else why not. The body rides stdin exactly as
    `comment`'s does; without one the flag goes alone — which GitHub accepts
    for an approval and refuses for requested changes, so the composer only
    offers the latter over a written comment. Never call on the main thread.
    """
    flag = _VERDICT_FLAGS.get(verdict)
    if flag is None:
        return _("Collins doesn't know how to do that.")
    args = ["pr", "review", pr.url, flag]
    if body:
        args += ["--body-file", "-"]
    return _refused(pr) or _run(args, stdin=body or None)


# The review-thread mutations (see prdetail.PrThread for where the ids come
# from). GraphQL because that is the only surface threads exist on; variables
# rather than string-building, like prdetail's query, so nothing typed or
# fetched is ever spliced into mutation text.
_REPLY_MUTATION = """\
mutation($threadId: ID!, $body: String!) {
  addPullRequestReviewThreadReply(
    input: {pullRequestReviewThreadId: $threadId, body: $body}
  ) { comment { id } }
}
"""
_RESOLVE_MUTATION = """\
mutation($threadId: ID!) {
  resolveReviewThread(input: {threadId: $threadId}) { thread { id } }
}
"""
_UNRESOLVE_MUTATION = """\
mutation($threadId: ID!) {
  unresolveReviewThread(input: {threadId: $threadId}) { thread { id } }
}
"""


def reply_in_thread(pr: PullRequest, thread_id: str, body: str) -> str | None:
    """Post *body* as a reply in review thread *thread_id* on *pr*.

    None when it worked, else why not. The body travels as ``-F body=@-`` —
    gh reading the variable's value off stdin — so free text never becomes
    an argv entry, exactly as `comment`'s does. Never call on the main
    thread.
    """
    refusal = _refused(pr) or _bad_thread(thread_id)
    if refusal:
        return refusal
    return _run(
        [
            "api", "graphql",
            "-f", f"query={_REPLY_MUTATION}",
            "-f", f"threadId={thread_id}",
            "-F", "body=@-",
        ],
        stdin=body,
    )


def set_thread_resolved(pr: PullRequest, thread_id: str, resolved: bool) -> str | None:
    """Mark review thread *thread_id* on *pr* resolved, or unresolved.

    None when it worked, else why not. Never call on the main thread.
    """
    refusal = _refused(pr) or _bad_thread(thread_id)
    if refusal:
        return refusal
    mutation = _RESOLVE_MUTATION if resolved else _UNRESOLVE_MUTATION
    return _run(
        ["api", "graphql", "-f", f"query={mutation}", "-f", f"threadId={thread_id}"]
    )


def _bad_thread(thread_id: str) -> str | None:
    """Why *thread_id* must not reach a subprocess — the ids the mutations
    take came from a GraphQL reply, and only what still looks like one may
    go back out (see prdetail.THREAD_ID)."""
    if not isinstance(thread_id, str) or not THREAD_ID.match(thread_id):
        return _("Collins doesn't know how to do that.")
    return None


def _refused(pr: PullRequest) -> str | None:
    """Why *pr* must not reach a subprocess at all — the gate `perform` opens
    with, for the write calls that don't need the repository name back."""
    if repository_for(pr.url) is None:
        return _("{url} doesn't look like a pull request.").format(url=pr.url)
    return None


def merge_method(repository: str) -> str:
    """The gh flag naming a merge method *repository* actually allows.

    One extra round trip per merge, and worth it: naming a method the
    repository has turned off fails the merge outright, and which methods are
    on is a per-repository setting Collins has no other way to know. If the
    question can't be answered, squash is assumed — GitHub's own default, and
    the method the repositories this is written for use.
    """
    fields = ",".join(field for field, _flag in _MERGE_METHODS)
    data = gh_json(["repo", "view", repository, "--json", fields])
    if not isinstance(data, dict):
        return _DEFAULT_MERGE_METHOD
    for field, flag in _MERGE_METHODS:
        if data.get(field) is True:
            return flag
    return _DEFAULT_MERGE_METHOD


def _run(args: list[str], stdin: str | None = None) -> str | None:
    ok, message = gh_run(args, stdin=stdin)
    return None if ok else message
