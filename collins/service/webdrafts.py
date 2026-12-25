# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""New-session drafts written on a phone (`~/specs/collins/mobile-web.md`
§3.8a): where the text of each save goes, and what a window's write of a draft
may not drop.

The drafts are the window's own (`newchat`, `AppState.new_chat_drafts`), so two
sides write them, and what they hold is the user's own writing. **Text that was
accepted is never dropped without a copy of it that the user will find**, and
the ordinary road, written on the phone and then opened, edited and sent in a
window, makes no copy. Every rule for that is one of two pure functions here:

- `decide`: a save from the web is never refused for a conflict. It is applied,
  or it goes to a draft of its own, and the page is told which.
- `before_client_write`: a client's write, or removal, of a record that carries
  the web's mark (`newchat.WEB_MARK`: nobody has shown it on a screen) keeps the
  text as a separate draft first, unless the new text begins with it.

What a page saw of a draft is a fingerprint (`newchat.draft_fingerprint`), which
the page hands back as `base`. A page's own two saves can cross on the way
(the one sent as the page is hidden, beside one still in flight) and a reply can
get lost, which `base` cannot tell from a second writer: `Desk` remembers, per
served page, where its last save went (`_Page`), in memory. After a restart
`base` alone decides, and the worst of that is a copy.

GTK-free, and the main loop's. `web` has the requests, `weblaunch` the form.
"""

from __future__ import annotations

import logging
import os
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .. import chats, newchat, panelhistory, webauth
from ..i18n import N_
from ..models import CHATS_GROUP
from ..sessions import project_name_for_cwd

log = logging.getLogger(__name__)

GROUP_DRAFTS_MAX = 50  # in a project, or in Chats: past it nothing new is made
DRAFTS_MAX = 200  # in all, likewise
COPIES_MAX = 400  # in all, where a copy is refused too: refusing one loses text
PAGES_MAX = 200
SAVES_PER_S, SAVES_BURST = 2, 10  # for each device

# What `decide` says is to be done.
SUPERSEDED = "superseded"  # a later save of the same page came first
NOTHING = "nothing"  # no text, and nothing of the page's to take away
NEW = "new"
SAME = "same"
APPLIED = "applied"
REMOVED = "removed"
MOVED = "moved"
COPIED = "copied"

# Why a save did not go where its page thought, as the page is told.
CHANGED = "changed"
GONE = "gone"

TOO_MANY = N_("Too many drafts: delete some first")
NOT_WRITTEN = N_("Collins could not write it down. Its log says why.")
NO_FOLDER = N_("This project has no folder recorded")

# For the person, when a window's write kept a copy.
OVERWRITTEN_MSGID = N_(
    "A draft edited on your phone was changed in Collins. The phone's version is kept as a separate draft."
)
REMOVED_MSGID = N_(
    "A draft was sent or discarded in Collins while it held newer text from your phone. The phone's "
    "version is kept as a separate draft."
)


class Unsaved(Exception):
    """Nothing was written: *status* and *notice*, a msgid and its args."""

    def __init__(self, status: int, notice: tuple[str, dict]) -> None:
        super().__init__(notice[0])
        self.status = status
        self.notice = notice


@dataclass(frozen=True)
class Body:
    """A save as it was sent and found in order: the content, with None for a
    box that is untouched or not on the form, and which draft the page thinks it
    writes, as it last saw it. "" for none."""

    text: str
    model: str = ""
    effort: str = ""
    worktree: bool | None = None
    sandbox: bool | None = None
    draft: str = ""
    base: str = ""

    def content(self, over: dict | None = None) -> list:
        """As `newchat.draft_content` has it. *over* the record it is written
        to: a box this says nothing of keeps what the record holds."""
        worktree, sandbox = self.worktree, self.sandbox
        if over is not None:
            worktree = over.get("worktree") if worktree is None else worktree
            sandbox = over.get("sandbox") if sandbox is None else sandbox
        return [self.text, self.model, self.effort, worktree, sandbox]


@dataclass(frozen=True)
class _Page:
    """Where a page's last accepted save went, and what it wrote. `cwd` is the
    folder of that draft."""

    draft: str
    seq: int
    base: str
    cwd: str = ""


@dataclass(frozen=True)
class Decision:
    action: str
    draft: str = ""  # the draft it is about: none yet for one to be made
    why: str = ""


def decide(
    drafts: Mapping[str, dict],
    body: Body,
    page: _Page | None = None,
    seq: int | None = None,
    folder: str = "",
) -> Decision:
    """Where the save *body* goes. *drafts* are those of the page's own project,
    whose folder is *folder*, or of Chats, which have none. *page* is what is
    remembered of the page that sent it, whose word on where it writes counts
    for less than ours: it may not have heard."""
    if page is not None and seq is not None and seq <= page.seq:
        return Decision(SUPERSEDED, page.draft)
    target, expected = (page.draft, page.base) if page is not None else (body.draft, body.base)
    worthy = newchat.draft_worthy(body.text, False)
    if not target:
        return Decision(NEW if worthy else NOTHING)
    stored = drafts.get(target)
    if stored is not None:
        if newchat.draft_content(stored) == body.content(stored):
            return Decision(SAME, target)
        if newchat.draft_fingerprint(stored) == expected:
            # A window's terminals are kept with the record, text or none.
            keeps = newchat.draft_worthy(body.text, bool(stored.get("layout")))
            return Decision(APPLIED if keeps else REMOVED, target)
    if not worthy:
        return Decision(NOTHING)
    why = GONE if stored is None else CHANGED
    if expected:
        # The copy that `before_client_write` made of this page's text has the
        # folder of the draft. Without it a draft that only reads the same could
        # be written over: a chat's that is gone, after a restart, is not known.
        cwd = stored["cwd"] if stored is not None else (page.cwd if page is not None else "") or folder
        for draft_id, other in drafts.items():
            same = other["cwd"] == cwd and newchat.draft_fingerprint(other) == expected
            if draft_id != target and same:
                return Decision(MOVED, draft_id, why)
    return Decision(COPIED, target, why)


def before_client_write(
    drafts: Mapping[str, dict], entry: str | None, value: object
) -> tuple[object, list[tuple[str, dict, str]]]:
    """What a client's write of the drafts comes to, before it is applied:
    *value* with no mark in it, which is the service's alone to set, and the
    drafts to keep beside it, each an id, a record and what to tell the person.
    *entry* is the draft written, None for all of them at once; *value* None is
    a removal. A write that the state will not take keeps nothing."""
    if entry is not None:
        if value is None:
            written = {entry: None}
        else:
            clean = newchat.valid_draft(value)
            if clean is None or not newchat.is_draft_id(entry):
                return value, []
            value = newchat.seen_draft(clean)
            written = {entry: value}
    else:
        value = {
            draft_id: newchat.seen_draft(clean)
            for draft_id, record in (value or {}).items()
            if newchat.is_draft_id(draft_id) and (clean := newchat.valid_draft(record)) is not None
        }
        written = {draft_id: value.get(draft_id) for draft_id in drafts}
    kept = []
    for draft_id, record in written.items():
        stored = drafts.get(draft_id)
        if stored is None or not stored.get(newchat.WEB_MARK):
            continue
        text = stored["text"]
        if not newchat.draft_worthy(text, False) or (record is not None and record["text"].startswith(text)):
            continue
        copy = {key: slot for key, slot in newchat.seen_draft(stored).items() if key != "layout"}
        told = REMOVED_MSGID if record is None else OVERWRITTEN_MSGID
        kept.append((newchat.new_draft_id(), {**copy, "created": time.time()}, told))
    return value, kept


def group_of(record: dict) -> tuple[str, str]:
    """The group a draft is listed in, as the window has it."""
    cwd = record["cwd"]
    return CHATS_GROUP if chats.is_chat_cwd(cwd) else ("proj", project_name_for_cwd(cwd))


@dataclass(frozen=True)
class Saved:
    """What became of a save: the draft the page writes to now and its
    fingerprint, "" for none, and `copied`, how it came to be another one than
    the page thought ("moved", "changed" or "gone", "" for not). `stale` is a
    save that a later one of its page overtook."""

    draft: str = ""
    base: str = ""
    copied: str = ""
    stale: bool = False

    def reply(self) -> dict:
        """The answer to a script."""
        if self.stale:
            return {"draft": self.draft, "base": self.base, "stale": True}
        if not self.draft:
            return {"draft": "", "removed": True}
        said = {"draft": self.draft, "base": self.base}
        return {**said, "copied": self.copied} if self.copied else said


class Desk:
    """The drafts as the web reads and writes them, over `AppState`. *folder*
    answers where a new draft of a project belongs, "" for nowhere."""

    def __init__(self, state, folder: Callable[[tuple[str, str]], str], clock=time.monotonic) -> None:
        self._state = state
        self._folder = folder
        self._clock = clock
        self._pages: OrderedDict[tuple, _Page] = OrderedDict()
        self._buckets: OrderedDict[str, webauth.TokenBucket] = OrderedDict()

    # -- reading

    def of(self, group: tuple[str, str]) -> dict[str, dict]:
        """The drafts of a group, by id, the newest first."""
        drafts = self._state.get_new_chat_drafts()
        return {
            draft_id: record for draft_id, record in reversed(drafts.items()) if group_of(record) == group
        }

    def get(self, draft_id: str, group: tuple[str, str] | None = None) -> dict | None:
        """The record, None for one that is not there, or not in *group*."""
        record = self._state.get_new_chat_draft(draft_id) if draft_id else None
        if record is None or (group is not None and group_of(record) != group):
            return None
        return record

    def may_save(self, device: str) -> bool:
        """Whether the device has not saved too often."""
        bucket = self._buckets.get(device)
        if bucket is None:
            bucket = self._buckets[device] = webauth.TokenBucket(SAVES_PER_S, self._clock, SAVES_BURST)
            while len(self._buckets) > webauth.DEVICES_MAX:
                self._buckets.popitem(last=False)
        self._buckets.move_to_end(device)
        return bucket.take()

    # -- writing

    def save(
        self, group: tuple[str, str], body: Body, device: str = "", page: str = "", seq: int | None = None
    ) -> Saved:
        """Keep *body*, which is in order, for a page of *group*. *page* and
        *seq* are the script's: the word of the form that was served and the
        number of the save; a form that is posted has neither. `Unsaved` when it
        could not be kept, and then nothing has changed."""
        key = (device, group, page)
        known = self._pages.get(key) if page and seq is not None else None
        drafts = self.of(group)
        folder = "" if group == CHATS_GROUP else self._folder(group)
        decision = decide(drafts, body, known, seq, folder)
        saved = self._carry_out(decision, group, drafts.get(decision.draft), body)
        if page and seq is not None and not saved.stale:
            cwd = self._state.get_new_chat_draft(saved.draft)["cwd"] if saved.draft else ""
            self._pages[key] = _Page(saved.draft, seq, saved.base, cwd)
            self._pages.move_to_end(key)
            while len(self._pages) > PAGES_MAX:
                self._pages.popitem(last=False)
        return saved

    def _carry_out(
        self, decision: Decision, group: tuple[str, str], stored: dict | None, body: Body
    ) -> Saved:
        action, draft_id = decision.action, decision.draft
        if action == SUPERSEDED:
            base = newchat.draft_fingerprint(stored) if stored is not None else ""
            return Saved(draft_id, base, stale=True)
        if action == NOTHING:
            return Saved()
        if action == REMOVED:
            self._write(draft_id, None)
            panelhistory.delete(draft_id)
            return Saved()
        if action == SAME:
            return Saved(draft_id, newchat.draft_fingerprint(stored))
        if action in (APPLIED, MOVED):
            record = _record(body.content(stored), stored["cwd"], stored)
            self._write(draft_id, record)
            return Saved(draft_id, newchat.draft_fingerprint(record), MOVED if action == MOVED else "")
        return self._make(group, stored, body, decision.why if action == COPIED else "")

    def _make(self, group: tuple[str, str], stored: dict | None, body: Body, copied: str) -> Saved:
        """A draft of its own: *copied* says that it is a page's text beside
        what somebody else made of its draft (*stored*, None for one gone)."""
        have = self._state.get_new_chat_drafts()
        in_group = sum(1 for record in have.values() if group_of(record) == group)
        if len(have) >= COPIES_MAX or (
            not copied and (len(have) >= DRAFTS_MAX or in_group >= GROUP_DRAFTS_MAX)
        ):
            raise Unsaved(409, (TOO_MANY, {}))
        made, draft_id = "", newchat.new_draft_id()
        try:
            if group == CHATS_GROUP:  # each has a folder of its own, as the window's has
                cwd = made = chats.create_chat_dir()
                chats.trust_chat_dir(cwd)
            else:
                cwd = stored["cwd"] if stored is not None else self._folder(group)
                if not cwd:
                    raise Unsaved(400, (NO_FOLDER, {}))
            record = _record(body.content(), cwd)
            self._write(draft_id, record)
        except Exception as err:
            if made:
                try:
                    os.rmdir(made)
                except OSError:
                    pass
            if isinstance(err, Unsaved):
                raise
            log.exception("web interface: no folder for a chat's draft")
            raise Unsaved(500, (NOT_WRITTEN, {})) from err
        return Saved(draft_id, newchat.draft_fingerprint(record), copied)

    def remove(self, draft_id: str, base: str) -> bool:
        """Take the draft away if it is still what the page saw, *base*. False,
        with nothing changed, for one that somebody wrote since."""
        record = self.get(draft_id)
        if record is None:
            return True
        if newchat.draft_fingerprint(record) != base:
            return False
        self._write(draft_id, None)
        panelhistory.delete(draft_id)
        return True

    def _write(self, draft_id: str, record: dict | None) -> None:
        """The record written to disk, or none of it: a write that fails leaves
        the state as it was, so that the same save sent again finds the draft
        that its page saw."""
        state = self._state
        before = state.get_new_chat_draft(draft_id)
        try:
            if record is None:
                state.remove_new_chat_draft(draft_id)
            else:
                state.set_new_chat_draft(draft_id, record)
        except Exception as err:
            if before is None:
                state.new_chat_drafts.pop(draft_id, None)
            else:
                state.new_chat_drafts[draft_id] = before
            log.exception("web interface: a draft could not be saved")
            raise Unsaved(500, (NOT_WRITTEN, {})) from err


def _record(content: list, cwd: str, stored: dict | None = None) -> dict:
    """The record of *content*, as the window writes one, with the web's mark.
    What is not a person's to edit stays as it is in *stored*."""
    text, model, effort, worktree, sandbox = content
    old = stored or {}
    record = newchat.draft_record(
        cwd=cwd,
        provider=old.get("provider", "claude"),
        text=text,
        worktree=worktree,
        layout=old.get("layout"),
        created=old["created"] if stored is not None else time.time(),
        model=model,
        effort=effort,
        sandbox=sandbox,
    )
    return {**record, newchat.WEB_MARK: True}
