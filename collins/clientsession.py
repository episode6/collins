# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""The client's mirror of one service session (spec §3.19, PR-1.12a).

Since PR-1.12a a session tab's `Session` lives on the service
(`service.session`, hosted by `service.hosting.SessionRecord`); the tab
holds a `ClientSession`: the last `session` event's fields, under the
attribute names `terminal.TerminalTab`'s forwarders always read
(`session_id`, `fork`, `provider`, `options`, `cwd`, `sandboxed`,
`sandbox_box`, `sandbox_plan_path`, ...), the reads that answer from them
with no round trip (`takes_prompt`, `prompt_block`, `entered_prompt`,
`unstarted_thread`, `has_running_command`, `agent_is_running`,
`current_agent_cwd`, `current_model`, ...: D28), and the requests the tab
makes of its session (`inject_prompt`, `switch_model`, `send_composed`,
`begin_cut`, `restore_draft`, `begin_close`, ...), each a message of
`api.protocol` through the tab's client. **A client never derives one of
these from its own VTE.**

`apply(event)` takes a `session` event and answers the names of the fields
that moved; the tab turns those into its GObject signals
(``session-resolved``, ``fork-resolved``, ``process-exited``), so
`window.py`'s handlers stay. The one-shots
(`landed`, `reset`, `finished`, `forked`) come back in the set each time
they are sent.

`probe`, `probe_set` and `probe_call` are the e2e checks' door past the
protocol (D27): the ``debug.*`` requests, served only by a service running
with ``COLLINS_DEBUG_API=1``.

GTK-free (the unit suite drives it through a fake client).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import Any

from . import apilink, editorfiles
from .api import protocol
from .api.protocol import RequestRefused
from .i18n import _
from .providers import EnteredPrompt, Provider, SessionOptions, options_from_record

log = logging.getLogger(__name__)

# The fields of the `session` event a mirror holds, with what each is before
# the first event lands (the identity fields are seeded from the tab's own
# arguments by `__init__`).
_FIELD_DEFAULTS: dict[str, Any] = {
    "agent_cwd": None,
    "pid": None,
    "resolver_cwd": None,
    "initial_command": None,
    "worktree_launch": False,
    "new_chat_prompt": None,
    "shells_follow_armed": False,
    "closing": False,
    "sandboxed": False,
    "sandbox_box": "",
    "sandbox_plan_path": None,
    "defaults_owed": False,
    "can_restart": False,
    "takes_prompt": False,
    "entered": None,
    "prompt_block": "",
    "unstarted": False,
    "foreign_paste": False,
    "agent_running": False,
    "running_command": False,
    "side_panel": None,
    "model": None,
    "effort": None,
    "permission_mode": None,
    "transcript_path": None,
    "prs": [],
    "lookup_empty": False,
    "touched_files": [],
    "attachments": [],
    "ledger_armed": False,
    "busy": False,
}
_ONE_SHOTS = ("landed", "reset", "finished", "forked")
# The requests that put nothing in the session's box and do nothing to its CLI.
# Every other one counts as a touch (`ClientSession.touched`), one added later
# included: a session is ended unasked only when nobody used it.
_TOUCHLESS = frozenset({
    "transcript.set", "transcript.relocate", "transcript.update", "prs.restore", "cwd.settle",
    "shells.follow", "resolver.arm", "close.end", "debug.session.get",
})
# What `apply` may set: the facts above and the identity the tab was opened
# with (a `session` event carries nothing else the mirror has a home for).
_IDENTITY = ("session_id", "fork", "options", "continue_recent", "cwd")
_SETTABLE = frozenset(_FIELD_DEFAULTS) | frozenset(_IDENTITY)

# What a `cut` event asks of the tab (`cut_action`): seed the composer,
# put the text back where a closed composer's would go, lower a composer
# whose box can't be read, or nothing.
CUT_SEED, CUT_STASH, CUT_REFUSE, CUT_IGNORE = "seed", "stash", "refuse", "ignore"

# What a `session` event that names `new_chat_prompt` says of the first prompt
# a new chat's Send left with the service (`prompt_outcome`).
PROMPT_OWED, PROMPT_TYPED, PROMPT_LOST = "owed", "typed", "lost"


def prompt_outcome(*, held: bool, handle_before: str | None, handle_now: str | None) -> str:
    """*held*: the session still holds the prompt and will type it. Not held,
    it was typed (or handed back, which its own event says), unless another
    session answers for the pty than the one it was given to: a handle is
    minted per service process, and a restarted service holds no prompt."""
    if held:
        return PROMPT_OWED
    if handle_before and handle_now and handle_before != handle_now:
        return PROMPT_LOST
    return PROMPT_TYPED


class ClientSession:
    """See the module docstring. *request* sends a request through the
    tab's client and answers the reply's fields (raising `RequestRefused`);
    the identity arguments are what the tab was opened with, shown until
    the service's first `session` event replaces them."""

    def __init__(
        self,
        *,
        request: Callable[[dict], dict],
        send: Callable[..., None],
        provider: Provider,
        session_id: str | None = None,
        fork: bool = False,
        options: SessionOptions | None = None,
        continue_recent: bool = False,
        cwd: str | None = None,
        jsonl_path: str | None = None,
    ) -> None:
        self._ask_service = request
        # Whether a request of this tab may have typed into the session, or
        # done anything else to its CLI (`TerminalTab.untouched`). For good.
        self.touched = False
        # The same request without the wait (`Link.send`: *message*,
        # *on_reply*, *on_refused*, landing on the main loop), for what the
        # main thread asks on a timer (`settle_cwd`).
        self._send = send
        self.provider = provider
        self._pty: int | None = None
        self._composing: int | None = None  # the pty the service was last told is written to (`composing`)
        self._composing_owed = False  # a person wrote before there was a pty to say it of
        self.handle: str | None = None
        self.session_id = session_id
        self.fork = bool(fork)
        # The session this tab was opened to fork, for the tab's life: no
        # event says it, and `fork` and `session_id` stop saying it at the
        # first one (`inherits`).
        self.fork_origin: str | None = session_id if fork else None
        self._origin_urls: frozenset[str] | None = None  # the PRs it had, from the first ask on
        self.options = options
        # A --continue of the newest conversation in the cwd: the service
        # assembles the command (PR-3.0 item 1); the tab only asks for it.
        self.continue_recent = bool(continue_recent)
        self.cwd = cwd
        self.transcript_path: str | None = str(jsonl_path) if jsonl_path else None
        self.exited = False
        # Whether a `session` event has ever said the CLI owns the terminal
        # (`running_command` True): until then a fresh spawn or an attach is
        # a tab whose CLI is still coming up, not a shell left after it
        # (`cli_exited`; PR 605's review, should-fix 5).
        self.cli_seen = False
        self.cut_refusal: str | None = None  # the last `cut` request's refusal msgid (D55)
        for name, value in _FIELD_DEFAULTS.items():
            if name == "transcript_path":
                continue
            if isinstance(value, dict):
                value = dict(value)
            elif isinstance(value, list):
                value = list(value)
            setattr(self, name, value)
        self.forked: str | None = None

    @property
    def pty(self) -> int | None:
        """The session's pty on the service, None before the spawn or the attach."""
        return self._pty

    @pty.setter
    def pty(self, pty: int | None) -> None:
        self._pty = pty
        if pty is not None and self._composing_owed:
            self._composing_owed = False
            self.composing()

    # -- the event -------------------------------------------------------------------

    def apply(self, event: dict) -> set[str]:
        """Take a `session` event's fields; the names of the ones that moved
        (the one-shots whenever they are sent)."""
        if self.pty is not None and event.get("pty") not in (None, self.pty):
            return set()
        changed: set[str] = set()
        if event.get("handle") and event.get("handle") != self.handle:
            self.handle = event["handle"]
            changed.add("handle")
        if event.get("pty") and self.pty is None:
            self.pty = int(event["pty"])
        for name, value in event.items():
            if name in ("t", "pty", "handle"):
                continue
            if name in _ONE_SHOTS:
                if value:
                    changed.add(name)
                    if name == "forked":
                        self.forked = str(value)
                continue
            if name == "session":
                value = str(value) if value else None
                attr = "session_id"
            elif name == "options":
                value = options_from_record(value)
                attr = "options"
            elif name == "provider":
                continue  # the provider object is the tab's, built from the id
            else:
                attr = name
            if attr not in _SETTABLE:
                continue  # a newer service's field: no home for it here (rule 5)
            if attr == "running_command" and value:
                self.cli_seen = True
            if getattr(self, attr, _MISSING) != value:
                setattr(self, attr, value)
                changed.add(attr)
        return changed

    # -- the decisions the tab makes on the session's events (GTK-free) ---------------

    def inherits(self, url: str, origin_urls: Iterable[str]) -> bool:
        """Whether *url* is a pull request this tab's fork has from the
        session it was forked from, whose list holds *origin_urls* now. The
        list is taken at the first ask, with the fork's first announcement: a
        PR its origin picks up later is news to the fork."""
        if self.fork_origin is None:
            return False
        if self._origin_urls is None:
            self._origin_urls = frozenset(origin_urls)
        return url in self._origin_urls

    @staticmethod
    def cut_action(state: str | None, composer_open: bool, known: bool = True) -> str:
        """What a `cut` event asks of the tab whose composer began it.
        `seeded` with the composer still up seeds it (`CUT_SEED`); arriving
        after the composer closed — over a socket the erase can land after
        the `cut.cancel` — the text goes back where a closing composer's
        does (`CUT_STASH`: `_restore_or_stash`), never lost. `refused` with
        the composer up lowers it (`CUT_REFUSE`); `refused` after it closed,
        and `cancelled` (the service let the handle go: an empty box, a box
        that never settled, a cancel of our own), ask nothing.

        A handle the tab does not *know* (the composer closed and forgot
        it; or, over a socket whose events outrun the sync channel's reply,
        a seed that lands before the `cut` reply names its handle) is the
        same with the composer counted closed: a seed's text is the box's,
        erased, and goes to the box or the stash — never dropped; anything
        else asks nothing."""
        if not known:
            composer_open = False
        if state == "seeded":
            return CUT_SEED if composer_open else CUT_STASH
        if state == "refused":
            return CUT_REFUSE if composer_open else CUT_IGNORE
        return CUT_IGNORE

    @staticmethod
    def close_action(state: str | None) -> str | None:
        """What a `close` event asks of the window: `budget` (the graceful
        close's poll ran out on the service) is the forced close the
        window's own budget always was ("force"); any other word asks
        nothing (the pty's exit is no `close` state: it reaches the tab as
        `pty-exited`)."""
        return "force" if state == "budget" else None

    def exit(self) -> None:
        """The pty exited (`pty-exited`): every read answers as with no child."""
        self.exited = True
        self.pid = None
        self.takes_prompt = False
        self.entered = None
        self.running_command = False
        self.agent_running = False
        self.unstarted = False

    # -- the reads (no round trip) ------------------------------------------------------

    def takes_prompt_now(self) -> bool:
        """Whether a prompt sent right now would land in an empty input box."""
        return bool(self.takes_prompt) and not self.exited

    def prompt_block_text(self) -> str:
        """Why a prompt sent to this session wouldn't land, translated, or ""."""
        if self.exited:
            return _("This session isn't at an empty prompt.")
        return _(self.prompt_block) if self.prompt_block else ""

    def entered_prompt(self) -> EnteredPrompt | None:
        entered = self.entered
        if self.exited or not isinstance(entered, dict):
            return None
        return EnteredPrompt(text=str(entered.get("text", "")), rows_below=int(entered.get("rows_below", 0)))

    def unstarted_thread(self) -> bool:
        return bool(self.unstarted) and not self.exited

    def has_running_command(self) -> bool:
        return bool(self.running_command) and not self.exited

    def cli_exited(self) -> bool:
        """Whether the CLI has come and gone: the pty exited, or the shell
        has the terminal back after the CLI was once seen owning it. False
        for a spawn or an attach whose first facts have not landed yet
        (`running_command` is False until the CLI's first output settles,
        about a second after the spawn): such a tab is an open session, not
        a shell alone, to the quit's rules (`quitrules`)."""
        if self.exited:
            return True
        return self.cli_seen and not self.running_command

    def agent_is_running(self) -> bool:
        return bool(self.agent_running) and not self.exited

    def foreign_paste_in_box(self) -> bool:
        return bool(self.foreign_paste) and not self.exited

    def takes_composer(self) -> bool:
        """Whether a composer can be raised unasked over this session (its
        saved draft, `TerminalTab._reopen_for_draft`): the CLI is up and its
        input box is drawn, empty or holding text the open-cut can read. A
        CLI still starting, a dialog in the box's place and a folded paste
        are all no."""
        return (
            self.agent_is_running()
            and (self.takes_prompt_now() or self.entered_prompt() is not None)
            and not self.foreign_paste_in_box()
        )

    def current_agent_cwd(self) -> str | None:
        return self.agent_cwd or self.cwd

    def current_model(self) -> str:
        return self.model or (self.options.model if self.options else "")

    def current_effort(self) -> str:
        return self.effort or (self.options.effort if self.options else "")

    def current_permission_mode(self) -> str:
        return self.permission_mode or (self.options.permission_mode if self.options else "")

    def can_restart_sandboxed(self) -> bool:
        return bool(self.can_restart)

    def child_pid(self) -> int | None:
        return None if self.exited else self.pid

    # -- the requests ----------------------------------------------------------------------

    def _request(self, message: dict) -> dict:
        if message.get("t") not in _TOUCHLESS:
            self.touched = True
        return self._ask_service(message)

    def _ask(self, message: dict, **fields) -> dict | None:
        """A request about this session's pty; its reply, or None when
        there is no pty yet or the service refused (logged)."""
        if self.pty is None or self.exited:
            return None
        message = {**message, "pty": self.pty, **fields}
        try:
            return self._request(message)
        except RequestRefused as refusal:
            log.info("session %s: %s refused: %s", self.handle, message.get("t"), refusal.msgid)
            return None
        except ValueError as error:
            log.error("session %s: %s is not a valid request: %s", self.handle, message.get("t"), error)
            return None

    def write_text(self, text: str) -> None:
        if text:
            self._ask({"t": "write"}, text=text)

    def write_mention(self, text: str) -> None:
        """Mention tokens built on the client (a drop's), typed with the
        leading space the box wants (the service reads the cursor's line)."""
        if text:
            self._ask({"t": "write"}, text=text, mention=True)

    def inject_prompt(self, text: str, when_empty: bool = False) -> bool:
        """Type *text* into the box and submit it; with *when_empty* only
        into an empty box, as the service reads it off the live screen
        (the mirror is a settle behind). Whether it went."""
        if not text:
            return False
        message = {"t": "prompt"}
        fields = {"text": text, "focus": True}
        if when_empty:
            fields["when_empty"] = True
        return self._ask(message, **fields) is not None

    def inject_prompt_unfocused(self, text: str, when_empty: bool = False) -> bool:
        if not text:
            return False
        fields = {"text": text, "focus": False}
        if when_empty:
            fields["when_empty"] = True
        return self._ask({"t": "prompt"}, **fields) is not None

    def _type_switch(self, command: str | None, on_refused: Callable[[], None] | None) -> None:
        """D5, no `composer`: a switch is the provider's command typed through
        `prompt`, into an empty box only. `prompt` with `focus` writes the
        text, then the Return alone a beat later, the road `switch` itself
        takes, so the CLI reads it as the command it is."""
        if command and not self.inject_prompt(command, when_empty=True) and on_refused is not None:
            on_refused()

    def switch_model(
        self, model_id: str, composer_open: bool = False, on_refused: Callable[[], None] | None = None
    ) -> None:
        if not model_id:
            return
        if not apilink.has(protocol.CAP_COMPOSER):
            self._type_switch(self.provider.model_switch_command(model_id), on_refused)
            return
        self._ask({"t": "switch"}, model=model_id, composer_open=bool(composer_open))

    def switch_effort(
        self, effort: str, composer_open: bool = False, on_refused: Callable[[], None] | None = None
    ) -> None:
        if not effort:
            return
        if not apilink.has(protocol.CAP_COMPOSER):
            self._type_switch(self.provider.effort_switch_command(effort), on_refused)
            return
        self._ask({"t": "switch"}, effort=effort, composer_open=bool(composer_open))

    def send_composed(
        self,
        text: str,
        clear: Callable[[], None],
        composer_open: bool = True,
        on_refused: Callable[[], None] | None = None,
    ) -> None:
        """The composer's send; *clear* runs when the service says it went
        now (a send waiting on a cut comes back as a `composer resend`).

        With no `composer` (D5) nothing was cut, so the box may hold what
        was typed there: the draft goes through `prompt`, into an empty box
        only, as a bracketed paste (`focus` off: a composed prompt is free
        text, often of many lines), and *on_refused* says so when the box
        would not take it; the draft stays with the composer."""
        if not text:
            return
        if not apilink.has(protocol.CAP_COMPOSER):
            if self.inject_prompt_unfocused(text, when_empty=True):
                clear()
            elif on_refused is not None:
                on_refused()
            return
        reply = self._ask({"t": "send"}, text=text, composer_open=bool(composer_open))
        if reply is not None and reply.get("sent"):
            clear()

    def begin_cut(self) -> str | None:
        """Start the open-cut; its handle, which the `cut` events carry, or
        None with the refusal's msgid in `cut_refusal` (D55: a box whose
        text would not reach the composer whole is left as it is; the tab
        paints the reason and the composer stays empty over it)."""
        self.cut_refusal = None
        if self.pty is None or self.exited or not apilink.has(protocol.CAP_COMPOSER):
            return None
        try:
            reply = self._request({"t": "cut", "pty": self.pty})
        except RequestRefused as refusal:
            log.info("session %s: cut refused: %s", self.handle, refusal.msgid)
            self.cut_refusal = str(refusal.msgid or "") or None
            return None
        except ValueError as error:
            log.error("session %s: cut is not a valid request: %s", self.handle, error)
            return None
        return str(reply["handle"]) if reply and reply.get("handle") else None

    def cancel_cut(self, handle: str | None = None) -> None:
        if not apilink.has(protocol.CAP_COMPOSER):
            return
        fields = {"handle": handle} if handle else {}
        self._ask({"t": "cut.cancel"}, **fields)

    def composing(self) -> None:
        """Tell the service that a person has begun to write to this session,
        in the composer, where the pty hears nothing of it: it types nothing
        by itself into the box from then on. Once per pty and link. Sent ahead,
        with no wait, on the primary: in order with the keys, and at a person's
        first one. With no pty yet it is owed, and goes out as this session gets
        one. A service from before the request refuses it, which changes
        nothing here."""
        if self.exited or (self.pty is not None and self._composing == self.pty):
            return
        if self.pty is None:
            self._composing_owed = True
            return
        if not apilink.has(protocol.CAP_COMPOSER):
            return
        self._composing = self.pty

        def refused(refusal: RequestRefused) -> None:
            log.info("session %s: composing refused: %s", self.handle, refusal.msgid)

        self._send({"t": "composing", "pty": self.pty}, None, refused)

    def relinked(self) -> None:
        """The link came back: a person who had begun to write is said again,
        since the service may be another one, or never have heard."""
        if self._composing is not None:
            self._composing = None
            self.composing()

    def restore_draft(self, text: str) -> bool:
        """Whether *text* went back into the CLI's box; False leaves it to
        the stash, which is every draft with no `composer` (D5)."""
        if not text:
            return True
        if not apilink.has(protocol.CAP_COMPOSER):
            return False
        reply = self._ask({"t": "draft.restore"}, text=text)
        return bool(reply and reply.get("restored"))

    def mention(self, path: str, start_line: int = 0, end_line: int = 0) -> str | None:
        """Type a file's mention into the box; the refusal's reason (a
        msgid, translated) when it didn't go, else None. With no `composer`
        (D5) the reference is built here and typed through `write`, as a
        dropped file's is."""
        if self.pty is None or self.exited:
            return _("Add to chat: the agent isn't running in this tab")
        if not apilink.has(protocol.CAP_COMPOSER):
            reference = self.provider.file_reference(path, self.current_agent_cwd(), start_line, end_line)
            if reference is None:
                return _("Add to chat isn't available for this file")
            self.write_mention(reference + " ")
            return None
        try:
            self._request(
                {
                    "t": "mention",
                    "pty": self.pty,
                    "path": path,
                    "start_line": start_line,
                    "end_line": end_line,
                }
            )
        except RequestRefused as refusal:
            return _(refusal.msgid).format_map(refusal.details) if refusal.msgid else _("Add to chat failed")
        except ValueError as error:
            return str(error)
        return None

    def set_transcript_path(self, path: str | None) -> None:
        if not apilink.has(protocol.CAP_INTERNAL):
            return
        self._ask({"t": "transcript.set"}, path=str(path) if path else None)

    def relocate_transcript(self, path: str) -> None:
        if not apilink.has(protocol.CAP_INTERNAL):
            return
        self._ask({"t": "transcript.relocate"}, path=str(path))

    def request_update(self, discover: bool = False) -> None:
        if not apilink.has(protocol.CAP_INTERNAL):
            return
        self._ask({"t": "transcript.update"}, discover=bool(discover))

    def restore_prs(self, records: object) -> None:
        if not apilink.has(protocol.CAP_PRS):
            return
        if isinstance(records, list) and records:
            self._ask({"t": "prs.restore"}, records=[r for r in records if isinstance(r, dict)])

    @staticmethod
    def _follow_scope(reply: dict | None) -> editorfiles.FollowScope | None:
        scope = (reply or {}).get("scope") or ""
        for member in editorfiles.FollowScope:
            if member.value == scope and member is not editorfiles.FollowScope.NONE:
                return member
        return None

    def settle_cwd(
        self, cwd: str | None, root: str, on_scope: Callable[[editorfiles.FollowScope | None], None]
    ) -> None:
        """Ask how a move of the agent's cwd settles from the editor's
        *root* (`cwd.settle`, `internal`): *on_scope* gets the
        `FollowScope`, or None for no move, on the main loop. The tab's
        tick asks this every 2 s on the main thread, so it never waits: a
        server that does not answer would freeze the window (§2.3). With no
        `internal` nothing is sent and the answer is None; the tab roots the
        editor at `agent_cwd` itself."""
        if not apilink.has(protocol.CAP_INTERNAL) or self.pty is None or self.exited:
            on_scope(None)
            return

        def refused(refusal: RequestRefused) -> None:
            log.info("session %s: cwd.settle refused: %s", self.handle, refusal.msgid)
            on_scope(None)

        self._send(
            {"t": "cwd.settle", "pty": self.pty, "cwd": cwd, "root": root},
            lambda reply: on_scope(self._follow_scope(reply)),
            refused,
        )

    def judge_cwd(self, cwd: str | None, root: str) -> editorfiles.FollowScope | None:
        """`cwd.settle` with `judge`: the scope of *cwd* from *root* now,
        none of the settling (the editor's queued move, PR-2.4). Blocking:
        the editor asks from a worker thread."""
        if not apilink.has(protocol.CAP_INTERNAL):
            return None
        return self._follow_scope(self._ask({"t": "cwd.settle"}, cwd=cwd, root=root, judge=True))

    def set_shells_follow_armed(self, armed: bool) -> None:
        self.shells_follow_armed = bool(armed)
        if not apilink.has(protocol.CAP_INTERNAL):
            return  # the flag is the tab's alone: no worktree follow to arm
        self._ask({"t": "shells.follow"}, armed=bool(armed))

    def arm_resolver(self) -> None:
        self._ask({"t": "resolver.arm"})

    def begin_close(self, exit_text: str) -> bool:
        """The graceful close; False when the service refused it (the
        window then forces the close). Always an exit: the window never
        asks the service for a /bg handoff (a session kept running is a
        detach)."""
        return self._ask({"t": "close"}, mode="exit", text=exit_text) is not None

    def end_close(self) -> None:
        if not apilink.has(protocol.CAP_INTERNAL):
            return
        self._ask({"t": "close.end"})

    def nudge_exit(self) -> None:
        if not apilink.has(protocol.CAP_INTERNAL):
            return
        self._ask({"t": "close.nudge"})

    def relaunch_without_worktree(self) -> None:
        if not apilink.has(protocol.CAP_INTERNAL):
            return
        self._ask({"t": "restart.worktreeless"})

    def restart_sandboxed(self) -> bool:
        """The chip's *Restart to apply* (`sandbox.restart`), by the box."""
        if self.pty is None or self.exited or not self.sandbox_box or not apilink.has(protocol.CAP_SANDBOX):
            return False
        try:
            self._request(
                {"t": "sandbox.restart", "box": self.sandbox_box, "pty": self.pty, "handle": self.handle}
            )
        except (RequestRefused, ValueError):
            return False
        return True

    # -- the probe (D27) ----------------------------------------------------------------------

    def _probe_ask(self, message: dict) -> dict | None:
        """A probe's request: None when the session has no pty (before the
        spawn, after the exit: nothing is held for it, every read answers
        as with no child), a `RuntimeError` on a refusal — a misnamed probe
        must never pass quietly."""
        if self.pty is None or self.exited:
            return None
        try:
            return self._request({**message, "pty": self.pty})
        except (RequestRefused, ValueError) as error:
            raise RuntimeError(f"{message.get('t')} {message.get('name', '')}: {error}") from error

    def probe(self, name: str):
        """A session attribute by (dotted) name, as the service holds it
        (None with no pty)."""
        reply = self._probe_ask({"t": "debug.session.get", "name": name})
        return reply.get("value") if reply is not None else None

    def probe_set(self, name: str, value) -> None:
        self._probe_ask({"t": "debug.session.set", "name": name, "value": value})

    def probe_call(self, name: str, *args, **kwargs):
        """A session method by (dotted) name with JSON arguments; its result
        JSON-encoded (None for what is not, and with no pty)."""
        message: dict = {"t": "debug.session.call", "name": name, "args": list(args)}
        if kwargs:
            message["kwargs"] = dict(kwargs)
        reply = self._probe_ask(message)
        return reply.get("value") if reply is not None else None


_MISSING = object()
