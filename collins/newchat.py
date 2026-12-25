# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The new-chat screen's bookkeeping: draft ids, records and labels.

A session Collins starts fresh no longer opens straight onto the agent's
console. It opens onto a *new-chat screen* -- the project's icon and name
over the native composer, with a checkbox for the worktree launch and a
picker for the model -- and only the first prompt's Send spawns the CLI
(see newchatview.NewChatView and TerminalTab.begin_session). Until then
the tab is a draft: nothing is running, so closing it loses nothing *as
long as what was written is kept* -- and it is, here. A draft that holds
text, or has a terminal open in its dock, is written to state.json under a
``draft-`` id, listed in the sidebar under its project, and comes back the
same way a session does.

The rules -- what makes a tab worth keeping, what a record has to look
like to be trusted back off disk, what a sidebar row calls a draft -- are
pure functions of the data, so they live here where CI's GTK-free tests
can reach them.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid

DRAFT_PREFIX = "draft-"

# A record's mark, True or not there: its text was last written from the web
# interface, and no window has shown it on a screen since. Set by the web's own
# saves (service/webdrafts.py) and taken off every record a client writes, so a
# window that shows a draft clears it by writing the record back
# (`seen_draft`), and the service knows what it may drop with no copy made
# (`webdrafts.before_client_write`).
WEB_MARK = "web"

# How much of a draft's first line a sidebar row shows. Rows ellipsize on
# their own; this is the cap on what is handed to them, so a pasted wall of
# text doesn't become the row's tooltip in full either.
_LABEL_CHARS = 80


def new_draft_id() -> str:
    """A fresh draft id. Distinct from session ids (the CLI's UUIDs) and the
    window's ``placeholder-N`` ids by its prefix, so everything that files
    things by id can tell a draft apart."""
    return f"{DRAFT_PREFIX}{uuid.uuid4().hex}"


def is_draft_id(value: object) -> bool:
    return isinstance(value, str) and value.startswith(DRAFT_PREFIX) and len(value) > len(DRAFT_PREFIX)


def draft_worthy(text: str, has_panel_pages: bool) -> bool:
    """Whether a new-chat tab has anything in it worth keeping.

    Text is the obvious half: a prompt half-written is the user's own
    writing. A dock with pages in it is the other: a shell opened beside
    the screen (Ctrl+J) is work in progress too -- something was run, or
    is about to be -- and the tab that holds it should come back with it.
    Whitespace alone is an emptied box, not a draft (see
    composerkeys.stashable_draft).
    """
    return bool(text.strip()) or bool(has_panel_pages)


def draft_record(
    cwd: str,
    provider: str,
    text: str,
    worktree: bool | None,
    layout: dict | None,
    created: float,
    model: str = "",
    effort: str = "",
    sandbox: bool | None = None,
) -> dict:
    """The persisted shape of a draft (see valid_draft for the contract).

    *worktree* is the checkbox as the user left it, or None when it was
    never touched -- an untouched box keeps following the project's default,
    which may change before the draft is picked up again; *sandbox* is the
    Sandboxed box on the same terms, kept even while no box is shown (see
    NewChatView.set_sandbox_choice). *model* is the picker's choice, ""
    while it stands on the CLI's default -- which, likewise, is read afresh
    when the draft comes back rather than kept; *effort* is the effort
    picker's, on the same terms.
    """
    record = {
        "cwd": cwd,
        "provider": provider,
        "text": text,
        "created": float(created),
    }
    if worktree is not None:
        record["worktree"] = bool(worktree)
    if sandbox is not None:
        record["sandbox"] = bool(sandbox)
    if model:
        record["model"] = model
    if effort:
        record["effort"] = effort
    if layout:
        record["layout"] = layout
    return record


def valid_draft(record: object) -> dict | None:
    """The trustworthy copy of a draft record read back off disk, or None.

    Persisted state is untrusted input (state.py's rule): a record missing
    its directory, or with the wrong shape in any slot, is dropped rather
    than half-restored. Optional slots are copied only when well-formed.
    """
    if not isinstance(record, dict):
        return None
    cwd = record.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return None
    text = record.get("text")
    provider = record.get("provider")
    created = record.get("created")
    clean = {
        "cwd": cwd,
        "provider": provider if isinstance(provider, str) and provider else "claude",
        "text": text if isinstance(text, str) else "",
        "created": float(created) if isinstance(created, (int, float)) else 0.0,
    }
    worktree = record.get("worktree")
    if isinstance(worktree, bool):
        clean["worktree"] = worktree
    sandbox = record.get("sandbox")
    if isinstance(sandbox, bool):
        clean["sandbox"] = sandbox
    model = record.get("model")
    if isinstance(model, str) and model.strip():
        clean["model"] = model.strip()
    effort = record.get("effort")
    if isinstance(effort, str) and effort.strip():
        clean["effort"] = effort.strip()
    layout = record.get("layout")
    if isinstance(layout, dict) and layout:
        clean["layout"] = layout
    if record.get(WEB_MARK) is True:
        clean[WEB_MARK] = True
    return clean


def seen_draft(record: dict) -> dict:
    """*record* without the web's mark."""
    return {key: value for key, value in record.items() if key != WEB_MARK}


def draft_content(record: object) -> list:
    """What a person edits of a draft: its text, model, effort, worktree and
    sandbox. Not in it: when it was made, its folder, the dock beside it and
    the web's mark, so a window that shows a draft, or moves a panel, has not
    changed it."""
    clean = valid_draft(record) or {}
    return [
        clean.get("text", ""),
        clean.get("model", ""),
        clean.get("effort", ""),
        clean.get("worktree"),
        clean.get("sandbox"),
    ]


def draft_fingerprint(record: object) -> str:
    """`draft_content` as a page of the web can hand it back: what it last saw
    of a draft, or wrote."""
    return hashlib.sha256(json.dumps(draft_content(record), separators=(",", ":")).encode()).hexdigest()


def screen_is_stale(now: list, stated: list | None, existing: object) -> bool:
    """Whether a window's screen has nothing of its own to write: what is on it
    (*now*, a `draft_content`) is what it last *stated*, by restoring a record
    or writing one, and the draft has other content by now (*existing*, None for
    one that is gone). Somebody else wrote it since, or started it, and the
    screen would put an older text over theirs. One that never stated anything
    (None) is always written."""
    if stated is None or now != stated:
        return False
    return existing is None or draft_content(existing) != stated


def draft_label(text: str, fallback: str) -> str:
    """What a sidebar row calls a draft: its first line with something on
    it, whitespace collapsed and capped, or *fallback* for a draft with no
    text (one kept for the terminal in its dock)."""
    for line in text.splitlines():
        words = re.sub(r"\s+", " ", line).strip()
        if words:
            if len(words) > _LABEL_CHARS:
                return words[: _LABEL_CHARS - 1].rstrip() + "…"
            return words
    return fallback


def effective_worktree(choice: bool | None, project_default: bool, is_git: bool) -> bool:
    """Whether a draft launches with the worktree flag: the checkbox as the
    user left it, else the project's default -- and never outside a git
    checkout, where the flag has no meaning (the window's rule, see
    MainWindow._worktree_for_new_session)."""
    if not is_git:
        return False
    return project_default if choice is None else bool(choice)


def worktree_wish(ticked: bool, is_git: bool | None) -> bool:
    """What the screen's Send says about the worktree box: ticked, and not
    in a directory known to be no checkout. *is_git* None is "the service
    has not answered yet" (`checkouts.ask`): the box is still hidden then,
    but it starts on the project's default (or a restored draft's choice),
    and reading a hidden box as unticked would launch a default-on project
    without its worktree for a Send that beat the answer. The wish is
    held to the answer by the window (`TerminalTab.when_checkout_known`,
    `send_outcome`), so a wish in what turns out to be no checkout still
    launches plain."""
    return bool(ticked) and is_git is not False


# What a Send does once the checkout question is settled (`send_outcome`).
SEND_WORKTREE = "worktree"
SEND_PLAIN = "plain"
SEND_REFUSED = "refused"


def send_outcome(wish: bool, answer: bool | None) -> str:
    """What the window does with a Send: *wish* is the screen's worktree
    flag (`worktree_wish`) and *answer* the service's word on the
    directory (`checkouts.ask_answer`: True, False, or None for "could
    not ask"). No wish launches plain and needs no answer. A wish in a
    checkout launches in a worktree; a wish in what is known to be no
    checkout launches plain (the flag has no meaning there); a wish the
    service could not answer is **refused**: nothing launches, the screen
    and the draft stay, because a session started outside the worktree
    the user asked for edits the checkout it was meant to protect."""
    if not wish:
        return SEND_PLAIN
    if answer is None:
        return SEND_REFUSED
    return SEND_WORKTREE if answer else SEND_PLAIN


def send_goes_on(held: bool, tab_alive: bool) -> bool:
    """Whether a held Send's answer still launches anything: only while
    the page is still held by this window (a detach, a close or a
    hand-over to another window calls the hold off) and its tab is still
    in a window."""
    return bool(held) and bool(tab_alive)


def worktree_draft_choice(ticked: bool, touched: bool, is_git: bool | None) -> bool | None:
    """What a draft record keeps of the worktree box: the user's explicit
    choice, None while the box follows the project's default and None
    where the directory is known to be no checkout (no box at all). A
    choice restored before the service's answer (*is_git* None) is kept
    through the wait, as the Sandboxed box keeps its own."""
    if is_git is False or not touched:
        return None
    return bool(ticked)


def effective_sandbox(choice: bool | None, project_default: bool, available: bool) -> bool:
    """Whether a draft launches inside a sandbox: the Sandboxed box as the
    user left it, else the project's default -- and never where no box can
    be built (sandboxplan.available), where the choice has no meaning and
    the box isn't shown (the window's rule, see
    MainWindow._sandbox_for_new_session)."""
    if not available:
        return False
    return project_default if choice is None else bool(choice)
