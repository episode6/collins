# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What the web interface starts (`~/specs/collins/mobile-web.md` §3.8, §3.9): a
new session, a new chat, a resume, and a project put in the list. `service/web.py`
has the routes, `webpages` the pages; here are the form's defaults, what is
checked of what comes back, and what became of each start.

**The form is the window's new-chat screen**: each default is the answer of the
function that screen asks, for the same state, and no rule is written again here.

**A prompt is typed, or it is a draft, or it is still in the form.** A form that
is refused comes back with its text, which is a draft by then too
(`Launcher._comes_back`; `webdrafts` has the rules). Once
`SessionStarter.start_unparented` has taken it, the draft it came from goes, if it
is still what the page saw, and the starter keeps what it cannot type as a new one.
A draft that could not be written is on the launch's page, to copy.

**A session that was to be sandboxed is, or it does not run.** One that asked for
a box and got none is ended before anything is typed into it, whether it was
started (`startsession._Spawn._no_box`) or resumed (`Launcher._awaits_box`).

**A form that is sent twice starts one session.** Each form that is served has a
word of its own (`once`), and the same form with the same words in it is the
launch it made already, unless that one failed (`Launcher._already`): a second
tap finds the first one's session. A page loaded again after the redirect is a
GET and starts nothing.

A launch is kept in memory for half an hour, for the device that made it alone.
All of it is the main loop's: the files read are the CLI's small settings files
and a few stats, as for the window's own screen, and the model catalog is asked
for on a thread.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any

from .. import chats, claudemodels, mcptools, newchat, providers, sandboxplan, trust, uploads
from ..api.protocol import ALREADY_RUNNING_MSGID
from ..i18n import N_
from ..models import CHATS_GROUP
from ..remotelink import LinkCache
from ..sessions import project_name_for_cwd
from . import files, ptyserver, startsession, webdrafts

log = logging.getLogger(__name__)

PROMPT_MAX = 32_768
WORD_MAX = 256  # characters in any other text of a save
LAUNCHES_MAX = 50
LAUNCH_LIFE_S = 30 * 60
MODELS_AGAIN_S = 300  # a catalog that could not be had is asked for again; longer than one try takes
SLOW_S = 60  # how long a launch's page looks again by itself

NO_FOLDER = webdrafts.NO_FOLDER
NO_PROMPT = N_("Write a prompt first")
LONG_PROMPT = N_("The prompt has {count} characters, more than the {most} it may have")
NO_SUCH_MODEL = N_("Choose a model from the list")
NO_SUCH_EFFORT = N_("Choose an effort level from the list")
NOT_ITS_EFFORT = N_("{model} doesn't take {level} effort")
NO_EFFORT = N_("This model has no effort setting")
NOT_TRUSTED = N_("This folder isn't trusted yet")
TRUST_ELSEWHERE = N_(
    "This folder isn't trusted yet. It holds Claude Code's or Collins' own files, so it can't be trusted "
    "from here: trust it in a Collins window, or start Claude Code in it once."
)
DRAFT_GONE = N_("That draft is gone: it was started or deleted.")
NOT_ITS_DRAFT = N_(
    "This draft was started or deleted somewhere else. Your text is kept here: press Start to start it."
)
UNREADABLE = N_("Collins could not read what was sent.")
TOO_OFTEN = N_("Too many requests. Wait a moment, then try again.")
NO_CHAT_DIR = N_("Could not create chat directory")
BROKEN = N_("Collins could not start it. Its log says why.")
ENDED = N_("The session ended before it could start.")
IS_OVER = N_("The session has ended.")
NOT_TYPED = N_("The prompt could not be typed into the session.")
NOT_RESUMED = N_(
    "No sandbox could be made for this session, so it was not resumed. Open it in a Collins window to "
    "see why."
)
# `startsession.NO_SANDBOX` where there is no draft either.
NOT_STARTED = N_(
    "No sandbox could be made for this session, so it was not started. Open the project in a Collins "
    "window to see why, or start it without Sandboxed."
)

NOT_ABSOLUTE = N_("Write the whole path, from / or ~")
NO_DIRECTORY = N_("There is no folder there that Collins can read")
NOT_A_PROJECT = N_(
    "That folder holds Claude Code's or Collins' own files and can't be a project here."
)
ARCHIVED = N_("That project is archived. Unarchive it in a Collins window first.")

# A text for the person: a msgid, and its args.
Notice = tuple[str, dict]

# The boxes a draft keeps a choice of, by their names in the form.
CHOICES = {"sandboxed": "sandbox", "worktree": "worktree"}


@dataclass(eq=False)
class Launch:
    """One start, as its page tells of it: *group* is where it leads back to,
    *fields* the form that made it."""

    device: str
    group: tuple[str, str]
    created: float
    fields: dict[str, str]
    spawn: startsession._Spawn | None = None
    answered: tuple[bool, str] | None = None
    session: str = ""  # a resume's
    resumed: Any = None  # and its `SessionRecord`
    refusal: Notice | None = None
    began: float | None = None  # when its page first found it spawned

    @property
    def record(self) -> Any:
        """The `SessionRecord`, once there is one."""
        return self.spawn.record if self.spawn is not None else self.resumed

    @property
    def failed(self) -> Notice | None:
        """Why there is no session, or none that will get its prompt."""
        if self.refusal is not None:
            return self.refusal
        ok, text = self.answered or (True, "")
        spawn = self.spawn
        if ok or text in startsession.GOING_ON:
            if spawn is None or spawn.kept is None or (spawn.record and spawn.record.session.session_id):
                return None
            text = startsession.NO_SANDBOX if spawn.refused_box else NOT_TYPED  # after the answer
        if text in (startsession.NOT_SENT, startsession.STOPPED):
            text = NOT_TYPED  # an agent is told not to start it again; a person may
        elif text == startsession.NO_SANDBOX and spawn is not None and spawn.kept is False:
            text = NOT_STARTED
        return text, {}


def _on_thread(work: Callable[[], object]) -> None:
    threading.Thread(target=work, name="collins-web-models", daemon=True).start()


class Launcher:
    """See the module docstring. *core* is the `ServiceCore`, None for a
    listener with no service behind it, which then lists nothing to start."""

    def __init__(
        self,
        core,
        clock: Callable[[], float] = time.monotonic,
        run: Callable[[Callable[[], object]], None] = _on_thread,
    ) -> None:
        self._core = core
        self._clock = clock
        self._run = run
        self._models_asked: float | None = None
        self._launches: dict[str, Launch] = {}
        # What was written on a phone and not started yet.
        self.drafts = (
            webdrafts.Desk(core.state, self._folder, clock, core.draft_copies) if core is not None else None
        )

    # -- the form ----------------------------------------------------------------------

    def _folder(self, key: tuple[str, str]) -> str:
        """A project's folder, "" for none known."""
        cwd = self._core.store.project_cwd(key[1])
        return cwd or self._core.state.get_virtual_projects().get(key[1]) or ""

    def _cwd(self, key: tuple[str, str], record: dict | None = None) -> str:
        """Where a session of the group *key* starts, "" for nowhere known: in
        the folder of its draft, if it is started from one, since two projects
        can have one name. A chat's folder is made when it starts, or its draft
        is, so its defaults are read as the chats' own directory has them, which
        is none."""
        if record is not None:
            return record["cwd"]
        return str(chats.CHATS_DIR) if key == CHATS_GROUP else self._folder(key)

    def _boxes(self, key: tuple[str, str], cwd: str) -> dict[str, bool]:
        """The boxes the form has, each with its default."""
        if key == CHATS_GROUP or not cwd:
            return {}
        state, boxes = self._core.state, {}
        if sandboxplan.probe_reason() == "" and not chats.is_chat_cwd(cwd):
            boxes["sandboxed"] = newchat.effective_sandbox(None, state.sandbox_for_project(key[1]), True)
        if os.path.exists(os.path.join(cwd, ".git")):
            boxes["worktree"] = newchat.effective_worktree(None, state.worktree_for_project(key[1]), True)
        if not self._trusted(key, cwd) and self._may_trust(cwd):
            boxes["trust"] = False
        return boxes

    @staticmethod
    def _trusted(key: tuple[str, str], cwd: str) -> bool:
        """Whether nobody has to be asked about the folder."""
        if key == CHATS_GROUP or not cwd or chats.is_chat_cwd(cwd):
            return True
        return trust.is_trusted(trust.trust_root(cwd))

    def _may_trust(self, cwd: str) -> bool:
        """Whether a phone may: not with a tree of ours in it, above it or below
        it, as for Add project."""
        return not _touches(os.path.realpath(trust.trust_root(cwd)), own_trees(self._core.app_id))

    def form(
        self,
        key: tuple[str, str],
        fields: dict[str, str] | None = None,
        notice: Notice | None = None,
        draft: str = "",
        unsaved: Notice | None = None,
    ) -> dict | None:
        """The form of a group's page, as `webpages` takes it: its own defaults,
        what the draft *draft* holds, or what is in *fields*, which came back
        with *notice* to say and is kept in *draft*, or is not and *unsaved* says
        why. None for a group nothing starts in."""
        if key != CHATS_GROUP and key[0] != "proj":
            return None
        self._look_for_models()
        record = self.drafts.get(draft, key)
        if draft and record is None and fields is None:
            notice = DRAFT_GONE, {}
        cwd = self._cwd(key, record)
        catalog = _catalog()
        settings = claudemodels.cli_settings(cwd or None)  # read once for them all
        own = claudemodels.cli_default_model(cwd or None, settings)
        kept, boxes = fields, self._boxes(key, cwd)
        if kept is None:
            kept = self._fields_of(record, boxes) if record is not None else {}
        untrusted = ""
        if not self._trusted(key, cwd):
            untrusted = NOT_TRUSTED if "trust" in boxes else TRUST_ELSEWHERE
        listed = {model.id for model in catalog}
        picked = kept.get("model", "")
        return {
            "prompt": kept.get("prompt", ""),
            "notice": notice if notice is not None or cwd else (NO_FOLDER, {}),
            "own_model": {
                "id": "",
                "label": claudemodels.model_label(own, catalog) if own else "",
                **_effort_facts(cwd, own, settings),
            },
            "families": [
                {
                    "name": claudemodels.family_name(family[0].id),
                    "models": [
                        {
                            "id": model.id,
                            "label": claudemodels.short_name(model.id) or model.id,
                            **_effort_facts(cwd, model.id, settings),
                        }
                        for model in family
                    ],
                }
                for family in claudemodels.grouped_models(catalog)
            ],
            "model": picked if picked in listed else "",
            "effort": kept.get("effort", ""),
            "boxes": _ticked(kept, boxes),
            "touched": {slot: _choice(kept, boxes, name) is not None for name, slot in CHOICES.items()},
            "untrusted": untrusted,
            "draft": draft if record is not None else "",
            "base": newchat.draft_fingerprint(record) if record is not None else "",
            "unsaved": unsaved,
            "once": secrets.token_hex(8),
        }

    @staticmethod
    def _fields_of(record: dict, boxes: dict[str, bool]) -> dict[str, str]:
        """The form that a draft would have been sent as: a choice it holds, and
        the default where it holds none."""
        fields = {
            "prompt": record["text"],
            "model": record.get("model", ""),
            "effort": record.get("effort", ""),
            "boxes": " ".join(boxes),
        }
        for name, default in boxes.items():
            slot = CHOICES.get(name)
            if slot is not None and slot in record:
                fields[f"{slot}_touched"] = "1"
                default = record[slot]
            if default:
                fields[name] = "1"
        return fields

    def _look_for_models(self) -> None:
        """Have a catalog that is missing or stale asked for, on a thread and
        one at a time: the next page has it."""
        now, asked = self._clock(), self._models_asked
        if (asked is not None and now - asked < MODELS_AGAIN_S) or not claudemodels.refresh_is_due():
            return
        self._models_asked = now
        try:
            self._run(claudemodels.available_models)
        except Exception:  # no thread to be had
            log.exception("web interface: the models could not be asked for")

    # -- a new session -------------------------------------------------------------------

    def start(self, key: tuple[str, str], device: str, fields: dict[str, str]) -> tuple[str, dict | None]:
        """Start what the posted form *fields* asks for in the group *key*: the
        launch's id, or "" and the form to show again."""
        draft, base = fields.get("draft", ""), fields.get("base", "")
        fields = {name: text for name, text in fields.items() if name not in ("csrf", "draft", "base")}
        already = self._already(device, key, fields)
        if already:
            return already, None
        before = set(self._launches)
        try:
            if draft and self.drafts.get(draft, key) is None and fields.get("prompt", "").strip():
                # Somebody started it, or meant it to go. This page did not know.
                notice = NOT_ITS_DRAFT, {}
            else:
                notice = self._start(key, device, fields, self.drafts.get(draft, key))
        except Exception:
            log.exception("web interface: a session could not be started")
            notice = BROKEN, {}
        # Whatever failed, one that was queued is the starter's: its page says
        # what comes of it.
        made = [launch for launch in self._launches if launch not in before]
        if made:
            if draft:
                self._spend(draft, base)
            return made[-1], None
        return "", self._comes_back(key, fields, notice or (BROKEN, {}), draft, base)

    def _spend(self, draft: str, base: str) -> None:
        """The draft was started. One that somebody wrote since its page saw it
        stays: that text was not what was started."""
        try:
            if not self.drafts.remove(draft, base):
                log.info("web interface: a draft that was started stays: it was changed since")
        except webdrafts.Unsaved:
            pass  # it is logged, and there still

    def _comes_back(
        self, key: tuple[str, str], fields: dict[str, str], notice: Notice, draft: str, base: str
    ) -> dict | None:
        """The form again, for one that started nothing, with what is in it kept
        as a draft: whatever the page's script did, or if it has none."""
        unsaved = None
        try:
            draft = self.drafts.save(key, self._body(key, fields, draft, base, strict=False)).draft
        except webdrafts.Unsaved as err:
            # What was too long to start is too long to keep, and said already.
            unsaved = err.notice
        except Exception:
            log.exception("web interface: a form that came back could not be kept")
            unsaved = webdrafts.NOT_WRITTEN, {}
        return self.form(key, fields, notice, draft, unsaved)

    def _body(
        self, key: tuple[str, str], fields: dict[str, str], draft: str, base: str, strict: bool = True
    ) -> webdrafts.Body:
        """The posted form as a save of a draft; `webdrafts.Unsaved` for what the
        form would not take. For a form that comes back, not *strict*, a pick that
        is none is left out and the text kept."""
        record = self.drafts.get(draft, key)
        misnamed = not newchat.is_draft_id(draft) or self.drafts.get(draft) is not None
        if draft and record is None and misnamed:  # it is no draft's, or one's of another project
            raise webdrafts.Unsaved(400, (UNREADABLE, {}))
        cwd = self._cwd(key, record)
        text, model, effort = _prose(fields), fields.get("model", ""), fields.get("effort", "")
        if len(text.strip()) > PROMPT_MAX:
            raise webdrafts.Unsaved(400, _wrong_prompt(text.strip()))
        wrong = _wrong_model(cwd, model, effort)
        if wrong is not None and strict:
            raise webdrafts.Unsaved(400, wrong)
        if wrong is not None:
            model = "" if _wrong_model(cwd, model, "") is not None else model
            effort = "" if _wrong_model(cwd, model, effort) is not None else effort
        boxes = self._boxes(key, cwd)
        choices = {slot: _choice(fields, boxes, name) for name, slot in CHOICES.items()}
        return webdrafts.Body(text, model, effort, draft=draft, base=base, **choices)

    def _start(
        self, key: tuple[str, str], device: str, fields: dict[str, str], record: dict | None
    ) -> Notice | None:
        cwd, chat = self._cwd(key, record), key == CHATS_GROUP
        if not cwd:
            return NO_FOLDER, {}
        if not chat and not os.path.isdir(cwd):
            return f"No such directory: {cwd}", {}
        prompt = _prose(fields).strip()
        model, effort = fields.get("model", ""), fields.get("effort", "")
        wrong = _wrong_prompt(prompt) or _wrong_model(cwd, model, effort)
        if wrong is not None:
            return wrong
        if not self._core.cli_found():
            return startsession.NO_CLI.format(name=providers.get_provider("claude").name), {}
        boxes = self._boxes(key, cwd)
        if "trust" not in boxes and not self._trusted(key, cwd):
            return TRUST_ELSEWHERE, {}
        if boxes.pop("trust", None) is not None:
            # Last: nothing is trusted for a start that is refused.
            if "trust" not in fields or not trust.trust_dir(trust.trust_root(cwd)):
                return NOT_TRUSTED, {}
        # For a box the form did not have yet: what its draft says goes first.
        said = {name: (record or {}).get(CHOICES.get(name, ""), default) for name, default in boxes.items()}
        wanted = _ticked(fields, said)
        launch = Launch(device, key, self._clock(), fields)

        def queued(spawn) -> None:
            launch.spawn = spawn
            self._keep(launch)

        def answer(ok: bool, text: str) -> None:
            launch.answered = ok, text

        def begin(where: str) -> str | None:
            return self._core._session_starter().start_unparented(
                where,
                prompt,
                model=model,
                effort=effort,
                sandboxed=wanted.get("sandboxed", False),
                worktree=wanted.get("worktree", False),
                on_answer=answer,
                on_spawn=queued,
            )

        if chat and record is not None and not chats.is_fallback_chat_dir(cwd):
            # The draft's own folder, which was swept if nothing was in it yet.
            chats.ensure_chat_dir(cwd)
            if not os.path.isdir(cwd):
                return NO_CHAT_DIR, {}
            chats.trust_chat_dir(cwd)
            refusal = begin(cwd)
        else:
            refusal = self._in_a_chat_dir(begin, launch) if chat else begin(cwd)
        return (refusal, {}) if refusal else None

    @staticmethod
    def _in_a_chat_dir(begin: Callable[[str], str | None], launch: Launch) -> str | None:
        """*begin* in a fresh folder, made and trusted as the window's is
        (`jobs.chats_trust`). The folder goes again, and only this one, while
        nothing was started in it."""
        try:
            cwd = chats.create_chat_dir()
        except OSError as err:
            log.warning("web interface: no folder for a chat: %s", err)
            return NO_CHAT_DIR
        try:
            chats.trust_chat_dir(cwd)
            return begin(cwd)
        finally:
            if launch.spawn is None:
                try:
                    os.rmdir(cwd)
                except OSError as err:
                    log.info("web interface: a chat's folder was left: %s", err)

    # -- a draft -------------------------------------------------------------------------

    def save_form(
        self, key: tuple[str, str], fields: dict[str, str]
    ) -> tuple[webdrafts.Saved | None, dict | None]:
        """Keep the posted form as a draft, for a browser with no script: what
        became of it, or the form to show again."""
        draft, base = fields.get("draft", ""), fields.get("base", "")
        try:
            return self.drafts.save(key, self._body(key, fields, draft, base)), None
        except webdrafts.Unsaved as err:
            return None, self.form(key, fields, None, draft, err.notice)

    def save(self, key: tuple[str, str], sent: dict, device: str) -> webdrafts.Saved:
        """A script's save, *sent* as it came; `webdrafts.Unsaved` when it is not
        kept."""
        texts = {name: sent.get(name, "") for name in ("text", "model", "effort", "draft", "base", "page")}
        choices = {slot: sent.get(slot) for slot in CHOICES.values()}
        seq = sent.get("seq")
        in_order = (
            all(isinstance(text, str) for text in texts.values())
            and all(len(texts[name]) <= WORD_MAX for name in texts if name != "text")
            and all(choice is None or isinstance(choice, bool) for choice in choices.values())
            and (seq is None or (isinstance(seq, int) and not isinstance(seq, bool)))
        )
        if not in_order:
            raise webdrafts.Unsaved(400, (UNREADABLE, {}))
        fields = {"prompt": texts["text"], "model": texts["model"], "effort": texts["effort"]}
        body = replace(self._body(key, fields, texts["draft"], texts["base"]), **choices)
        return self.drafts.save(key, body, device, texts["page"], seq)

    # -- a resume ------------------------------------------------------------------------

    def resume(self, session_id: str, device: str) -> str:
        """Resume the session, which is one the lists have: the launch's id, or
        "" for one that runs already. The request is the one a window's tab
        makes of it (`MainWindow.open_session`, `TerminalTab._service_spawn`)."""
        core = self._core
        session = core.store.get_session(session_id)
        cols, rows = startsession.DEFAULT_SIZE
        request: dict = {
            "t": "spawn",
            "kind": "agent",
            "cols": cols,
            "rows": rows,
            "cwd": session.resume_at or os.path.expanduser("~"),
            "provider": session.provider,
            "session": session_id,
        }
        if session.has_transcript:
            request["jsonl_path"] = str(session.jsonl_path)
        if core.state.is_sandboxed(session_id):
            bypass = core.state.get_setting("sandbox_bypass_permissions")
            request["sandbox"] = True
            request["permission_mode"] = "bypassPermissions" if bypass else ""
            box = core.state.sandbox_box(session_id)
            if box:
                request["sandbox_box"] = box
        reply = core.ask(request)
        if not reply.get("ok") and reply.get("msgid") == ALREADY_RUNNING_MSGID:
            return ""
        item = core.store.get_item(session_id)
        group = item.group_key if item is not None else ("proj", session.project_name)
        launch = Launch(
            device,
            tuple(group),
            self._clock(),
            {},
            session=session_id,
            resumed=core.sessions.get(reply.get("pty")),
        )
        if not reply.get("ok"):
            launch.refusal = reply.get("msgid") or BROKEN, reply.get("args") or {}
        elif request.get("sandbox") and self._awaits_box(launch):
            core._session_starter().timeout_add(startsession.POLL_MS, lambda: self._awaits_box(launch))
        return self._keep(launch)

    def _awaits_box(self, launch: Launch) -> bool:
        """Whether it is still to be seen if the resumed session, which is to be
        sandboxed, has its box: a worktree that is gone is checked out again
        first, off the main loop, and the box made after it. One that has none
        is closed. Nothing was typed into it, and its record keeps its box."""
        record = launch.resumed
        if record is None or self._core.sessions.get(record.pty_id) is not record:
            return False
        if record.session.launch_pending:
            return True
        if not record.session.sandboxed:
            launch.refusal = NOT_RESUMED, {}
            self._core._session_starter().end(record)
        return False

    # -- the launches ----------------------------------------------------------------------

    def _keep(self, launch: Launch) -> str:
        self._forget_old()
        while len(self._launches) >= LAUNCHES_MAX:
            del self._launches[next(iter(self._launches))]
        launch_id = secrets.token_hex(8)
        self._launches[launch_id] = launch
        return launch_id

    def _forget_old(self) -> None:
        now = self._clock()
        self._launches = {
            launch_id: launch
            for launch_id, launch in self._launches.items()
            if now - launch.created < LAUNCH_LIFE_S
        }

    def _already(self, device: str, key: tuple[str, str], fields: dict[str, str]) -> str:
        """The launch that this very form made, "" for none, or one that came to
        nothing: that is to be tried again."""
        self._forget_old()
        for launch_id, launch in self._launches.items():
            same = (launch.device, launch.group, launch.fields) == (device, key, fields)
            if same and "once" in fields and self._failed(launch) is None:
                return launch_id
        return ""

    def _failed(self, launch: Launch) -> Notice | None:
        """`Launch.failed`, and a session that is gone: a new one with no id to
        its name, or one that was resumed."""
        record = launch.record
        if launch.failed is not None or record is None or self._core.sessions.get(record.pty_id) is record:
            return launch.failed
        if launch.spawn is None:
            return IS_OVER, {}
        return None if record.session.session_id else (ENDED, {})

    def page(self, launch_id: str, device: str, links: LinkCache) -> dict | None:
        """What a launch has come to, as `webpages.render_launch` takes it; None
        for one there is not, or another device's."""
        self._forget_old()
        launch = self._launches.get(launch_id)
        if launch is None or launch.device != device:
            return None
        session_id, record = launch.session, launch.record
        state, text, link = "queued", self._failed(launch), ""
        if text is None and launch.spawn is not None and record is not None:
            session_id, state = record.session.session_id or "", "starting"
        if session_id and text is None:
            runs = session_id in self._core.feed.running()
            # A new session's id is its CLI's word; a resumed one had it before.
            state = "running" if runs or launch.spawn is not None else "starting"
            if runs:
                link = links.link(self._transcript(launch, session_id))
        if launch.began is None and state != "queued":
            launch.began = self._clock()
        kept = launch.spawn.kept if launch.spawn is not None else None
        return {
            "group": {"kind": launch.group[0], "name": launch.group[1]},
            "resumed": launch.spawn is None,
            "state": "failed" if text is not None else "link" if link else state,
            "text": text,
            "link": link,
            "slow": launch.began is not None and self._clock() - launch.began >= SLOW_S,
            "kept": kept,
            "prompt": launch.fields.get("prompt", "") if kept is False else "",
            "session": session_id if self._listed(session_id) else "",
        }

    def _listed(self, session_id: str) -> bool:
        """Whether the session has a page: a new one has none until the store
        has found its transcript."""
        session = self._core.store.get_session(session_id) if session_id else None
        return session is not None and not self._core.store.is_out_of_sight(session)

    def _transcript(self, launch: Launch, session_id: str):
        found = self._core.store.get_session(session_id)
        if found is not None:
            return found.jsonl_path
        # Not in the store yet: the file the session itself reads, which for one
        # in a worktree is not under the folder it was launched in.
        session = launch.spawn.record.session if launch.spawn is not None else None
        if session is None:
            return None
        return session.transcript_path or session.provider.transcript_for_id(session.cwd or "", session_id)

    # -- a project ---------------------------------------------------------------------------

    def add_project(self, fields: dict[str, str]) -> tuple[str, Notice | None]:
        """Put the folder of the posted form in the list: the project's name, or
        "" and why not."""
        trees = own_trees(self._core.app_id)
        path, wrong = project_path(fields.get("path", ""), trees)
        if wrong is not None:
            return "", wrong
        # The folder the form of a new session asks about, which for one in a
        # Claude-managed worktree is the repository.
        root = trust.trust_root(path)
        if "trust" in fields and _touches(os.path.realpath(root), trees):
            return "", (NOT_A_PROJECT, {})
        name = project_name_for_cwd(path)
        if self._core.state.is_project_archived(name):
            return "", (ARCHIVED, {})
        self._core.store.add_project(path)
        if "trust" in fields and not trust.trust_dir(root):
            log.warning("web interface: a folder's trust could not be written down")
        return name, None


def _prose(fields: dict[str, str]) -> str:
    """The prompt of a form, with a phone's line ends made ours, and fit for
    UTF-8: a script can send half a surrogate pair."""
    text = fields.get("prompt", "").replace("\r\n", "\n")
    return text.encode("utf-8", "replace").decode("utf-8")


def _choice(fields: dict[str, str], boxes: dict[str, bool], name: str) -> bool | None:
    """What a draft keeps of the box *name*: None while nobody touched it, so
    that it goes on following the project's default, and for one the form did
    not have. With no script only a box that is not at its default shows that it
    was touched."""
    if name not in boxes or name not in fields.get("boxes", "").split():
        return None
    ticked = name in fields
    return ticked if fields.get(f"{CHOICES[name]}_touched") or ticked != boxes[name] else None


def _catalog() -> list[claudemodels.ClaudeModel]:
    return claudemodels.cached_models() or list(claudemodels.FALLBACK_MODELS)


def _effort_facts(cwd: str, model: str | None, settings: list[dict]) -> dict:
    """The levels *model* takes (None: every one, as far as is known) and the
    one the CLI runs it at with nothing picked, "" where nothing says."""
    level = claudemodels.cli_default_effort(cwd or None, model, settings)
    return {
        "efforts": claudemodels.model_efforts(model or ""),
        "own_effort": level if level in claudemodels.EFFORT_LEVELS else "",
    }


def _ticked(fields: dict[str, str], boxes: dict[str, bool]) -> dict[str, bool]:
    """*boxes* as the form *fields* left them. An unticked box is not in a form,
    so the form says which it had (`boxes`): one that it had not, since the
    sandbox's probe had not landed yet, keeps its default."""
    shown = fields.get("boxes", "").split()
    return {name: name in fields if name in shown else default for name, default in boxes.items()}


def _wrong_prompt(prompt: str) -> Notice | None:
    if not prompt:
        return NO_PROMPT, {}
    if len(prompt) > PROMPT_MAX:
        return LONG_PROMPT, {"count": len(prompt), "most": PROMPT_MAX}
    return None


def _wrong_model(cwd: str, model: str, effort: str) -> Notice | None:
    """The rule behind the pickers, whatever the page's script did."""
    catalog = _catalog()
    if model and not (mcptools.valid_model(model) and any(one.id == model for one in catalog)):
        return NO_SUCH_MODEL, {}
    if not effort:
        return None
    if effort not in claudemodels.EFFORT_LEVELS:
        return NO_SUCH_EFFORT, {}
    runs = model or claudemodels.cli_default_model(cwd or None) or ""
    takes = claudemodels.model_efforts(runs)
    if takes is None or effort in takes:
        return None
    if not takes:
        return NO_EFFORT, {}
    return NOT_ITS_EFFORT, {"model": claudemodels.model_label(runs, catalog), "level": effort}


def own_trees(app_id: str) -> frozenset[str]:
    """The folders the CLI and Collins keep their own files in, wherever this
    service was told they are, all their links followed."""
    data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    trees = (
        os.path.expanduser("~/.claude"),
        claudemodels.cli_config_dir(),
        providers.get_provider("claude").projects_dir,
        *sandboxplan.protected_paths(app_id),  # the config, state and cache, the web's, the boxes
        os.path.join(data, "collins"),
        os.path.dirname(mcptools.runtime_dir(app_id)),
        chats.CHATS_DIR,
        uploads.root(),
        ptyserver.default_state_dir(),
    )
    return frozenset(os.path.realpath(tree) for tree in trees)


def _touches(path: str, trees: Iterable[str]) -> bool:
    """Whether *path* is one of *trees*, in one, or above one: a folder that is
    trusted is trusted with everything below it."""
    return any(sandboxplan.within(tree, path) or sandboxplan.within(path, tree) for tree in trees)


def project_path(text: str, trees: Iterable[str]) -> tuple[str, Notice | None]:
    """The folder that *text*, typed on a phone, names, all its links followed,
    or why it can be no project (§3.9). *trees* is `own_trees`."""
    asked = files.expand_home(text.strip())
    if not os.path.isabs(asked):
        return "", (NOT_ABSOLUTE, {})
    try:
        # "//" stays as it is in `realpath`, and is "/".
        path = re.sub(r"^//+", "/", os.path.realpath(asked))
        readable = os.path.isdir(path) and os.access(path, os.R_OK | os.X_OK)
    except (OSError, ValueError):  # a NUL in it
        return "", (NO_DIRECTORY, {})
    if not readable:
        return "", (NO_DIRECTORY, {})
    if _touches(path, trees):
        return "", (NOT_A_PROJECT, {})
    return path, None
