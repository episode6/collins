# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""start_session: the service starts the sibling itself (`service.tools`).

The tool is the service's whoever is attached. It resolves the directory
on its own disk, settles the sandbox and the permission mode from its own
state, spawns the agent's pty, types the prompt once the CLI is at its box
and answers with the id its resolver binds. The two requests a window used
to make for this (`sandbox.derive`, `spawn`) are made of the core itself
(`ServiceCore.ask`), so the session is built by the one road every other
session is.

A window has one part left, and only when one is attached: the caller's
active client is told of the new pty (`ServiceCore.show_pty`, the
`pty.show` event), and opens a tab on it when it shows no other session.
With no client, or one that shows a session, the new one runs with nobody
attached, like one a window detached from, and is a running row in the
sidebar.

The caller is answered within `DEADLINE_MS`, whatever the session is at. A
session that is not at its box by then (a slow startup file, a fetch, a
worktree refused and tried again) is **late**: the answer says it is still
starting, and the same poll goes on until its prompt is typed, or kept as
a new chat's draft when it can't be (`_Spawn._poll_late`), `HOLD_MS` after
the call at the latest. A service that stops keeps every prompt not typed
yet the same way (`SessionStarter.stop`).

Spawns run one at a time per project root: two fresh sessions resolving
in one directory at once could each take the other's transcript for its
own. The queue is here alone, so a window attaching or leaving between
two calls changes nothing about it. It moves on when a call is answered,
so callers never wait on a late session; what keeps the ids apart then is
that a session nothing was typed into claims no transcript
(`Session._nothing_sent`), that a late one leaves out all there are by the
time it is typed into (`Session.rebaseline_resolver`), and that no prompt is
typed while another session this started in the root has been sent its own
and has no id yet (`SessionStarter.may_send`).

**The web interface starts sessions here too** (`start_unparented`): one with no
parent, for a person at a phone whose words are gone from the screen once they
are sent. So a prompt of its that is not typed is a draft whatever went wrong
(`_Spawn._unsent`), where an agent that is refused still has its prompt and is
told so. It waits in the same queues. And one that was to be sandboxed and got
no box is ended with nothing typed into it (`_Spawn._no_box`): the warning
`Session._sandbox_options` paints is in a terminal the phone does not see.

The directory's two stats (is it a directory, is it a checkout) are read
inline on the main loop, as `tools.resolve_file` reads a tool's path: a
call names one directory, and the reply waits on it either way.

GLib only; nothing here imports GTK.
"""

from __future__ import annotations

import logging
import os
import time
from collections import deque
from collections.abc import Callable

from .. import chats, mcptools, newchat, providers, sandboxplan, trust
from ..i18n import _, english
from ..sessions import project_name_for_cwd, worktree_project_root
from . import files as files_mod
from .session import plain_text

log = logging.getLogger(__name__)

# The whole wait, spawn to id. It must come in under the CLI's own MCP
# tool-call timeout (probed 2026-08-15: about 17 s) and the shim's 15 s: a
# reply sent after the caller gave up is an opaque "did not respond in
# time" in place of our own words, and the id is lost. A healthy spawn
# resolves in a few seconds, a fresh worktree's in about five.
DEADLINE_MS = 12_000
# How often the spawned session is looked at: its box, its id, its pty.
POLL_MS = 200
# A late session is given up on once its shell has sat at its prompt this
# long, with nothing running and nothing unread: its CLI isn't coming.
GIVE_UP_MS = 10_000
# How long after the call a prompt may still be typed. A session that is not
# at an empty box by then waits for a person (a dialog, their own text), and
# a prompt that arrived much later would surprise them.
HOLD_MS = 10 * 60_000
# How long the box of a late session somebody has typed in must stay empty
# before the prompt goes in: long enough for the turn or the id of a prompt
# they sent to be heard of, and for them to be done at a dialog.
TOUCHED_MS = 2_000
# The grid of a session nobody has ever looked at, when its parent's pty
# has none to copy. A window that opens a tab on it sizes it to its own.
DEFAULT_SIZE = (120, 40)

NOT_TRUSTED = (
    "Collins hasn't been trusted to run agents in {cwd}; open a session there "
    "once by hand and it will be."
)
EXITED = "The session exited on launch (status {status}) before it could start."
NO_ID = (
    "The session didn't report its id within the time limit. It is still "
    "running in Collins, which will keep trying to resolve it, and is listed "
    "in the sidebar."
)
STILL_STARTING = (
    "The session is still starting, so do not start it again. Its prompt will "
    "be sent as soon as it is ready, or kept as a draft in the sidebar if it "
    "can't be sent. The session is listed there once it is up."
)
STOPPED = (
    "Collins is stopping, so the prompt was not sent. It is kept as a draft in "
    "the sidebar; do not start the session again."
)
SENT_NO_ID = (
    "The session was started and its prompt sent, but an internal error in "
    "Collins kept its id from being reported. It is still running in Collins and "
    "is listed in the sidebar; do not start it again."
)
NOT_SENT = (
    "The session was started, but an internal error in Collins kept its prompt "
    "from being sent. The prompt is kept as a draft in the sidebar; do not start "
    "the session again."
)
FAILED = "Collins couldn't start the session: {reason}"
NO_SANDBOX = (
    "No sandbox could be made for this session, so it was not started. Your "
    "prompt is kept as a draft. Open the project in a Collins window to see "
    "why, or start it without Sandboxed."
)
NO_CLI = "The {name} CLI isn't available to start a session."
# The answers that say the session goes on, and nothing of it failed.
GOING_ON = frozenset({STILL_STARTING, NO_ID, SENT_NO_ID})


class _Spawn:
    """One call in flight: spawn, type the prompt at an empty box, answer
    with the id (or why not). Whatever the outcome the session stays: a
    failed call is unreported, not undone. The poll outlives the answer
    while the prompt is still to be typed, and while the id it leads to is
    still to come. *parent* is the session that asked, None for a person at a
    web page; *answer* is called once, with whether it went well and the text.
    With *strict_sandbox* a session that asked for a sandbox and has none is
    ended, its prompt a draft."""

    def __init__(
        self, starter, parent, root, cwd, options, worktree, prompt, answer, on_done,
        strict_sandbox=False, client_network=None,
    ) -> None:
        self._starter = starter
        self._core = starter.core
        self._parent = parent
        self._provider = parent.provider if parent is not None else providers.get_provider("claude")
        self.root = root
        self._cwd = cwd
        self._options = options
        self._asked = worktree  # the argument: True, False, or None for the default
        self._client_network = client_network  # the argument, likewise
        self._wanted = False
        self._is_git = False
        self._prompt = prompt
        self._tell = answer
        self._on_done = on_done
        self._boxed_only = strict_sandbox and options.sandbox
        self._refused_box = False
        self._record = None
        self._pty = None
        self._held = True  # the prompt is still to be typed, or kept
        self._kept: bool | None = None
        self._source = 0
        self._deadline = 0
        self._answered = False
        # How long, by the poll: since the deadline, since the prompt was
        # typed, the box empty at every look, the shell idle at every look.
        self._late_ms = self._sent_ms = self._empty_ms = self._idle_ms = 0
        self._typed = 0  # what somebody had typed in it by the last look, counted

    @property
    def record(self):
        """The session's `SessionRecord` once it is spawned, else None."""
        return self._record

    @property
    def held(self) -> bool:
        """Whether the prompt is still to be typed, or kept."""
        return self._held

    @property
    def kept(self) -> bool | None:
        """Whether the prompt became a draft: None while it is held and once it
        is typed, False when the draft could not be written."""
        return self._kept

    @property
    def refused_box(self) -> bool:
        """Whether the session was ended for want of its sandbox, which may be
        after the answer (a worktree refused late is a second launch)."""
        return self._refused_box

    @property
    def _late(self) -> bool:
        """Answered with the prompt still to be typed."""
        return self._answered and self._held

    def begin(self) -> None:
        """Start the spawn. Whatever fails, the call is answered and the
        root's queue moves on (rule 4: the box's grammar, the process tree
        and the transcript are read from here on)."""
        try:
            self._begin()
        except Exception:
            log.exception("start_session: the spawn in %s failed", self._cwd)
            if self._record is None:
                self._starter.drop_box(self._options)
                self._finish(False, FAILED.format(reason="an internal error"))
            else:
                self._broke()
                self._stop()

    def _begin(self) -> None:
        cwd, options = self._cwd, self._options
        wanted = self._asked
        if wanted is None:
            wanted = self._starter.worktree_default(cwd)
        self._wanted = bool(wanted)
        # Only a launch that wants a worktree asks whether this is a
        # checkout (`.git` is a file in a worktree's own checkout).
        self._is_git = self._wanted and os.path.exists(os.path.join(cwd, ".git"))
        if not (chats.is_chat_cwd(cwd) or trust.is_trusted(trust.trust_root(cwd))):
            # A refusal, never a question: there is nobody to ask.
            self._starter.drop_box(options)
            self._finish(False, NOT_TRUSTED.format(cwd=cwd))
            return
        if self._wanted and self._is_git:
            # `claude -w` reads trust off the launch directory itself, with
            # no inheritance (trust.trust_launch_dir).
            trust.trust_launch_dir(cwd)
            options = providers.replace_options(options, worktree=True)
        cols, rows = self._starter.size_for(self._parent)
        request: dict = {
            "t": "spawn",
            "kind": "agent",
            "cwd": cwd,
            "provider": self._provider.id,
            "cols": cols,
            "rows": rows,
            "model": options.model,
            "effort": options.effort,
            "permission_mode": options.permission_mode,
            "worktree": bool(options.worktree),
            "sandbox": bool(options.sandbox),
        }
        if self._client_network is not None:
            request["reach"] = self._client_network
        elif self._parent is not None and self._parent.reach_asked:
            # A session that was launched able to use a client's network
            # hands that on; any other leaves it to the setting.
            request["reach"] = True
        if options.sandbox_box:
            request["sandbox_box"] = options.sandbox_box
        if options.sandbox_plan:
            request["sandbox_plan"] = options.sandbox_plan
        reply = self._core.ask(request)
        record = self._core.sessions.get(reply.get("pty")) if reply.get("ok") else None
        if record is None:
            # Nothing adopted the sibling's plan or its box.
            self._starter.drop_box(options)
            reason = english(reply.get("msgid") or "", reply.get("args")) or "no pty"
            self._finish(False, FAILED.format(reason=reason))
            return
        self._record = record
        self._pty = record.pty()
        if self._boxed_only and not record.session.sandboxed:
            self._no_box()
            self._stop()
            return
        self._starter.looking(self)
        self._source = self._starter.timeout_add(POLL_MS, self._tick)
        self._deadline = self._starter.timeout_add(DEADLINE_MS, self._on_deadline)
        if self._parent is None:
            return
        # Whoever lends the parent something hears whose child this is, and
        # before a window is told to show it: a tab's own attach would
        # otherwise have settled what that window lends the new session.
        self._core.reach_child(self._parent, record.pty_id)
        # A window attached: one that shows no session opens a tab on this
        # one. The session is the service's either way.
        try:
            self._core.show_pty(self._parent, record.pty_id, record.session.cwd or cwd)
        except Exception:
            log.exception("start_session: no window could be told of the new session")

    def _on_deadline(self) -> bool:
        self._deadline = 0
        self._answer(False, STILL_STARTING if self._held else NO_ID)
        return False

    def _tick(self) -> bool:
        try:
            going = self._poll()
        except Exception:
            log.exception("start_session: the poll of the new session failed")
            going = False
            self._broke()
        if not going:
            self._source = 0
            self._stop()
        return going

    def _broke(self) -> None:
        """An error of our own, with the session up: it lives on, so a prompt
        not typed yet is kept, whether or not its caller has been answered."""
        if self._held:
            self._keep_prompt("an internal error")
            self._answer(False, NOT_SENT)
        else:
            self._answer(False, SENT_NO_ID)

    def _poll(self) -> bool:
        """One look at the session; False once there is nothing left to
        look for."""
        record, session = self._record, self._record.session
        if self._core.sessions.get(record.pty_id) is not record:
            status = getattr(self._pty, "exit_status", None)
            if self._late:
                self._keep_prompt("its shell ended")
            self._unsent("its shell ended")
            self._answer(False, EXITED.format(status=-1 if status is None else status))
            return False
        if self._late and not self._poll_late(session):
            return False
        if session.session_id:
            self._unsent("somebody sent it a prompt of their own")
            self._answer(
                True,
                mcptools.start_session_reply(
                    session.session_id,
                    session.current_agent_cwd() or self._cwd,
                    asked=self._asked,
                    wanted=self._wanted,
                    is_git=self._is_git,
                    flag_ran=bool(session.options and session.options.worktree),
                    no_network=self._client_network is True and session.reach_refused,
                ),
            )
            return False
        if not self._held:
            # Answered, and still no id: looked for as long again, so that a
            # sibling's prompt waits for it, and no longer.
            self._sent_ms += POLL_MS
            return not self._answered or self._sent_ms < DEADLINE_MS
        if self._box_is_free(session) and self._starter.may_send(self):
            if self._boxed_only and not session.sandboxed:
                # A worktree that was refused is a second launch, with the
                # sandbox settled again.
                self._no_box()
                return False
            # The id only comes after this: a fresh session's transcript is
            # written when its first prompt is submitted.
            if self._late:  # siblings may have come and gone since it began
                session.rebaseline_resolver()
            session.inject_prompt_unfocused(self._prompt)
            self._held = False
            self._starter.sent(self)
        return True

    def _poll_late(self, session) -> bool:
        """What can become of a prompt whose caller has its answer, but for
        the session ending. A person may have opened the session and sent a
        prompt of their own: ours is not put behind it. They may have left
        the CLI it was launched with, and one they start in its place can be
        on an old conversation (a `/resume` inside the CLI gives no sign, and
        only `HOLD_MS` bounds that). Or the CLI never came up, or came and
        left, or nobody made room in time. Whichever it is, the prompt is
        kept as a draft and the look is over (False)."""
        self._late_ms += POLL_MS
        if session.session_id or session.turn_seen:
            self._keep_prompt("somebody sent it a prompt of their own")
            return False
        idle = session.shell_is_idle()
        if idle and self._record.cli_ever_ran and session.pty.had_input():
            self._keep_prompt("somebody left its agent")
            return False
        if DEADLINE_MS + self._late_ms >= HOLD_MS:
            self._keep_prompt("it was not ready in time")
            return False
        self._idle_ms = self._idle_ms + POLL_MS if idle else 0
        if self._idle_ms >= GIVE_UP_MS:
            session.host.paint(_("the agent didn't start — its prompt is kept as a draft in the sidebar"))
            self._keep_prompt("its agent did not start")
            return False
        return True

    def _box_is_free(self, session) -> bool:
        """Whether the prompt can be typed now: the box is empty, and in a
        late session somebody has typed in it has been for a while. That while
        begins again at every look that finds they have typed since the last:
        the box may have been empty for long before, the prompt waiting on a
        sibling's id, and what they paste and send between two looks is never
        seen in it. Nor is a late one free while its CLI says it is at work and
        that may be a turn, a phone's (`Session.turn_pending`)."""
        typed = session.pty.input_count()
        if typed != self._typed:
            self._typed = typed
            self._empty_ms = 0
        if self._late and (session.closing or session.turn_pending()):
            self._empty_ms = 0
            return False
        if not session.takes_prompt():
            self._empty_ms = 0
            return False
        self._empty_ms += POLL_MS
        return not (self._late and typed) or self._empty_ms > TOUCHED_MS

    def _no_box(self) -> None:
        """The session was to run in a sandbox and does not: it ends, with
        nothing typed into it."""
        self._refused_box = True
        self._keep_prompt("no sandbox could be made")
        self._starter.end(self._record)
        self._answer(False, NO_SANDBOX)

    def _unsent(self, why: str) -> None:
        """A prompt that will not be typed and whose caller has not been
        answered: with no parent, nobody else has it."""
        if self._held and self._parent is None:
            self._keep_prompt(why)

    def _keep_prompt(self, why: str) -> None:
        """The prompt will not be typed: it becomes a new chat's draft in
        the project, a row of the sidebar whoever is attached, with what the
        session was launched with. (A session's own stash is an attached
        window's to keep, and there may be none.) Cleaned as the paste would
        have cleaned it: whoever opens the draft types it."""
        self._held = self._kept = False
        log.info("start_session: the prompt for %s was not sent, %s", self._cwd, why)
        state, options = self._core.state, self._options
        if state is None:
            return
        try:
            state.set_new_chat_draft(
                newchat.new_draft_id(),
                newchat.draft_record(
                    cwd=self._cwd,
                    provider=self._provider.id,
                    text=plain_text(self._prompt),
                    worktree=self._asked,
                    layout=None,
                    created=time.time(),
                    model=options.model,
                    effort=options.effort,
                    sandbox=options.sandbox,
                ),
            )
            self._kept = True
        except Exception:
            log.exception("start_session: the prompt could not be kept as a draft")

    def service_stops(self) -> None:
        """No later service knows of this call: a prompt not typed yet is
        kept, and a caller still waiting for its answer told so."""
        if self._held:
            if self._record is None:  # still queued: nothing took its box
                self._starter.drop_box(self._options)
            self._keep_prompt("the service stopped")
            self._answer(False, STOPPED)
        self._stop()

    def _finish(self, ok: bool, text: str) -> None:
        self._stop()
        self._unsent("it was not started")
        self._answer(ok, text)

    def _stop(self) -> None:
        for name in ("_source", "_deadline"):
            source = getattr(self, name)
            if source:
                self._starter.source_remove(source)
                setattr(self, name, 0)
        self._starter.over(self)

    def _answer(self, ok: bool, text: str) -> None:
        """The caller's answer, once; the root's next call begins."""
        if self._answered:
            return
        self._answered = True
        if self._deadline:
            self._starter.source_remove(self._deadline)
            self._deadline = 0
        try:
            self._tell(ok, text)
        finally:
            self._on_done()


class SessionStarter:
    """The service's own start_session (see the module docstring). *core*
    is the `ServiceCore`; *timeout_add* / *source_remove* are GLib's (a
    test's fake clock)."""

    def __init__(
        self,
        core,
        timeout_add: Callable[..., int] | None = None,
        source_remove: Callable[[int], object] | None = None,
    ) -> None:
        self.core = core
        if timeout_add is None or source_remove is None:
            from gi.repository import GLib

            timeout_add = timeout_add or GLib.timeout_add
            source_remove = source_remove or GLib.source_remove
        self.timeout_add = timeout_add
        self.source_remove = source_remove
        # project root -> the spawns waiting on it, the head in flight.
        self._chains: dict[str, deque[_Spawn]] = {}
        # The spawns still looked at, answered or not, and per root the one
        # whose prompt was typed last and has no id yet.
        self._looking: set[_Spawn] = set()
        self._sent: dict[str, _Spawn] = {}

    # -- the service's own facts -------------------------------------------------

    def worktree_default(self, cwd: str) -> bool:
        state = self.core.state
        return bool(state is not None and state.worktree_for_project(project_name_for_cwd(cwd)))

    def sandbox_default(self, cwd: str) -> bool:
        """The project's default for a new session, where a box can be
        built (`MainWindow._sandbox_for_new_session`'s rule; a chat is
        never sandboxed)."""
        state = self.core.state
        if state is None or chats.is_chat_cwd(cwd):
            return False
        return newchat.effective_sandbox(
            None,
            state.sandbox_for_project(project_name_for_cwd(cwd)),
            sandboxplan.probe_reason() == "",
        )

    def size_for(self, parent) -> tuple[int, int]:
        """The sibling's grid: its parent's, so it lays out like the
        session that asked for it."""
        for record in self.core.sessions.values():
            if record.session is parent:
                pty = record.pty()
                if pty is not None and pty.cols > 0 and pty.rows > 0:
                    return pty.cols, pty.rows
        return DEFAULT_SIZE

    def drop_box(self, options) -> None:
        """A sibling that will not launch after all: its derived plan and
        the box minted with it are let go (`sandbox.drop`)."""
        if not options.sandbox_box:
            return
        message: dict = {"t": "sandbox.drop", "box": options.sandbox_box}
        if options.sandbox_plan:
            message["plan"] = options.sandbox_plan
        reply = self.core.ask(message)
        if not reply.get("ok"):
            log.info("sandbox.drop %s refused: %s", options.sandbox_box, reply.get("msgid"))

    def end(self, record) -> None:
        """End a session nobody will use, as a window's forced close does."""
        reply = self.core.ask({"t": "close", "pty": record.pty_id, "mode": "kill"})
        if not reply.get("ok"):
            log.warning("pty %d could not be closed: %s", record.pty_id, reply.get("msgid"))

    def require_box(self, record, refused: Callable[[], None]) -> None:
        """The session on *record* was resumed to be sandboxed: one that turns
        out to have no box is ended, and *refused* called. That is known at once,
        or once its launch is typed: a worktree that is gone is checked out again
        first, off the main loop, and the box made after it. Nothing was typed
        into the session, and its record keeps its box."""

        def look() -> bool:
            """Whether it is still to be seen."""
            if record is None or self.core.sessions.get(record.pty_id) is not record:
                return False
            if record.session.launch_pending:
                return True
            if not record.session.sandboxed:
                self.end(record)
                refused()
            return False

        if look():
            self.timeout_add(POLL_MS, look)

    # -- the call ---------------------------------------------------------------

    def start(self, session, args: dict, sandboxed: bool = False) -> mcptools.ToolResult:
        """`SessionTools._tool_start_session`: everything up to the spawn
        checked at once, then the spawn queued behind its root's."""
        provider = session.provider
        if not getattr(provider, "supports_mcp_config", False):
            return False, "This session's agent can't start Collins sessions."

        raw_cwd = args.get("cwd")
        if raw_cwd:
            # A `~` is this machine's home; a relative path is taken
            # against the agent's own cwd, the directory it would mean.
            asked = files_mod.expand_home(raw_cwd)
            if not os.path.isabs(asked):
                base = session.current_agent_cwd()
                asked = os.path.join(base, asked) if base else ""
            if not asked or not os.path.isdir(asked):
                return False, f"No such directory: {raw_cwd}"
            cwd = os.path.normpath(asked)
        else:
            cwd = session.current_agent_cwd()
            if not cwd:
                return False, "Couldn't work out a directory to start the session in."
        if why := self.core.held_msgid(cwd):
            # Said, though it would start in the repository: what was asked
            # for is about to go.
            return False, FAILED.format(reason=english(why))
        # Never inside an existing worktree: the resolver baselines and
        # follows relative to the launch directory.
        cwd = worktree_project_root(cwd) or cwd

        sandboxed = mcptools.sibling_sandboxed(sandboxed, self.sandbox_default(cwd))
        plan = box = ""
        if session.sandboxed:
            # The parent's launched plan re-issued for the sibling's
            # directory and a box of its own; a cwd the box doesn't reach
            # is refused.
            if not session.sandbox_box:
                return False, mcptools.sibling_cwd_refusal(
                    "the parent session's sandbox plan isn't available"
                )
            derived = self.core.ask(
                {"t": "sandbox.derive", "box": session.sandbox_box, "handle": session.handle, "cwd": cwd}
            )
            if not derived.get("ok"):
                return False, mcptools.sibling_cwd_refusal(
                    derived.get("msgid") or "the sandbox host refused"
                )
            plan, box = derived.get("plan") or "", derived.get("box") or ""
            if not plan:
                return False, mcptools.sibling_cwd_refusal(derived.get("reason") or "")
        options = providers.SessionOptions(sandbox_plan=plan, sandbox_box=box)

        mode = args.get("permission_mode")
        if mode:
            allowed = {value for value, _label in provider.permission_modes()}
            if not sandboxed:
                allowed.discard("bypassPermissions")
            if mode not in allowed:
                self.drop_box(options)
                if mode == "bypassPermissions":
                    return False, (
                        "start_session won't grant bypassPermissions to a spawned session."
                    )
                return False, f"permission_mode must be one of: {', '.join(sorted(allowed))}."
        else:
            mode = mcptools.inherited_permission_mode(
                session.current_permission_mode(), sandboxed=sandboxed
            )

        model = args.get("model")
        if model:
            if not mcptools.valid_model(model):
                self.drop_box(options)
                return False, "model must be a CLI alias (opus, sonnet, haiku) or a full model id."
        else:
            model = mcptools.inherited_model(session.current_model())
        effort = args.get("effort") or mcptools.inherited_effort(session.current_effort())

        if sandboxed and not mode and self.core._get_setting("sandbox_bypass_permissions"):
            mode = "bypassPermissions"
        options = providers.replace_options(
            options, model=model, effort=effort, permission_mode=mode or "", sandbox=sandboxed
        )
        if not self.core.cli_found():
            self.drop_box(options)
            return False, NO_CLI.format(name=provider.name)

        deferred = mcptools.DeferredResult()
        self._queue(
            session, cwd, options, args.get("worktree"), args["prompt"], deferred.resolve,
            client_network=args.get("client_network"),
        )
        return deferred

    def start_unparented(
        self,
        cwd: str,
        prompt: str,
        *,
        model: str,
        effort: str,
        sandboxed: bool,
        worktree: bool,
        on_answer: Callable[[bool, str], object],
        on_spawn: Callable[[_Spawn], object] = lambda _spawn: None,
    ) -> str | None:
        """A session no session asked for, for the web interface: the refusal,
        with nothing started and the prompt still the caller's, or None once it
        is queued. From then on the prompt is typed or a draft. *on_spawn* gets
        the `_Spawn`, to look at, before anything of it runs; *on_answer* what a
        start_session's caller is answered. The choices are made by now, and a
        sandboxed session makes its own box (`Session.spawn`), or does not run."""
        if not os.path.isdir(cwd):
            return f"No such directory: {cwd}"
        cwd = worktree_project_root(cwd) or cwd
        if not self.core.cli_found():
            return NO_CLI.format(name=providers.get_provider("claude").name)
        bypass = sandboxed and self.core._get_setting("sandbox_bypass_permissions")
        options = providers.SessionOptions(
            model=model,
            effort=effort,
            permission_mode="bypassPermissions" if bypass else "",
            sandbox=sandboxed,
        )
        self._queue(None, cwd, options, worktree, prompt, on_answer, on_spawn, strict_sandbox=True)
        return None

    def _queue(
        self, parent, cwd, options, worktree, prompt, answer, on_spawn=lambda _spawn: None,
        strict_sandbox=False, client_network=None,
    ) -> None:
        """The spawn behind its root's others; the first begins at once."""
        root = os.path.normpath(cwd)
        spawn = _Spawn(
            self, parent, root, cwd, options, worktree, prompt, answer,
            on_done=lambda: self._advance(root), strict_sandbox=strict_sandbox,
            client_network=client_network,
        )
        on_spawn(spawn)
        self._chains.setdefault(root, deque()).append(spawn)
        if len(self._chains[root]) == 1:
            spawn.begin()

    # -- the prompts still to go ------------------------------------------------

    def looking(self, spawn: _Spawn) -> None:
        self._looking.add(spawn)

    def may_send(self, spawn: _Spawn) -> bool:
        """No other session started here in the root is between its prompt
        and its id: either could take the other's transcript for its own."""
        return self._sent.get(spawn.root) in (None, spawn)

    def sent(self, spawn: _Spawn) -> None:
        self._sent[spawn.root] = spawn

    def over(self, spawn: _Spawn) -> None:
        self._looking.discard(spawn)
        if self._sent.get(spawn.root) is spawn:
            del self._sent[spawn.root]

    def stop(self) -> None:
        """The service is stopping: first thing, while a caller can still be
        answered (`ServiceCore.stop_mcp`), and again with the rest of it
        (`_stop_services`). The calls still queued go the same way, and with
        the queues gone no answer begins the next."""
        queued = [spawn for queue in self._chains.values() for spawn in queue]
        self._chains.clear()
        for spawn in {*self._looking, *queued}:
            spawn.service_stops()

    def _advance(self, root: str) -> None:
        queue = self._chains.get(root)
        if not queue:
            return
        queue.popleft()
        if queue:
            queue[0].begin()
        else:
            del self._chains[root]
