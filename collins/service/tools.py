# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""The session tools, served by the service (split-service spec §3.7).

Every launched session's MCP shim relays its tool calls over the service's
Unix socket (`mcpserver.SessionToolService`, `mcptools`' framing and
schemas); this module is what that socket service dispatches to. It used to
be `App._mcp_*`, where dispatch needed every window and every tab. It needs
neither now: a call binds to a **Session** (`service.session.Session`, by
the shim's kernel-verified pid walked up `/proc`: `find`), and what a
session is offered, refused and told is decided here, from the service's
own records.

**What does not move** (§5's third rule: nothing a sandboxed session is
offered or refused changes as a side effect of the move). The skeleton is
`mcptools.run_tool_call` (validate, the Preferences switch, identity, the
caller's own list, the handler), unchanged; `tool_offered` is
`App._mcp_tool_offered` word for word over the Session instead of its tab
(`Session.sandboxed`, `Session.sandbox_box`, what the tab forwarded to);
`list_tools` is `App._mcp_list_tools`; the switch is read off the service's
settings, which are the ones Preferences writes; and every handler gets the
same `sandboxed` reading of its caller, which the halves that reach the
host apply the policy on (`mcptools.tool_shells`, `sibling_sandboxed`, the
derived plan).

**Where each tool runs.** A tool that needs the session's **tab** goes to a
client that has it, as a `tool` event: a subscribed client attached to the
session's agent pty (`ServiceCore._tab_client`: that one only, the pty's
active client before another). With no tab on any client the service answers
the call itself, whether or not a window is open on something else
(`_headless_*`): a window showing another session is never handed a tool
call for one it doesn't show. A tool that needs only a **screen**
(`open_in_browser`) goes to that same client when there is one, else to
another subscribed one (D20; `ServiceCore._tool_client`). A forwarded call
is a `mcptools.DeferredResult` that resolves on the client's `tool-reply` or
at `TOOL_BOUND_S`, under the shim's own 15 s call timeout. A call that
finishes at once still returns its ``(ok, text)`` at once (`_settled`). The
table, as implemented:

====================  ====================================  ===========================================
Tool                  With a tab on a client                With no tab on any client
====================  ====================================  ===========================================
set_session_title     the service's store renames; the      the same
                      client's tab title follows its mirror
attach_pr             the session's own PR list             the same
                      (`Session.attach_pr`)
start_session         the service spawns the sibling        the same; the active client, when there is
                      itself (`startsession.                one, is asked all the same, and with none
                      SessionStarter`: the rules, the       the session runs with nobody attached, a
                      per-root queue, the prompt, the       running row in the next window
                      reply) and tells the active client
                      (`pty.show`), which opens a tab
                      on it when it shows none
read_terminal,        that client (the shells' pages)       the session's panel shells (`shells_of`), by
run_in_terminal                                             ordinal, read through the model; another is
                                                            spawned when none is idle (`_busy`: one just
                                                            typed into is not), up to
                                                            `TOOL_SHELLS_MAX`, then the call is refused.
                                                            The one typed into last is brought forward by
                                                            the client that opens the session next
                                                            (`PanelShells.typed_unseen`)
show_image            the lightbox, recorded too: a path    recorded as an attachment; the reply says
                      resolved here (the event carries      nobody is looking
                      it absolute), a URL downloaded here
                      first (the client shows it over
                      `kind=remote`)
notify_user           the client's delivery table; the      recorded in the history, the row unread and
                      row is the service's (notify.post)    the session flagged; a subscribed client
                                                            announces the row by its own delivery table,
                                                            and with none it is the `notify_command`
                                                            sink's
open_in_editor        the editor                            refused: the session isn't open in a window
open_in_browser       that client's default browser (the    another client's (it needs no tab); with
                      URL checked here first, and again     no client subscribed to the service at all,
                      there)                                refused: there is no machine of the user's
                                                            to open it on
client_access         what the relay (`service.reach`)      the same: nothing is on
                      says of the session's agent pty
show_diff             the git page; an older one still      recorded as the session's pending load
                      queued for the session is dropped     (``pending_diffs``), handed to a client
                                                            that attaches to the session, and again to
                                                            a later attach when the first detached
                                                            before it answered; the reply waits up to
                                                            `PENDING_DIFF_WAIT_S`, then "queued"
diff_context,         the git page (its loaded diff), the   the service's `diffnotes` store over its
annotate_diff, ...    marks written through to the          own read of the session's diff
                      service's store
====================  ====================================  ===========================================

**open_in_browser is also the shells' browser** (`redirect_browser_opens`):
the agent's and panel shells' `BROWSER` and `xdg-open` run
`collins/browser_shim.py`, which calls it over the same socket. A program
run under the agent is found as the agent's shim is; one run in a panel
shell is found by the session that owns the shell (`find_shell_owner`, off
the shell's `Pty.owner`), for `SHELL_TOOLS` only.

**show_image is resolved on the service** (PR-2.7): a path names a file
on this machine, so it is resolved here (`resolve_file`) and the event
carries the absolute path the client's lightbox fetches as `GET
/api/blob?kind=file` — the path recorded in the session's `ImageRegistry`
first, which is what lets a client that is not `local` read a /tmp
screenshot the agent showed (D38); a URL is downloaded here first
(`fetch_remote`: `service.blobs.RemoteBlobs.download_then`, the 25 MiB cap
and the agent's words for a failure) and the client shows it over
`kind=remote` from the service's cache. The download's time comes off the
forwarded call's bound, so the whole call stays under `TOOL_BOUND_S`.

**A call whose tab went away before it answered** (a client's `tool-reply`
of `mcptools.NOT_FROM_TAB_ERROR`: it had no tab for the handle, and ran
nothing) is answered headless after all, when it went to the session's tab
and the tool has a headless half (`_Call.fallback`, set by `_handler`'s own
road alone: not show_image's or open_in_browser's), within the same
`TOOL_BOUND_S` from its start.

A call whose `tool` event the protocol refuses (an argument past one of
its bounds) is refused (`ARGS_DONT_FIT`), whoever is attached: it is
never taken for "no tab on any client" and answered headless.

Error strings and replies are agent-facing English, as they always were
(§3.14: tool replies to the agent stay English). GLib only; nothing here
imports GTK.
"""

from __future__ import annotations

import itertools
import logging
import os
import time
from collections.abc import Callable, Iterable
from typing import Any

from .. import attachrecords, editorfiles, mcptools, notifycenter, proctree, remoteimages
from ..api import protocol
from ..prstatus import parse_pr_url
from ..shellinput import shell_command
from ..uistate import open_tab_pty
from . import diffs as diffs_mod

log = logging.getLogger(__name__)

# How long a UI-bound call waits for its client's reply: under the shim's
# own call timeout (mcp_shim._CALL_TIMEOUT, 15 s), so the agent hears
# Collins' words rather than a transport timeout. That leaves about a
# second for the answer to cross back to the shim, which a local socket needs a
# fraction of; a remote link may want more.
# It stays above the client's own deadline (a show_diff's load is 12 s,
# gitloads.SHOW_DIFF_DEADLINE_S) on purpose: its failure says what went
# wrong, and must reach the agent before this generic one.
TOOL_BOUND_S = 14.0
# How long a show_diff of a session with no tab waits for one before
# answering "queued" (§3.7: up to 10 s).
PENDING_DIFF_WAIT_S = 10.0
# How many live shells of a session run_in_terminal may find before it opens no
# more with no tab on any client: nobody closes a page that was never drawn.
# Every one counts, whoever opened it: an ended Network terminal, and those of
# a sandboxed session's earlier launches, which the call can't reach. With a tab
# the client opens them, and has no such bound.
TOOL_SHELLS_MAX = 8

# The tools a session's own data serves, whoever is attached.
SERVICE_TOOLS = frozenset({"set_session_title", "attach_pr", "start_session", "client_access"})
# The tools a program in one of a session's panel shells may call as that
# session (`SessionTools.find_shell_owner`): the browser opener's, which a
# shell's BROWSER and xdg-open send to (collins/browser_shim.py). Every
# other tool stays the agent's own.
SHELL_TOOLS = frozenset({"open_in_browser"})

NOT_RESOLVED = "The session isn't resolved in Collins yet — try again in a moment"
ARGS_DONT_FIT = "The arguments don't fit the protocol Collins hands them to its window over"
# With no tab on any client, whether or not a window is open on another
# session: the words say what is true of both.
NO_CLIENT = "This session isn't open in a Collins window, so there is nowhere to show that"
NO_ANSWER = "Collins didn't answer in time; the request may still land"
SHOW_IMAGE_RECORDED = (
    "This session isn't open in a Collins window: the image is recorded in its attachments for when it is."
)
NOTIFY_RECORDED = (
    "This session isn't open in a Collins window: the message is in the user's notification "
    "history, unread."
)
START_UNAVAILABLE = "Collins can't start sessions here"
# A show_diff no tab has shown yet: its record is kept for the next one.
DIFF_QUEUED = (
    "Queued: this session isn't open in a Collins window; the git page opens on that diff when it is."
)

# What a call answered in its tab's place (`_Call.fallback`) says when that is
# not over by `TOOL_BOUND_S` from the start of the call; any other `NO_ANSWER`.
_FALLBACK_LATE: dict[str, tuple[bool, str]] = {"show_diff": (True, DIFF_QUEUED)}


def _settled(result: mcptools.ToolResult) -> mcptools.ToolResult:
    """A DeferredResult that is already resolved, as its ``(ok, text)``: the
    shape a handler that finished at once always answered with."""
    if isinstance(result, mcptools.DeferredResult) and result.resolved:
        return result.result()
    return result


class _Call:
    __slots__ = ("id", "deferred", "client", "timer", "name", "started", "fallback")

    def __init__(
        self,
        call_id: str,
        deferred: mcptools.DeferredResult,
        client,
        name: str,
        started: float,
        fallback: Callable[[], mcptools.ToolResult] | None = None,
    ):
        self.id = call_id
        self.deferred = deferred
        self.client = client
        self.timer = 0
        self.name = name
        self.started = started
        # What answers it when its client had no tab for it after all.
        self.fallback = fallback


class SessionTools:
    """The dispatcher the socket service is handed. See the module docstring.

    *get_setting* reads the service's settings; *sessions* lists every
    session the service holds (`service.session.Session`s: the core's own
    records, `ServiceCore._sessions_list`); *sandbox_host* is the SandboxHost or
    None; *send_tool(session, event, tab)* hands a `tool` event to a client
    (*tab* true: one that has the session's tab; false: that one, else any
    subscribed one) and answers which client took it (None: there is no such
    client); *tab_client(session)* is the client that has the session's tab
    now, or None (`ServiceCore._tab_client`); *row_id(session)* is the id of
    its sidebar row, which its message is filed under (`ServiceCore._row_id`);
    *store* is the service's SessionStore, *state* its AppState, *ptys* its
    PtyServer, *session_starter* its start_session,
    *notifications* its `notifications.
    ServiceNotifications` and *diffs* its `diffs.DiffNotes` (each optional:
    a tool that needs a missing one answers as it would with no client).
    *session_of_pty(pty_id)* is the session on a live agent pty, or None
    (`ServiceCore._session_of_pty`; unset, no shell is any session's).
    *shells_of(session)* lists its live panel shells by ordinal
    (`ServiceCore._tool_shells`), and *shell_typed(pty)* is told of each one
    run_in_terminal typed into with no tab on any client.
    *reach_of(session)* is its agent pty's `reach` event, {} for none, and
    *serves_commands()* whether sessions are handed `collins-client`.
    *timeout_add* / *source_remove* are GLib's (a test's fake clock)."""

    def __init__(
        self,
        *,
        get_setting: Callable[[str], Any],
        sessions: Callable[[], Iterable[Any]],
        session_of_pty: Callable[[int], Any] = lambda pty_id: None,
        sandbox_host: Callable[[], Any] = lambda: None,
        send_tool: Callable[[Any, dict, bool], Any] = lambda session, event, tab: None,
        tab_client: Callable[[Any], Any] = lambda session: None,
        row_id: Callable[[Any], str] = lambda session: session.session_id or "",
        store=None,
        state=None,
        ptys=None,
        notifications=None,
        diffs=None,
        shell_spawner: Callable[[Any, bool], int | None] | None = None,
        shells_of: Callable[[Any], list] = lambda session: [],
        shell_typed: Callable[[Any], None] = lambda pty: None,
        session_starter: Callable[[Any, dict, bool], mcptools.ToolResult] | None = None,
        timeout_add: Callable[..., int] | None = None,
        source_remove: Callable[[int], Any] | None = None,
        registry=None,
        fetch_remote: Callable[[str, Callable[[str | None], None]], None] | None = None,
        reach_of: Callable[[Any], dict] = lambda session: {},
        serves_commands: Callable[[], bool] = lambda: True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._get_setting = get_setting
        self._sessions = sessions
        self._session_of_pty = session_of_pty
        self._host = sandbox_host
        self._send_tool = send_tool
        self._tab_client = tab_client
        self._row_id = row_id
        self.store = store
        self.state = state
        self.ptys = ptys
        self.notifications = notifications
        self.diffs = diffs
        self._spawn_shell = shell_spawner
        self._shells_of = shells_of
        self._shell_typed = shell_typed
        # start_session (`startsession.SessionStarter.start`); None refuses
        # it (`START_UNAVAILABLE`: a dispatcher over no core, a test's).
        self._start_session = session_starter
        # The paths a session's show_image named (service.blobs.ImageRegistry,
        # D38) and the service's download of a URL (PR-2.7).
        self.registry = registry
        self._fetch_remote = fetch_remote
        self._reach_of = reach_of
        self._serves_commands = serves_commands
        self._clock = clock
        if timeout_add is None or source_remove is None:
            from gi.repository import GLib

            timeout_add = timeout_add or GLib.timeout_add
            source_remove = source_remove or GLib.source_remove
        self._timeout_add = timeout_add
        self._source_remove = source_remove
        self._ids = itertools.count(1)
        self._calls: dict[str, _Call] = {}
        # show_diff calls made while the session had no tab, waiting for
        # one: session key -> the deferred replies to settle when it comes.
        self._waiting_diffs: dict[str, list[tuple[mcptools.DeferredResult, int]]] = {}
        # A pending show_diff handed to a tab and not answered yet: session
        # id -> the number of its latest handover (`apply_pending_diffs`).
        self._handover_ids = itertools.count(1)
        self._handovers: dict[str, int] = {}
        # When run_in_terminal last typed into a shell: pty id -> the clock
        # (`_settling`).
        self._typed: dict[int, float] = {}

    # -- who is calling, and what it is offered ---------------------------------

    def find(self, shim_pid: int):
        """The Session whose terminal the calling shim descends from, or
        None (a daemon-hosted background job, a chat session, a session
        since closed). Resolved fresh per call: pids recycle."""
        ancestors = proctree.ancestor_pids(shim_pid)
        for session in list(self._sessions()):
            if session.owns_pid_ancestors(ancestors):
                return session
        return None

    def find_shell_owner(self, pid: int):
        """The Session one of whose panel shells *pid* descends from, or
        None: the shells whose child is in *pid*'s ancestry, and the session
        on the agent pty that owns them (`Pty.owner`). Never by the history
        key, a session id that a fork shares with its origin; None as well
        when a shell of the ancestry has no owner or two disagree, since
        the wrong session is worse than none. `SHELL_TOOLS` ask it
        (`_find_caller`), and the client reach socket
        (`ServiceCore._reach_caller`)."""
        if self.ptys is None:
            return None
        ancestors = proctree.ancestor_pids(pid)
        owners = set()
        for pty in list(self.ptys.ptys.values()):
            if pty.kind != "shell":
                continue
            child = pty.child_pid()
            if child is not None and child in ancestors:
                owners.add(pty.owner)
        owner = owners.pop() if len(owners) == 1 else None
        return self._session_of_pty(owner) if owner is not None else None

    def _find_caller(self, pid: int, tool: str):
        """The session a call from *pid* acts for: the one whose agent it
        descends from, else, for a `SHELL_TOOLS` tool, the one whose panel
        shell it descends from."""
        found = self.find(pid)
        if found is None and tool in SHELL_TOOLS:
            found = self.find_shell_owner(pid)
        return found

    def tool_enabled(self, name: str) -> bool:
        """Whether the user leaves this tool switched on (Preferences →
        Session tools). Read per list and per call, never cached: a session
        keeps the tool list it was handed at startup, so the switch reaching
        a running session at all depends on this being asked again."""
        return bool(self._get_setting(mcptools.tool_setting_key(name)))

    def tool_offered(self, session, name: str) -> bool:
        """Whether the calling session is offered the tool: always, for an
        unsandboxed one; for a sandboxed one, what its box's switches and
        the defaults for sandboxed sessions say (SandboxHost.tool_enabled).
        Whether the session is sandboxed, and which box is its, are the
        service's own records of the launch — the caller is only ever the
        pid the kernel named."""
        if not session.sandboxed:
            return True
        host = self._host()
        if host is None:
            return mcptools.sandbox_tool_enabled(
                name, self._get_setting(mcptools.sandbox_tool_setting_key(name)), {}
            )
        return host.tool_enabled(session.sandbox_box, name)

    def list_tools(self, pid: int) -> list[dict]:
        """The tools the session whose shim is *pid* is told about: the ones
        switched on, less — for a sandboxed session — the ones it isn't
        offered. A caller no session owns gets the first list; it can call
        none of them."""
        found = self.find(pid)
        return mcptools.enabled_tools(
            lambda name: self.tool_enabled(name) and (found is None or self.tool_offered(found, name))
        )

    def instructions(self, pid: int) -> str:
        """The MCP instructions for the session whose shim is *pid*:
        guidance for the tools it is offered (mcptools.session_instructions),
        "" for a caller no session owns (it can call none of them). Where no
        session is handed `collins-client`, none is told to run it; the
        `reach_exec` setting is not asked, since it can be switched on under
        a conversation that is told once."""
        found = self.find(pid)
        if found is None:
            return ""
        return mcptools.session_instructions(
            lambda name: self.tool_enabled(name) and self.tool_offered(found, name),
            lambda name: name != "client_access" or self._serves_commands(),
        )

    def dispatch(self, pid: int, tool: str, args: object) -> mcptools.ToolResult:
        """Run one tool call from the shim at *pid*: (ok, message-or-error),
        or a DeferredResult (see the module docstring)."""
        return _settled(
            mcptools.run_tool_call(
                tool,
                args,
                find_tab=lambda: self._find_caller(pid, tool),
                handlers={name: self._handler(name) for name in mcptools.tool_names()},
                is_enabled=self.tool_enabled,
                is_sandboxed=lambda session: session.sandboxed,
                is_offered=self.tool_offered,
            )
        )

    def _handler(self, name: str):
        own = getattr(self, "_tool_" + name, None)
        if name in SERVICE_TOOLS and own is not None:
            return own
        if name == "show_image":
            return self._ui_show_image
        if name == "open_in_browser":
            return self._ui_open_in_browser

        def ui(session, args: dict, sandboxed: bool = False) -> mcptools.ToolResult:
            # A diff tool's files are resolved here, on the service's disk
            # and with its home, before any client sees the call (PR-3.0
            # item 5); the headless half gets them resolved too.
            args = diffs_mod.resolve_tool_files(name, args, session.current_agent_cwd())
            headless = getattr(self, "_headless_" + name, None)
            fallback = None if headless is None else lambda: headless(session, args, sandboxed)
            forwarded = self._forward(session, name, args, sandboxed, fallback=fallback)
            if forwarded is not None:
                if name == "show_diff":
                    # The agent's newer ask: an older one still queued must
                    # not replace it at a later attach.
                    self._drop_pending_diff(session.session_id)
                return forwarded
            if headless is None:
                return False, NO_CLIENT
            return headless(session, args, sandboxed)

        return ui

    def _ui_open_in_browser(
        self, session, args: dict, sandboxed: bool = False
    ) -> mcptools.ToolResult:
        """open_in_browser: the URL held to the rule here, so a refusal
        never depends on which client is attached, then the call forwarded
        (the client checks it again: rule 5). It needs the user's machine
        and not the session's tab, so it goes to another window when none
        shows the session."""
        refusal = mcptools.browser_url_refusal(args["url"])
        if refusal is not None:
            return False, refusal
        forwarded = self._forward(session, "open_in_browser", args, sandboxed, tab=False)
        if forwarded is not None:
            return forwarded
        return self._headless_open_in_browser(session, args, sandboxed)

    def _ui_show_image(self, session, args: dict, sandboxed: bool = False) -> mcptools.ToolResult:
        """show_image (see the module docstring): the path resolved and
        registered, or the URL downloaded, before the call goes to the
        client with the session's tab; no tab is the headless record."""
        raw = args["path"]
        if remoteimages.looks_remote(raw):
            error = remoteimages.url_error(raw)
            if error is not None:
                return False, error
            if self._fetch_remote is None:
                return self._show_image_on(session, dict(args), sandboxed)
            deferred = mcptools.DeferredResult()
            started = self._clock()
            # Bounded from the start: a download that outruns the bound (a
            # server dripping bytes) answers the agent at TOOL_BOUND_S,
            # under the shim's own timeout, and its landing is dropped.
            timer = [0]

            def timed_out() -> bool:
                timer[0] = 0
                deferred.resolve(False, f"Timed out after {TOOL_BOUND_S:g}s fetching {raw}")
                return False

            timer[0] = self._timeout_add(int(TOOL_BOUND_S * 1000), timed_out)

            def fetched(failure: str | None) -> None:
                if timer[0]:
                    self._source_remove(timer[0])
                    timer[0] = 0
                if deferred.resolved:
                    return  # the bound answered first
                if failure is not None:
                    deferred.resolve(False, failure)
                    return
                left = TOOL_BOUND_S - (self._clock() - started)
                _settle_into(self._show_image_on(session, dict(args), sandboxed, bound=left), deferred)

            self._fetch_remote(raw, fetched)
            return deferred
        key = resolve_file(session, raw)
        if key is None:
            return False, f"No such file: {raw}"
        if not editorfiles.is_image_path(key):
            return False, f"Not an image Collins can display: {raw}"
        self.admit_image(session, key)
        return self._show_image_on(session, {**args, "path": key}, sandboxed)

    def admit_image(self, session, path: str) -> None:
        """Record *path* as one the session's agent named (D38): its
        resolved path, which is what a `kind=file` GET is compared by."""
        if self.registry is not None:
            self.registry.admit((session.session_id, getattr(session, "handle", None)), path)

    def _show_image_on(self, session, args: dict, sandboxed: bool, bound: float | None = None):
        forwarded = self._forward(session, "show_image", args, sandboxed, bound=bound)
        if forwarded is not None:
            return forwarded
        return self._headless_show_image(session, args, sandboxed)

    # -- the client that shows it ---------------------------------------------

    def _forward(
        self,
        session,
        name: str,
        args: dict,
        sandboxed: bool,
        bound: float | None = None,
        tab: bool = True,
        fallback: Callable[[], mcptools.ToolResult] | None = None,
    ) -> mcptools.ToolResult | None:
        """Hand the call to a client as a `tool` event: with *tab*, one that
        has the session's tab; without, that one or else any subscribed one,
        for a tool that needs only a screen. None when there is no such client.
        An event the protocol refuses (an argument past one of its bounds)
        refuses the call, whoever is attached: it is never taken for "no
        tab" and answered headless. *fallback* answers in the client's
        place if it turns out to have no tab for the call (`reply`)."""
        call_id = f"call-{next(self._ids)}"
        deferred = mcptools.DeferredResult()
        event = {
            "t": "tool",
            "call": call_id,
            "session": session.session_id or "",
            "handle": session.handle,
            "name": name,
            "arguments": dict(args),
            "sandboxed": bool(sandboxed),
        }
        checked = protocol.validate(dict(event), protocol.SERVICE)
        if isinstance(checked, protocol.Refusal):
            log.warning("tools: a %s call the protocol can't carry: %s", name, checked.msgid)
            return False, ARGS_DONT_FIT
        call = _Call(call_id, deferred, None, name, self._clock(), fallback)
        self._calls[call_id] = call
        client = self._send_tool(session, event, tab)
        if client is None:
            self._calls.pop(call_id, None)
            return None
        if deferred.resolved:
            return _settled(deferred)
        call.client = client
        wait = TOOL_BOUND_S if bound is None else max(0.5, min(TOOL_BOUND_S, bound))
        call.timer = self._timeout_add(int(wait * 1000), self._on_bound, call_id)
        return deferred

    def reply(self, call_id: str, ok: bool, text: str, client=None) -> bool:
        """A client's `tool-reply`: resolve the call it answers. A reply
        from a client the call was not sent to, or for a call already
        settled, is dropped (False). One that says the client had no tab for
        the call (it closed while the call was on its way, and nothing ran)
        is answered by the call's *fallback* when it has one, in what is left
        of the call's bound; should that fail, the client's own words are
        passed on."""
        call = self._calls.get(call_id)
        if call is None or (call.client is not None and client is not None and call.client is not client):
            return False
        del self._calls[call_id]
        if call.timer:
            self._source_remove(call.timer)
            call.timer = 0
        result: mcptools.ToolResult = (bool(ok), str(text))
        if not ok and text == mcptools.NOT_FROM_TAB_ERROR and call.fallback is not None:
            try:
                result = call.fallback()
            except Exception:
                log.exception("tools: %s could not be answered with no tab", call.name)
        if isinstance(result, mcptools.DeferredResult) and not result.resolved:
            self._settle_in_time(result, call)
        else:
            _settle_into(result, call.deferred)
        return True

    def _settle_in_time(self, result: mcptools.DeferredResult, call: _Call) -> None:
        """Answer *call* with *result* when that comes, or without it once the
        call has taken `TOOL_BOUND_S` in all: the time its client had it is
        gone from what the shim waits."""
        timer = [0]

        def too_late() -> bool:
            timer[0] = 0
            call.deferred.resolve(*_FALLBACK_LATE.get(call.name, (False, NO_ANSWER)))
            return False

        def came(ok: bool, text: str) -> None:
            if timer[0]:
                self._source_remove(timer[0])
                timer[0] = 0
            call.deferred.resolve(ok, text)

        left = max(0.5, TOOL_BOUND_S - (self._clock() - call.started))
        timer[0] = self._timeout_add(int(left * 1000), too_late)
        result.watch(came)

    def _on_bound(self, call_id: str) -> bool:
        call = self._calls.pop(call_id, None)
        if call is not None:
            call.timer = 0
            call.deferred.resolve(False, NO_ANSWER)
        return False

    def client_gone(self, client) -> None:
        """A client went away with calls of its unanswered: they answer now
        rather than at the bound."""
        for call_id, call in list(self._calls.items()):
            if call.client is client:
                self._calls.pop(call_id, None)
                if call.timer:
                    self._source_remove(call.timer)
                call.deferred.resolve(False, "The Collins window answering this went away")

    # -- the session's own data -------------------------------------------------

    def _tool_set_session_title(self, session, args: dict, sandboxed: bool = False):
        if not session.session_id:
            return False, NOT_RESOLVED
        if self.store is None:
            return False, NO_CLIENT
        self.store.rename(session.session_id, args["title"])
        return True, "Session renamed."

    def _tool_attach_pr(self, session, args: dict, sandboxed: bool = False):
        """Put a PR on the calling session's row without a gh call: the
        number and repository are read off the URL here and the session's
        own update thread fetches title and status right after (the PR hub
        persists it, keyed by session id — hence the resolution guard)."""
        if not session.session_id:
            return False, NOT_RESOLVED
        pr = parse_pr_url(args["url"])
        if pr is None:
            return False, f"Not a GitHub pull request URL: {args['url']}"
        if not session.attach_pr(pr):
            return True, f"{pr.slug} is already attached to this session."
        return True, f"Attached {pr.slug} to this session."

    def _tool_start_session(self, session, args: dict, sandboxed: bool = False):
        """The service spawns the sibling itself, whoever is attached
        (`startsession`); a dispatcher built without a starter has nothing
        to spawn it with."""
        if self._start_session is None:
            return False, START_UNAVAILABLE
        return self._start_session(session, args, sandboxed)

    def _tool_client_access(self, session, args: dict, sandboxed: bool = False):
        return True, mcptools.client_access_reply(self._reach_of(session), self._serves_commands())

    # -- with no tab on any client (§3.7's last column) ---------------------------

    def _headless_open_in_editor(self, session, args: dict, sandboxed: bool = False):
        return False, NO_CLIENT

    def _headless_open_in_browser(self, session, args: dict, sandboxed: bool = False):
        return False, mcptools.BROWSER_NEEDS_CLIENT

    def _headless_show_image(self, session, args: dict, sandboxed: bool = False):
        """Recorded as an attachment (the record a lightbox sighting writes:
        a local image by its path, a remote one by its URL), so the gallery
        has it when a client opens the session."""
        raw = args["path"]
        if remoteimages.looks_remote(raw):
            error = remoteimages.url_error(raw)
            if error is not None:
                return False, error
            key = raw
        else:
            key = resolve_file(session, raw)
            if key is None:
                return False, f"No such file: {raw}"
            if not editorfiles.is_image_path(key):
                return False, f"Not an image Collins can display: {raw}"
            self.admit_image(session, key)
        if not session.session_id or self.state is None:
            return False, NO_CLIENT
        one = attachrecords.sighting(
            key, source=attachrecords.LIGHTBOX, caption=args.get("caption"), origin=raw
        )
        if one is None:
            return False, f"Not an image Collins can display: {raw}"
        saved = attachrecords.from_records(self.state.get_session_attachments(session.session_id))
        everything = attachrecords.fold({a.key: a for a in saved}, one)
        self.state.set_session_attachments(session.session_id, attachrecords.to_records(everything.values()))
        self.state.save()
        return True, SHOW_IMAGE_RECORDED

    def _headless_notify_user(self, session, args: dict, sandboxed: bool = False):
        """Recorded in the history, unread, and the session's row flagged,
        as the delivery table does for a user away from Collins (the
        `notify_command` of §3.13 is run for it too, when one is set and no
        client is subscribed)."""
        if self.notifications is None:
            return False, "Collins couldn't post a notification"
        row_id = self._row_id(session)
        title, project = session_identity(self.store, session, row_id)
        self.notifications.post(
            notifycenter.KIND_MESSAGE,
            row_id,
            title,
            project,
            args["message"],
            None,
        )
        item = self.store.get_item(row_id) if self.store is not None and row_id else None
        self.notifications.sink(
            notifycenter.KIND_MESSAGE,
            row_id,
            title,
            project,
            args["message"],
            transcript=item.session.jsonl_path if item is not None else None,
        )
        # A session the store has no row for is named by its pty: no flag.
        if row_id and open_tab_pty(row_id) is None and self.store is not None:
            self.store.set_unread(row_id, True)
        return True, NOTIFY_RECORDED

    def _headless_show_diff(self, session, args: dict, sandboxed: bool = False):
        """The session's pending load (``pending_diffs``), applied when a
        client attaches to it (`apply_pending_diffs`); the reply waits up to
        PENDING_DIFF_WAIT_S for that, then says it is queued."""
        key = session.session_id
        if not key or self.state is None:
            return False, NO_CLIENT
        self.state.set_pending_diff(key, dict(args))
        self.state.save()
        deferred = mcptools.DeferredResult()
        timer = self._timeout_add(int(PENDING_DIFF_WAIT_S * 1000), self._on_diff_wait_over, key, deferred)
        self._waiting_diffs.setdefault(key, []).append((deferred, timer))
        return deferred

    def _on_diff_wait_over(self, key: str, deferred: mcptools.DeferredResult) -> bool:
        waiting = self._waiting_diffs.get(key, [])
        self._waiting_diffs[key] = [(d, t) for d, t in waiting if d is not deferred]
        if not self._waiting_diffs[key]:
            del self._waiting_diffs[key]
        deferred.resolve(True, DIFF_QUEUED)
        return False

    def apply_pending_diffs(self, client, session_id: str | None = None) -> int:
        """*client* attached to the session *session_id*, whose tab it is
        opening: hand that session's pending show_diff over as a `tool`
        event (its reply settles a call still waiting). With no *session_id*
        (*client* subscribed), every session's that a client is attached to:
        none for a client that subscribes before it attaches, since each
        goes as its tab opens. *client* is only who caused it: which client
        is handed the call is `_tab_client`'s pick, as for every tool that
        needs the tab, so another one when that one is the pty's active
        client. Returns how many went.

        The record outlives the sending: a tab that closed before it
        answered never showed the diff, and the next attach is handed it
        again (`_handover_landed` says which answers clear it). Every attach
        is handed it, an unanswered handover or not: it is a new tab."""
        if self.state is None:
            return 0
        pending = self.state.get_pending_diffs()
        if session_id is not None:
            pending = {key: args for key, args in pending.items() if key == session_id}
        sent = 0
        for key, args in list(pending.items()):
            session = next((s for s in self._sessions() if s.session_id == key), None)
            if session is None:
                continue
            result = self._forward(session, "show_diff", dict(args), bool(session.sandboxed))
            if result is None:
                continue
            sent += 1
            waiting = self._waiting_diffs.pop(key, [])
            if not isinstance(result, mcptools.DeferredResult):
                # Answered at once: the protocol can't carry it
                # (ARGS_DONT_FIT), and never will.
                self._drop_pending_diff(key)
                self._settle_waiting(waiting, *result)
                continue
            taker = self._tab_client(session)  # the same turn: the client that took it
            number = self._handovers[key] = next(self._handover_ids)

            def landed(
                ok: bool,
                text: str,
                key=key,
                session=session,
                args=args,
                taker=taker,
                number=number,
                waiting=waiting,
            ) -> None:
                kept = self._handover_landed(key, session, args, taker, number, ok)
                self._settle_waiting(waiting, *((True, DIFF_QUEUED) if kept else (ok, text)))

            result.watch(landed)
        return sent

    def _handover_landed(self, key: str, session, args: dict, taker, number: int, ok: bool) -> bool:
        """The outcome of handover *number* of *session*'s pending
        show_diff *args* (filed under *key*), taken by the client *taker*: a
        `tool-reply`, the bound or the client gone. Clears the record when a
        tab answered for it, and says whether it is kept for the next attach.

        Shown is shown, whichever handover it was. A failure counts only
        from the latest handover and only while the client that took it
        still has the tab: a diff that can't load is refused once and never
        again. Otherwise nobody saw it. Where the client is now tells the
        two apart, never the reply's text, which is the client's own: a
        tab's detach is a blocking request, so it is always processed before
        that tab's ``ok: false``."""
        latest = self._handovers.get(key) == number
        if latest:
            del self._handovers[key]
        if self.state.get_pending_diffs().get(key) != args:
            return False  # a newer record, or none: not this handover's to touch
        if ok or (latest and self._tab_client(session) is taker):
            self._drop_pending_diff(key)
            return False
        return True

    def _drop_pending_diff(self, key: str | None) -> None:
        if key and self.state is not None and key in self.state.get_pending_diffs():
            self.state.set_pending_diff(key, None)
            self.state.save()

    def _settle_waiting(self, waiting: list, ok: bool, text: str) -> None:
        """Answer the agent's show_diff calls that waited for a tab."""
        for deferred, timer in waiting:
            if not deferred.resolved:  # else its own wait ran out first, and its timer with it
                self._source_remove(timer)
                deferred.resolve(ok, text)

    def _headless_diff_context(self, session, args: dict, sandboxed: bool = False):
        if self.diffs is None:
            return False, NO_CLIENT
        return self.diffs.context(session, args)

    def _headless_annotate_diff(self, session, args: dict, sandboxed: bool = False):
        if self.diffs is None:
            return False, NO_CLIENT
        return self.diffs.annotate(session, args)

    def _headless_highlight_diff(self, session, args: dict, sandboxed: bool = False):
        if self.diffs is None:
            return False, NO_CLIENT
        return self.diffs.highlight(session, args)

    def _headless_clear_diff_marks(self, session, args: dict, sandboxed: bool = False):
        if self.diffs is None:
            return False, NO_CLIENT
        return self.diffs.clear(session, args)

    # -- the terminal tools, headless: the session's shell ptys ------------------

    def _shell_ptys(self, session, sandboxed: bool) -> tuple[list, int]:
        """The session's live panel shells a call can reach, by ordinal (the
        order the client that opens the session next shows them in), and how
        many live ones the session has in all. A sandboxed session reaches only
        the shells of its own box, launched on the plan it runs on
        (mcptools.tool_shells' rule, by the pty's records): not those of an
        earlier launch, each of which had a plan of its own."""
        shells = list(self._shells_of(session))
        total = len(shells)
        if sandboxed:
            shells = [pty for pty in shells if pty.box and pty.plan and pty.plan == session.sandbox_plan_path]
        return shells, total

    def _settling(self, pty) -> bool:
        """Whether *pty* is still taking what run_in_terminal typed into it:
        for `mcptools.TOOL_TYPED_HOLD_S`, and while nothing has read it, up to
        `TOOL_TYPED_HOLD_MAX_S`."""
        typed = self._typed.get(pty.id)
        if typed is None:
            return False
        age = self._clock() - typed
        if age < mcptools.TOOL_TYPED_HOLD_S:
            return True
        if age < mcptools.TOOL_TYPED_HOLD_MAX_S and pty.input_pending():
            return True
        del self._typed[pty.id]
        return False

    def _busy(self, pty) -> bool:
        """Whether a command typed into *pty* now would not run by itself."""
        return pty.has_running_command() or self._settling(pty)

    def _headless_read_terminal(self, session, args: dict, sandboxed: bool = False):
        shells, _total = self._shell_ptys(session, sandboxed)
        if not shells:
            if sandboxed:
                return True, "No sandboxed shells are open in this session."
            return True, "No terminal-panel tabs are open in this session."
        numbered = list(enumerate(shells, start=1))
        wanted = args.get("terminal")
        if wanted is not None:
            chosen = [(n, pty) for n, pty in numbered if n == wanted]
            if not chosen:
                numbers = ", ".join(str(n) for n, _pty in numbered)
                kind = "sandboxed shell" if sandboxed else "terminal"
                return False, f"No {kind} numbered {wanted} — open: {numbers}"
            numbered = chosen
        sections = [
            (
                number,
                pty.has_running_command(),
                pty.screen.capture_contents(),
                _shell_kind(pty),
            )
            for number, pty in numbered
        ]
        return True, mcptools.terminal_reply(sections, args.get("lines", mcptools.TERMINAL_DEFAULT_LINES))

    def _headless_run_in_terminal(self, session, args: dict, sandboxed: bool = False):
        shells, total = self._shell_ptys(session, sandboxed)
        now = self._clock()
        self._typed = {
            pty_id: typed
            for pty_id, typed in self._typed.items()
            if now - typed < mcptools.TOOL_TYPED_HOLD_MAX_S
        }
        kind = "Sandboxed shell" if sandboxed else "Terminal"
        wanted = args.get("terminal")
        numbered = list(enumerate(shells, start=1))
        opened = False
        if wanted is not None:
            target = next(((n, pty) for n, pty in numbered if n == wanted), None)
            if target is None:
                numbers = ", ".join(str(n) for n, _pty in numbered)
                return False, f"No {kind.lower()} numbered {wanted} — open: {numbers or 'none'}"
            if self._busy(target[1]):
                return False, (
                    f"{_shell_kind(target[1])} {wanted} is busy running a command — pick an "
                    "idle one, or omit 'terminal' to open a new tab"
                )
        else:
            # Never one whose network is over by itself: a command would fail
            # there for no reason the agent can see.
            target = next(
                ((n, pty) for n, pty in numbered if not pty.reach_ended and not self._busy(pty)), None
            )
            if target is None:
                if total >= TOOL_SHELLS_MAX:
                    return False, self._no_free_shell(shells, total, sandboxed)
                try:
                    pty_id = self._spawn_shell(session, sandboxed) if self._spawn_shell is not None else None
                except OSError as exc:
                    return False, f"Collins couldn't open a terminal in this session: {exc.strerror}"
                if pty_id is None:
                    return False, "Collins couldn't open a terminal in this session"
                target = (len(numbered) + 1, self.ptys.get(pty_id))
                opened = True
        self.ptys.write(target[1].id, shell_command(args["command"].rstrip("\n") + "\n").encode())
        self._typed[target[1].id] = self._clock()
        self._shell_typed(target[1])
        prefix = "Running in new" if opened else "Running in"
        return True, f"{prefix} {_shell_kind(target[1])} {target[0]}.{mcptools.RAN_UNSEEN}"

    def _no_free_shell(self, shells: list, total: int, sandboxed: bool) -> str:
        """Why run_in_terminal opens no other shell for a session with *total*
        of them, *shells* the ones it can reach: each of those is busy, or is a
        Network terminal at its prompt whose network is over, which is typed
        into only by its number."""
        if total > len(shells):
            return (
                f"This session has {total} terminals open, {total - len(shells)} of them outside this "
                "sandbox's reach, and none it can reach is free for a command — wait for one, or ask the "
                "user to close some"
            )
        kinds = "sandboxed shells" if sandboxed else "terminals"
        ended = sum(1 for pty in shells if pty.reach_ended and not self._busy(pty))
        if not ended:
            return (
                f"This session has {total} {kinds} open and every one is busy running a command — "
                "wait for one, or name an idle one with 'terminal'"
            )
        return (
            f"This session has {total} {kinds} open and none is free for a command "
            f"({total - ended} busy running one, {ended} whose network has ended) — wait for a busy "
            "one, or name one with 'terminal'"
        )


def _shell_kind(pty) -> str:
    """What a shell's pty is called in a terminal tool's reply."""
    return mcptools.shell_kind(bool(pty.box), pty.reach is not None, pty.reach_ended)


def _settle_into(result: mcptools.ToolResult, deferred: mcptools.DeferredResult) -> None:
    """Resolve *deferred* with *result*: at once for an ``(ok, text)``,
    when it resolves for another DeferredResult."""
    if isinstance(result, mcptools.DeferredResult):
        result.watch(deferred.resolve)
    else:
        deferred.resolve(*result)


def session_identity(store, session, session_id: str | None) -> tuple[str, str]:
    """What a row the service posts for *session* is titled and filed under:
    the name and the project of *session_id*'s row in *store*, else no title
    (each client has its own word for one) and the project of the directory
    the agent is in."""
    item = store.get_item(session_id) if store is not None and session_id else None
    if item is not None:
        return item.display_name, item.session.project_name
    from ..sessions import project_name_for_cwd

    cwd = session.current_agent_cwd()
    return "", project_name_for_cwd(cwd) if cwd else ""


def resolve_file(session, raw: str) -> str | None:
    """The existing file a tool's path argument names, or None. Relative
    paths try the running agent's cwd first (it may have cd'd into a
    worktree), then the session's launch directory — the order clickable
    file references resolve in."""
    expanded = os.path.expanduser(raw)
    if os.path.isabs(expanded):
        trials = [expanded]
    else:
        roots = [session.current_agent_cwd(), session.cwd]
        trials = [os.path.join(root, expanded) for root in roots if root]
    for trial in trials:
        if os.path.isfile(trial):
            return os.path.normpath(trial)
    return None
