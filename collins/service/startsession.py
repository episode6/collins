# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""start_session with no client attached (`service.tools`' table).

With a window open the tool is the window's: `toolclient.ToolClient.
start_session` opens a background tab, whose `spawn` the service serves.
With none, nothing of that needs a window: the service resolves the
directory on its own disk, settles the sandbox and the permission mode
from its own state, spawns the agent's pty itself, types the prompt once
the CLI is at its box and answers with the id its resolver binds. The
session then runs with nobody attached, like one a window detached from:
its row is a running one in the next window's sidebar.

The rules are the window half's, in its order, and both halves read them
from `mcptools` where they are pure (the sibling's sandbox, the inherited
mode, model and effort, the reply's sentences). What differs is where a
fact comes from: here the disk, `trust` and the state are read directly,
and the two requests a window would make (`sandbox.derive`, `spawn`) are
made of the core itself (`ServiceCore.ask`), so the session is built by
the one road every other session is.

Spawns run one at a time per project root, as the window's do
(`toolclient._BackgroundSpawn`): two fresh sessions resolving in one
directory at once could each take the other's transcript for its own.
The two halves keep separate queues, so only a window attaching or leaving
between two back-to-back calls could overlap them.

GLib only; nothing here imports GTK.
"""

from __future__ import annotations

import logging
import os
from collections import deque
from collections.abc import Callable

from .. import chats, mcptools, newchat, providers, sandboxplan, trust
from ..i18n import english
from ..sessions import project_name_for_cwd, worktree_project_root
from . import files as files_mod

log = logging.getLogger(__name__)

# The whole wait, spawn to id: the window half's
# (`toolclient._START_SESSION_DEADLINE_MS`), under the shim's 15 s.
DEADLINE_MS = 12_000
# How often the spawned session is looked at: its box, its id, its pty.
POLL_MS = 200
# The grid of a session nobody has ever looked at, when its parent's pty
# has none to copy (the window's `_BACKGROUND_TERMINAL_SIZE`).
DEFAULT_SIZE = (120, 40)

NOT_TRUSTED = (
    "Collins hasn't been trusted to run agents in {cwd}; open a session there "
    "once by hand and it will be."
)
EXITED = "The session exited on launch (status {status}) before it could start."
NO_ID = (
    "The session didn't report its id within the time limit. It is still "
    "running in the Collins service, which will keep trying to resolve it; "
    "no Collins window is open, and it is listed in the next one."
)


class _Spawn:
    """One call in flight: spawn, type the prompt at an empty box, answer
    with the id (or why not). Whatever the outcome the session stays: a
    failed call is unreported, not undone."""

    def __init__(self, starter, parent, cwd, options, worktree, prompt, deferred, on_done) -> None:
        self._starter = starter
        self._core = starter.core
        self._parent = parent
        self._cwd = cwd
        self._options = options
        self._asked = worktree  # the argument: True, False, or None for the default
        self._wanted = False
        self._is_git = False
        self._prompt = prompt
        self._deferred = deferred
        self._on_done = on_done
        self._record = None
        self._pty = None
        self._typed = False
        self._ticks_left = max(1, DEADLINE_MS // POLL_MS)
        self._source = 0
        self._finished = False

    def begin(self) -> None:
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
            "provider": self._parent.provider.id,
            "cols": cols,
            "rows": rows,
            "model": options.model,
            "effort": options.effort,
            "permission_mode": options.permission_mode,
            "worktree": bool(options.worktree),
            "sandbox": bool(options.sandbox),
        }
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
            self._finish(False, f"Collins couldn't start the session: {reason}")
            return
        self._record = record
        self._pty = record.pty()
        self._source = self._starter.timeout_add(POLL_MS, self._tick)

    def _tick(self) -> bool:
        if self._finished:
            self._source = 0
            return False
        record, session = self._record, self._record.session
        if self._core.sessions.get(record.pty_id) is not record:
            status = getattr(self._pty, "exit_status", None)
            self._source = 0
            self._finish(False, EXITED.format(status=-1 if status is None else status))
            return False
        if session.session_id:
            self._source = 0
            self._finish(
                True,
                mcptools.start_session_reply(
                    session.session_id,
                    session.current_agent_cwd() or self._cwd,
                    asked=self._asked,
                    wanted=self._wanted,
                    is_git=self._is_git,
                    flag_ran=bool(session.options and session.options.worktree),
                ),
            )
            return False
        if not self._typed and session.takes_prompt():
            # The id only comes after this: a fresh session's transcript is
            # written when its first prompt is submitted.
            session.inject_prompt_unfocused(self._prompt)
            self._typed = True
        self._ticks_left -= 1
        if self._ticks_left <= 0:
            self._source = 0
            self._finish(False, NO_ID)
            return False
        return True

    def _finish(self, ok: bool, text: str) -> None:
        if self._finished:
            return
        self._finished = True
        if self._source:
            self._starter.source_remove(self._source)
            self._source = 0
        self._deferred.resolve(ok, text)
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

    # -- the call ---------------------------------------------------------------

    def start(self, session, args: dict, sandboxed: bool = False) -> mcptools.ToolResult:
        """`SessionTools._headless_start_session`: everything up to the
        spawn checked at once, then the spawn queued behind its root's."""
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
            return False, f"The {provider.name} CLI isn't available to start a session."

        deferred = mcptools.DeferredResult()
        root = os.path.normpath(cwd)
        spawn = _Spawn(
            self, session, cwd, options, args.get("worktree"), args["prompt"], deferred,
            on_done=lambda: self._advance(root),
        )
        self._chains.setdefault(root, deque()).append(spawn)
        if len(self._chains[root]) == 1:
            spawn.begin()
        return deferred

    def _advance(self, root: str) -> None:
        queue = self._chains.get(root)
        if not queue:
            return
        queue.popleft()
        if queue:
            queue[0].begin()
        else:
            del self._chains[root]
