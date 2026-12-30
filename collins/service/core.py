# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""`ServiceCore`: the service's request router.

The service of the split (spec §3.1) is one object the transport hands
validated messages to and takes events back from. It has two halves so
far. The pty half: the pty table (`ptyserver.PtyServer`) and the requests
that reach it (`spawn`, `attach`, `detach`, `paint`, `close`) and the
events that come from a client about it (`resize`, `focus`, `theme`). The
store and state half (PR-1.10): the core owns the service's `AppState`
(built with ``migrate=True``: the service's instance is the one that
writes the state split, and with ``device=False``: ui-state.json is the
client's from then on) and `SessionStore`, answers `subscribe` with the
snapshot and keeps every subscriber current through `storefeed.StoreFeed`,
and serves `state.get`, `state.set` and every mutation the sidebar, the
window and Preferences make as a `store.*` request, plus the CLI's folder
trust (`trust.*`). PR-1.11 adds the rest, each in a module of its own
the core routes to: the PR hub's events and every gh call
(`prfeed`), the notification history (`notifications`), the session
tools and the MCP socket (`tools`, `start_tools`, `start_mcp`, and
beside it the client reach socket, `reachserver`, `start_reach`; a
UI-bound call is a `tool` event to a client that has the session's tab,
`_tab_client`, or for one that needs only a screen to that one or else
another subscriber, `_tool_client`, answered by `tool-reply`), the
Sandboxed chip's requests (`sandbox`, `start_sandbox`), the diffs' marks
(`diffs`), token use (`tokenuse`) and the jobs (`jobs`). GLib only; nothing
here imports GTK.

**The service decides which keys a client writes** (`state.set`): every
key of `state.SHARED_KEYS` but those only the service writes
(``service_id``, ``ptys``, ``pty_next_id``, ...), and `settings` one service
setting at a time; a device setting, which lives in the client's
ui-state.json and never reaches the service, is `refused`, and so is a
value the key's cleaner would drop, a setting the catalogue
(`state.DEFAULT_SETTINGS`) does not name, and a setting of a type other
than its default's (rule 5: a bool is no int, an int stands in for a
float). A settings write is followed by the
store's two reactions to its title switches (`apply_pr_titles`,
`apply_cli_titles`): the service acting on its own settings.

**The sessions are the service's** (§3.19, PR-1.12a). `sessions` holds a
`hosting.SessionRecord` per live agent pty, built by `spawn` for kind
``agent`` from the request's fields (`SessionOptions`' and the rest of
what `session.Session` takes) and dropped once the pty's exit has been
reported. The record is the session's host and ports; the facts a client
reads off its tab arrive as `session` events (whole on `attach`, changed
fields after); the requests a tab makes of its session (`prompt`, `write`,
`switch`, `send`, `cut`, `close`, ...) are routed to it by its pty. The
MCP identity walk and the Sandboxed chip's requests read `sessions`, and a
box's plan is the session's that runs in it (`hosting.sandbox_plan_of`).

**Busy and the finish verdict are the service's** (§3.6, D29). The
tracker (`tracking.ServiceActivity`, `start_activity`) is fed by the stream
filter's `Progress` events, every pty's output after the filter, the input
frames and the ``/proc`` poll, and sets `busy` and a counted finish's
`unread` on the store's items itself. `store.flags` keeps what a person did
at a client's screen — `status`, `unread` off (the person looked) or on (a
notification its delivery table flagged) — and refuses `busy`,
`backgrounding` and `can_background`, the service's own verdicts.

**The background agents are the service's** (§3.22, PR-1.12d,
`bgagents.BackgroundAgents`, `start_background`): the agent list's poller
and the rows' `background` fact, the /bg handoff a session's
``close {mode: background}`` starts (the fork watch, the pending detach,
the rows' `backgrounding`), the gate (`can_background`), the replay at
start, the repair (the ``session.repair`` job) and the busy feed into the
tracker. `store.flags` refuses `backgrounding` and `can_background`. The
rest of what the window did with the service's files moved with them: a
transcript that moved under a session on worktree entry is followed here
(`sync_transcript_paths`, on every refresh of the store), the archive's
worktree ask reads the transcript here (the ``worktree.check`` job), a
forgotten transcript's files and records go here (`store.forget`), the
archive sweep runs on the service's own timer (`start_housekeeping`, over
`autodelete`), a chat's throwaway folder is made again before a spawn in
it, and `service.status` says whether the service's `gh` is ready.

**The sandbox host is the service's** (`start_sandbox_host`): the
`sandboxplan.SandboxHost` over the service's state, the live grants, the
sweeps and the probe, whose verdict reaches clients as a `sandbox` event
(``what: "probe"``).

**The probe** (D27). With ``COLLINS_DEBUG_API=1`` in the service's
environment the ``debug.*`` requests are served — a session attribute read,
written or called by name, a pty's screen and process facts, a call on the
sandbox host or the live grants — so the e2e checks reach past the protocol
through one door; a service started otherwise refuses them as `unknown`.

A client is anything the transport represents as a `Client`: it has a
`device` name, a sink per pty (`sink_for(pty)`: the object the pty server
hands output and events to), `forget(pty)` for when a pty is gone, and
`deliver(event)` for the store and state events of its subscription. The
socket server (`api.server.SocketClient`, PR-1.12b) is the transport, and
the unit suite's `tests/inproc.py` stands in for it; both give the core
the same dicts, already validated by `api.protocol`, and get the same
replies back.

Spawning is the core's: a client asks for an agent's or a shell's pty in a
directory at a grid, and the core runs the user's `$SHELL` there with the
service's own environment (the login-shell capture, `service.main`) plus the two declarations
that coax the CLI's progress announcements out (`session.agent_environment`,
decided by the `progress_termprop` setting at spawn, as the VTE path did).
For an agent the `Session` is built first and `Session.spawn` settles the
directory, the sandbox plan and the command; its `spawn_shell` is the pty
server's spawn (`spawn_agent_pty`) and `shell_spawned` types the command,
the `sandboxrun.py` wrapper included. A `SpawnError` is refused with the
child's errno in the message, so the tab shows it where it used to show
VTE's spawn error.

`close` with mode ``exit`` or ``background`` and the provider's keystrokes
is the session's graceful close (`Session.begin_close`: the keystrokes,
the nudges, the worktree dialog, the shell's exit, the budgets; a budget
running out is a `close` event the window answers); ``kill``, or `force`,
is the pty's child sent SIGHUP and the master closed (`PtyServer.close`),
with SIGKILL after the grace.

Panel shells (PR-1.8, spec §3.15) are ptys of kind ``shell``: the user's
`$SHELL` with the service's environment and none of the agent's progress
declarations (a panel shell never had them). A sandboxed one (``sandbox``
with the session's ``sandbox_box``) runs `providers.sandboxed_shell_argv`
around the shell, the launcher a sandboxed session's typed line starts
with, on the plan the service's own records hold for that box (the
*sandbox_plan* lookup: the `Session` the box belongs to, one of the core's
own records, `session_for_box`), and is refused when there is none; the plan is the pty's
(its row's ``plan``, read back as the shell's `sandbox_plan`), and a cwd
inside the box's workspace other than where bwrap lands the shell is one
queued ``cd`` away, typed before anything else. A shell belongs to its
session and outlives the clients that show it: what ends one, which ordinal
it has and which session finds it again (`panel.list`) is
`panelshells.PanelShells` (`shells`). ``clear`` on a shell wipes
its model (`PtyServer.clear`); on an agent it is the composer's erase of
the box (the provider's clear keys for what the box holds). The panel history is written here
from the models: by the tab's three saves (`write_panel_history`), and
(PR-1.11, §3.15) when a shell's child exits, from its
model before the model is dropped, under the key and ordinal the shell was
spawned with (`spawn`'s ``history`` and ``ordinal``) or re-filed under
since (`panel.key`, or `PanelShells.rekey` when the session its ``handle``
names resolves; none once the shell's page closed for good, so a closed
shell's history goes with it). The cwd,
foreground and inner-shell reads a panel shell asks of its pty are the pty
server's (`Pty.process_cwd`, `Pty.has_running_command`, `Pty.shell_pid`).

**Jobs** (PR-1.11): `job.start` and `job.cancel` are `jobs.JobRunner`'s,
whose `job` events go to the client that started each one.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from gi.repository import GLib

from .. import (
    APP_ID,
    autodelete,
    bgblock,
    chats,
    clisetup,
    crashresume,
    mcptools,
    newchat,
    notifycenter,
    panelhistory,
    proctree,
    projectfiles,
    providers,
    sandboxgrants,
    sandboxplan,
    sessionenv,
    sessions,
    sshagent,
    trust,
    webcert,
)
from .. import uploads as uploads_mod
from ..activity import PROCESS_POLL_MS
from ..api import protocol
from ..i18n import N_, english
from ..shellinput import shell_command
from ..state import DEFAULT_SETTINGS, MAP, SCALAR, SHARED_KEYS, setting_allowed
from . import (
    bgagents,
    gitfeed,
    hosting,
    jobs,
    panelshells,
    prfeed,
    ptyserver,
    reach,
    reachserver,
    resumer,
    storefeed,
    termstream,
    tokenuse,
    tracking,
    transcripttail,
)
from . import blobs as blobs_mod
from . import diffs as diffs_mod
from . import files as files_mod
from . import keeper as keeper_mod
from . import notifications as notifications_mod
from . import sandbox as sandbox_mod
from . import startsession as startsession_mod
from . import tools as tools_mod
from . import web as web_mod
from . import webdrafts as webdrafts_mod
from .session import CUT_TOO_LARGE_MSGID, PROMPT_BLOCK_MSGID

# The refusal a client translates (§3.14) when it names a transcript the
# service may not tail: `spawn`'s `jsonl_path`, `transcript.set`, `relocate`.
NOT_A_TRANSCRIPT_MSGID = N_("Not a transcript Collins reads")
NO_SUCH_SESSION_MSGID = N_("No such session")

log = logging.getLogger(__name__)

# The requests of the store and state half, besides every ``store.*`` type:
# refused as `unknown` by a core with no store. ``trust.*`` is not gated: the
# CLI's folder trust is a file of the service's machine, not the store's.
_STORE_REQUESTS = frozenset({"subscribe", "state.get", "state.set"})

# What a spawned shell never inherits from the service: the e2e probe's
# flag and stubs (D27: a child cannot tell it runs under a probing
# service), and systemd's per-invocation variables.
SPAWN_ENV_STRIPPED = (
    "COLLINS_DEBUG_API",
    "COLLINS_E2E_STUBS",
    "COLLINS_E2E_STUBS_DATA",
    "NOTIFY_SOCKET",
    "INVOCATION_ID",
    "JOURNAL_STREAM",
)
ALREADY_RUNNING_MSGID = protocol.ALREADY_RUNNING_MSGID
# A session whose pty a keeper holds that this service could not read or
# speak to (`keeper_unread`): a second CLI on its transcript is refused.
HELD_BY_KEEPER_MSGID = N_("This session is running in a keeper this Collins service cannot read")
# How long stop_sessions waits for every close flow (the agent's exit
# budget, the shell's, the SIGKILL grace) before shutting what is left.
STOP_BOUND_S = 30.0
# How long end_sessions gives the close flows before it shuts what is left:
# past the exit's budget and the shell's, for a close some client began and
# left waiting on an answer of its own.
END_BOUND_S = 15.0
END_POLL_MS = 100
# Why a transcript was left where it is, and a worktree: a session in it that
# would not end, or that started meanwhile.
STILL_RUNNING_MSGID = N_("The session is still running")
RUNS_AS_AGENT_MSGID = N_("The session runs as a background agent")
HELD_TRANSCRIPT_MSGID = N_("The session runs under a keeper this service cannot read")
CLEARED_INTO_MSGID = N_("A running session was cleared into this one; stop it first")
UNNAMED_WRITER_MSGID = N_(
    "A session with no known ID is running in this project and may be writing this transcript; stop it first"
)
# How long after its start a session with no known id may be about to write a
# file nobody can date yet, and how much older than a pty's start a file's own
# time may read and still be its child's.
UNNAMED_YOUNG_S = 5.0
UNNAMED_SLACK_S = 2.0
WORKTREE_IN_USE_MSGID = N_("A session is still running in this worktree")
# The row about sessions archived while they ran (note_archived_running).
ARCHIVED_RUNNING_MSGID = N_("Archived sessions still running: {n} ({names})")
ARCHIVED_RUNNING_MORE_MSGID = N_("Archived sessions still running: {n} ({names} and {more} more)")
# How long the one look for sessions archived while they ran waits for the
# first reading of the agent list, and how much of a name its row carries.
ARCHIVED_RUNNING_WAIT_S = 30
ARCHIVED_RUNNING_NAME_MAX = 80
# How long a job's thread waits for its main-loop landing (the repair's
# forward, the worktree ask's sharing verdict) before reporting anyway.
LANDING_WAIT_S = 10.0

# How often the archive sweep asks autodelete whether a day has passed
# (the hour the client's update check rode before PR-1.12d).
SWEEP_POLL_S = 3600


# The requests the service makes of itself (`ServiceCore.ask`).
ASKABLE = frozenset({"spawn", "close", "sandbox.derive", "sandbox.drop"})


@dataclass(frozen=True)
class _AgentFacts:
    """What an agent pty runs, and where, for a session that is put away: its
    session, the id its CLI was launched with while it has none, its own
    directory and the agent's, and when it started."""

    session: str | None
    minted: str
    cwd: str
    agent_cwd: str | None
    started: float


class Client(Protocol):
    """What the core needs of a connected client (the transport's object)."""

    device: str
    term: dict  # its terminal (the hello's ``term``, the ``theme`` event)

    def sink_for(self, pty: int):
        """The sink the pty server hands this client's output and events
        for *pty* (one object per client and pty, kept for the attachment's
        life)."""
        ...

    def forget(self, pty: int) -> None:
        """The pty is gone (exited or closed): drop its sink."""
        ...

    def deliver(self, event: dict) -> None:
        """An event of this client's store and state subscription."""
        ...

    # A transport with a reach channel also has `send_reach(event) -> bool`
    # and `send_reach_frame(stream, flags, offset, data) -> bool`, each
    # False when the client has no such channel now (client reach),
    # `has_reach() -> bool` (whether that channel is open) and the
    # attribute `reach_exec` (whether its hello listed `reach-exec`). The
    # core asks for them by name, so a client without them is one that
    # serves no stream.


# The least time between two bell rows the service posts for one pty
# (`ServiceCore._on_bell`). Each is a synchronous write of state.json and an
# event to every client, and what a program prints is not ours to trust.
BELL_FLOOR_S = 5.0

# Why no session can be launched able to route to a client's network, where
# it is the service's own doing and not the machine's (`reach.probe`): the
# socket its forwarder would connect to is not served.
REACH_NO_SOCKET = "the service has no socket for it"
# What a refused `reach.restart` says.
REACH_RESTART_UNAVAILABLE_MSGID = "Client network is not available on this service: {reason}"
REACH_RESTART_REFUSED_MSGID = "This session cannot be restarted"
# How long after a namespace began to end the shells in it are looked at once
# more: its holder goes with pasta, a few milliseconds after its connection.
REACH_SHELLS_AGAIN_MS = 500
# `web.pair` with no listener, what `web.renew-cert` and `web.revoke` are
# refused, and the title of the web interface's own rows in the notification
# history (`_web_notify`).
WEB_NOT_LISTENING_MSGID = N_("The web interface is not listening")
WEB_NO_ADDRESS_MSGID = N_("The web interface has no address to make a certificate for")
WEB_NO_DEVICE_MSGID = N_("No such device is paired")
WEB_NOT_SAVED_MSGID = N_(
    "Unpaired, but that is not saved yet ({error}). If the service restarts before this is saved, "
    "revoke again."
)
WEB_TITLE = N_("Web interface")
# The title of the rows on what a crash or a reboot took (`_interrupted_notify`).
INTERRUPTED_TITLE = N_("Collins")


# What a refused `close {mode: background}` says for each of the gate's
# codes (`bgblock.background_blocker`); the code itself rides in `args`.
BACKGROUND_REFUSALS = {
    bgblock.BLOCK_NOT_SESSION: "Only a session can be handed to the background",
    bgblock.BLOCK_UNSUPPORTED: "This agent has no background handoff",
    bgblock.BLOCK_UNREGISTERED: "The session is not registered yet; a handoff needs its id and its row",
    bgblock.BLOCK_IN_FLIGHT: "Another handoff is still in flight",
    bgblock.BLOCK_SANDBOXED: "A sandboxed session is never handed to the background",
}


class ServiceCore:
    """The router. See the module docstring."""

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        record: Callable[[int, dict | None], None] | None = None,
        record_next_id: Callable[[int], None] | None = None,
        next_id: int | None = None,
        get_setting: Callable[[str], Any] = lambda key: None,
        environment: Callable[[], dict[str, str]] | None = None,
        on_stream_event: Callable[[int, object], None] | None = None,
        sandbox_plan: Callable[[str], str | None] | None = None,
        agent_socket: Callable[[], str | None] | None = None,
        state=None,
        app_id: str | None = None,
    ) -> None:
        """*record*, *record_next_id* and *next_id* are `AppState.set_pty`,
        `AppState.set_pty_next_id` and `AppState.get_pty_next_id` for this
        service's *app_id* (the pty table of §3.8, by app id: PR-3.6's
        ruling on M4 of the review of PR 629; the default is the
        environment's ``COLLINS_APP_ID``, else the app's); *get_setting*
        reads the service's settings (only ``progress_termprop`` so far);
        *environment* is the session environment of §3.10 (the process's
        own by default); *on_stream_event* hears every stream event
        (progress, bell, title, modes) off every pty, for the service's
        own detection (§3.6); *sandbox_plan* is the plan file the session
        running in a box launched from, by the box's id (None when there
        is none): what a sandboxed panel shell is spawned on. *agent_socket*
        is the logged-in session's ssh agent (`collins.sshagent`), set as
        ``SSH_AUTH_SOCK`` for every unsandboxed spawn; a sandboxed one keeps
        the environment as it was (none: the environment as it is). *state_dir*
        is the pty models' root; the files live in its ``<app id>/``
        subdirectory.

        *state* is the service's `AppState`; given one, the pty table is
        written to it and the settings are read off it (the callables above
        default to its), and `start_store` builds the store over it.
        Without one (a check or a test driving ptys alone) the core is the
        pty half only, and the store's requests are `unknown`."""
        self.state = state
        # Which copy was kept of which phone's draft (`_unseen_drafts`).
        self.draft_copies = webdrafts_mod.Copies()
        # The web interface (`service/web.py`): None without a state, whose
        # settings it is made of; inert until `start_web`.
        self.web: web_mod.WebFront | None = None
        self.store = None
        self.feed: storefeed.StoreFeed | None = None
        self.notifications: notifications_mod.ServiceNotifications | None = None
        self.prs: prfeed.PrFeed | None = None
        self.diffs: diffs_mod.DiffNotes | None = None
        self.app_id = app_id or os.environ.get("COLLINS_APP_ID") or APP_ID
        if state is not None:
            own = self.app_id
            record = record or (lambda pty_id, row: state.set_pty(own, pty_id, row))
            record_next_id = record_next_id or (lambda n: state.set_pty_next_id(own, n))
            if next_id is None:
                next_id = state.get_pty_next_id(own)
            get_setting = state.get_setting
        self._get_setting = get_setting
        # The sessions (§3.19): one record per live agent pty, by pty id.
        self.sessions: dict[int, hosting.SessionRecord] = {}
        self._sandbox_plan = sandbox_plan or (lambda box: hosting.sandbox_plan_of(self._records, box))
        self._environment = environment or (lambda: dict(os.environ))
        self._agent_socket = agent_socket
        # The browser opener's scripts (start_mcp; None until they are written).
        self.browser_bin: str | None = None
        self._stream_listener = on_stream_event
        self.ptys = ptyserver.PtyServer(
            state_dir=Path(state_dir or ptyserver.default_state_dir()) / self.app_id,
            record=record,
            record_next_id=record_next_id,
            next_id=1 if next_id is None else next_id,
            on_event=self._on_stream_event,
            on_exit=self._on_pty_exit,
            on_output=self._on_pty_output,
            on_role=self._on_pty_role,
            on_detach=self._on_pty_detach,
            on_keeper=self._on_new_keeper,
        )
        # The panel shells: whose each is, and what ends one (panelshells).
        self.shells = panelshells.PanelShells(self)
        # The rows last told of an unseen command that is a later id's
        # (`unseen_command`), to be told again whenever one moves.
        self._unseen_spoken: set[str] = set()
        # Client reach: the streams between a session and a client that
        # offered it its network or its machine. Every agent pty's attach,
        # detach, exit and change of active client is told to it below, and
        # who is attached is read off the pty table itself: `_reach_sinks`
        # is pty id -> id(sink) -> (the sink, its client), kept while the
        # sink may be attached (the sink held so its id is not reused).
        # Every agent pty's attach is in it, offer or no offer, which is
        # what `_tab_client` reads too.
        self._reach_sinks: dict[int, dict[int, tuple[object, Client]]] = {}
        # The agent ptys whose bell is about to be posted (`_on_bell`).
        self._bells: set[int] = set()
        # The agent ptys whose bell was posted less than BELL_FLOOR_S ago,
        # and whether another has rung since and is owed a post.
        self._bell_floor: dict[int, bool] = {}
        self._timeout_add = GLib.timeout_add  # a test's own clock goes here
        self._reach_attaching: int | None = None
        self._debug_reach: dict[int, reach.BufferEnd] = {}
        self._debug_reach_routes: dict[int, list[list[str]]] = {}
        self.reach = reach.ReachRelay(
            attached_clients=self._reach_attached,
            active_client=self._reach_active,
            send_primary=self._reach_send_primary,
            send_reach=self._reach_send,
            send_frame=self._reach_send_frame,
            exec_allowed=self.reach_exec_allowed,
            timeout_add=GLib.timeout_add,
            source_remove=GLib.source_remove,
            session_id=lambda pty_id: self.agent_pty_sessions(include_finished=True).get(pty_id),
            has_reach=self._reach_has_channel,
            exec_told=self._reach_exec_told,
        )
        # The socket a session's programs ask for a stream on (start_reach;
        # None until it is up, and for good when it can't be bound).
        self.reach_server: reachserver.ReachServer | None = None
        self._reach_probe: reach.MachineProbe | None = None  # probe_reach
        # The sessions launched able to route whose forwarder is not there.
        self._reach_watch = reach.ReadyWatch(self._reach_failed, GLib.timeout_add, GLib.source_remove)
        # The process that holds each such session's namespace, by agent pty:
        # its pid and when it started, which together are no other process's.
        # What a panel shell of the session joins (`_reach_holder_alive`).
        self._reach_holders: dict[int, tuple[int, int]] = {}
        # The looks for shells whose namespace is over (`_reach_shells_look`).
        self._reach_shells_poll = self._reach_shells_again = 0
        # What every shell finds `collins-client` by (`_spawn_env`): the
        # directory it is in and the socket it asks on. None with no socket.
        self.reach_bin: str | None = None
        self.reach_socket = ""
        self.jobs = jobs.JobRunner()
        # Git over the API (PR-2.1): every git.* request, the blob GET and
        # the watches, answered off the main loop.
        self.git = gitfeed.GitFeed(self)
        # A PR file's blob GET (PR-2.2, `kind=pr`): gh on a thread, no store.
        self.pr_blobs = prfeed.PrBlobs()
        # Files over the API (PR-2.3): the editor's reads, writes and
        # file watches, answered off the main loop.
        self.files = files_mod.Files(self)
        # The image blobs and the uploads (PR-2.7): `kind=file`, `kind=remote`
        # and `kind=icon` GETs and `PUT /api/upload`, each on a thread; the
        # registry of the paths a session's own tool calls named (D38).
        self.image_registry = blobs_mod.ImageRegistry()
        # The files a session's transcript says were delivered, each by the
        # path it resolved to when first seen (D51): what `as=file` admits.
        self.delivered_files = blobs_mod.DeliveredFiles()
        # The device each pending upload came from (PR-3.5): a drop made
        # before its session had an id is served back to that device only.
        self.pending_owners = uploads_mod.PendingOwners()
        # The tree copies fs.paste has in flight, as rows of state.json
        # (PR-3.6, §8): what `remove_inflight_copies` reads at start.
        self.inflight_copies = InflightCopies(self)
        self.file_blobs = blobs_mod.FileBlobs(self)
        self.remote_blobs = blobs_mod.RemoteBlobs(self)
        self.icon_blobs = blobs_mod.IconBlobs(self)
        self.upload_blobs = blobs_mod.UploadBlobs(self)
        self.tools: tools_mod.SessionTools | None = None
        self.sandbox = None  # service.sandbox.SandboxRequests, once start_sandbox ran
        # The sandbox host and the live grants (start_sandbox_host), the
        # tracker (start_activity): None until started (a core that only
        # serves ptys, as a test's).
        self.sandbox_host: sandboxplan.SandboxHost | None = None
        self.sandbox_grants: sandboxgrants.GrantMounts | None = None
        self.activity: tracking.ServiceActivity | None = None
        # The background agents (start_background, PR-1.12d).
        self.background: bgagents.BackgroundAgents | None = None
        # The service's gh, as ghsetup last found it (None: not asked yet),
        # and the archive sweep's timer (start_housekeeping).
        self.gh_status: str | None = None
        self._gh_checking = False
        self._gh_wanted = 0  # bumped by each drop of the answer (check_gh)
        # When the service starts by itself (`protocol.AUTOSTARTS`), as `main`
        # learnt it once at the start; None until then or where it can't be told.
        self.autostart: str | None = None
        self._sweep_source = 0
        self._orphan_sweep_refused = False  # logged once (sweep_orphan_uploads)
        # The e2e probe (D27): served only when the service runs with the
        # flag in its environment.
        self.debug = os.environ.get("COLLINS_DEBUG_API") == "1"
        if state is not None:
            self.web = web_mod.WebFront(
                webcert.web_dir(self.app_id),
                state.get_setting,
                notify=self._web_notify,
                feed=lambda: self.feed,
                core=self,
                debug=self.debug,
            )
        self._started = time.time()
        self._clients: set[int] = set()  # id(client)
        # The subscribed clients, in the order they subscribed: who a
        # UI-bound tool call can go to (_tool_client).
        self._subscribers: list[Client] = []
        # A restart waiting for no session to be busy (restart_when_idle):
        # what to call, and the poll's source.
        self._restart_waiting: Callable[[], None] | None = None
        self._restart_source = 0
        # Agent pty id -> whether its CLI runs (the facts' running_command,
        # hosting.SessionRecord._send_changed): a session counts as running
        # only while it does (cli_changed).
        self._cli_running: dict[int, bool] = {}
        # The sessions being ended because they were put away (end_sessions):
        # each ending's timer, with the ptys it waits for.
        self._endings: dict[int, frozenset[int]] = {}
        # What ran on a pty that has left the table while its hung-up CLI may
        # still live (`PtyServer.stopping`): pty id -> the facts its record
        # went with.
        self._stopping_facts: dict[int, _AgentFacts] = {}
        # The one look for sessions archived while they ran, while it waits.
        self._archived_look = 0
        # Those it has told of in this run: its two halves can name the same.
        self._archived_told: set[str] = set()
        # The plan files the adopted ptys launched from (PR-3.6): what the
        # start-up sweep of plan files keeps.
        self._adopted_plans: set[str] = set()
        # A keeper of another protocol that holds ptys (PR-3.6's ruling on
        # an older keeper): how many it holds; the service runs without one
        # and `service.status` says so (`keeper_mismatch`).
        self.keeper_mismatch = 0
        # Whether a keeper exists for this app id that the service could not
        # read or speak to at start (M3 of the review of PR 629, and its
        # verification's N-M1: an unreadable list, another protocol, one
        # that does not answer): nothing is adopted, dropped, pruned or
        # swept, the rows wait for a service that can read it, and a
        # session they name is refused a second spawn (`keeper_held`).
        self.keeper_unread = False
        self.keeper_unread_reason = ""
        self.keeper_unread_pid: int | None = None  # the unread keeper's pid, when known
        # What `adopt_ptys` tells an interruption by (`set_start_facts`): with
        # neither said it finds none. And whether this run is the one
        # `service_runs` has on record.
        self._boot = ""
        self._keeper_word = crashresume.KEEPER_NONE
        self._run_recorded = False
        self._resumer: resumer.Resumer | None = None  # while there is a plan (start_resume)
        self._interruption_found = False  # this start made the plan, not the last one

    # -- the keeper and the adoption (PR-3.6, §3.10 item 2)

    def attach_keeper(self, client, restart: Callable[[], object] | None = None) -> None:
        """Every spawn goes through *client* (a connected
        `keeper.KeeperClient`) from here on; *restart* brings a new keeper
        when it is lost (`PtyServer._keeper_lost`)."""
        self.ptys.keeper = client
        self.ptys._keeper_restart = restart

    def set_start_facts(self, boot: str, keeper: str) -> None:
        """This boot of the machine (`crashresume.boot_id`) and what the start
        found of the keeper (`crashresume.keeper_word`), before `adopt_ptys`."""
        self._boot = boot
        self._keeper_word = keeper

    def _note_interruption(self, lost: dict[int, dict]) -> None:
        """The rows the keeper has no pty for, about to go: when they went with
        the machine or with the processes that ran them (`crashresume.
        classify`), the sessions they name are kept first, as the plan
        `start_resume` takes up."""
        if self.state is None:
            return
        prev = self.state.get_service_run(self.app_id)
        ended = prev["ended"] if prev is not None else []
        kind = crashresume.classify(prev, self._boot, self._keeper_word) if lost or ended else None
        if kind is None:
            return
        provider = providers.get_provider("claude")

        def size_of(session_id: str, cwd: str) -> int | None:
            try:
                path = self._transcript_for(provider, session_id, cwd)
                return os.stat(path).st_size if path else None
            except OSError:
                return None

        # What a stop with no keeper ended by itself counts for a reboot
        # alone: within one boot somebody asked for that stop.
        entries = crashresume.candidates(lost, ended if kind == crashresume.REBOOT else [], size_of)
        if not entries:
            return
        left = self.state.get_interruption(self.app_id)
        plan = crashresume.new_plan(kind, entries, prev, time.time(), left)
        self._interruption_found = True  # in memory whatever becomes of the write
        try:
            self.state.set_interruption(self.app_id, plan)
        except OSError as exc:
            log.error("the interruption's plan was not written (%s)", exc)

    def _note_run(self) -> None:
        """This run on record as the last one, once the last one was judged.
        What that one's stop ended was judged with it, and goes with its entry:
        the next start finds this run's own, also when its stop is cut short
        before it says anything."""
        if self.state is None:
            return
        now = time.time()
        self._run_recorded = True
        try:
            self.state.set_service_run(
                self.app_id,
                boot=self._boot,
                started=now,
                stopped=0,
                keeper=keeper_mod.client_identity(self.ptys.keeper),
                ended=[],
            )
        except OSError as exc:
            log.error("this run was not recorded (%s)", exc)
        try:
            stamps = self.state.get_auto_resumed()
            self.state.set_auto_resumed(crashresume.clean_auto_resumed(stamps, now))
        except OSError as exc:
            log.error("the old stamps of the loop guard were not cleared (%s)", exc)

    def record_stopping(self) -> None:
        """The stop sequence has begun: what tells a machine that was shut down
        from one that crashed. A run that could not read its keeper wrote no
        record, and leaves the one before it as it is."""
        self._update_run(stopped=time.time())

    def _on_new_keeper(self, client) -> None:
        self._update_run(keeper=keeper_mod.client_identity(client))

    def _update_run(self, **fields) -> None:
        if self.state is None or not self._run_recorded:
            return
        try:
            self.state.set_service_run(self.app_id, **fields)
        except OSError as exc:
            log.error("this run's record was not updated (%s)", exc)

    def start_resume(self) -> None:
        """The service is up: what `adopt_ptys` found an interruption to have
        taken, or the last start left unfinished, is taken up (`resumer`). Not
        beside a keeper that can't be read: the sessions may run in it, and the
        plan waits, as the rows do."""
        if self.state is None or self.store is None or self.keeper_unread:
            return
        if self.state.get_interruption(self.app_id) is None:
            return
        seconds = web_mod.debug_seconds
        try:
            self._resumer = resumer.Resumer(
                self,
                found_now=self._interruption_found,
                settle_s=seconds("COLLINS_RESUME_SETTLE_S", resumer.SETTLE_S, self.debug),
                stagger_s=seconds("COLLINS_RESUME_STAGGER_S", resumer.STAGGER_S, self.debug),
                taken_wait_s=seconds("COLLINS_RESUME_TAKEN_S", resumer.TAKEN_WAIT_S, self.debug),
            )
            self._resumer.start()
        except Exception:
            log.exception("the interrupted sessions could not be taken up")

    def stop_resume(self) -> None:
        """Nothing more is resumed by this service; the plan stays in the state
        for the next. Called again, it does nothing."""
        going, self._resumer = self._resumer, None
        if going is not None:
            try:
                going.stop()
            except Exception:
                log.exception("the resuming of interrupted sessions could not be stopped")

    def adopt_ptys(self) -> list[int]:
        """At start, before the store: every pty the keeper lists whose row
        the state kept for this app id is adopted (`PtyServer.adopt`, at the
        grid the keeper read off the master), an agent's with a
        `SessionRecord` over it (`adopt_session`); a row the keeper has no
        pty for is dropped (the pty died with a service that had no keeper,
        or the keeper was restarted and lost it), once an interruption that
        took it has kept its session (`_note_interruption`); a pty the keeper holds
        with no row is adopted as an anonymous shell (kind ``shell``, its
        cwd read off ``/proc``, no session: PR-3.6's ruling, the review of
        PR 629's Q3) and never signalled for the absence of a row. Then
        every adopted program is made to repaint, a shell no session could
        find is given its hold (`PanelShells.judge`), and the model files of
        ptys not in the table are pruned. **A keeper whose list cannot be
        read leaves everything as it is** (M3): no row dropped, no model
        pruned, nothing adopted; `keeper_unread` says so, and one entry of
        the list that cannot be read is the whole list. Only this app
        id's rows and files are read or touched (M4). Returns the adopted
        ids."""
        keeper = self.ptys.keeper
        rows = self.state.get_ptys(self.app_id) if self.state is not None else {}
        log.info("adoption: %d row(s) in the pty table for %s: %s", len(rows), self.app_id, sorted(rows))
        adopted: list[int] = []
        entries: list[dict] = []
        if self.keeper_unread:
            # A keeper exists that this service cannot read or speak to
            # (`mark_keeper_unread`): its ptys live, so every row and model
            # stays for a service that can (N-M1).
            log.error(
                "a keeper holds this app id's ptys and cannot be read (%s): %d row(s) left as they are",
                self.keeper_unread_reason, len(rows),
            )
            return []
        if keeper is not None:
            try:
                entries = keeper.list(with_fds=True)
            except keeper_mod.KeeperError as exc:
                log.error(
                    "the keeper's list could not be read (%s): %d row(s) left as they are, nothing adopted",
                    exc, len(rows),
                )
                self.mark_keeper_unread("its list could not be read")
                return []
        if not all(_readable_entry(entry) for entry in entries):
            # Each is a pty the keeper holds: passed over, its row would read
            # as one whose session is gone, and so as one to start again.
            log.error(
                "an entry of the keeper's list could not be read: %d row(s) left as they are",
                len(rows),
            )
            for entry in entries:
                fd = entry.get("fd") if isinstance(entry, dict) else None
                if _is_int(fd):
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            self.mark_keeper_unread("an entry of its list could not be read")
            return []
        seen: set[int] = set()
        for entry in entries:
            pty_id, pid, fd = entry["id"], entry["pid"], entry["fd"]
            seen.add(pty_id)
            row = rows.get(pty_id)
            alive = bool(entry.get("alive"))
            grid = (entry.get("cols"), entry.get("rows"))
            if row is None:
                log.warning("pty %d: held by the keeper with no row in the state; adopted as a shell", pty_id)
                # Said in its row from here on: what runs on it is not known,
                # and no hold ever ends it (`Pty.unrecorded`).
                where = proctree.process_cwd(pid) or str(Path.home())
                row = {"kind": "shell", "cwd": where, "unrecorded": True}
            try:
                pty = self.ptys.adopt(pty_id, fd, pid, row, alive=alive, grid=grid)
            except Exception:
                log.exception("pty %d: adopting it failed; left to the keeper", pty_id)
                try:
                    os.close(fd)
                except OSError:
                    pass
                continue
            if not alive:
                status = entry.get("status")
                if isinstance(status, int):
                    try:
                        pty.exit_status = os.waitstatus_to_exitcode(status)
                    except ValueError:
                        pty.exit_status = None
            adopted.append(pty_id)
            if pty.kind != "shell" and alive:
                if pty.plan:
                    self._adopted_plans.add(pty.plan)  # a live agent's (N5)
                try:
                    self.adopt_session(pty)
                except Exception:
                    log.exception("pty %d: no session could be built over the adopted pty", pty_id)
        lost = {pty_id: row for pty_id, row in rows.items() if pty_id not in seen}
        self._note_interruption(lost)  # on the disk before the rows go
        if lost:
            try:
                self.state.remove_ptys(self.app_id, lost)
            except OSError as exc:
                log.error("the removal of the lost rows was not written (%s)", exc)
        self._note_run()
        if rows and not seen:
            log.info("no pty of the %d in the table survived; the rows are dropped", len(rows))
        for pty_id in adopted:
            pty = self.ptys.ptys.get(pty_id)
            if pty is None:
                continue
            if not pty._reaped:
                self.ptys.repaint(pty_id)
            else:
                # Already gone: the EOF its master reads finishes it
                # (`_maybe_finish`); a shell's history is written there.
                GLib.idle_add(self._finish_adopted_dead, pty, priority=GLib.PRIORITY_DEFAULT)
        # Every agent is back by now, so a shell whose own did not come is
        # told from one whose did.
        self.shells.judge_all()
        self._reach_shells_watch()  # a namespace may have ended with no service here
        pruned = self.ptys.prune_models()
        if pruned:
            log.info("pruned %d model file(s) of ptys no longer in the table", pruned)
        if adopted:
            log.info("adopted %d pty(s) from the keeper: %s", len(adopted), adopted)
        return adopted

    def mark_keeper_unread(self, reason: str, pid: int | None = None) -> None:
        """A keeper exists for this app id but this service cannot read it
        or speak its protocol (*reason*; *pid* when known): the adoption
        touches nothing, the sandbox sweeps are skipped, `service.status`
        says so and a session a kept row names is refused a second spawn,
        for as long as that keeper and the row's child live
        (`held_session_ids`)."""
        self.keeper_unread = True
        self.keeper_unread_reason = reason
        self.keeper_unread_pid = pid

    def held_session_ids(self) -> set[str]:
        """The sessions the kept rows name while the keeper is unread: each
        has a CLI running somewhere this service cannot see. A row counts
        only while its child (`pid`) and the unread keeper are alive (V2-S1
        of the verification of PR 629): once the user has stopped that
        keeper, as the dialog advises, its rows are dropped, their models
        pruned, and with none left the service is no longer unread, so the
        sessions resume as any ended session does."""
        if not self.keeper_unread or self.state is None:
            return set()
        keeper_alive = self.keeper_unread_pid is None or keeper_mod.pid_alive(self.keeper_unread_pid)
        held: set[str] = set()
        live_rows = 0
        for pty_id, row in self.state.get_ptys(self.app_id).items():
            pid = row.get("pid")
            whole = isinstance(pid, int) and not isinstance(pid, bool)
            alive = keeper_alive and whole and keeper_mod.pid_alive(pid)
            if not alive:
                log.info("pty %d: its child or its keeper is gone; the row and its model are dropped", pty_id)
                self.state.remove_pty(self.app_id, pty_id)
                try:
                    (self.ptys.state_dir / f"{pty_id}{ptyserver.MODEL_SUFFIX}").unlink()
                except OSError:
                    pass
                continue
            live_rows += 1
            session = row.get("session")
            if isinstance(session, str) and session:
                held.add(session)
        if not live_rows:
            log.info("nothing is held by the unread keeper any more (%s)", self.keeper_unread_reason)
            self.keeper_unread = False
            self.keeper_unread_reason = ""
            self.keeper_unread_pid = None
            self.keeper_mismatch = 0
            self.ptys.prune_models()
        return held

    def _finish_adopted_dead(self, pty: ptyserver.Pty) -> bool:
        if pty.id in self.ptys.ptys and not pty._finished:
            self.ptys._drain(pty)
            self.ptys._finish(pty)
        return GLib.SOURCE_REMOVE

    def adopt_session(self, pty: ptyserver.Pty) -> hosting.SessionRecord:
        """The `SessionRecord` of an adopted agent pty: built from the row
        (its session id, or the one it was launched with, cwd, options, box
        and plan) with nothing typed, the transcript found by the id and
        tailed, and registered as a running session when its CLI owns the
        terminal."""
        provider = providers.get_provider("claude")
        row = dict(pty.options or {})
        env_port = row.pop("env_port", 0)
        options = providers.options_from_record(row or None)
        transcript = self._transcript_for(provider, pty.session, pty.cwd)
        record = hosting.SessionRecord(
            self,
            provider=provider,
            session_id=pty.session,
            options=options,
            cwd=pty.cwd,
            jsonl_path=transcript,
            progress=True,
            progress_env=self._get_setting("progress_termprop") in (None, True),
        )
        if sessionenv.valid_port(env_port):
            record.session.env_port = env_port
        record.grid = (pty.cols, pty.rows)
        record.pty_id = pty.id
        pty.handle = record.handle
        self.sessions[pty.id] = record
        record.session.adopt(pty.cwd, box=pty.box or "", plan=pty.plan, attached=pty.attached)
        self._reach_adopted(record)
        # The constructor only aims the parser at the file; the tail (the
        # file monitor, the backstop poll and the first read) starts here,
        # as `spawn` starts it, or the footer's model and effort, the PR
        # chips and the agent's files stay blank for the rest of the run.
        record.session.set_transcript_path(transcript)
        if not pty.session and pty.cwd:
            # No id yet (its first prompt not sent when the last service
            # stopped, or sent moments before).
            if pty.minted:
                # Its row says which id its CLI was launched with: the
                # transcript is known by name, whenever it was written.
                record.session.minted_id = pty.minted
                record.session.start_resolver(pty.cwd)
            else:
                # The resolver, baselined at the child's start rather than
                # now, so its own transcript is not swallowed (S6 of the
                # review of PR 629).
                since = keeper_mod.process_start_wall(pty.pid) if pty.pid else None
                record.session.start_resolver(pty.cwd, since=since)
        running = False
        try:
            running = bool(record.session.has_running_command())
            # By its name: the foreground may be a startup file's program.
            record.cli_ever_ran = record.session.agent_is_running()
            # One fresh read; the record's own `agent_running` has none yet.
            self.ptys.set_cli(pty, running and record.cli_ever_ran)
        except Exception:
            log.exception("session %s: the adopted pty's foreground could not be read", record.handle)
        if running:
            self._cli_running[pty.id] = True
        if not record.cli_ever_ran:
            # A shell alone, or one the last service was still holding for
            # its CLI: that hold's re-check went with it, and no change
            # will be heard of a CLI that is not up. Or a window showed it,
            # its CLI long gone, with somebody's work in it: the hold is as
            # long as a window may take to come back, which takes it off.
            record.begin_adopted_hold()
        log.info(
            "pty %d: adopted as session %s (%s)", pty.id, pty.session or "unresolved",
            "the CLI runs" if running else "a shell alone",
        )
        return record

    @staticmethod
    def _transcript_for(provider, session_id: str | None, cwd: str) -> str | None:
        """The transcript of *session_id*: the one in *cwd*'s project
        directory, else the newest anywhere under the projects directory;
        None with no id or no file."""
        if not session_id or not sessions._UUID_RE.match(session_id):
            return None
        for path in provider.transcripts_for_cwd(cwd):
            if path.stem == session_id and transcript_path_allowed(str(path)):
                return str(path)
        try:
            candidates = list(provider.projects_dir.glob(f"*/{session_id}.jsonl"))
            allowed = [p for p in candidates if transcript_path_allowed(str(p))]
            found = sorted(allowed, key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return None
        return str(found[0]) if found else None

    @classmethod
    def with_state(cls, **kwargs) -> ServiceCore:
        """The service's core over its own `AppState`: the instance that
        migrates the state split and never writes the device's half (see
        the module docstring). The store is started apart (`start_store`),
        so what must happen between the state and the first scan can (the
        CLI's saved path going on PATH)."""
        from ..state import AppState

        return cls(state=AppState(migrate=True, device=False), **kwargs)

    def start_store(self, store=None) -> None:
        """Build the `SessionStore` over the core's state, publish it and
        start its first scan; or publish *store*, one a test built."""
        if self.state is None:
            raise RuntimeError("the core has no state to build a store over")
        start = store is None
        if store is None:
            from ..store import SessionStore

            store = SessionStore(self.state)
        self.store = store
        self.feed = storefeed.StoreFeed(
            store,
            self.state,
            running=self.running_sessions,
            unlisted=self._unlisted_flags,
            unseen=self.unseen_command,
        )
        # The notification history (PR-1.11): the service's, over the same
        # state, published to the same subscribers.
        self.notifications = notifications_mod.ServiceNotifications(
            self.state,
            get_setting=self._get_setting,
            has_clients=lambda: bool(self._subscribers),
            environment=self._spawn_env,
        )
        # The PR hub is the store's own; its events go to the same
        # subscribers (PR-1.11).
        self.prs = prfeed.PrFeed(store.pr_store)
        store.pr_store.connect("session-changed", self._saved_prs_changed)
        # The marks on each session's diff (PR-1.11, service.diffs).
        self.diffs = diffs_mod.DiffNotes(self.state, self._broadcast, self._get_setting)
        if start:
            store.start()

    def ask_cli_ahead(self) -> None:
        """Ask the `claude` on the PATH whether it takes `--session-id`, on a
        thread, so the first launch after a login finds the answer
        (`Provider.supports_session_id`) and doesn't wait for a cold CLI on
        the main loop. Nothing waits for it either."""

        def work() -> None:
            try:
                providers.get_provider("claude").supports_session_id()
            except Exception:  # noqa: BLE001 - the first launch asks for itself
                log.warning("could not ask the CLI for its flags ahead of a launch", exc_info=True)

        threading.Thread(target=work, name="cli-help", daemon=True).start()

    # -- clients

    def client_connected(self, client: Client) -> None:
        self._clients.add(id(client))

    def client_gone(self, client: Client) -> None:
        """A client went away however it went: nothing changes on the
        service but "no client is attached" (§3.1 rule 5)."""
        self._clients.discard(id(client))
        self.jobs.forget(client.deliver)
        self.git.client_gone(client)
        self.files.client_gone(client)
        self._subscribers = [c for c in self._subscribers if c is not client]
        if self.tools is not None:
            self.tools.client_gone(client)
        # Its reach streams end and its offers go, before the detaches
        # below pass the role on (which re-picks who serves each pty).
        self._reach_tell("client_gone", client)
        if self.feed is not None:
            self.feed.unsubscribe(client)
        if self.notifications is not None:
            self.notifications.unsubscribe(client)
        if self.prs is not None:
            self.prs.unsubscribe(client)
        for pty_id in list(self.ptys.ptys):
            sink = client.sink_for(pty_id)
            self._reach_forget_sink(pty_id, sink)
            record = self.sessions.get(pty_id)
            if record is not None:
                # A cut whose composer went with the client is called off;
                # nothing else about the session changes — but a close
                # whose budget this client was told of is forced once no
                # client is left to answer (`client_detached`).
                record.client_gone(sink)
                record.asker_gone(client)
            self.ptys.detach(pty_id, sink)
            if record is not None:
                record.client_detached()

    # -- requests

    def handle(self, message: protocol.Message, client: Client) -> dict:
        """Answer a validated request: the reply dict (`protocol.reply`) or a
        refusal (`protocol.refuse`)."""
        handler = getattr(self, "_req_" + message.type.replace(".", "_").replace("-", "_"), None)
        if handler is None or (message.type.startswith("debug.") and not self.debug):
            return protocol.refuse(
                message.id, protocol.ERROR_UNKNOWN, "{type}: not served here", {"type": message.type}
            )
        if message.type in _STORE_REQUESTS or message.type.startswith("store."):
            if self.feed is None:
                return protocol.refuse(
                    message.id, protocol.ERROR_UNKNOWN, "{type}: not served here", {"type": message.type}
                )
            return handler(message, client)
        try:
            return handler(message, client)
        except KeyError:
            return protocol.refuse(
                message.id, protocol.ERROR_GONE, protocol.PTY_GONE_MSGID, {"pty": message.get("pty")}
            )
        except Exception:
            # One request's failure is that request's (rule 4): the service
            # hosts every session, so a read of a CLI internal that moved
            # (the box, the transcript, the process tree) is logged and
            # refused, never raised through the router.
            log.exception("%s: the handler failed", message.type)
            return protocol.refuse(
                message.id, protocol.ERROR_FAILED, "{type}: failed on the service", {"type": message.type}
            )

    def ask(self, fields: dict) -> dict:
        """A request the service makes of itself, held to the table and
        routed as a client's is, with no client behind it: the reply or the
        refusal, as `handle` answers. For work a window used to ask for
        that is the service's own now (`startsession`: a `spawn`, a
        `sandbox.derive`), so it goes down the one road everything else
        does. Only the types in `ASKABLE`: each is answered at once by a
        handler that reads no client."""
        if fields.get("t") not in ASKABLE:
            return protocol.refuse(
                0, protocol.ERROR_REFUSED, "{type}: not served here", {"type": str(fields.get("t"))}
            )
        checked = protocol.validate({"id": 0, **fields}, protocol.CLIENT)
        if isinstance(checked, protocol.Refusal):
            return protocol.refuse(0, checked.error, checked.msgid, checked.args)
        answer = self.handle(checked, None)
        if isinstance(answer, protocol.Deferred):
            return protocol.refuse(
                0, protocol.ERROR_FAILED, "{type}: failed on the service", {"type": checked.type}
            )
        return answer

    def reach_child(self, parent, pty_id: int) -> None:
        """Session *parent*'s start_session made the session on agent pty
        *pty_id*: the new one's `reach` event names the parent's pty, to
        the clients that lend the parent something as well. What they make
        of it is theirs (`ReachClient` lends the child the same): nothing
        is offered or served here."""
        parent_pty = self._pty_of_session(parent)
        if parent_pty is not None and self._reach_pty(pty_id) is not None:
            self._reach_tell("child_started", pty_id, parent_pty)

    def show_pty(self, session, pty_id: int, cwd: str) -> bool:
        """Tell *session*'s active client of agent pty *pty_id*, which the
        service just started in *cwd* for it (`pty.show`; start_session's
        sibling); a window opens a tab on it when it shows no other session.
        Whether a client was told: with none attached nothing is, and the
        pty is a running row in the next window."""
        client = self._tool_client(session)
        if client is None:
            return False
        event = {"t": "pty.show", "pty": pty_id, "cwd": cwd, "handle": session.handle}
        checked = protocol.validate(dict(event), protocol.SERVICE)
        if isinstance(checked, protocol.Refusal):
            log.warning("pty.show: an event the protocol refuses: %s", checked.msgid)
            return False
        try:
            client.deliver(event)
        except Exception:
            log.exception("pty.show: a client's delivery failed")
            return False
        return True

    def deliver(self, event: protocol.Message, client: Client) -> None:
        """A validated client event (`resize`, `focus`, `theme`)."""
        handler = getattr(self, "_ev_" + event.type.replace(".", "_").replace("-", "_"), None)
        if handler is None:
            return
        try:
            handler(event, client)
        except KeyError:
            pass

    def _req_spawn(self, message: protocol.Message, client: Client) -> dict:
        if message.get("kind") != "shell":
            return self._spawn_agent(message, client)
        shell = os.environ.get("SHELL") or "/bin/bash"
        cwd = message.get("cwd")
        if why := self.held_msgid(cwd):
            return protocol.refuse(message.id, protocol.ERROR_REFUSED, why)
        # A chat's throwaway folder may have been swept since (PR-1.12d: the
        # client never makes it).
        chats.ensure_chat_dir(cwd)
        # D39: the client sends the cwd it has and never looks; a cwd that
        # is no directory here starts the shell in this machine's home.
        cwd = spawn_cwd(cwd)
        owner = self._owner_of(message.get("handle"))
        joins = bool(message.get("reach"))
        if joins and (refused := self._reach_shell_refused(message, owner)) is not None:
            return refused
        # (One in its session's network has a client's network by what it is,
        # whatever the session's own stands at in this moment.)
        env = self._spawn_env(
            sandboxed=bool(message.get("sandbox")),
            extra=self._session_env(self.sessions.get(owner), ready=True if joins else None),
        )
        cols = message.get("cols") or ptyserver.termscreen.DEFAULT_COLS
        rows = message.get("rows") or ptyserver.termscreen.DEFAULT_ROWS
        argv = [shell]
        box = plan = None
        if message.get("sandbox"):
            box = message.get("sandbox_box") or ""
            plan = self._sandbox_plan(box) if box else None
            if not plan:
                # No box to run in: nothing is spawned rather than a
                # shell that would run unconfined under that title.
                return protocol.refuse(
                    message.id,
                    protocol.ERROR_REFUSED,
                    "no sandbox plan for this session — the shell was not started",
                )
            argv = providers.sandboxed_shell_argv(plan, shell)
        joined = None
        if joins:
            argv = self._reach_join_argv(owner, argv)
            pid, start = self._reach_holders[owner]
            joined = {"pty": owner, "pid": pid, "start": start}
        # One that names its session and no key is filed under the session's
        # id when it has one, as those it had before it got the id were. One in
        # its session's network is that session's whatever key the request
        # names (`PanelShells.stays`): a window's may be a moment behind.
        named = None if joins else message.get("history")
        history = named or self.shells.key_for(owner)
        try:
            # A panel shell is the user's own: no progress declarations,
            # which the VTE path never gave one either.
            pty_id = self._spawn_pty(
                "shell",
                argv,
                cwd,
                env,
                cols,
                rows,
                session=message.get("session"),
                box=box,
                plan=plan,
                progress=False,
                history=history,
                ordinal=self.shells.ordinal_for(message.get("ordinal"), history, owner),
                owner=owner,
                reach=joined,
            )
        except ptyserver.SpawnError as exc:
            return _spawn_refusal(message, exc)
        except (OSError, ValueError) as exc:
            return protocol.refuse(
                message.id, protocol.ERROR_FAILED, "failed to start shell: {msg}", {"msg": str(exc)}
            )
        pty = self.ptys.get(pty_id)
        pty.handle = message.get("handle")
        self.shells.opened(pty)
        if plan:
            self._enter_cwd_in_box(pty_id, plan, cwd)
        fields = {"pty": pty_id, "cols": pty.cols, "rows": pty.rows, "cwd": pty.cwd, "ordinal": pty.ordinal}
        if joins:
            self._reach_shells_watch()
            fields["reach"] = ptyserver.REACH_JOINED
        return protocol.reply(message.id, **fields)

    def held_msgid(self, cwd: object, transcript: object = None, worktree: bool = False) -> str:
        """Why nothing may start in *cwd* right now, as a msgid; "" when it
        may. It is in a worktree whose background agent is being stopped, and
        which may be deleted with it; or *transcript*, resumed, goes back into
        that one by itself wherever it starts; or the launch asks the CLI for
        a *worktree*, which may be that one, in the same repository. On the
        main loop, so of a transcript only its name and its end are read."""
        if self.background is None or not self.background.holding:
            return ""
        where = cwd if isinstance(cwd, str) else ""
        if where and self.background.held(where):
            return bgagents.HELD_MSGID
        if isinstance(transcript, (str, Path)) and transcript:
            if self.background.held_transcript(Path(transcript)):
                return bgagents.HELD_MSGID
        if worktree and where and self.background.held_repository(where):
            return bgagents.HELD_REPOSITORY_MSGID
        return ""

    def _spawn_pty(
        self, kind: str, argv: list[str], cwd: str, *rest, worktree: bool = False, **more
    ) -> int:
        """`PtyServer.spawn`, and the only way to it from here: nothing starts
        where an agent is being stopped (`_HeldError`), nor, with *worktree*,
        a CLI asked for one in its repository."""
        if why := self.held_msgid(cwd, worktree=worktree):
            raise _HeldError(why, cwd)
        return self.ptys.spawn(kind, argv, cwd, *rest, **more)

    # -- the sessions (§3.19)

    def _owner_of(self, handle: str | None) -> int | None:
        """The live agent pty of the session a client names by *handle*
        (`Pty.owner`); None for no handle and for one that names nobody."""
        if not handle:
            return None
        for pty_id, record in self.sessions.items():
            if record.handle == handle and record.pty() is not None:
                return pty_id
        return None

    def _pty_of_session(self, session) -> int | None:
        """The live agent pty *session* (a `service.session.Session`) sits on."""
        for pty_id, record in self.sessions.items():
            if record.session is session and record.pty() is not None:
                return pty_id
        return None

    def _session_of_pty(self, pty_id: int):
        """The `Session` on the live agent pty *pty_id*, else None."""
        record = self.sessions.get(pty_id)
        return record.session if record is not None and record.pty() is not None else None

    def _records(self) -> list[hosting.SessionRecord]:
        return list(self.sessions.values())

    def _sessions_list(self) -> list:
        """Every live session (`SessionTools`' and `SandboxRequests`' lookup)."""
        return [record.session for record in self.sessions.values()]

    def _record(self, message: protocol.Message) -> hosting.SessionRecord:
        """The session record the request's pty names (KeyError: gone)."""
        pty_id = message.get("pty")
        record = self.sessions.get(pty_id)
        if record is None:
            raise KeyError(pty_id)
        return record

    def session_for_box(self, box: str) -> hosting.SessionRecord | None:
        for record in self.sessions.values():
            if record.session.sandbox_box == box:
                return record
        return None

    def _spawn_agent(self, message: protocol.Message, client: Client) -> dict:
        """An agent's pty: the `Session` built from the request's fields,
        then `Session.spawn`, whose `spawn_shell` is `spawn_agent_pty`
        below; the reply is the pty and the session's handle, or the
        spawn's refusal."""
        provider = providers.get_provider(message.get("provider") or "claude")
        jsonl_path = message.get("jsonl_path")
        if jsonl_path is not None and not transcript_path_allowed(jsonl_path):
            # The same confinement as `transcript.set` and `relocate` (rule
            # 5): a client names a transcript the service tails only under
            # the projects or chats directory. The spawn is refused, not
            # started without the field: a resume with no transcript would
            # be a tab with no facts and no refusal painted anywhere.
            return protocol.refuse(message.id, protocol.ERROR_REFUSED, NOT_A_TRANSCRIPT_MSGID)
        # A resume and a --continue cut no worktree, whatever the request says.
        cuts = message.get("worktree") and not (message.get("session") or message.get("continue_recent"))
        if why := self.held_msgid(message.get("cwd"), jsonl_path, worktree=bool(cuts)):
            return protocol.refuse(message.id, protocol.ERROR_REFUSED, why)
        options = self._launch_options(message)
        if options is not None and message.get("sandbox") and not options.sandbox_plan:
            options = self._box_for_launch(message, options)
        wanted = message.get("session")
        if wanted and not message.get("fork") and wanted in self.held_session_ids():
            # Its CLI runs in a keeper this service cannot read (N-S2): a
            # second CLI on the transcript is refused, as for a running pty.
            return protocol.refuse(message.id, protocol.ERROR_REFUSED, HELD_BY_KEEPER_MSGID)
        # A fork starts its own conversation: no running pty of its origin
        # stands in for it, and none is closed for it (PR-1.12c review).
        if wanted and not message.get("fork"):
            for live in self._records():
                if live.pty_id not in self.ptys.ptys or live.session.session_id != wanted:
                    continue
                if live.session.fork:
                    # A fork's pty is no view of the session it forked
                    # from: neither attached to nor closed for it.
                    continue
                if live.session.has_running_command():
                    # Two CLIs on one transcript would both write it; the
                    # client (PR-1.12c) attaches to the running pty it names;
                    # a client that cannot paints it where a spawn error goes.
                    return protocol.refuse(
                        message.id, protocol.ERROR_REFUSED, ALREADY_RUNNING_MSGID, {"pty": live.pty_id}
                    )
                # The CLI left and only the shell sits on the pty (a quit
                # before 1.12c's attach): that pty is ended, its row and
                # history kept, and the resume takes a fresh one, with the
                # session's panel shells (`_launch_agent`), unless they were
                # to go with this pty: a stop this resume did not wait for.
                log.info("spawn: session %s has a shell-only pty %d; closing it", wanted, live.pty_id)
                if live.stopped:
                    try:
                        self.shells.agent_exited(self.ptys.get(live.pty_id), wanted, stopped=True)
                    except Exception:
                        log.exception("pty %d: its session's panel shells could not be ended", live.pty_id)
                live.session.end_close()
                self.ptys.close(live.pty_id)
        # A fork launched with an id of its own is a new session from here on:
        # only the command, and what this request settles above and below (its
        # box, its reach, the directory put back), know of its origin. A CLI
        # that takes no id leaves it a session that wears its origin's.
        forks = bool(wanted and message.get("fork") and provider.supports_session_id())
        record = hosting.SessionRecord(
            self,
            provider=provider,
            session_id=None if forks else wanted,
            fork=bool(message.get("fork")) and not forks,
            fork_of=wanted if forks else None,
            options=options,
            continue_recent=bool(message.get("continue_recent")),
            cwd=message.get("cwd"),
            jsonl_path=message.get("jsonl_path"),
            # The service's ProgressWatch reads the stream's Progress events,
            # so no VTE version is asked (§3.19); the declarations that coax
            # them out of the CLI follow the setting at spawn, as before.
            progress=True,
            progress_env=self._get_setting("progress_termprop") in (None, True),
        )
        record.grid = (
            message.get("cols") or ptyserver.termscreen.DEFAULT_COLS,
            message.get("rows") or ptyserver.termscreen.DEFAULT_ROWS,
        )
        session = record.session
        session.fork_resolve = bool(message.get("fork_resolve")) and not forks
        prompt = message.get("prompt")
        if prompt:
            session.hold_new_chat_prompt(prompt)
        try:
            session.reach_asked = self._reach_wanted(message)
        except Exception:
            # Nothing of client reach can stop a launch (as below).
            log.exception("reading how the session was to launch failed; it launches plainly")
        # A fork's tail stays on its origin's transcript until its own is bound:
        # the model and the effort it goes on with are there from the start.
        session.set_transcript_path(jsonl_path)
        # A chat's throwaway folder may have been swept or trashed since:
        # made again rather than the spawn falling back to $HOME (what the
        # window did before it opened the tab, PR-1.12d).
        chats.ensure_chat_dir(message.get("cwd"))
        if client is None:
            # `ask`'s: nobody is coming, and a shell left alone is ended at once.
            return self._launch_agent(message, record)
        # Its tab attaches when it has the reply: a CLI seen up and gone
        # before that (inside this request, even) leaves a shell that is the
        # tab's to show, not one alone. The wait's clock starts as the launch
        # ends, and however it ends: no failure leaves a pty awaited for good.
        record.await_attach(client)
        try:
            return self._launch_agent(message, record)
        finally:
            record.spawn_answered()

    def _launch_agent(self, message: protocol.Message, record: hosting.SessionRecord) -> dict:
        """`_spawn_agent`'s second half: *record*'s session spawned and told
        of, and the reply."""
        session, prompt, jsonl_path = record.session, message.get("prompt"), message.get("jsonl_path")
        try:
            session.spawn(message.get("cwd"), message.get("session"))
            if record.spawn_error is not None:
                return _spawn_refusal(message, record.spawn_error)
            if record.pty_id is None:
                return protocol.refuse(
                    message.id, protocol.ERROR_FAILED, "failed to start shell: {msg}", {"msg": "no pty"}
                )
            forks = session.fork_of is not None
            fresh = message.get("session") is None or forks
            if forks:
                # With no id in its command nothing it could bind is its own.
                if session.minted_id is not None or session.launch_pending:
                    session.start_resolver(session.cwd or message.get("cwd"))
            elif jsonl_path is None and fresh:
                session.start_resolver(session.cwd or message.get("cwd"))
            elif session.fork_resolve:
                session.start_resolver(session.cwd or message.get("cwd"))
            if prompt:
                session.start_new_chat_prompt_poll()
            if self.activity is not None:
                self.activity.started(record, fresh=fresh)
            try:
                self._reach_launched(message, record)
            except Exception:
                # Nothing of client reach can stop a launch: the session
                # is up, and its `reach` event says `off` until told.
                log.exception("pty %d: recording how the session was launched failed", record.pty_id)
        except Exception:
            # The router answers `failed`; a pty already live under the
            # record would otherwise stay in `sessions` with no client ever
            # told of it to attach or close. Closing it runs the exit's own
            # clean-up (`_on_pty_exit`: the session's, the record dropped).
            if record.pty_id is not None and self.ptys.ptys.get(record.pty_id) is not None:
                log.exception("session %s: the spawn failed after its pty was live; closed", record.handle)
                self.ptys.close(record.pty_id)
            raise
        pty = self.ptys.get(record.pty_id)
        resumed = message.get("session")
        if resumed:
            try:
                self.shells.take_over(record, resumed)
            except Exception:
                # Nor can anything of its panel shells: the session is up.
                log.exception("pty %d: its session's panel shells could not be taken over", record.pty_id)
        # Every subscriber's sidebar hears of the new agent pty (PR-1.12c).
        # The broadcast is queued before the reply is returned, but the
        # requester's client lands the reply first (a `call` returns before
        # the events the reply implies are drained, api.client), so its tab
        # knows its own pty by the time the table names it.
        self.publish_pty(record.pty_id)
        if self.background is not None:
            self.background.sessions_changed()
        # `cwd` (D39): where the session's shell started, which is the
        # request's unless that was no directory here (`Session.spawn`'s
        # fallback: the repository of a worktree that is gone, else this
        # machine's home). The pty's row carries the same.
        return protocol.reply(
            message.id,
            pty=record.pty_id,
            cols=pty.cols,
            rows=pty.rows,
            handle=record.handle,
            cwd=session.cwd or pty.cwd,
        )

    def _reach_wanted(self, message: protocol.Message) -> bool:
        """Whether an agent spawn is to launch able to route to a client's
        network: the request's `reach` when it says, else what a resumed
        session was last launched with (a fork launches as the session it
        forks did), else, for a new session, the `reach_new_sessions`
        setting. A --continue is no new session, and which one it resumes
        is not known yet: it launches plainly."""
        asked = message.get("reach")
        if asked is not None:
            return bool(asked)
        session_id = message.get("session")
        if session_id:
            return self.state is not None and self.state.reach_session(session_id) is True
        if message.get("continue_recent"):
            return False
        return self._get_setting("reach_new_sessions") is True

    def _reach_launched(self, message: protocol.Message, record: hosting.SessionRecord) -> None:
        """An agent spawn has its pty: what it was launched with is recorded
        for a session that has its id (a new one's is as the id resolves).
        Nothing is written for a resume that only follows its record."""
        session, session_id = record.session, message.get("session")
        if session.reach_asked:
            self.reach_launch_settled(record)
        if self.state is None or not session_id or message.get("fork"):
            return
        if session.reach_asked or message.get("reach") is not None:
            self.state.set_reach_session(session_id, session.reach_asked)

    def reach_launch_config(self, record: hosting.SessionRecord) -> str | None:
        """The config file of a launch able to route (`SessionHost.
        reach_config`), or None when this service can't make such a launch:
        whatever fails here, the session launches plainly. Before the spawn
        there is no pty to name in it: `spawn_agent_pty` writes it then. A
        config that can't be written is missing, which the launcher takes
        as it takes any other that is no good: it starts the session
        plainly."""
        try:
            status = self.reach_status()
            if status != "available":
                log.info("session %s: launched without a client's network: %s", record.handle, status)
                return None
            path = os.path.join(sandboxplan.reach_config_dir(self.app_id), f"{uuid.uuid4()}.json")
            if record.pty_id is not None and not self._write_reach_config(path, record):
                return None
            return path
        except Exception:
            log.exception("session %s: no launch with a client's network", record.handle)
            return None

    def _write_reach_config(self, path: str, record: hosting.SessionRecord) -> bool:
        return reach.write_config(
            path,
            self._reach_probed(),
            self.reach_socket or "",
            record.pty_id,
            self._reach_launch_env(record),
        )

    def _reach_launch_env(self, record: hosting.SessionRecord) -> dict[str, str]:
        """The variables *record*'s launch carries for a session that comes
        up able to route: of each name `reach_session_env` sets, what a new
        terminal of that session would start with, so a line of the session's
        own wins and a `PATH` keeps the helper in front. Not in the pty's
        environment: its shell is outside the namespace, and stays when the
        session is restarted in it. Read at each launch. {} on any failure,
        which is said without what was in the lists."""
        try:
            names = [name for name, _value in sessionenv.parse_lines(self._get_setting("reach_session_env"))]
            if not names:
                return {}
            session = record.session
            extra = self._session_env(record, ready=True)
            env = self._spawn_env(sandboxed=session.sandboxed or bool(session.sandbox_box), extra=extra)
            return {
                name: env[name] for name in names if name in extra and name not in ptyserver.SPAWN_ENV_SET
            }
        except Exception as exc:  # nothing of this can stop a launch
            log.warning(
                "session %s: launched without the client network's variables (%s)",
                record.handle,
                type(exc).__name__,
            )
            return {}

    def reach_launch_settled(self, record: hosting.SessionRecord) -> None:
        """A launch asked to be able to route, or one after it, is about to
        be typed (`SessionHost.reach_settled`): its `reach` event says
        `starting` when the line has the launcher in it, `unavailable` when
        that was asked for and could not be, `off` otherwise (never asked, or
        attached to an agent the CLI's daemon runs). A wait for the forwarder
        of the launch before is over, and the pty's row carries the options
        as they are now, for the service that adopts it."""
        pty = record.pty()
        if pty is None:
            return  # the spawn's own: `_spawn_agent` comes back to it
        self._reach_watch.settle(pty.id)
        if record.session.reach_refused:
            reason = reach.REASON_UNAVAILABLE
        else:
            reason = reach.REASON_STARTING if self._reach_owed(record) else reach.REASON_OFF
        self._reach_tell("set_reason", pty.id, reason)
        pty.options = self._row_options(record.session)
        self.ptys._record_row(pty)

    @staticmethod
    def _launch_options(message: protocol.Message):
        """The `SessionOptions` a spawn request carries, None when it
        carries none of them (a plain resume)."""
        names = ("model", "effort", "permission_mode", "add_dirs", "worktree", "worktree_name",
                 "sandbox", "sandbox_box", "sandbox_plan")
        if all(message.get(name) is None for name in names):
            return None
        return providers.SessionOptions(
            model=message.get("model") or "",
            effort=message.get("effort") or "",
            permission_mode=message.get("permission_mode") or "",
            add_dirs=tuple(message.get("add_dirs") or ()),
            worktree=bool(message.get("worktree")),
            worktree_name=message.get("worktree_name") or "",
            sandbox=bool(message.get("sandbox")),
            sandbox_plan=message.get("sandbox_plan") or "",
            sandbox_box=message.get("sandbox_box") or "",
        )

    def _box_for_launch(self, message: protocol.Message, options):
        """The box a sandboxed resume or fork runs in (what MainWindow.
        open_session minted before the sessions were the service's): a
        fork gets a box of its own seeded with a copy of its origin's
        grants and tool switches, taken once; a resumed session with no
        box yet (recorded before the boxes, or its transcript back from the
        trash) gets one here, recorded against its id, starting with its
        project's defaults. A fresh session's box is the launch's own."""
        session_id, host, state = message.get("session"), self.sandbox_host, self.state
        if not session_id or host is None or state is None:
            return options
        cwd = message.get("cwd") or ""
        box = options.sandbox_box or state.sandbox_box(session_id)
        if message.get("fork"):
            origin = box
            box = host.mint_box(cwd, seed=False)
            grants = state.get_sandbox_grants(origin) if origin else []
            if grants:
                state.set_sandbox_grants(box, grants)
            host.copy_tools(origin, box)
        elif not box:
            box = host.mint_box(cwd)
            state.set_sandboxed(session_id, True, box=box)
        return providers.replace_options(options, sandbox_box=box)

    def _spawn_env(self, sandboxed: bool = False, extra: dict[str, str] | None = None) -> dict[str, str]:
        """The environment a shell spawns with: the service's own, less the
        e2e probe's flag (D27: a child never sees it, so a check's agent
        shell cannot tell it runs under a probing service), with the
        logged-in session's ssh agent as ``SSH_AUTH_SOCK`` unless the pty
        is *sandboxed*: a box's agent, when its `sandbox_share_ssh` is on,
        goes in through the plan (the socket bound, the variable set by
        bwrap: `sandboxplan.build_plan`), never through this
        environment. With `redirect_browser_opens` on, an unsandboxed pty
        gets the browser redirect too (`mcptools.browser_environment`).
        Every pty, a sandboxed one's included, finds `collins-client`
        (`mcptools.reach_environment`): whose session a program is, and
        whether it may run anything, is asked of the program when it calls
        (`_reach_caller`, `ReachRelay.open_exec`), not guessed here.

        *extra* is a session's own variables (`_session_env`), over all of
        that but two directories: whatever `PATH` they say, `collins-client`
        and the browser redirect's `xdg-open` stay in front of it. A box has
        them by inheriting this environment, less what its plan strips and
        under what its plan sets."""
        extra = dict(extra or {})
        env = dict(self._environment())
        for name in SPAWN_ENV_STRIPPED:
            env.pop(name, None)
        if self._agent_socket is not None and not sandboxed:
            sshagent.apply(env, self._agent_socket())
        if "PATH" in extra:
            env["PATH"] = extra.pop("PATH")
        bin_dir = self.browser_bin
        if bin_dir and not sandboxed and self._get_setting("redirect_browser_opens") in (None, True):
            # A box has neither the scripts' directory nor, by default, the
            # tool (collins-sandboxed-sessions): its shells open browsers as
            # they always did.
            env = mcptools.browser_environment(env, bin_dir)
        env.update(extra)
        return mcptools.reach_environment(env, self.reach_bin, self.reach_socket)

    def _session_env(self, record: hosting.SessionRecord | None, ready: bool | None = None) -> dict[str, str]:
        """The variables a session starts with, for its agent's pty and for
        each of its terminals (`sessionenv.build`): the `session_env` setting,
        with *ready* the `reach_session_env` one (None: as the session stands,
        `_env_ready`), and its own. {} for a shell of no session. Read as a
        pty is spawned and never again: a program keeps what it started with.
        The agent's pty never has the second list, whose agent gets it from
        its launcher (`_reach_launch_env`).

        `{port}` is picked the first time a variable asks for it and kept
        with the agent's pty (`_row_options`), so the session's terminals,
        and a service that adopts them, say the same one.

        Nothing of this can stop a pty: on any failure it starts with none of
        them, never with some, which is said without what was in the lists."""
        if record is None:
            return {}
        try:
            return self._build_session_env(record, ready)
        except Exception as exc:  # its text could hold a value
            log.warning(
                "session %s: started without its variables (%s)", record.handle, type(exc).__name__
            )
            return {}

    def _build_session_env(self, record: hosting.SessionRecord, ready: bool | None) -> dict[str, str]:
        session, own = record.session, []
        session_id = self._env_session_id(record)
        if session_id and self.state is not None:
            own = self.state.session_env(session_id)
        lists = (self._get_setting("session_env"), self._get_setting("reach_session_env"), own)
        if ready is None:
            ready = self._env_ready(record)
        if not session.env_port and sessionenv.needs_port(*lists, ready=ready):
            session.env_port = sessionenv.pick_port(
                {other.session.env_port for other in self._records() if other is not record}
            )
            if not session.env_port:
                log.warning("session %s: no free port for its variables; they are left out", record.handle)
            elif (pty := record.pty()) is not None:  # else the spawn's own, which writes the row
                pty.options = self._row_options(session)
                self.ptys._record_row(pty)
        return sessionenv.build(*lists, ready=ready, port=session.env_port, session=session_id)

    @staticmethod
    def _env_session_id(record: hosting.SessionRecord) -> str:
        """The id of the conversation *record* runs, "" while nobody knows
        it: the one it was launched with counts from the start."""
        session = record.session
        if session.fork:
            return record.forked or ""  # it wears its origin's until then
        return session.session_id or session.minted_id or ""

    def _env_ready(self, record: hosting.SessionRecord) -> bool:
        """Whether a terminal opened now is one of a session able to route:
        *record*'s line has the launcher in it, and the service has not said
        that its launch failed. A first spawn that waits for its worktree has
        no line yet: it is what was asked and this machine can do."""
        session = record.session
        if session.launch_settled:
            return self._reach_owed(record) and self.reach.reason(record.pty_id) != reach.REASON_FAILED
        try:
            return session.reach_asked and self.reach_status() == "available"
        except Exception:  # nothing of client reach can stop a launch
            log.exception("session %s: whether it is to be able to route could not be read", record.handle)
            return False

    @staticmethod
    def _row_options(session) -> dict | None:
        """The options an agent pty's row carries, for the service that
        adopts it: the launch's, and the session's `{port}` once it has one."""
        options = providers.options_record(session.options)
        if session.env_port:
            options = {**(options or {}), "env_port": session.env_port}
        return options

    def spawn_agent_pty(self, record: hosting.SessionRecord, cwd: str) -> None:
        """The session's `spawn_shell`: the user's shell on a new pty in
        *cwd*, the record bound to it. A refusal is kept on the record for
        the `spawn` reply (`SpawnError`); nothing is spawned."""
        shell = os.environ.get("SHELL") or "/bin/bash"
        session = record.session
        cols, rows = record.grid
        try:
            pty_id = self._spawn_pty(
                "agent",
                [shell],
                cwd,
                self._spawn_env(
                    sandboxed=session.sandboxed or bool(session.sandbox_box),
                    extra=self._session_env(record, ready=False),
                ),
                cols,
                rows,
                session=session.session_id,
                box=session.sandbox_box or None,
                plan=session.sandbox_plan_path,
                options=self._row_options(session),
                progress=session.progress_env,
                # Minted with the command, before there was a pty.
                minted=session.minted_id if session.session_id is None else None,
                fork=session.fork,  # under its origin's id
                worktree=session.worktree_launch,
            )
        except ptyserver.SpawnError as exc:
            record.spawn_error = exc
            return
        except (OSError, ValueError) as exc:
            record.spawn_error = ptyserver.SpawnError(0, str(exc), cwd)
            return
        record.pty_id = pty_id
        if session.options is not None and session.options.reach_config:
            # Named as the launch was settled, before there was a pty to
            # name in it; the line is typed after this.
            if not self._write_reach_config(session.options.reach_config, record):
                session.reach_config_failed()
        pty = self.ptys.get(pty_id)
        pty.handle = record.handle
        # Registered the moment the pty is live, so an exception later in
        # the spawn (the session's own set-up) leaves no pty without its
        # record: the exit still reaches the session's clean-up.
        self.sessions[pty_id] = record
        # Settled with the launch, before there was a pty to say it of.
        self.ptys.set_attached(pty, session.attached_background)

    def _on_pty_output(self, pty: ptyserver.Pty) -> None:
        record = self.sessions.get(pty.id)
        if record is not None:
            record.output_arrived()

    def _on_stream_event(self, pty_id: int, event: object) -> None:
        record = self.sessions.get(pty_id)
        if record is not None:
            # Before the tracker, which drops the CLI's word that it is at work
            # while a fresh spawn's startup is held, and with none running too.
            record.session.stream_said(event)
        if isinstance(event, termstream.Progress):
            if record is not None and self.activity is not None:
                self.activity.on_progress(record, event)
        elif isinstance(event, termstream.Bell):
            self._on_bell(pty_id)
        if self._stream_listener is not None:
            self._stream_listener(pty_id, event)

    def _on_bell(self, pty_id: int) -> None:
        """A BEL on a pty. With a client attached the client rings (its own
        VTE's bell, the delivery table's answer); an agent's pty nobody is
        attached to has its bell posted here, or a session waiting on a
        permission prompt would say so to nobody. Once per main-loop turn, as
        VTE rings once for what it was fed at once, and then at most once per
        BELL_FLOOR_S: a bell inside the floor is only noted, and however many
        ring there are one post when it is over."""
        record, pty = self.sessions.get(pty_id), self.ptys.ptys.get(pty_id)
        if record is None or pty is None or pty.attachments or self.notifications is None:
            return
        if pty_id in self._bell_floor:
            self._bell_floor[pty_id] = True
        elif pty_id not in self._bells:
            self._bells.add(pty_id)
            GLib.idle_add(self._post_bell, record, pty_id, priority=GLib.PRIORITY_DEFAULT)

    def _post_bell(self, record: hosting.SessionRecord, pty_id: int) -> bool:
        """Post the bell row of a pty nobody was attached to when it rang,
        and start its floor: the words and the kind a window's own bell row
        has, so the center coalesces the two. No unread flag and no
        notify_command, as for a window's. A client that attached since the
        BEL changes nothing: its redraw rings nothing, so the row is the
        only word of it, and one with a tab for the session announces none."""
        self._bells.discard(pty_id)
        if self.notifications is not None:
            row_id = self._row_id(record)
            title, project = tools_mod.session_identity(self.store, record.session, row_id)
            self.notifications.post(
                notifycenter.KIND_BELL, row_id, title, project, notifycenter.BELL_MSGID, None
            )
            self._bell_floor[pty_id] = False
            self._timeout_add(int(BELL_FLOOR_S * 1000), self._bell_floor_over, pty_id)
        return GLib.SOURCE_REMOVE

    def _bell_floor_over(self, pty_id: int) -> bool:
        """The floor of *pty_id* ran out: the bell owed is posted, and the
        floor starts again, if the pty is still an agent's that nobody is
        attached to; else the next bell posts at once."""
        owed = self._bell_floor.pop(pty_id, False)
        record, pty = self.sessions.get(pty_id), self.ptys.ptys.get(pty_id)
        if owed and record is not None and pty is not None and not pty.attachments:
            self._post_bell(record, pty_id)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _row_id(record: hosting.SessionRecord) -> str:
        """The id of the sidebar row *record*'s session has, which its
        notifications are filed under: the conversation a fork made once it
        is known, a resolved session's own, else ``pty:<id>``, the running
        row a client shows for an agent pty with no session. Never a fork's
        origin: that would flag, and a click would open, another session."""
        session = record.session
        own = record.forked if session.fork else session.session_id
        return own or f"pty:{record.pty_id}"

    def _row_id_of_session(self, session) -> str:
        """`_row_id` by the session (the tools hold no record)."""
        pty_id = self._pty_of_session(session)
        record = self.sessions.get(pty_id) if pty_id is not None else None
        return self._row_id(record) if record is not None else session.session_id or ""

    def _refile_rows(self, record: hosting.SessionRecord, session_id: str) -> None:
        """Move the bell and message rows filed under *record*'s ``pty:<id>``
        (`_row_id`) to the id its session has now, or opening the session
        would never read them. Each client hears its row again under the same
        id, which announces nothing. An unread message flags the session, as
        `notify_user` would have had it had a row to flag."""
        if self.notifications is None or record.pty_id is None or not session_id:
            return
        center, old = self.notifications.center, f"pty:{record.pty_id}"
        flag = any(
            row.session_id == old and row.kind == notifycenter.KIND_MESSAGE and not row.read
            for row in center.rows()
        )
        if center.rekey_session(old, session_id) and flag and self.store is not None:
            self.store.set_unread(session_id, True)

    def session_opened(self, session_id: str) -> None:
        """The person opened a session where no client of ours shows it (the web
        interface's link to Claude): what a window does for a tab that is looked
        at. Its rows are unread no more, and what it said is read, under every id
        its row runs as."""
        ids = {session_id}
        for row_id in self.store.rows_representing(session_id):
            self.store.set_unread(row_id, False)
            ids.update(self.state.forward_chain(row_id))
        if self.notifications is not None:
            for key in ids:
                self.notifications.session_seen(key)

    def session_minted(self, record: hosting.SessionRecord, session_id: str | None) -> None:
        """A fresh session's command carries an id of this service's choosing
        (`Session.minted_id`; None: typed again without one), which its pty's
        row says before the command is typed, for the service after a restart
        to bind the session by. On a first launch there is no pty yet and the
        spawn writes it (`spawn_agent_pty`). No client is told: the session
        has no id until its transcript exists."""
        log.info("session %s: launched with id %s", record.handle, session_id or "of the CLI's own")
        pty = record.pty()
        if pty is not None:
            self._reach_config_minted(record)
        if pty is None or pty.session:
            return
        if (session_id or "") != pty.minted:
            pty.minted = session_id or ""
            self.ptys._record_row(pty)

    def _reach_config_minted(self, record: hosting.SessionRecord) -> None:
        """A launch typed again in its shell has a new id, minted after its
        config was written: that is written again, for the variables that say
        the id."""
        options = record.session.options
        if options is None or not options.reach_config:
            return
        try:
            reach.release_config(options.reach_config)
            if not self._write_reach_config(options.reach_config, record):
                record.session.reach_config_failed()
                self.reach_launch_settled(record)
        except Exception:  # nothing of client reach can stop a launch
            log.exception("session %s: its launch's config could not be written again", record.handle)

    def session_resolved(self, record: hosting.SessionRecord, session_id: str) -> None:
        """The resolver bound a session: its pty's row names it, its box is
        settled and recorded (what MainWindow._settle_sandbox_box did), its
        shells' history re-filed, and the tracker told."""
        pty = record.pty()
        if pty is not None:
            pty.session = session_id
            pty.minted = ""  # the row names the session from here
            self.ptys._record_row(pty)
        session = record.session
        if session.sandboxed and self.state is not None:
            box = session.sandbox_box
            owed = session.take_sandbox_defaults_owed()
            host = self.sandbox_host
            if host is None:
                self.state.set_sandboxed(session_id, True, box=box)
            elif host.settle_box(session_id, box, session.cwd, owed) and self.sandbox_grants is not None:
                self.sandbox_grants.sync(box)
        if session.reach_asked and self.state is not None:
            self.state.set_reach_session(session_id, True)
        self.shells.rekey(record, session_id)
        # A --continue goes on with a session that may have shells of its own.
        self.shells.take_over(record, session_id)
        self._refile_rows(record, session_id)
        if self.activity is not None:
            self.activity.resolved(record)
        if pty is not None:
            # The row of the pty table names the session now (PR-1.12c).
            self.publish_pty(pty.id)
            # ...and so does its `reach` event.
            self._reach_tell("session_changed", pty.id)
        if self.background is not None:
            # Half of registering: the id is known; the row is the other half.
            self.background.sessions_changed()

    def session_forked(self, record: hosting.SessionRecord, session_id: str) -> None:
        """A sandboxed fork's resolver found the forked conversation: its
        pty runs that session from now on, as the pty table tells it."""
        record.forked = session_id
        if record.session.reach_asked and self.state is not None:
            self.state.set_reach_session(session_id, True)
        self._refile_rows(record, session_id)
        if record.pty_id is not None:
            self.publish_pty(record.pty_id)

    # -- a session's saved pull requests while it has no tab: the service
    # restores, adopts and saves them as a tab does while there is one

    def pr_hub(self):
        """The hub every session's PRs are saved through, None before the
        store is up."""
        return self.store.pr_store if self.store is not None else None

    def has_tab(self, session) -> bool:
        return self._tab_client(session) is not None

    def restore_saved_prs(self, record: hosting.SessionRecord) -> None:
        """Hand a session the PRs saved for it, before a read of its
        transcript lands and is saved over them. With a tab attached too: it
        is the list the tab hands over a moment later (`prs.restore`). Not
        for a fork, which wears its origin's id. A session adopted from the
        keeper gets here before the store is built (`service.main` adopts
        first), so its list is read from the state, where the hub keeps it."""
        session = record.session
        session_id = session.session_id
        if not session_id or session.fork:
            return
        hub = self.pr_hub()
        if hub is not None:
            session.restore_prs(hub.records(session_id))
        elif self.state is not None:
            session.restore_prs(self.state.get_session_prs(session_id))

    def _saved_prs_changed(self, hub, session_id: str) -> None:
        """A saved list changed: the session it belongs to adopts it while no
        client has its tab (with one, the tab does)."""
        for record in self._records():
            session = record.session
            if session.session_id == session_id and not session.fork and not self.has_tab(session):
                record.saved_prs_changed(hub.records(session_id))

    def session_transcript_landed(self, record: hosting.SessionRecord) -> None:
        blobs_mod.note_delivered(self, record)
        if self.activity is not None:
            self.activity.transcript_landed(record)

    # -- the requests a tab makes of its session (§3.19)

    def _req_prompt(self, message: protocol.Message, client: Client) -> dict:
        session = self._record(message).session
        if message.get("when_empty") and not session.takes_prompt():
            # The client's mirror is a settle behind the screen: the live
            # model decides whether the box is empty.
            return protocol.refuse(message.id, protocol.ERROR_REFUSED, PROMPT_BLOCK_MSGID)
        if message.get("focus", True):
            session.inject_prompt(message.get("text"))
        else:
            session.inject_prompt_unfocused(message.get("text"))
        return protocol.reply(message.id)

    def _req_write(self, message: protocol.Message, client: Client) -> dict:
        """Raw keystrokes for the pty; a mention (a drop's tokens, built on
        the client) gets the leading space the box wants in front of it."""
        session = self._record(message).session
        text = message.get("text")
        if message.get("mention"):
            text = session.mention_leading_space() + text
        session.write_text(text)
        return protocol.reply(message.id)

    def _req_switch(self, message: protocol.Message, client: Client) -> dict:
        record = self._record(message)
        record.set_composer_open(message.get("composer_open"))
        if message.get("model"):
            record.session.switch_model(message.get("model"))
        if message.get("effort"):
            record.session.switch_effort(message.get("effort"))
        return protocol.reply(message.id)

    def _req_send(self, message: protocol.Message, client: Client) -> dict:
        record = self._record(message)
        record.set_composer_open(message.get("composer_open"))
        sent = []
        record.session.send_composed(message.get("text"), lambda: sent.append(True))
        return protocol.reply(message.id, sent=bool(sent))

    def _req_cut(self, message: protocol.Message, client: Client) -> dict:
        record = self._record(message)
        record.set_composer_open(True)  # it opens either way: over an emptied box, or an intact one
        if not record.session.cut_fits_now():
            # D55: a box whose text would not frame is not cut; the client
            # paints the reason and its composer stays empty over the box.
            return protocol.refuse(message.id, protocol.ERROR_REFUSED, CUT_TOO_LARGE_MSGID)
        handle = record.begin_cut(client.sink_for(record.pty_id))
        return protocol.reply(message.id, handle=handle)

    def _req_cut_cancel(self, message: protocol.Message, client: Client) -> dict:
        """A client calls its cuts off: one by handle, else every one of its
        own (never another client's)."""
        record = self._record(message)
        record.cancel_cuts(sink=client.sink_for(record.pty_id), handle=message.get("handle"))
        record.set_composer_open(False)
        return protocol.reply(message.id)

    def _req_composing(self, message: protocol.Message, client: Client) -> dict:
        """A person writes to the session at a client, where its pty hears
        nothing of it: remembered for the resumer, which then types nothing."""
        self._record(message).set_composing()
        return protocol.reply(message.id)

    def _req_draft_restore(self, message: protocol.Message, client: Client) -> dict:
        record = self._record(message)
        record.set_composer_open(False)
        return protocol.reply(message.id, restored=bool(record.session.restore_draft(message.get("text"))))

    def _req_mention(self, message: protocol.Message, client: Client) -> dict:
        """The editor's "Add to chat" typed into the box: the mention token
        for the path, a leading space when the box has a sentence in it
        already (Session.mention_leading_space)."""
        session = self._record(message).session
        if not session.agent_is_running():
            return protocol.refuse(
                message.id, protocol.ERROR_REFUSED, N_("Add to chat: the agent isn't running in this tab")
            )
        reference = session.provider.file_reference(
            message.get("path"),
            session.current_agent_cwd(),
            int(message.get("start_line") or 0),
            int(message.get("end_line") or 0),
        )
        if reference is None:
            return protocol.refuse(
                message.id, protocol.ERROR_REFUSED, N_("Add to chat isn't available for this file")
            )
        session.write_text(session.mention_leading_space() + reference + " ")
        return protocol.reply(message.id)

    def _req_close_nudge(self, message: protocol.Message, client: Client) -> dict:
        self._record(message).session.nudge_exit()
        return protocol.reply(message.id)

    def _req_close_end(self, message: protocol.Message, client: Client) -> dict:
        """The close poll stops. On a pty still open that is the close called
        off: the session runs on, nobody stopped it, and an exit of its own
        later ends none of its panel shells (`SessionRecord.stopped`). A pty
        already hung up is on its way out, whichever of the two requests of a
        closing page came first; a session put away stays so."""
        record = self.sessions.get(message.get("pty"))
        if record is not None:
            record.session.end_close()
            pty = record.pty()
            if pty is not None and pty.master >= 0 and not record.put_away:
                record.stopped = False
        return protocol.reply(message.id)

    def _req_resolver_arm(self, message: protocol.Message, client: Client) -> dict:
        self._record(message).session.arm_resolver()
        return protocol.reply(message.id)

    def _req_transcript_update(self, message: protocol.Message, client: Client) -> dict:
        self._record(message).session.request_update(bool(message.get("discover")))
        return protocol.reply(message.id)

    def _req_transcript_set(self, message: protocol.Message, client: Client) -> dict:
        path = message.get("path")
        if path is not None and not transcript_path_allowed(path):
            return protocol.refuse(message.id, protocol.ERROR_REFUSED, NOT_A_TRANSCRIPT_MSGID)
        self._record(message).session.set_transcript_path(path)
        return protocol.reply(message.id)

    def _req_transcript_relocate(self, message: protocol.Message, client: Client) -> dict:
        path = message.get("path")
        if not transcript_path_allowed(path):
            return protocol.refuse(message.id, protocol.ERROR_REFUSED, NOT_A_TRANSCRIPT_MSGID)
        self._record(message).session.relocate_transcript(path)
        return protocol.reply(message.id)

    def _req_prs_restore(self, message: protocol.Message, client: Client) -> dict:
        self._record(message).session.restore_prs(message.get("records"))
        return protocol.reply(message.id)

    def _req_cwd_settle(self, message: protocol.Message, client: Client) -> dict:
        session = self._record(message).session
        judge = session.judge_cwd if message.get("judge") else session.settle_cwd
        cwd = message.get("cwd")
        if isinstance(cwd, str):
            cwd = files_mod.expand_home(cwd)  # a `~` is this machine's home (PR-3.0 item 4)
        scope = judge(cwd, message.get("root"))
        return protocol.reply(message.id, scope=scope.name.lower() if scope is not None else "")

    def _req_shells_follow(self, message: protocol.Message, client: Client) -> dict:
        record = self._record(message)
        record.session.shells_follow_armed = bool(message.get("armed"))
        record.refresh_facts()
        return protocol.reply(message.id)

    def _req_finish_witness(self, message: protocol.Message, client: Client) -> dict:
        stamp, size = self._record(message).session.finish_witness()
        return protocol.reply(message.id, stamp=[int(stamp[0]), int(stamp[1])], size=size)

    def _req_baseline_absorb(self, message: protocol.Message, client: Client) -> dict:
        record = self._record(message)
        capturing = self.activity.absorb_baseline(record.session) if self.activity is not None else False
        return protocol.reply(message.id, capturing=bool(capturing))

    def _req_baseline_cmdlines(self, message: protocol.Message, client: Client) -> dict:
        cmdlines = sorted(self._record(message).session.background_descendant_cmdlines())
        return protocol.reply(message.id, cmdlines=[c[: protocol.ARG_TEXT_MAX] for c in cmdlines[:1000]])

    def _req_restart_worktreeless(self, message: protocol.Message, client: Client) -> dict:
        self._record(message).session.relaunch_without_worktree()
        return protocol.reply(message.id)

    # -- the e2e probe (D27)

    def _req_debug_session_get(self, message: protocol.Message, client: Client) -> dict:
        target, name = self._debug_target(self._record(message).session, message.get("name"))
        value = getattr(target, name)
        if callable(value):
            return protocol.reply(message.id, callable=True)
        return protocol.reply(message.id, value=_jsonable(value))

    def _req_debug_session_set(self, message: protocol.Message, client: Client) -> dict:
        record = self._record(message)
        target, name = self._debug_target(record.session, message.get("name"))
        setattr(target, name, message.get("value"))
        record.refresh_facts()
        return protocol.reply(message.id)

    def _req_debug_session_call(self, message: protocol.Message, client: Client) -> dict:
        record = self._record(message)
        target, name = self._debug_target(record.session, message.get("name"))
        result = getattr(target, name)(*(message.get("args") or []), **(message.get("kwargs") or {}))
        record.refresh_facts()
        return protocol.reply(message.id, value=_jsonable(result))

    def _debug_target(self, session, name: str):
        """A dotted name walked from the session (`finish_ledger.armed`,
        `transcript.set_path`, `activity.judge.held`): the owner and the
        last part. `activity` and `core` reach the service's tracker and
        the core itself."""
        parts = name.split(".")
        target: Any = session
        for part in parts[:-1]:
            if target is session and part == "activity":
                target = self.activity
            elif target is session and part == "core":
                target = self
            else:
                target = getattr(target, part)
        return target, parts[-1]

    def _req_debug_screen(self, message: protocol.Message, client: Client) -> dict:
        screen = self.ptys.get(message.get("pty")).screen
        column, row = screen.cursor()
        return protocol.reply(
            message.id,
            rows=screen.rows(),
            cursor=[int(column), int(row)],
            columns=screen.columns(),
            row_count=screen.row_count(),
            capture=screen.capture_contents()[: protocol.TEXT_MAX],
        )

    def _req_debug_pty(self, message: protocol.Message, client: Client) -> dict:
        pty = self.ptys.get(message.get("pty"))
        return protocol.reply(
            message.id,
            child_pid=pty.child_pid(),
            foreground_pgrp=pty.foreground_pgrp(),
            shell_pid=pty.shell_pid(),
            process_cwd=pty.process_cwd(),
        )

    def _req_debug_local(self, message: protocol.Message, client: Client) -> dict:
        """`debug.local {local}`: whether the service treats the asking
        client as local (D60): a check's stand-in for a client over ssh,
        the service then confining its requests and serving it a file the
        session's agent named whole (D51), which it never serves a local
        client. The proof, `prove_local` and the `local` request are
        untouched; served only with COLLINS_DEBUG_API=1 (`handle`'s gate)."""
        client.local = bool(message.get("local"))
        return protocol.reply(message.id)

    def _req_debug_sandbox(self, message: protocol.Message, client: Client) -> dict:
        targets = {"host": self.sandbox_host, "grants": self.sandbox_grants, "core": self}
        target = targets[message.get("target")]
        if target is None:
            return protocol.refuse(message.id, protocol.ERROR_GONE, "Sandboxed sessions aren't set up here")
        method = getattr(target, message.get("name"))
        result = method(*(message.get("args") or []), **(message.get("kwargs") or {}))
        return protocol.reply(message.id, value=_jsonable(result))

    def _req_service_status(self, message: protocol.Message, client: Client) -> dict:
        """What the service is running (§3.10): its version and protocol,
        the counts, when it started, the sandbox probe's verdict, the
        live grants' word and where its claude CLI is."""
        from .. import __version__

        busy = self.activity.busy_count() if self.activity is not None else 0
        fields: dict = {
            "version": __version__,
            "protocol": protocol.PROTOCOL,
            "ptys": len(self.ptys.ptys),
            "busy": busy,
            "clients": len(self._clients),
            "started": self._started,
            "pid": os.getpid(),
            "cli": self.cli_found(),
        }
        home = str(Path.home())
        if home.startswith("/") and len(home) <= protocol.PATH_MAX:
            fields["home"] = home
        reason = sandboxplan.probe_reason()
        if reason is not None:
            fields["sandbox"] = reason[: protocol.ARG_TEXT_MAX]
        if self.sandbox_grants is not None:
            fields["live"] = (self.sandbox_grants.capable() or "")[: protocol.ARG_TEXT_MAX]
        fields["reach"] = self.reach_status()[: protocol.ARG_TEXT_MAX]
        if self.gh_status is not None:
            fields["gh"] = self.gh_status[: protocol.SHORT_MAX]
        if self.autostart is not None:
            fields["autostart"] = self.autostart
        keeper = self.ptys.keeper
        if keeper is not None and keeper.connected and isinstance(keeper.pid, int) and keeper.pid > 0:
            # The keeper's pid (PR-3.6): with one, a restart keeps every pty
            # it holds; `unkept` counts the agent ptys forked while it was
            # away, which a restart ends and resumes (S1).
            fields["keeper"] = keeper.pid
            unkept = len(self.unkept_agent_ptys())
            if unkept:
                fields["unkept"] = unkept
        if self.keeper_mismatch:
            # An older keeper holds sessions this service cannot adopt
            # (PR-3.6's ruling): stop it to go on with a keeper.
            fields["keeper_mismatch"] = self.keeper_mismatch
        if self.keeper_unread:
            # A keeper this service could not read or speak to holds the
            # rows left in the table (N-S2): how many sessions that is.
            fields["keeper_unread"] = True
            fields["keeper_held"] = len(self.held_session_ids())
        return protocol.reply(message.id, **fields)

    @property
    def keeper_holds(self) -> bool:
        """Whether a keeper is connected to hand the ptys to the next
        service: what makes a stop a `suspend` rather than an end."""
        keeper = self.ptys.keeper
        return keeper is not None and keeper.connected

    def unkept_agent_ptys(self) -> list[int]:
        """The live agent ptys no keeper holds (forked while the keeper was
        lost and not handed to its replacement): what a stop with a keeper
        still ends the item-1 way (S1 of the review of PR 629)."""
        return [pty.id for pty in self.ptys.unkept_ptys() if pty.kind != "shell"]

    def cli_search_path(self) -> str:
        """The PATH the service looks the claude CLI up on: its session
        environment's (§3.10: the login shell's merged over the process's,
        what every shell it spawns has), with a stored answer's entry
        (`clisetup.apply`). Not this process's own PATH: a service started
        by a non-interactive ssh command has one without `~/.local/bin`
        while its shells find the CLI there (PR-3.0 item 10)."""
        return clisetup.search_path(self._environment().get("PATH", ""))

    def cli_found(self) -> str:
        """Where the service's `claude` lookup lands, "" for none (or for a
        path too long to carry, which is no path anyone answered)."""
        found = clisetup.found_at(self.cli_search_path()) or ""
        return found if len(found) <= protocol.PATH_MAX else ""

    def _req_cli_check(self, message: protocol.Message, client: Client) -> dict:
        """The claude CLI on this machine, for the welcome dialog and
        Preferences: where a lookup lands now, and either the pre-fill
        (no path asked about) or a typed path's verdict. Every answer is
        clisetup's, judged here, where the CLI runs; the client's own PATH
        and disk say nothing about it."""
        path = message.get("path")
        fields: dict = {"found": self.cli_found()}
        if path is None:
            detected = clisetup.detect()
            fields["detected"] = detected if len(detected) <= protocol.PATH_MAX else ""
        else:
            fields["status"] = clisetup.validate(path)
        return protocol.reply(message.id, **fields)

    def activity_call(self, name: str, *args, **kwargs):
        """A method of the service's tracker by dotted name (`tracker.mark`,
        `judge.drop`): the probe's door for a check with no tab to reach
        it through (`debug.sandbox` with target ``core``)."""
        target: Any = self.activity
        parts = name.split(".")
        for part in parts[:-1]:
            target = getattr(target, part)
        return getattr(target, parts[-1])(*args, **kwargs)

    def sandbox_hosted(self) -> bool:
        """Whether this service runs sandboxed sessions (a host was started)."""
        return self.sandbox_host is not None

    def grants_live(self) -> bool:
        """Whether the live grants exist (with the host)."""
        return self.sandbox_grants is not None

    def restart_grants(self) -> None:
        """The e2e checks' last pass: the live grants built again (the
        bindfs override gone from the environment), in the service's place."""
        if self.sandbox_grants is not None:
            self.sandbox_grants.shutdown()
        self.sandbox_grants = sandboxgrants.GrantMounts(self.sandbox_host)

    def _enter_cwd_in_box(self, pty_id: int, plan: str, cwd: str) -> None:
        """A sandboxed shell starts where bwrap's ``--chdir`` lands it (the
        box's workspace, or the checkout of a launch narrowed to its
        worktree); a *cwd* inside the workspace other than that is one
        ``cd`` away, queued for the shell to read the moment it is up,
        behind the line reset everything typed into a shell gets."""
        loaded = sandboxplan.load_plan(plan)
        if not loaded:
            return
        workspace, start = loaded["workspace"], sandboxplan.plan_start_dir(loaded)
        if workspace and cwd != start and _within(workspace, cwd):
            self.ptys.write(pty_id, shell_command(f"cd {shlex.quote(cwd)}\n").encode())

    def _req_attach(self, message: protocol.Message, client: Client) -> dict:
        pty_id = message.get("pty")
        sink = client.sink_for(pty_id)
        # Whose sink this is, before the pty server takes it: the attach
        # may hand it the role, and the role's listener asks.
        reaches = self._reach_remember_sink(pty_id, sink, client)
        # (The role's listener sits this attach out: `client_attached`
        # below picks again and sends the event once, after the session's
        # own facts.)
        self._reach_attaching = pty_id
        try:
            answer = self.ptys.attach(pty_id, sink, message.get("cols"), message.get("rows"))
        except Exception:
            if reaches:
                # The pty table says who is attached, and a failed attach
                # may leave the sink in it: one attached before this call
                # (an attach said again), or one the pty server took and
                # then failed to redraw. Such a sink stays remembered, so
                # that its client still reads as attached; only one the
                # table does not hold is forgotten.
                pty = self._reach_pty(pty_id)
                if pty is None or id(sink) not in pty.attachments:
                    self._reach_forget_sink(pty_id, sink)
                else:
                    # (The role may have passed to it while its listener
                    # sat the attach out: who serves is picked again.)
                    self._reach_tell("role_changed", pty_id)
            raise
        finally:
            self._reach_attaching = None
        shown = self.ptys.ptys.get(pty_id)
        if shown is not None:
            self.shells.judge(shown)  # a shell left to nobody has somebody again
            shown.front = False  # brought forward, by the client that shows it now
        record = self.sessions.get(pty_id)
        if record is not None:
            # The session's facts, whole, before any live word (§3.19).
            record.client_attached(sink)
        if reaches:
            # Its `reach` event, whole. (An offer the client made before
            # it attached serves already.)
            self._reach_tell("client_attached", client, pty_id)
        if record is not None:
            self._apply_pending_diff(record.session, client)
        return protocol.reply(message.id, **answer)

    def _apply_pending_diff(self, session, client: Client) -> None:
        """*client* attached to *session*: a show_diff asked for while the
        session had no tab lands in this one. After the session's facts,
        which name the handle the client finds the tab by; a failure is
        logged and never fails the attach (rule 4)."""
        if self.tools is None or not session.session_id:
            return
        try:
            self.tools.apply_pending_diffs(client, session.session_id)
        except Exception:
            log.exception("tools: a pending show_diff could not be handed over")

    def _req_detach(self, message: protocol.Message, client: Client) -> dict:
        pty_id = message.get("pty")
        self.ptys.get(pty_id)
        sink = client.sink_for(pty_id)
        if self._reach_forget_sink(pty_id, sink):
            # Its offer for this pty stands and its streams go on; who
            # serves is picked again, here and as the role passes on.
            self._reach_tell("client_detached", client, pty_id)
        self.ptys.detach(pty_id, sink)
        client.forget(pty_id)
        record = self.sessions.get(pty_id)
        if record is not None:
            record.client_detached()
        return protocol.reply(message.id)

    def _req_paint(self, message: protocol.Message, client: Client) -> dict:
        self.ptys.paint(message.get("pty"), message.get("text"))
        return protocol.reply(message.id)

    def _req_close(self, message: protocol.Message, client: Client) -> dict:
        """A session's close: `exit` types the agent's own exit keys and
        `background` its handoff command, `text` typed instead when sent
        (§5 ruling 54); `kill` and `force` end the pty. However it is
        spelled, a client's close is somebody stopping the session, and its
        panel shells go once its pty has (`SessionRecord.stopped`)."""
        pty_id = message.get("pty")
        mode = message.get("mode")
        record = self.sessions.get(pty_id)
        if mode in ("exit", "background") and not message.get("force") and record is not None:
            # The keystrokes are the server's to know (§5 ruling 54): a
            # bare close types the agent's own exit keys or its handoff
            # command, as the pages allow; `text` is a client's override.
            # Refused only when the server has no keys and the client
            # sent none.
            provider = record.session.provider
            own = provider.graceful_exit() if mode == "exit" else provider.background_exit()
            text = message.get("text") or own or ""
            if not text:
                return protocol.refuse(
                    message.id,
                    protocol.ERROR_REFUSED,
                    "This agent has no exit keystrokes; send them as text"
                    if mode == "exit"
                    else "This agent has no background handoff",
                )
            record.budget_spent = False
            if mode == "background" and self.background is not None:
                # The gate, on the service (§5: a sandboxed session is never
                # handed to the CLI's daemon, which would respawn it outside
                # its box): a /bg that could not be tracked is refused, and
                # the window falls back to the graceful exit. The refusal
                # reads as a sentence; the gate's code rides in `args`.
                blocker = self.background.blocker(record.session)
                if blocker:
                    why = BACKGROUND_REFUSALS.get(blocker, "This session cannot be handed to the background")
                    return protocol.refuse(message.id, protocol.ERROR_REFUSED, why, {"reason": blocker})
                # The fork watch and the pre-emptive "detached" (PR-1.12d),
                # before the /bg is typed: the agents listed so far are noted
                # first.
                self.background.handoff(record)
            record.stopped = record.stopped or client is not None
            record.session.begin_close(text, mode == "background", record.close_budget)
            return protocol.reply(message.id)
        if record is not None:
            record.stopped = record.stopped or client is not None
            record.session.end_close()
            record.budget_spent = False
        self.ptys.close(pty_id)
        return protocol.reply(message.id)

    def _req_clear(self, message: protocol.Message, client: Client) -> dict:
        """A shell's *Clear*: its screen and scrollback wiped from the model
        (the client attaches again to be redrawn from it). An agent's
        ``clear`` is the composer's erase of the CLI's box: the provider's
        clear keys for what the box holds now (nothing for an empty one)."""
        pty_id = message.get("pty")
        if self.ptys.get(pty_id).kind != "shell":
            record = self._record(message)
            entered = record.session.entered_prompt()
            keys = record.session.provider.clear_prompt_keys(entered) if entered is not None else None
            if keys:
                record.session.write_text(keys)
            return protocol.reply(message.id)
        self.ptys.clear(pty_id)
        return protocol.reply(message.id)

    def _req_pty_info(self, message: protocol.Message, client: Client) -> dict:
        """A pty's process facts (a panel shell's reads: its shell, whether
        a command runs, where the shell is), from the master the service
        holds and its /proc."""
        pty = self.ptys.get(message.get("pty"))
        return protocol.reply(
            message.id,
            **({"reach": pty.reach_fact} if pty.reach_fact is not None else {}),
            kind=pty.kind,
            child_pid=pty.child_pid(),
            shell_pid=pty.shell_pid(),
            foreground_pgrp=pty.foreground_pgrp(),
            running_command=bool(pty.has_running_command()),
            process_cwd=pty.process_cwd(),
            cwd=pty.cwd,
            plan=pty.plan,
            cols=pty.cols,
            rows=pty.rows,
        )

    def _req_pty_capture(self, message: protocol.Message, client: Client) -> dict:
        """A pty's text from the model of record (what the panel history
        is written from and the terminal tools read)."""
        return protocol.reply(message.id, text=self.ptys.capture(message.get("pty"))[: protocol.TEXT_MAX])

    def _req_panel_list(self, message: protocol.Message, client: Client) -> dict:
        """A session's live shells, by its id or by its agent's pty: what a
        client that opens it finds again (`PanelShells.listed`)."""
        session_id, pty_id = message.get("session"), message.get("pty")
        if session_id is not None and pty_id is not None:
            return protocol.refuse(
                message.id, protocol.ERROR_INVALID, "Name the session or its agent's pty, not both"
            )
        if pty_id is not None:
            pty = self.ptys.ptys.get(pty_id)
            if pty is None:
                return protocol.reply(message.id, shells=[])
            if pty.kind == "shell":
                return protocol.refuse(
                    message.id, protocol.ERROR_REFUSED, "Only an agent's pty has panel shells"
                )
        found = self.shells.listed(session_id=session_id, agent=pty_id)
        return protocol.reply(message.id, shells=panelshells.rows(found[: protocol.PANEL_SHELLS_MAX]))

    def _req_panel_key(self, message: protocol.Message, client: Client) -> dict:
        """File a shell's history under a new key (the resolver bound its
        tab to a session id), or under none (its page closed for good). What
        would take a shell that is in its session's network to another session
        is left out, and the reply is the same (`PanelShells.stays`)."""
        pty = self.ptys.get(message.get("pty"))
        if pty.kind != "shell":
            return protocol.refuse(message.id, protocol.ERROR_REFUSED, "Only a shell has a panel history")
        named, filed = self.shells.stays(pty, message.get("handle"), message.get("history"))
        if named and message.get("handle"):
            # A shell opened before its session was spawned (the new-chat
            # screen's) learns the session it belongs to: `PanelShells.rekey`
            # re-files it when the session resolves, and the programs in it
            # act for that session (`_owner_of`). A handle that names nobody
            # clears the owner, it does not leave the last one: that one may
            # be a live session, and the client has just said the shell is
            # another's (a page dragged into the dock of a tab whose session
            # is not known here yet), so what runs in it would go on acting
            # for a session the person no longer sees it under. Nobody's
            # until it is named again is the refusing side.
            pty.handle = message.get("handle")
            self.ptys.set_owner(pty, self._owner_of(pty.handle))
        if filed:
            self.shells.file(pty, message.get("history"))
        self.shells.judge(pty)
        return protocol.reply(message.id)

    def _on_pty_exit(self, pty: ptyserver.Pty) -> None:
        """A shell's child exited: its history, from its model while the
        model is still whole (§3.15, `PanelShells.exited`). A shell filed
        under no key (a fork's, a page closed for good, a tab with no session
        yet) writes nothing. An agent's exit is its session's
        (`Session.shell_exited`: the box released, the plan unlinked), ends
        its panel shells when the session was stopped and only then
        (`PanelShells.agent_exited`), and drops the session once the exit is
        reported."""
        if pty.kind != "shell":
            ran = self.agent_pty_sessions(include_finished=True).get(pty.id)
            self._cli_running.pop(pty.id, None)
            if any(entry.pty_id == pty.id for entry in self.ptys.stopping()):
                gone = self.sessions.get(pty.id)
                agent_cwd = gone.session.current_agent_cwd() if gone is not None else None
                self._stopping_facts[pty.id] = _AgentFacts(ran, pty.minted, pty.cwd, agent_cwd, pty.started)
            # Its reach streams end (`pty`) while their clients are still
            # attached to be told, and everything kept for it goes.
            self._reach_tell("pty_exited", pty.id)
            self._reach_watch.settle(pty.id)
            self._reach_sinks.pop(pty.id, None)
            self._reach_holders.pop(pty.id, None)
            self._debug_reach_routes.pop(pty.id, None)
            record = self.sessions.pop(pty.id, None)
            # The subscribers' word that the agent's row left the table
            # (PR-1.12c): its session runs no more.
            self._broadcast(
                {"t": "pty-exited", "pty": pty.id, "status": pty.exit_status, "table": True}
            )
            try:
                if self.feed is not None and ran:
                    self.feed.refresh_running({ran})
                if record is not None:
                    status = -1 if pty.exit_status is None else int(pty.exit_status)
                    try:
                        record.session.shell_exited(status)
                    except Exception:
                        log.exception("session %s: the exit's clean-up failed", record.handle)
                    if self.activity is not None:
                        self.activity.ended(record)
                if self.background is not None:
                    self.background.session_ended(ran or pty.session)
            finally:
                # Whatever failed before it: nothing else ever ends the shells
                # of a session that was stopped.
                self.shells.agent_exited(pty, ran, stopped=record is not None and record.stopped)
                self._reach_shells_soon()  # its namespace goes with it
            return
        self.shells.exited(pty)

    # -- jobs (PR-1.11)

    def _req_job_start(self, message: protocol.Message, client: Client) -> dict:
        args = message.get("args") or {}
        if message.get("kind") == "session.repair":
            # What the match reads off the store and the state, here on the
            # main loop; the job's thread only asks the agent CLI.
            session_id = args.get("session")
            inputs = None
            if self.background is not None and isinstance(session_id, str):
                inputs = self.background.repair_inputs(session_id)
            args = {"inputs": inputs}
        elif message.get("kind") in ("agent.check", "agent.stop"):
            # Which ids the row stands for, here on the main loop. The agent is
            # read afresh on the job's thread, never taken from a client.
            session_id = args.get("session")
            inputs = None
            if self.background is not None and isinstance(session_id, str):
                inputs = self.background.stop_inputs(session_id)
            args = {"inputs": inputs}
        elif message.get("kind") == "worktree.check":
            # The session's transcript and directory, looked up here on the
            # main loop; the job's thread reads the transcript.
            session_id = args.get("session")
            session = self.store.get_session(session_id) if isinstance(session_id, str) else None
            args = {"session": session_id if session is not None else None}
            if session is not None:
                args.update(path=str(session.jsonl_path), cwd=session.cwd or "")
        before = None
        if message.get("kind") == "worktree.trash":
            state = args.get("state")
            path = state.get("worktreePath") if isinstance(state, dict) else None
            if isinstance(path, str) and path:
                if self._stopping_in(path):
                    before = self._when_free(path)
                elif self.runs_in(path):
                    return protocol.refuse(message.id, protocol.ERROR_REFUSED, WORKTREE_IN_USE_MSGID)
        job_id = self.jobs.start(message.get("kind"), args, client.deliver, before=before)
        return protocol.reply(message.id, job=job_id)

    # -- notifications (PR-1.11; service.notifications)

    def _notify(self, message: protocol.Message, client: Client) -> dict:
        if self.notifications is None:
            return protocol.refuse(
                message.id, protocol.ERROR_UNKNOWN, "{type}: not served here", {"type": message.type}
            )
        return self.notifications.handle(message, client)

    _req_notify_post = _notify
    _req_notify_remove = _notify
    _req_notify_clear = _notify
    _req_notify_green = _notify
    _req_notify_rekey = _notify
    _req_notify_test = _notify
    _req_seen = _notify

    # -- pull requests (PR-1.11; service.prfeed)

    def _req_pr_set(self, message: protocol.Message, client: Client) -> dict:
        if self.prs is None:
            return protocol.refuse(
                message.id, protocol.ERROR_UNKNOWN, "{type}: not served here", {"type": message.type}
            )
        return self.prs.set_records(message)

    def _gh(self, message: protocol.Message, client: Client) -> protocol.Deferred:
        # Off the main loop: gh takes seconds, and every pty and every
        # client's call would wait on it (prfeed's docstring).
        return prfeed.handle_gh_later(message)

    _req_pr_fetch = _gh
    _req_pr_sweep = _gh
    _req_pr_detail = _gh
    _req_pr_threads = _gh
    _req_pr_blob = _gh
    _req_pr_action = _gh
    _req_pr_comment = _gh
    _req_pr_review = _gh
    _req_pr_thread = _gh

    # -- git over the API (PR-2.1; service.gitfeed, service.files)

    def _git(self, message: protocol.Message, client: Client) -> dict | protocol.Deferred:
        return self.git.handle(message, client)

    _req_git_run = _git
    _req_git_info = _git
    _req_git_sizes = _git
    _req_git_watch = _git
    _req_git_unwatch = _git
    _req_git_plan = _git

    def _req_fs_trash(self, message: protocol.Message, client: Client) -> dict | protocol.Deferred:
        return files_mod.handle_trash(self, client, message, later=self.git._later)

    # -- files over the API (PR-2.3; service.files): the editor's files

    def _files(self, message: protocol.Message, client: Client) -> dict | protocol.Deferred:
        return self.files.handle(message, client)

    _req_fs_read = _files
    _req_fs_write = _files
    _req_fs_watch = _files
    _req_fs_unwatch = _files
    _req_fs_names = _files
    _req_fs_stat = _files  # the tree, quick open and roots (PR-2.4)
    _req_fs_list = _files
    _req_fs_walk = _files
    _req_fs_rename = _files  # file operations (PR-2.5)
    _req_fs_paste = _files
    _req_fs_mkdir = _files
    _req_fs_dirs = _files  # the path picker's two, unconfined (PR-3.2, D60)
    _req_fs_newdir = _files

    # -- the diffs' marks (PR-1.11; service.diffs)

    def _req_diff_set_notes(self, message: protocol.Message, client: Client) -> dict:
        if self.diffs is None:
            return protocol.refuse(
                message.id, protocol.ERROR_UNKNOWN, "{type}: not served here", {"type": message.type}
            )
        return self.diffs.set_notes(message)

    # -- token use (PR-1.11; service.tokenuse)

    def _req_usage_get(self, message: protocol.Message, client: Client) -> dict:
        return tokenuse.usage_get(message)

    def _req_models_get(self, message: protocol.Message, client: Client) -> dict:
        return tokenuse.models_get(message)

    def _req_models_defaults(self, message: protocol.Message, client: Client) -> dict:
        return tokenuse.models_defaults(message)

    def _req_icon_save(self, message: protocol.Message, client: Client) -> dict:
        return tokenuse.icon_save(message)

    def _req_job_cancel(self, message: protocol.Message, client: Client) -> dict:
        if not self.jobs.cancel(message.get("job")):
            return protocol.refuse(
                message.id, protocol.ERROR_GONE, "No such job: {job}", {"job": message.get("job")}
            )
        return protocol.reply(message.id)

    # -- the store and the state (PR-1.10)

    def _req_subscribe(self, message: protocol.Message, client: Client) -> dict:
        items = self.feed.subscribe(client, client.deliver)
        ptys = 0
        for pty_id in list(self.ptys.ptys):
            event = self.table_row(pty_id)
            if event is None:
                continue
            client.deliver(event)
            ptys += 1
        for record in self._records():
            if record.pty_id is not None:
                client.deliver(
                    {"t": "session", "pty": record.pty_id, "handle": record.handle, **record.snapshot()}
                )
        if self.notifications is not None:
            self.notifications.subscribe(client, client.deliver)
        if self.prs is not None:
            self.prs.subscribe(client, client.deliver)
        if self.diffs is not None:
            self.diffs.subscribe(client.deliver)
        if all(c is not client for c in self._subscribers):
            self._subscribers.append(client)
        if self.activity is not None and self.activity.push is not None:
            # This client sees the unread rows: no push is sent for them,
            # and none late once it leaves (finishpush).
            self.activity.push.drop_all()
        if self.tools is not None:
            # A show_diff asked for while its session had no tab: for a
            # session this client already attached to (a client may do the
            # two in either order). The rest go as each is attached to.
            self.tools.apply_pending_diffs(client)
        # A client's launch is when gh is asked about (ghsetup, the notice
        # ghwelcome shows): the last answer may predate an install or a
        # login, so it is dropped and asked again.
        self.check_gh(fresh=True)
        return protocol.reply(message.id, items=items, ptys=ptys)

    def _req_state_get(self, message: protocol.Message, client: Client) -> dict:
        name, entry = message.get("key"), message.get("entry")
        key = SHARED_KEYS.get(name)
        if key is None:
            return protocol.refuse(message.id, protocol.ERROR_GONE, "No such state key: {key}", {"key": name})
        if name == "settings" and entry is not None and self.state.is_device_setting(entry):
            return protocol.refuse(
                message.id,
                protocol.ERROR_REFUSED,
                "{setting} is a setting of this device, not of the service",
                {"setting": entry},
            )
        value = self.state.export_key(name)
        if entry is not None:
            if key.form != MAP:
                return protocol.refuse(
                    message.id, protocol.ERROR_INVALID, "{key} has no entries", {"key": name}
                )
            value = value.get(entry)
        return protocol.reply(message.id, value=value)

    def _req_state_set(self, message: protocol.Message, client: Client) -> dict:
        """A client's write of a shared key; the module docstring says
        which the service takes. Saved (and so published) only when the
        value moved."""
        name, entry, value = message.get("key"), message.get("entry"), message.get("value")
        key = SHARED_KEYS.get(name)
        if key is None:
            return protocol.refuse(message.id, protocol.ERROR_GONE, "No such state key: {key}", {"key": name})
        if not key.writable:
            return protocol.refuse(
                message.id, protocol.ERROR_REFUSED, "{key} is written by the service alone", {"key": name}
            )
        state = self.state
        before = state.export_key(name)
        kept: list[webdrafts_mod.Kept] = []
        if entry is None:
            if name == "settings":
                return protocol.refuse(
                    message.id, protocol.ERROR_REFUSED, "Settings are written one at a time", {}
                )
            shape = dict if key.form == MAP else list
            if key.form != SCALAR and not isinstance(value, shape):
                return protocol.refuse(
                    message.id, protocol.ERROR_REFUSED, "{key} does not take that value", {"key": name}
                )
            if name == "new_chat_drafts":
                value, kept = self._unseen_drafts(None, value)
            state.import_key(name, value)
        else:
            if key.form != MAP:
                return protocol.refuse(
                    message.id, protocol.ERROR_INVALID, "{key} has no entries", {"key": name}
                )
            if name == "settings" and state.is_device_setting(entry):
                return protocol.refuse(
                    message.id,
                    protocol.ERROR_REFUSED,
                    "{setting} is a setting of this device, not of the service",
                    {"setting": entry},
                )
            if name == "settings" and value is not None and not setting_allowed(entry, value):
                return protocol.refuse(
                    message.id,
                    protocol.ERROR_INVALID,
                    "{setting} does not take that value",
                    {"setting": entry},
                )
            if name == "new_chat_drafts":
                value, kept = self._unseen_drafts(entry, value)
            if not state.import_entry(name, entry, value):
                if name == "settings":
                    return protocol.refuse(
                        message.id,
                        protocol.ERROR_REFUSED,
                        "{setting} does not take that value",
                        {"setting": entry},
                    )
                return protocol.refuse(
                    message.id, protocol.ERROR_REFUSED, "{key} does not take that value", {"key": name}
                )
        for copy in kept:
            state.new_chat_drafts[copy.draft] = copy.record
            self.draft_copies.add(copy)
        if state.export_key(name) != before:
            state.save()  # the write and what was kept of the drafts, in one
            for copy in kept:
                self._tell_of_draft(copy.msgid)
            if name == "settings":
                # A client's answer to "where is claude" (the welcome, or
                # Preferences) goes on this PATH at once: the next spawn,
                # and the cli.check that follows it, find it. Cleared, the
                # entry an earlier answer added comes off.
                if entry == clisetup.PATH_SETTING:
                    clisetup.apply(state.get_setting(clisetup.PATH_SETTING) or "")
                self.store.apply_pr_titles()
                self.store.apply_cli_titles()
                if self.background is not None:
                    self.background.settings_changed()
                if entry in web_mod.SETTINGS:
                    self._apply_web_settings()
                if entry == "reach_exec":
                    # Every session's `reach` event says whether a client
                    # serves it commands, which this switch decides.
                    self._reach_tell("exec_switched")
        return protocol.reply(message.id)

    def _unseen_drafts(self, entry: str | None, value) -> tuple[object, list[webdrafts_mod.Kept]]:
        """`webdrafts.before_client_write`, which can be the end of no client's
        write: one it fails on goes on as it came, without the web's mark, which
        is the service's alone to set."""
        try:
            return webdrafts_mod.before_client_write(self.state.new_chat_drafts, entry, value)
        except Exception:
            log.exception("a client's write of a draft: what it replaces could not be looked at")

            def unmarked(record):
                return newchat.seen_draft(record) if isinstance(record, dict) else record

            if entry is not None or not isinstance(value, dict):
                return unmarked(value), []
            return {draft_id: unmarked(record) for draft_id, record in value.items()}, []

    def _tell_of_draft(self, msgid: str) -> None:
        try:
            self._web_notify(msgid, {})
        except Exception:
            log.exception("a kept draft could not be told of")

    def _req_store_lookup(self, message: protocol.Message, client: Client) -> dict:
        record = self.feed.send_one(client, message.get("session"))
        return protocol.reply(message.id, found=record is not None, sessions=[record] if record else [])

    def _req_store_page_archived(self, message: protocol.Message, client: Client) -> dict:
        records = self.feed.page(client)
        return protocol.reply(message.id, items=len(records), sessions=records)

    def _req_store_refresh(self, message: protocol.Message, client: Client) -> dict:
        self.store.refresh(force_rebuild=bool(message.get("force")))
        return protocol.reply(message.id)

    def _req_store_show_archived(self, message: protocol.Message, client: Client) -> dict:
        self.store.set_show_archived(bool(message.get("show")))
        return protocol.reply(message.id)

    def _req_store_rename(self, message: protocol.Message, client: Client) -> dict:
        self.store.rename(message.get("session"), message.get("name"))
        return protocol.reply(message.id)

    def _req_store_regenerate_name(self, message: protocol.Message, client: Client) -> dict:
        self.store.regenerate_name(message.get("session"))
        return protocol.reply(message.id)

    def _req_store_favorite(self, message: protocol.Message, client: Client) -> dict:
        self.store.set_favorites(list(message.get("sessions")), bool(message.get("favorite")))
        return protocol.reply(message.id)

    def _req_store_archive(self, message: protocol.Message, client: Client) -> dict:
        """Archiving stops what runs (`end_sessions`), its panel shells too,
        whoever asks and whether the session was archived before; the reply
        does not wait for it. A restore starts nothing. A background agent of the CLI's runs on:
        only a person at a window can say to stop one (`agent.stop`).

        A session whose running CLI no fact names (a fork, one that was
        cleared: `unnamed_writer`) is archived all the same, and that CLI is
        never ended by a session's archive: evidence is enough to refuse a
        trash, never to end somebody's work. This is the one place that decides
        it. A project's archive does end it (`_req_store_archive_project`)."""
        sessions = list(message.get("sessions"))
        if message.get("archived"):
            self.store.archive_many(sessions)
            self.end_sessions(self.session_ptys(sessions), sessions=sessions)
        else:
            self.store.restore_many(sessions)
        return protocol.reply(message.id)

    def _req_store_archive_project(self, message: protocol.Message, client: Client) -> dict:
        """As `store.archive`, for every session of the project, and for the
        agent ptys that run in the project with no session anybody knows: the
        gesture names the project, so ending those is no guess
        (`project_ptys`)."""
        project, archived = message.get("project"), bool(message.get("archived"))
        self.store.set_project_archived(project, archived)
        if archived:
            self.end_sessions(self.project_ptys(project), sessions=self.store.project_sessions(project))
        return protocol.reply(message.id)

    def _req_store_trash(self, message: protocol.Message, client: Client) -> dict | protocol.Deferred:
        sessions = list(message.get("sessions"))

        def trash() -> dict:
            errors = self._still_in_use(sessions)
            errors.update(self.store.trash_many([sid for sid in sessions if sid not in errors]))
            return protocol.reply(
                message.id,
                errors={sid: str(error)[: protocol.ARG_TEXT_MAX] for sid, error in errors.items()},
            )

        return self._once_stopped(message, sessions, trash)

    def _req_store_delete(self, message: protocol.Message, client: Client) -> dict | protocol.Deferred:
        session_id = message.get("session")

        def delete() -> dict:
            error = self._still_in_use([session_id]).get(session_id) or self.store.delete(session_id)
            if error:
                return protocol.reply(message.id, error=str(error)[: protocol.ARG_TEXT_MAX])
            return protocol.reply(message.id)

        return self._once_stopped(message, [session_id], delete)

    def _still_in_use(self, session_ids: list[str]) -> dict[str, str]:
        """Which of these sessions' transcripts must stay where they are, and
        why, asked right before they would go: session id -> the reason. One a
        CLI still runs in (it would not end, or it was started while the
        others were ending), one that runs as a background agent of the CLI's
        (nobody can be asked here, so it is left running), and one a CLI may be
        writing that no fact names, or that a keeper nobody can read holds
        (`unnamed_writer`)."""
        errors = {}
        for sid in session_ids:
            session = self.store.get_session(sid)
            if self.session_ptys([sid]):
                errors[sid] = STILL_RUNNING_MSGID
            elif self.background is not None and self.background.runs_as_agent(sid):
                errors[sid] = RUNS_AS_AGENT_MSGID
            elif session is not None and (reason := self.unnamed_writer(session)):
                errors[sid] = reason
        return errors

    def _once_stopped(
        self, message: protocol.Message, session_ids: list[str], then: Callable[[], dict]
    ) -> dict | protocol.Deferred:
        """*then*'s reply, once nothing of the service's runs *session_ids*
        any more, a panel shell of theirs included, whose last word is a file
        of theirs: at once when nothing does, else as a deferred reply, when
        they have ended or would not (*then* looks again: `_still_in_use`, at
        the agents alone. A panel shell that outlived even the force is no
        reason to keep a transcript: it holds none, and the worst it does is
        write its history file after the session is gone)."""
        ptys = self.session_ptys(session_ids)
        if not ptys and not self.session_shells(session_ids):
            return then()
        deferred = protocol.Deferred()

        def ended(_alive: set[int]) -> None:
            try:
                reply = then()
            except Exception:
                log.exception("%s: failed once its sessions had ended", message.type)
                reply = protocol.refuse(
                    message.id, protocol.ERROR_FAILED, "{type}: failed on the service", {"type": message.type}
                )
            deferred.settle(reply)

        self.end_sessions(ptys, ended, sessions=session_ids)
        return deferred

    def _req_store_forward(self, message: protocol.Message, client: Client) -> dict:
        self.store.record_forward(message.get("session"), message.get("to"))
        return protocol.reply(message.id)

    def _req_store_add_project(self, message: protocol.Message, client: Client) -> dict:
        self.store.add_project(message.get("cwd"))
        return protocol.reply(message.id)

    def _req_store_keep_projects(self, message: protocol.Message, client: Client) -> dict:
        self.store.keep_projects(list(message.get("projects")))
        return protocol.reply(message.id)

    def _req_store_forget_project(self, message: protocol.Message, client: Client) -> dict:
        self.store.forget_project(message.get("project"))
        return protocol.reply(message.id)

    def _req_store_move_project(self, message: protocol.Message, client: Client) -> dict:
        self.store.move_project(message.get("project"), message.get("before"))
        return protocol.reply(message.id)

    def _req_store_flags(self, message: protocol.Message, client: Client) -> dict:
        """The tracker's verdicts (see the module docstring), set on the
        service's items; each lands back as an `item` field. A session with
        no row is a silent no-op, as the store's setters are: the reply is
        ok and no event follows (the client sends none for a row it lacks)."""
        session_id = message.get("session")
        store = self.store
        if message.get("busy") is not None:
            # D29: busy is the service's own verdict (tracking.ServiceActivity);
            # a client says what the person did at its screen: the status,
            # unread off (the person looked) or on (a notification its
            # delivery table flagged, a placeholder's flag handed to the row).
            return protocol.refuse(
                message.id, protocol.ERROR_REFUSED, "Busy is decided by the service, not a client"
            )
        if message.get("backgrounding") is not None or message.get("can_background") is not None:
            # §3.22: the /bg handoff and its gate are the service's own
            # (bgagents), sent to every client as `item` fields.
            return protocol.refuse(
                message.id,
                protocol.ERROR_REFUSED,
                "The background handoff is decided by the service, not a client",
            )
        if (status := message.get("status")) is not None:
            store.set_status(session_id, status)
        if (unread := message.get("unread")) is not None:
            store.set_unread(session_id, unread)
        return protocol.reply(message.id)

    def _req_store_transcript_tail(
        self, message: protocol.Message, client: Client
    ) -> dict | protocol.Deferred:
        """The links in the tail of a session's transcript (§3.23, PR-2.6):
        the transcript's own path off the store's row (never a client's),
        a `.jsonl` under the CLI's projects directory or the chats'
        (`transcript_path_allowed`, rule 5), read and parsed on a thread
        (`transcripttail`). A session with no transcript here answers no
        links."""
        session = self.store.get_session(message.get("session"))
        path = str(session.jsonl_path) if session is not None and session.jsonl_path else None
        if path is None or not transcript_path_allowed(path):
            return protocol.reply(message.id, links=[])
        return self.files._later(
            message,
            "transcript-tail",
            lambda: protocol.reply(message.id, links=transcripttail.read_links(path)),
        )

    def _req_store_transcript_export(
        self, message: protocol.Message, client: Client
    ) -> dict | protocol.Deferred:
        """A session's transcript as Markdown (§3.23, PR-2.8): what the
        window's *Export as Markdown…* wrote from the transcript itself
        before the split. The session, its title and its transcript's path
        are the store's (never a client's: the request names only the
        session), the path a `.jsonl` under the CLI's projects directory
        or the chats' (`transcript_path_allowed`, rule 5), read and
        rendered on a thread (`sessions.export_markdown`, which reads a
        transcript that has gone as one with no messages, as it always
        did). A render over TRANSCRIPT_EXPORT_MAX is refused rather than
        cut: half a conversation under the whole one's title is worse
        than a refusal that says why."""
        session = self.store.get_session(message.get("session"))
        if session is None:
            return protocol.refuse(message.id, protocol.ERROR_GONE, "This session is not here any more")
        path = str(session.jsonl_path) if session.jsonl_path else None
        if path is None or not transcript_path_allowed(path):
            return protocol.refuse(
                message.id, protocol.ERROR_REFUSED, "This session's transcript is not one Collins reads"
            )
        title = self.store.display_name(session)
        session_id, cwd = session.session_id, session.cwd

        def work() -> dict:
            text = sessions.export_markdown(Path(path), title, session_id, cwd)
            if len(text) > protocol.TRANSCRIPT_EXPORT_MAX:
                return protocol.refuse(
                    message.id,
                    protocol.ERROR_REFUSED,
                    "The transcript is too long to export ({size} characters; the most is {limit})",
                    {"size": len(text), "limit": protocol.TRANSCRIPT_EXPORT_MAX},
                )
            return protocol.reply(message.id, text=text)

        return self.files._later(message, "transcript-export", work)

    def _req_store_forget(self, message: protocol.Message, client: Client) -> dict:
        session_id = message.get("session")
        if self.store.get_session(session_id) is not None:
            # Its transcript is still there (a forget is what follows a trash
            # or a delete, which take the session out of the store first):
            # its records are not a client's to drop.
            return protocol.refuse(
                message.id, protocol.ERROR_REFUSED, "This session's transcript is still there"
            )
        self.forget_session(session_id)
        return protocol.reply(message.id)

    def forget_session(self, session_id: str, announce: bool = False) -> None:
        """Let go of what the service kept for a session whose transcript
        went (what MainWindow._forget_transcript did with the service's
        files): its panel history, its PRs, its images, its draft, and its
        box with what the box was allowed — unlinked, not trashed (Collins'
        own derived data). The sticky flag stays, so a transcript restored
        from the trash resumes boxed, in a fresh home. A box another id of
        the conversation still names keeps its grants and stays; one a
        live session runs in goes when that lets go. *announce* tells the
        clients (`forgotten`): the sweep's forget, which no client asked
        for."""
        if not session_id:
            return
        panelhistory.delete(session_id)
        state = self.state
        state.set_session_draft(session_id, "")
        state.set_session_attachments(session_id, [])
        state.set_reach_session(session_id, None)
        state.set_session_env(session_id, [])
        self.store.pr_store.set_records(session_id, [])
        if session_id in state.sandboxed_sessions:
            box = state.sandboxed_sessions[session_id]
            state.set_sandboxed(session_id, True, box="")
            if box and self.session_for_box(box) is not None:
                log.info("forget %s: a session runs in its box %s; kept", session_id, box)
            elif box and self.sandbox_host is not None:
                self.sandbox_host.forget_box(box)
        if announce:
            self._broadcast({"t": "forgotten", "session": session_id})

    def _req_trust_check(self, message: protocol.Message, client: Client) -> dict:
        root = trust.trust_root(message.get("path"))
        fields: dict = {"trusted": trust.is_trusted(root)}
        if root.startswith("/"):
            fields["root"] = root
        return protocol.reply(message.id, **fields)

    def _req_trust_grant(self, message: protocol.Message, client: Client) -> dict:
        path = message.get("path")
        if message.get("scope") == "launch":
            written = trust.trust_launch_dir(path)
        else:
            written = trust.trust_dir(trust.trust_root(path))
        return protocol.reply(message.id, written=bool(written))

    # -- the session tools (PR-1.11, service.tools)

    def start_tools(self, sessions=None, sandbox_host=None, notifications=None, diffs=None):
        """The session tools' dispatcher over the core's records: the
        service's sessions (`sessions`, a test's own lookup given one) and
        its sandbox host. Returns it: what the MCP socket service
        dispatches to."""
        self.tools = tools_mod.SessionTools(
            get_setting=self._get_setting,
            sessions=sessions or self._sessions_list,
            session_of_pty=self._session_of_pty,
            sandbox_host=sandbox_host or (lambda: self.sandbox_host),
            send_tool=self._send_tool,
            tab_client=self._tab_client,
            row_id=self._row_id_of_session,
            store=self.store,
            state=self.state,
            ptys=self.ptys,
            notifications=notifications or self.notifications,
            diffs=diffs or self.diffs,
            shell_spawner=self._spawn_tool_shell,
            shells_of=self._tool_shells,
            shell_typed=self.shells.typed_unseen,
            session_starter=self._session_starter().start,
            registry=self.image_registry,
            fetch_remote=self.remote_blobs.download_then,
            reach_of=self._reach_of_session,
            serves_commands=lambda: self.reach_bin is not None,
        )
        return self.tools

    def resume_request(self, session_id: str) -> dict | None:
        """The `spawn` that resumes the session, as a window's tab makes it
        (`MainWindow.open_session`, `TerminalTab._service_spawn`), for a resume
        with no window behind it: the phone's and the resumer's. None for a
        session the store does not know. No permission mode is brought back but
        the sandbox's own."""
        session = self.store.get_session(session_id)
        if session is None:
            return None
        cols, rows = startsession_mod.DEFAULT_SIZE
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
        if self.state.is_sandboxed(session_id):
            bypass = self.state.get_setting("sandbox_bypass_permissions")
            request["sandbox"] = True
            request["permission_mode"] = "bypassPermissions" if bypass else ""
            box = self.state.sandbox_box(session_id)
            if box:
                request["sandbox_box"] = box
        return request

    def _session_starter(self) -> startsession_mod.SessionStarter:
        """The service's start_session (one per core: it holds the queue)."""
        starter = getattr(self, "_starter", None)
        if starter is None:
            starter = self._starter = startsession_mod.SessionStarter(self)
        return starter

    def start_mcp(self, app_id: str) -> str | None:
        """The socket every launched session's MCP shim relays its calls
        through (`mcpserver.SessionToolService`, dispatching to the tools of
        `start_tools`) and the `--mcp-config` file naming it. The path of
        that file, or None when either could not be made (logged): the
        tools are conveniences, never load-bearing."""
        from .. import mcpserver

        self.mcp_service = None
        if self.tools is None:
            return None
        service = mcpserver.SessionToolService(
            mcptools.socket_path(app_id),
            list_tools=self.tools.list_tools,
            dispatch=self.tools.dispatch,
            instructions=self.tools.instructions,
        )
        try:
            service.start()
        except Exception:  # GLib.Error, OSError
            log.exception("session MCP socket unavailable")
            return None
        config = mcptools.write_config(app_id)
        if config is None:
            log.error("session MCP config not writable")
            service.stop()
            return None
        self.mcp_service = service
        # The opener scripts the shells' BROWSER and PATH name
        # (`_spawn_env`, collins/browser_shim.py): beside the config, and
        # only with the socket they call up.
        self.browser_bin = mcptools.write_browser_bin(app_id)
        if self.browser_bin is None:
            log.warning("browser redirect scripts not writable; shells open browsers themselves")
        return config

    def stop_mcp(self) -> None:
        """Stop accepting and unlink the socket; the config file stays
        behind on purpose: the app-id-keyed path is stable across restarts,
        so a session that outlives this run reconnects to the next one, and
        until then its shim degrades to clean "Collins is not running"
        errors rather than breaking the session. The start_session calls
        still in flight are answered first, while their callers can hear."""
        self._stop_starter()
        service = getattr(self, "mcp_service", None)
        if service is not None:
            service.stop()
            self.mcp_service = None

    def start_reach(self, app_id: str) -> bool:
        """The socket a program of a session asks for a client's help on
        (`reachserver.ReachServer`, over `self.reach`). False when it can't
        be bound, or when this kernel can't pin a caller (`pins_callers`):
        logged, and the service and every session run without it. The
        forwarders of the sessions the keeper held have been trying since
        the last service went, and have as long from here as any other to
        be back: `starting` until then, before any client is told. With the
        socket up, `collins-client` is written for the shells to find
        (`mcptools.write_reach_bin`, `_spawn_env`); only then."""
        self._sweep_reach_configs()
        for pty_id, record in list(self.sessions.items()):
            if not self._cli_running.get(pty_id):
                continue
            if self._reach_awaited(record):
                self._reach_tell("set_reason", pty_id, reach.REASON_STARTING)
            self._reach_expected(record)
        if not reachserver.pins_callers():
            log.warning(
                "commands on clients and their networks need Linux 6.5 or later on this machine: "
                "none are served"
            )
            return False
        path = mcptools.reach_socket_path(app_id)
        server = reachserver.ReachServer(
            path,
            relay=self.reach,
            find_pty=self._reach_caller,
            is_holder=self._reach_holder,
            on_forwarder=self._reach_forwarder,
        )
        try:
            server.start()
        except Exception:  # GLib.Error, OSError
            log.exception("client reach socket unavailable")
            return False
        self.reach_server = server
        self.reach_bin, self.reach_socket = mcptools.write_reach_bin(app_id), path
        if self.reach_bin is None:
            log.warning("collins-client not writable; sessions run without it")
        return True

    def start_web(self) -> None:
        """The web interface, which listens only once it is switched on
        (`web_enabled`). A service without one is none the worse."""
        if self.web is None:
            return
        try:
            self.web.start()
        except Exception:
            log.exception("the web interface could not be started")

    def stop_web(self) -> None:
        if self.web is None:
            return
        try:
            self.web.stop()
        except Exception:
            log.exception("the web interface could not be stopped")

    def _apply_web_settings(self) -> None:
        if self.web is None:
            return
        try:
            self.web.apply_settings()
        except Exception:  # the setting is saved: its writer is told so
            log.exception("the web interface could not take its settings")

    def _web_notify(self, msgid: str, args: dict[str, str]) -> None:
        """Something the web interface has to tell the person, wherever they
        are: a row, and with no client subscribed the notify_command, which
        gets no session, project or URL (there are none). It is about no
        session, which is what the row's kind says: a `message` with none is
        never announced (`remotenotify._is_news`)."""
        if self.notifications is not None:
            self.notifications.post(notifycenter.KIND_WEB, "", WEB_TITLE, "", msgid, args)
            self.notifications.sink(notifycenter.KIND_WEB, "", WEB_TITLE, "", english(msgid, args))

    def _interrupted_notify(self, msgid: str, args: dict, *, always: bool = False) -> None:
        """What became of sessions that a crash or a reboot took (`resumer`),
        told as `_web_notify` tells; with *always* the notify_command runs
        whoever is subscribed."""
        if self.notifications is not None:
            kind, title = notifycenter.KIND_INTERRUPTED, INTERRUPTED_TITLE
            self.notifications.post(kind, "", title, "", msgid, args)
            self.notifications.sink(kind, "", title, "", english(msgid, args), always=always)

    @staticmethod
    def _no_web(message: protocol.Message) -> dict:
        return protocol.refuse(
            message.id, protocol.ERROR_UNKNOWN, "{type}: not served here", {"type": message.type}
        )

    def _req_web_pair(self, message: protocol.Message, client: Client) -> dict:
        """A new pairing code (`WebFront.pair`). Never a session tool's, and
        in no log: `ApiServer` logs a request's type alone."""
        if self.web is None:
            return self._no_web(message)
        minted = self.web.pair()
        if minted is None:
            return protocol.refuse(
                message.id,
                protocol.ERROR_REFUSED,
                WEB_NOT_LISTENING_MSGID,
                {"reason": protocol.WEB_NOT_LISTENING, "problem": self.web.status()["problem"]},
            )
        return protocol.reply(message.id, **minted)

    def _req_web_revoke(self, message: protocol.Message, client: Client) -> dict:
        if self.web is None:
            return self._no_web(message)
        device = message.get("device")
        try:
            revoked = self.web.revoke(device)
        except OSError as err:
            log.warning("web.revoke: not saved: %s", err)
            said = str(err)[: protocol.ARG_TEXT_MAX]
            return protocol.refuse(message.id, protocol.ERROR_FAILED, WEB_NOT_SAVED_MSGID, {"error": said})
        if not revoked and device != protocol.WEB_EVERY_DEVICE:
            return protocol.refuse(message.id, protocol.ERROR_INVALID, WEB_NO_DEVICE_MSGID)
        return protocol.reply(message.id, revoked=revoked)

    def _req_web_renew_cert(self, message: protocol.Message, client: Client) -> dict:
        """Answered at once: openssl is a worker's (`WebFront.renew_certificate`)."""
        if self.web is None:
            return self._no_web(message)
        if not self.web.renew_certificate():
            return protocol.refuse(
                message.id,
                protocol.ERROR_REFUSED,
                WEB_NO_ADDRESS_MSGID,
                {"reason": protocol.WEB_NOT_LISTENING, "problem": self.web.status()["problem"]},
            )
        return protocol.reply(message.id)

    def _req_web_status(self, message: protocol.Message, client: Client) -> dict:
        if self.web is None:
            return self._no_web(message)
        status = self.web.status()
        status["detail"] = status["detail"][: protocol.ARG_TEXT_MAX]
        return protocol.reply(message.id, **status)

    def _sweep_reach_configs(self) -> None:
        """Remove the launch configs of sessions that are over. Not while a
        keeper is unread: whose they are is not known then."""
        if self.keeper_unread:
            return
        options = [record.session.options for record in self._records()]
        swept = reach.sweep_configs(self.app_id, keep=[o.reach_config for o in options if o is not None])
        if swept:
            log.info("reach: removed the launch configs of %d session(s) that are over", swept)

    def _reach_holder(self, pty_id: int, pid: int) -> bool:
        """Whether *pid* holds the namespace that the session on agent pty
        *pty_id* was launched in: the one process that may be its forwarder
        and open its connections. By the process's place under this very
        launch (`proctree.is_reach_holder`), which the options name, an
        adopted session's by its row. No program of a session can stand
        there, so none can say `ready` for it. False for a pty that is no live
        one, or was launched without the launcher."""
        pty = self._reach_pty(pty_id)
        record = self.sessions.get(pty_id) if pty is not None else None
        options = record.session.options if record is not None else None
        if options is None or not options.reach or not options.reach_config:
            return False
        return proctree.is_reach_holder(pid, pty.child_pid(), options.reach_config)

    def _reach_forwarder(self, pty_id: int, forwarder) -> None:
        """The forwarder of *pty_id* came (or, None, went): `ready` is
        whether it is there, and the process it is holds the namespace
        (`_reach_remember_holder`). One that went from a session still running has
        a while to come back (pasta may have died under it), and the session
        is `starting` meanwhile; any other reads `off`, one whose agent was
        not seen yet until it is (`_reach_first_seen`). A reason is set while
        the forwarder is there, where nobody sees it, so that each of these is
        one event."""
        if forwarder is None:
            # Its namespace may have ended, and shells in it outlive its pty.
            self._reach_shells_soon()
        if self._reach_pty(pty_id) is None:
            return
        if forwarder is not None:
            self._reach_remember_holder(pty_id, getattr(forwarder, "pid", None))
            self._reach_watch.settle(pty_id)
            self._reach_tell("register_forwarder", pty_id, forwarder)
            self._reach_tell("set_reason", pty_id, reach.REASON_OFF)
            return
        record = self.sessions.get(pty_id)
        back = self._reach_owed(record) and bool(self._cli_running.get(pty_id))
        if back:
            self._reach_tell("set_reason", pty_id, reach.REASON_STARTING)
        self._reach_tell("register_forwarder", pty_id, None)
        if back:
            self._reach_expected(record)

    # -- a panel shell in its session's network (client-network-terminals)

    def _reach_remember_holder(self, pty_id: int, pid: int | None) -> None:
        """*pid* registered as *pty_id*'s forwarder: with its start time, the
        process a shell of the session joins the namespace of. Whether it is
        the holder is asked again after the start time was read, so the two are
        one process's; of one that can't be told, nothing is known, its
        predecessor included, until a spawn asks again (`_reach_shell_refused`).
        Kept when its connection goes: the namespace is the process's, which
        comes back to this service or to the next."""
        if pid is None:
            return  # the debug API's stand-in, which is no process
        self._reach_holders.pop(pty_id, None)
        start = proctree.process_start_time(pid)
        if start is not None and self._reach_holder(pty_id, pid):
            self._reach_holders[pty_id] = (pid, start)

    def _reach_holder_alive(self, pty_id: int) -> tuple[int, int] | None:
        """The holder of *pty_id*'s namespace, its pid and start time, or None
        when it is not known or has gone."""
        held = self._reach_holders.get(pty_id)
        if held is None or proctree.process_start_time(held[0]) != held[1]:
            return None
        return held

    def _reach_shell_refused(self, message: protocol.Message, owner: int | None) -> dict | None:
        """Why the shell *message* asks for in the network of the session on
        *owner* is not started, as the reply; None when it can be. Before
        anything of it is made. What moves after this is the launcher's, which
        starts no shell either (`reachrun.join`)."""

        def refused(msgid: str, args: dict | None = None) -> dict:
            return protocol.refuse(message.id, protocol.ERROR_REFUSED, msgid, args)

        if message.get("sandbox"):
            return refused(reach.REACH_SHELL_SANDBOX_MSGID)
        if owner is None:
            return refused(reach.REACH_SHELL_SESSION_MSGID)
        options, ready = self.sessions[owner].session.options, self.reach.has_forwarder(owner)
        if ready and self._reach_holder_alive(owner) is None:
            # A forwarder that is there and could not be verified as it
            # registered (/proc unread, say) registers no second time.
            self._reach_remember_holder(owner, getattr(self.reach.forwarder(owner), "pid", None))
        if not ready or self._reach_holder_alive(owner) is None or not (options and options.reach_config):
            # The session's own reason, and none beside an event that says it is
            # `ready`: what is missing then is not the session's.
            args = None if ready else {"reason": self.reach.reason(owner)}
            return refused(reach.REACH_SHELL_NOT_READY_MSGID, args)
        if not self.reach.snapshot(owner)["routes"]:
            return refused(reach.REACH_SHELL_NOT_LENT_MSGID)
        return None

    def _reach_join_argv(self, owner: int, command: list[str]) -> list[str]:
        """*command* in the namespace of the session on agent pty *owner*, for
        one that `_reach_shell_refused` let through. The one place it is made:
        an e2e check without namespaces stands in for it here."""
        pid, start = self._reach_holders[owner]
        config = self.sessions[owner].session.options.reach_config
        return providers.reach_join_argv(config, pid, start, command)

    def _reach_joined(self) -> list[ptyserver.Pty]:
        """The live shells in a session's network, as far as is known."""
        return [
            pty for pty in self.ptys.ptys.values()
            if pty.reach is not None and not pty.reach_ended and not pty._finished
        ]  # fmt: skip

    def _reach_shells_look(self) -> bool:
        """Tell the shells whose namespace is over (`Pty.reach`): its holder's
        process has gone. Not the forwarder's connection, which a service that
        restarts loses for a moment, nor `ready`, which a session is not while
        it starts again. Seen to have gone: `ended` is for good, so a read that
        failed ends nothing. True while there is one to look at again."""
        for pty in self._reach_joined():
            if proctree.process_gone(pty.reach["pid"], pty.reach["start"]):
                self.ptys.set_reach_ended(pty)
        return bool(self._reach_joined())

    def _reach_shells_watch(self) -> None:
        """Look now, and every `PROCESS_POLL_MS` for as long as there is a
        shell to look at: its session's agent may have gone, and the tracker's
        own /proc poll with the last of them."""
        if self._reach_shells_look() and not self._reach_shells_poll:
            self._reach_shells_poll = GLib.timeout_add(
                PROCESS_POLL_MS, self._on_reach_shells_poll, priority=GLib.PRIORITY_DEFAULT
            )

    def _on_reach_shells_poll(self) -> bool:
        if self._reach_shells_look():
            return GLib.SOURCE_CONTINUE
        self._reach_shells_poll = 0
        return GLib.SOURCE_REMOVE

    def _reach_shells_soon(self) -> None:
        """A namespace is likely ending: look now, and once more when a holder
        that was still on its way out has gone."""
        if self._reach_shells_again:
            GLib.source_remove(self._reach_shells_again)
            self._reach_shells_again = 0
        if self._reach_shells_look():
            self._reach_shells_again = GLib.timeout_add(
                REACH_SHELLS_AGAIN_MS, self._on_reach_shells_again, priority=GLib.PRIORITY_DEFAULT
            )

    def _on_reach_shells_again(self) -> bool:
        self._reach_shells_again = 0
        self._reach_shells_look()
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _reach_owed(record: hosting.SessionRecord | None) -> bool:
        """Whether *record*'s line had the network launcher in it."""
        options = record.session.options if record is not None else None
        return options is not None and bool(options.reach)

    def _reach_awaited(self, record: hosting.SessionRecord | None) -> bool:
        """Whether *record*'s line had the launcher in it and its forwarder is
        not there."""
        if record is None or record.pty_id is None:
            return False
        return self._reach_owed(record) and not self.reach.has_forwarder(record.pty_id)

    def _reach_expected(self, record: hosting.SessionRecord | None) -> None:
        """*record*'s CLI is up: when its line had the network launcher in
        it, its forwarder should be there within `reach.READY_GRACE_S`. (The
        launcher that could not make the namespace started the session
        plainly, and has nobody else to tell.)"""
        if self._reach_awaited(record):
            self._reach_watch.expect(record.pty_id)

    def _reach_first_seen(self, record: hosting.SessionRecord) -> None:
        """*record*'s agent is seen for the first time since its shell began
        to start it, or since this service adopted it. Owed a forwarder that is
        not there, it is `starting` whatever was said before (`off` of a
        forwarder that came and went already), and a wait that began before
        begins again (`_reach_expected`, right after)."""
        if self._reach_awaited(record):
            self._reach_watch.settle(record.pty_id)
            self._reach_tell("set_reason", record.pty_id, reach.REASON_STARTING)

    def _reach_failed(self, pty_id: int) -> None:
        """*pty_id* waited `reach.READY_GRACE_S` for its forwarder."""
        if self._reach_pty(pty_id) is not None and self._cli_running.get(pty_id):
            log.warning("pty %d: launched to use a client's network, and has no forwarder", pty_id)
            self._reach_tell("set_reason", pty_id, reach.REASON_FAILED)

    def _reach_adopted(self, record: hosting.SessionRecord) -> None:
        """A session the keeper held was launched as its row says, and was
        asked to as its record does; one this machine could not launch so
        reads `unavailable` again. One attached to a background agent was
        never launched so, whatever the machine can: it reads `off`, as it
        did."""
        session = record.session
        launched = session.options is not None and session.options.reach
        recorded = self.state is not None and bool(session.session_id)
        session.reach_asked = launched or (
            recorded and self.state.reach_session(session.session_id) is True
        )
        if session.reach_asked and not launched and not session.attached_background:
            session.reach_refused = True
            self._reach_tell("set_reason", record.pty_id, reach.REASON_UNAVAILABLE)

    def _reach_of_session(self, session) -> dict:
        """The `reach` event of *session*'s agent pty, whole; {} when it
        has none (the client_access tool)."""
        pty_id = self._pty_of_session(session)
        return self.reach.snapshot(pty_id) if pty_id is not None else {}

    def _reach_caller(self, pid: int) -> int | None:
        """The agent pty of the session the process *pid* acts for: the one
        whose agent it descends from, else the one whose panel shell it does
        (`SessionTools.find_shell_owner`). None for any other program."""
        if self.tools is None:
            return None
        session = self.tools.find(pid) or self.tools.find_shell_owner(pid)
        return self._pty_of_session(session) if session is not None else None

    def start_sandbox(self, host=None, grants=None, sessions=None) -> None:
        """The Sandboxed chip's requests (service.sandbox) over the core's
        sandbox host, live grants and sessions (each a test's own lookup
        when given); the plan of a box is the core's own lookup."""
        self.sandbox = sandbox_mod.SandboxRequests(
            host=host or (lambda: self.sandbox_host),
            grants=grants or (lambda: self.sandbox_grants),
            plan_of=self._sandbox_plan,
            sessions=sessions or self._sessions_list,
            broadcast=self._broadcast,
            app_id=lambda: self.app_id,
            session_for_box=self.session_for_box,
        )

    def start_sandbox_host(self, app_id: str) -> None:
        """The sandbox host (§3.9, PR-1.12a: what App._start_sandbox_support
        did): the `SandboxHost` over the service's own state, the plans a
        previous run never released swept, the grants of boxes that are
        gone pruned, the live grants and their worker, the mounts a dead
        instance left and the boxes nobody names swept off the main loop,
        and the probe, whose verdict goes to every subscriber as a `sandbox`
        event (``what: "probe"``)."""
        self.app_id = app_id
        state = self.state
        if state is None:
            return
        host = sandboxplan.SandboxHost(app_id, state, state.state_file())
        self.sandbox_host = host
        if self.keeper_unread:
            # The sessions left in a keeper this service cannot read still
            # run in their boxes with their plans (N-S1): no plan is
            # unlinked, no box or mount swept; the grants' worker serves
            # what this service spawns, and the sweeps are the next
            # service's that can read the keeper.
            log.warning("sandbox: the keeper is unread; the plan, box and mount sweeps are skipped")
            self.sandbox_grants = sandboxgrants.GrantMounts(host)
            sandboxplan.probe_async(self._on_probe)
            return
        # The adopted sessions first (PR-3.6, §3.9's order: adopt, re-hold,
        # re-mount, then sweep): each box held again under this pid (its
        # lease rewritten), its plan file kept from the sweep below.
        adopted = [
            record for record in self._records()
            if record.session.sandbox_box and record.session.sandbox_plan_path
        ]
        for record in adopted:
            host.hold(record.session.sandbox_box)
        self.shells.hold_boxes()
        swept = sandboxplan.sweep_plans(app_id, keep=self._adopted_plans)
        if swept:
            log.info("sandbox: swept %d stale plan file(s)", swept)
        # Here, on the main loop, before the sweep's thread: it writes the state.
        pruned = host.prune_grants()
        if pruned:
            log.info("sandbox: dropped the grants of %d box(es) that are gone", pruned)
        grants = sandboxgrants.GrantMounts(host)
        self.sandbox_grants = grants

        def sweep() -> None:
            # A box with a mount under it is never removed: the mounts first.
            unmounted = grants.sweep_mounts()
            if unmounted:
                log.info("sandbox: unmounted %d grant(s) a dead instance left", unmounted)
            gone = host.sweep_boxes()
            if gone:
                log.info("sandbox: removed %d unused box(es)", gone)

        # The live grants of every adopted box mounted again (`register`
        # delivers what the state holds that the plan lacks; a dead
        # instance's stale mount at the point is unmounted first), and only
        # once the last registration has landed do the sweeps run: the
        # mounts made here carry this pid and are nobody's to sweep.
        plans = [sandboxplan.load_plan(record.session.sandbox_plan_path) for record in adopted]
        plans = [plan for plan in plans if plan]
        remaining = [len(plans)]
        lock = threading.Lock()

        def registered(_deliveries) -> None:
            with lock:
                remaining[0] -= 1
                last = remaining[0] <= 0
            if last:
                threading.Thread(target=sweep, name="sandbox-sweep", daemon=True).start()

        if plans:
            for plan in plans:
                grants.register(plan, done=registered)
        else:
            threading.Thread(target=sweep, name="sandbox-sweep", daemon=True).start()
        sandboxplan.probe_async(self._on_probe)

    def _on_probe(self, reason: str) -> None:
        """The probe's verdict, on its thread: told to every subscriber on
        the main loop."""
        from gi.repository import GLib

        def landed() -> bool:
            self._broadcast({"t": "sandbox", "what": "probe", "reason": reason[: protocol.ARG_TEXT_MAX]})
            return False

        GLib.idle_add(landed, priority=GLib.PRIORITY_DEFAULT)

    def start_activity(self) -> tracking.ServiceActivity:
        """The tracker (§3.6, D29): built over the core's sessions, store
        and state, fed by the pty server's output and stream events and the
        input frames from here on."""
        self.activity = tracking.ServiceActivity(
            records=self._records,
            store=self.store,
            state=self.state,
            get_setting=lambda key: self._get_setting(key) in (None, True),
            announce=self._announce_finished,
            push_finished=self._push_finished,
            has_clients=lambda: bool(self._subscribers),
            push_delay=self._finish_push_delay,
        )
        # The sessions adopted before the tracker existed (PR-3.6): each
        # registered as a spawn with an id is, never as fresh (its
        # plumbing baseline was captured by the service that spawned it).
        for record in self._records():
            self.activity.started(record, fresh=False)
        return self.activity

    def start_background(self, **kwargs) -> bgagents.BackgroundAgents:
        """The background agents (§3.22, PR-1.12d): built over the core's
        store, state, sessions and tracker, the repair's job registered, and
        started (the watch, the first reading, the replay). *kwargs* are a
        test's own fetches, timers and poller."""
        if self.store is None or self.state is None:
            raise RuntimeError("the core has no store to keep the background agents in")
        background = bgagents.BackgroundAgents(
            store=self.store,
            state=self.state,
            records=self._records,
            activity=self.activity,
            # The sweep's "running" is any live agent pty (deviation 7: the
            # old "a tab is open"), the CLI up or not: a tab left at its
            # shell, or a spawn the resolver has not bound, is a tab somebody
            # is looking at, not a transcript to trash and close under them.
            running=lambda: {sid for sid in self.agent_pty_sessions(include_finished=True).values() if sid},
            shares=self.shares_directory,
            owns_pids=lambda pids: any(r.session.owns_pid_ancestors(pids) for r in self._records()),
            entering=self._entering_worktrees,
            get_setting=self._get_setting,
            **kwargs,
        )
        self.background = background
        if self.activity is not None:
            self.activity.on_sessions_changed = background.sync_busy_poll
        else:
            # The busy feed has nobody to tell: start_activity first.
            log.warning("background agents started with no tracker: the busy feed is off")
        self.jobs.register("session.repair", self._repair_job)
        self.jobs.register("worktree.check", self._worktree_check_job)
        self.jobs.register("agent.check", background.agent_check)
        self.jobs.register("agent.stop", background.agent_stop)
        self.store.connect("refreshed", lambda *_a: self.sync_transcript_paths())
        background.start()
        return background

    def _repair_job(self, job: jobs.Job, args: dict) -> dict:
        """The ``session.repair`` job's worker, on its thread: the match
        (the agent CLI, the transcripts), then the forward recorded back on
        the main loop before the job's outcome is reported. The result's
        ``found`` is the agent's id, "" when the session is itself the
        listed agent, None when nothing (or more than one) matches."""
        inputs = args.get("inputs")
        background = self.background
        if background is None or not isinstance(inputs, dict):
            raise jobs.JobRefused("No such session")
        found = background.repair_match(inputs)
        landed = threading.Event()

        def land() -> None:
            try:
                background.repair_landed(inputs, found)
            finally:
                landed.set()

        background._land(land)
        if not landed.wait(LANDING_WAIT_S):
            # The result is reported either way; the forward lands when the
            # loop frees up. Said, so a stuck loop is visible in the log.
            log.warning("session.repair: the main loop took over %s s to record the link; reporting anyway",
                        LANDING_WAIT_S)
        return {"found": found}

    def _worktree_check_job(self, job: jobs.Job, args: dict) -> dict:
        """The ``worktree.check`` job's worker (the archive's worktree ask,
        §3.22): on its thread, the worktree the session's transcript still
        records on disk (`sessions.removable_worktree`, a read of the whole
        transcript, never on the main loop); then, back on the main loop,
        whether it is not the client's to take — the session runs on as a
        background agent, or one works in there. The result is
        ``removable`` (the worktree state, or None) and ``shares``. The tabs
        that may work in it are the client's to count. A verdict that never
        lands within `LANDING_WAIT_S` is ``shares: True``: the safe answer,
        since a false "unshared" trashes a worktree an agent works in and a
        false "shared" only keeps one."""
        session_id = args.get("session")
        if not session_id:
            return {"removable": None, "shares": False}
        state = sessions.removable_worktree(args.get("path") or None, args.get("cwd") or "")
        shares = [False]
        background = self.background
        if background is not None:
            landed = threading.Event()

            def land() -> None:
                try:
                    if state is not None:
                        shares[0] = background.worktree_shared(session_id, str(state["worktreePath"]))
                    else:
                        shares[0] = background.is_detached(session_id)
                finally:
                    landed.set()

            background._land(land)
            if not landed.wait(LANDING_WAIT_S):
                log.warning("worktree.check: the main loop took over %s s to judge sharing; saying shared",
                            LANDING_WAIT_S)
                shares[0] = True
        return {"removable": _jsonable(state), "shares": bool(shares[0])}

    def sync_transcript_paths(self) -> None:
        """Follow a transcript that moved out from under a live session (what
        MainWindow._sync_transcript_paths did, §3.22). The CLI keys a
        session's transcript by its working directory, so a session that
        enters a git worktree has its file re-homed under a new project
        directory; the session's tail would otherwise follow a path that
        no longer exists for the rest of the run. Only a session whose own
        path has gone missing is touched, and only when the store found
        that same session somewhere that exists, so a session deliberately
        pointed at another file (an attached fork tails the fork's
        transcript) is never dragged off it. The client hears the new path
        as the session's `transcript_path` and the row's `path`."""
        if self.store is None:
            return
        for record in self._records():
            session = record.session
            if record.exited or not session.session_id or session.fork:
                continue
            current = session.transcript_path
            if not current or Path(current).exists():
                continue
            found = self.store.get_session(session.session_id)
            if found is None:
                continue
            moved = str(found.jsonl_path)
            if moved == current or not Path(moved).exists():
                continue
            log.info("transcript moved: %s -> %s", current, moved)
            try:
                session.relocate_transcript(moved)
            except Exception:
                log.exception("session %s: following the moved transcript failed", record.handle)

    def remove_inflight_copies(self) -> None:
        """At start (PR-3.6, §8): every tree a dead service left building
        under a temporary name (`inflight_copies`) is removed off the main
        loop, exactly those and nothing else (`projectfiles.remove_inflight`
        takes only a `.collins-<hex>` directory), and the rows cleared."""
        state = self.state
        if state is None:
            return
        rows = state.get_inflight_copies()
        if not rows:
            return

        def work() -> None:
            removed = sum(1 for row in rows if projectfiles.remove_inflight(row["dest"], row["name"]))
            log.info("removed %d of %d unfinished tree copies a dead service left", removed, len(rows))

            def landed() -> bool:
                for row in rows:
                    state.remove_inflight_copy(row["dest"], row["name"])
                return GLib.SOURCE_REMOVE

            GLib.idle_add(landed, priority=GLib.PRIORITY_DEFAULT)

        threading.Thread(target=work, name="inflight-copies", daemon=True).start()

    def start_housekeeping(self) -> None:
        """The service's own timers (PR-1.12d): the archive sweep at start
        and every `SWEEP_POLL_S` (autodelete makes it one sweep a day, none
        until the setting is on), the pending uploads' week (D37) and the
        uploads of sessions the service no longer knows
        (`sweep_orphan_uploads`) on the same tick, and gh asked about once. The first sweep
        waits for the store's first scan: before it the store knows no
        session, and a sweep then would stamp the day having trashed
        nothing."""
        if self.store is not None and not self.store.applied:
            handler = None

            def first(*_args) -> None:
                self.store.disconnect(handler)
                self.sweep_archived()
                self.sweep_orphan_uploads()

            handler = self.store.connect("refreshed", first)
        else:
            self.sweep_archived()
            self.sweep_orphan_uploads()
        self.sweep_pending_uploads()
        self._watch_archived_running()
        if not self._sweep_source:
            self._sweep_source = GLib.timeout_add_seconds(SWEEP_POLL_S, self._sweep_tick)
        self.check_gh()

    def _agents_read(self) -> bool:
        """Whether a reading of the CLI's agent list has landed in this run."""
        return self.background is not None and self.background.poller.read_once

    def _watch_archived_running(self) -> None:
        """Have `note_archived_running` look, on the first start of a version
        that stops what is archived: once the store's first scan is in, and the
        first reading of the agent list or `ARCHIVED_RUNNING_WAIT_S`. A list
        that has not been read by then is looked at when it is, if it is in
        this run: the poller tells, and nothing waits for a CLI that is not
        there. With a keeper nobody can read there is no look in this run:
        it would find nothing, and be the only one."""
        if self.state is None or self.store is None or self.keeper_unread:
            return
        if all(self.state.archived_running_notified.values()):
            return
        deadline = time.monotonic() + ARCHIVED_RUNNING_WAIT_S

        def note() -> None:
            try:
                self.note_archived_running()
            except Exception:  # never let housekeeping take the service down
                log.warning("the look for archived sessions that run failed", exc_info=True)

        def look() -> bool:
            read = self._agents_read()
            if not self.store.applied or not (read or time.monotonic() >= deadline):
                return GLib.SOURCE_CONTINUE
            self._archived_look = 0
            note()
            if not read and self.background is not None:
                self.background.poller.on_first_read(note)
            return GLib.SOURCE_REMOVE

        self._archived_look = GLib.timeout_add(500, look)

    def _unlisted_flags(self, session_id: str) -> dict:
        """What a client is told of a session with no row, whose flags no item
        holds: an archived one may run on, and what stops it asks about that."""
        flags = {}
        if self.activity is not None:
            flags["busy"] = session_id in self.activity.tracker.busy()
        if self.background is not None:
            flags["background"] = self.background.row_background(session_id)
        return flags

    def archived_running(self, ptys: bool = True, agents: bool = True) -> list[str]:
        """The sessions put away (archived, or their project is) that run: an
        agent pty whose CLI runs (*ptys*), or a background agent (*agents*).
        Each by the row that stands for it: its own where the store lists it,
        else the archived one it went on from. One with a row still in the list
        is not among them, whatever became of the ids it had before."""
        store, state = self.store, self.state
        running: set[str] = set()
        if ptys:
            running |= self.running_sessions()
            running.update(
                record.session.session_id
                for record in self._records()
                if not record.session.fork
                and record.session.session_id
                and record.session.has_running_command()
            )
        if agents and self.background is not None:
            running |= set(self.background.background_ids)
        found = []
        for session in store.all_sessions():
            session_id = session.session_id
            if running.intersection(state.own_chain(session_id, self._listed)) and (
                state.is_archived(session_id) or state.is_project_archived(session.project_name)
            ):
                found.append(session_id)
        return found

    def note_archived_running(self) -> None:
        """Say, once in this state file's life, that sessions are archived and
        run on: an earlier version left them so, and nothing here ends what no
        gesture named. A row of the notification history, which a window turns
        into the question whether to stop them. A look that finds none is the
        one look all the same, and is spent only on what it could see: the ptys
        at once, the background agents when their list has been read (with a row
        of their own then, for those the first did not have), and neither while
        a keeper nobody can read holds the ptys."""
        if self.state is None or self.keeper_unread:
            return
        looked = self.state.archived_running_notified
        due = [half for half in ("ptys", "agents") if not looked[half]]
        if not self._agents_read() and "agents" in due:
            due.remove("agents")
        if not due:
            return
        found = [
            sid
            for sid in self.archived_running(ptys="ptys" in due, agents="agents" in due)
            if sid not in self._archived_told
        ]
        self._archived_told.update(found)
        self.state.set_archived_running_notified(*due)
        if not found or self.notifications is None:
            return
        names = [
            self.store.display_name(self.store.get_session(sid))[:ARCHIVED_RUNNING_NAME_MAX]
            for sid in found
        ]
        args: dict[str, Any] = {"n": len(names), "names": ", ".join(names[:3])}
        msgid = ARCHIVED_RUNNING_MSGID
        if len(names) > 3:
            args["more"] = len(names) - 3
            msgid = ARCHIVED_RUNNING_MORE_MSGID
        self.notifications.post(notifycenter.KIND_ARCHIVED_RUNNING, "", "Collins", "", msgid, args)

    def _sweep_tick(self) -> bool:
        self.sweep_archived()
        self.sweep_pending_uploads()
        self.sweep_orphan_uploads()
        return True

    def sweep_orphan_uploads(self) -> None:
        """The uploads of a session the service no longer knows go
        (`uploads.sweep_orphans`): a transcript the CLI's own
        `cleanupPeriodDays` took, or one removed outside Collins, never
        reaches `store.trash_many` / `delete`, so nothing else would remove
        its `uploads/<id>/`. The known ids are gathered here, on the main
        loop (every agent pty's session, resolved or finished, and every
        session the store's last scan listed); the scandir and the removes
        run on a thread, and a directory under a day old is left for the
        next tick (a session the scan has not caught up with). Nothing runs
        before the store's first scan: with no sessions known, every upload
        would read as an orphan. For the same reason a scan that listed no
        session at all is not trusted (`providers.discover` answers [] when
        the projects directory is not there — a transient unmount, an
        unreadable directory — and the store applies it), and the thread
        checks the projects directory is a readable directory before it
        scans the uploads: every refusal is logged, nothing is removed.
        And the sessions and the uploads must come from the same world
        (`uploads.sweep_refusal`, the 612 follow-up of the PR 613
        verification): a scratch service on staged sessions
        (`COLLINS_PROJECTS_DIR`) with the uploads root not named by
        `COLLINS_UPLOADS_DIR` would judge the user's real upload
        directories orphans, so it does not sweep at all.
        Never raises."""
        from .. import uploads

        store = self.store
        if store is None or not store.applied:
            return
        refusal = uploads.sweep_refusal(sessions.CLAUDE_PROJECTS_DIR, sessions.DEFAULT_PROJECTS_DIR)
        if refusal is not None:
            if not self._orphan_sweep_refused:
                self._orphan_sweep_refused = True
                log.warning("orphan uploads sweep refused: %s", refusal)
            return
        known: set[str] = set()
        try:
            listed = {s.session_id for s in store.all_sessions() if s.session_id}
            if not listed:
                log.info("orphan uploads sweep skipped: the store's scan listed no session")
                return
            known.update(listed)
            known.update(sid for sid in self.agent_pty_sessions(include_finished=True).values() if sid)
            for record in list(self.sessions.values()):
                sid = getattr(record.session, "session_id", None)
                if sid:
                    known.add(sid)
        except Exception:
            log.warning("orphan uploads sweep: the known sessions could not be read", exc_info=True)
            return
        base = sessions.CLAUDE_PROJECTS_DIR

        def sweep() -> None:
            try:
                try:
                    os.listdir(base)
                except OSError as error:
                    log.info("orphan uploads sweep skipped: %s is not a readable directory (%s)", base, error)
                    return
                gone = uploads.sweep_orphans(known)
            except Exception:
                log.warning("orphan uploads sweep failed", exc_info=True)
                return
            if gone:
                log.info("orphan uploads sweep: removed the uploads of %d gone session(s)", len(gone))

        gitfeed.spawn_default(sweep, "orphan-sweep")

    def sweep_pending_uploads(self) -> None:
        """The uploads made with no session id (D37) that are older than a
        week go (`uploads.sweep_pending`: a scandir and an unlink per
        entry, so on a thread, never the main loop). Never raises."""
        from .. import uploads

        def sweep() -> None:
            try:
                uploads.sweep_pending()
            except Exception:
                log.warning("pending uploads sweep failed", exc_info=True)

        gitfeed.spawn_default(sweep, "pending-sweep")

    def sweep_archived(self) -> list[str] | None:
        """Ask autodelete whether a sweep is due (the setting and the
        once-a-day file are its to weigh) and trash what has expired."""
        if self.store is None or self.state is None:
            return None
        try:
            return autodelete.maybe_sweep(
                self.state.settings, dict(self.state.archived_at), self.trash_expired_archives
            )
        except Exception:  # never let housekeeping take the service down
            log.warning("archive sweep failed", exc_info=True)
            return None

    def trash_expired_archives(self, session_ids: list[str]) -> list[str]:
        """The automatic delete (autodelete.maybe_sweep's *trash*): the path
        of *Delete archived sessions…* without the dialog. A session still
        running (an agent pty on the service, or a background agent), or that
        a running one may be writing (`unnamed_writer`), is skipped — it
        comes round again tomorrow — and a project this empties is kept as
        an empty header: an automatic delete has nobody to ask. Returns the ids that were not trashed."""
        from ..store import emptied_projects

        store, state = self.store, self.state
        sessions_by_id = {s.session_id: s for s in store.all_sessions()}
        running = self.background.session_is_running if self.background is not None else (lambda _s: False)
        wanted = [
            sid
            for sid in session_ids
            if sid in sessions_by_id
            and state.is_archived(sid)
            and not running(sid)
            and not self.unnamed_writer(sessions_by_id[sid])
        ]
        skipped = [sid for sid in session_ids if sid not in wanted]
        if not wanted:
            return skipped
        emptied = emptied_projects(list(sessions_by_id.values()), set(wanted))
        if emptied:
            store.keep_projects(emptied)
        errors = store.trash_many(wanted)
        for session_id in wanted:
            if session_id in errors:
                continue
            self.forget_session(session_id, announce=True)
            # The row is gone for good: its id (and its archive stamp) go
            # from the state too.
            state.set_archived(session_id, False)
        for session_id, error in errors.items():
            log.warning("archive sweep: could not trash %s: %s", session_id, error)
        return skipped + list(errors)

    def check_gh(self, fresh: bool = False) -> None:
        """Ask ghsetup, off the main loop, whether the service's gh is there
        to be used; `service.status` carries the answer once it has landed.
        *fresh* drops the last answer first (a client's launch: the user
        may have installed gh or logged in since): a check already running
        then started before the drop, so its answer is not kept and one
        more check follows it."""
        if fresh:
            self.gh_status = None
            self._gh_wanted += 1
        if self._gh_checking:
            return
        self._gh_checking = True
        asked = self._gh_wanted
        from gi.repository import GLib

        def landed(status: str | None) -> bool:
            self._gh_checking = False
            if asked == self._gh_wanted:
                self.gh_status = status
            else:
                self.check_gh()  # dropped while it ran: ask again
            return False

        def work() -> None:
            from .. import ghsetup

            try:
                status = ghsetup.check()
            except Exception:
                log.exception("gh: the check failed")
                status = None
            GLib.idle_add(landed, status, priority=GLib.PRIORITY_DEFAULT)

        threading.Thread(target=work, name="gh-check", daemon=True).start()

    def background_call(self, name: str, *args, **kwargs):
        """A method of the background agents by dotted name
        (`mark_backgrounding`, `poller.background_ids.add`): the probe's door
        (`debug.sandbox` with target ``core``), as `activity_call` is the
        tracker's."""
        target: Any = self.background
        parts = name.split(".")
        for part in parts[:-1]:
            target = getattr(target, part)
        return getattr(target, parts[-1])(*args, **kwargs)

    def _announce_finished(self, session_id: str) -> None:
        """A counted finish, to every subscriber (§3.19): a `notify` event of
        kind ``finished`` (never persisted, as today), which a client's
        delivery runs on — the pull requests re-read, the green announced —
        before the row's unread flag follows it. With no client subscribed
        nobody hears it: the tracker owes that finish a push instead
        (`finishpush`), which `_push_finished` sends. The pull requests of a
        session no client has a tab for are re-read here
        (`SessionRecord.run_finished`)."""
        ending = frozenset().union(*self._endings.values())
        for record in self._records():
            if record.session.session_id == session_id and not record.session.fork:
                if record.pty_id in ending:
                    return  # stopped because it was put away: nobody waits for this run
                record.run_finished()
        self._broadcast(
            {
                "t": "notify",
                "notification": f"finished:{session_id}",
                "kind": "finished",
                "session": session_id,
                "when": time.time(),
            }
        )

    def _push_finished(self, session_id: str) -> None:
        """The push a counted finish was owed (`finishpush.FinishPush`: the
        session has stood idle since): the notify_command, only while no
        client is subscribed (§3.13)."""
        if self.notifications is not None and not self._subscribers:
            session = self.store.get_session(session_id) if self.store is not None else None
            if session is not None and self.store.is_out_of_sight(session):
                return  # put away since: nobody waits for this run
            item = self.store.get_item(session_id) if self.store is not None else None
            self.notifications.sink(
                notifycenter.KIND_FINISHED,
                session_id,
                item.display_name if item is not None else "",
                item.session.project_name if item is not None else "",
                english(notifycenter.FINISHED_MSGID),
                transcript=item.session.jsonl_path if item is not None else None,
            )

    def _finish_push_delay(self) -> float:
        """The `notify_finish_delay` setting in seconds, 0 to 600; a value
        that is no whole number reads as the default."""
        value = self._get_setting("notify_finish_delay")
        if isinstance(value, int) and not isinstance(value, bool):
            return float(max(0, min(600, value)))
        return float(DEFAULT_SETTINGS["notify_finish_delay"])

    def _broadcast(self, event: dict) -> None:
        """An event for every subscribed client."""
        for client in list(self._subscribers):
            try:
                client.deliver(dict(event))
            except Exception:
                log.exception("a client's delivery failed")

    def _req_sandbox(self, message: protocol.Message, client: Client) -> dict:
        if getattr(self, "sandbox", None) is None:
            return protocol.refuse(
                message.id, protocol.ERROR_UNKNOWN, "{type}: not served here", {"type": message.type}
            )
        return self.sandbox.handle(message)

    _req_sandbox_plan = _req_sandbox
    _req_sandbox_grants = _req_sandbox
    _req_sandbox_allow = _req_sandbox
    _req_sandbox_revoke = _req_sandbox
    _req_sandbox_tools = _req_sandbox
    _req_sandbox_restart = _req_sandbox
    _req_sandbox_derive = _req_sandbox
    _req_sandbox_drop = _req_sandbox
    _req_sandbox_forget = _req_sandbox

    # -- client reach (the `reach` family)

    def reach_exec_allowed(self) -> bool:
        """Whether this service runs commands on clients: the owner's switch
        (the `reach_exec` setting) and a kernel that can say who is asking
        (`reachserver.pins_callers`). Read at each hello, for `reach-exec`
        in the caps, and by the relay at each command."""
        return self._get_setting("reach_exec") is not False and reachserver.pins_callers()

    def probe_reach(self) -> None:
        """Ask the machine whether it can launch a session able to route to
        a client's network (`reach.probe`), on a thread. Early in the
        service's start, so that the answer is there when it is wanted."""
        self._reach_probe = reach.MachineProbe(self._environment())

    def reach_status(self) -> str:
        """`service.status`'s `reach`: "available", or why a session cannot
        be launched able to route to a client's network here. Two things
        have to hold: the machine can do it (`probe_reach`), and the socket
        the session's forwarder connects to is served (`start_reach`), which
        it is not on a kernel that can't say who is asking: the forwarder
        and its connections are told from any other program by their pid."""
        if self.reach_server is None:
            return REACH_NO_SOCKET if reachserver.pins_callers() else reachserver.OLD_KERNEL
        return self._reach_probed().verdict

    def _reach_probed(self) -> reach.Probed:
        return self._reach_probe.answer() if self._reach_probe else reach.Probed(reach.NOT_ASKED)

    def _reach_tell(self, edge: str, *args) -> None:
        """One of the relay's edges, told from a road that is the pty
        table's own (an attach, a detach, an exit, a client going, a stop)
        or from the socket: a failure in the relay is logged and never
        stops that road (rule 4)."""
        try:
            getattr(self.reach, edge)(*args)
        except Exception:
            log.exception("reach: %s failed", edge)

    def _reach_pty(self, pty_id) -> ptyserver.Pty | None:
        """The live agent pty *pty_id*, or None: reach is a session's, so
        a panel shell has no offers, no streams and no `reach` event."""
        pty = self.ptys.ptys.get(pty_id)
        if pty is None or pty.kind == "shell":
            return None
        return pty

    def _reach_remember_sink(self, pty_id: int, sink, client: Client) -> bool:
        if self._reach_pty(pty_id) is None:
            return False
        self._reach_sinks.setdefault(pty_id, {})[id(sink)] = (sink, client)
        return True

    def _reach_forget_sink(self, pty_id: int, sink) -> bool:
        held = self._reach_sinks.get(pty_id)
        if held is None or held.pop(id(sink), None) is None:
            return False
        if not held:
            del self._reach_sinks[pty_id]
        return True

    def _reach_attached(self, pty_id: int) -> list[Client]:
        """The clients attached to agent pty *pty_id*, as the pty server
        has them."""
        pty, held = self._reach_pty(pty_id), self._reach_sinks.get(pty_id)
        if pty is None or not held:
            return []
        return [held[key][1] for key in list(pty.attachments) if key in held]

    def _reach_active(self, pty_id: int) -> Client | None:
        pty, held = self._reach_pty(pty_id), self._reach_sinks.get(pty_id)
        if pty is None or not held or pty.active not in pty.attachments:
            return None
        entry = held.get(pty.active)
        return entry[1] if entry is not None else None

    def _on_pty_detach(self, pty: ptyserver.Pty, sink) -> None:
        """The pty server detached a sink. A client's own `detach` and
        its going were told to the relay before they reached the pty
        server (their sink is forgotten by now, so this does nothing);
        what is left is the pty server detaching a sink by itself because
        it failed, which the relay hears as any other detach. A shell nobody
        shows any more may be one nobody can find (`PanelShells.judge`)."""
        self.shells.judge(pty)
        entry = self._reach_sinks.get(pty.id, {}).get(id(sink))
        if entry is not None and self._reach_forget_sink(pty.id, sink):
            self._reach_tell("client_detached", entry[1], pty.id)

    @staticmethod
    def _reach_has_channel(client: Client) -> bool:
        """Whether *client*'s reach channel is open now: one without it
        is asked for no stream, and another client that offered serves."""
        probe = getattr(client, "has_reach", None)
        try:
            return probe is not None and probe() is True
        except Exception:
            log.exception("reach: a client's reach channel could not be asked for")
            return False

    @staticmethod
    def _reach_exec_told(client: Client) -> bool:
        """Whether *client*'s hello listed `reach-exec`. The setting is
        read at each hello and again at each command; a client whose hello
        said this server opens no command is asked for none even after the
        setting went on, until it says hello again."""
        return getattr(client, "reach_exec", False) is True

    def _on_pty_role(self, pty: ptyserver.Pty) -> None:
        """The pty server set or cleared a pty's active client: who serves
        the session's later streams is picked again. A pty that is ending
        (its row already gone) has nothing to pick."""
        if pty.kind != "shell" and self.ptys.ptys.get(pty.id) is pty and pty.id != self._reach_attaching:
            self._reach_tell("role_changed", pty.id)

    @staticmethod
    def _reach_send_primary(client: Client, event: dict) -> None:
        try:
            client.deliver(event)
        except Exception:
            log.exception("reach: a client's delivery failed")

    @staticmethod
    def _reach_send(client: Client, event: dict) -> bool:
        send = getattr(client, "send_reach", None)
        if send is None:
            return False
        try:
            return bool(send(event))
        except Exception:
            log.exception("reach: a client's reach channel failed")
            return False

    @staticmethod
    def _reach_send_frame(client: Client, stream: int, flags: int, offset: int, data: bytes) -> bool:
        send = getattr(client, "send_reach_frame", None)
        if send is None:
            return False
        try:
            return bool(send(stream, flags, offset, data))
        except Exception:
            log.exception("reach: a client's reach channel failed")
            return False

    def _ev_reach_offer(self, event: protocol.Message, client: Client) -> None:
        """What a client serves for a session from now on. One naming no
        live agent pty is dropped (nothing is kept for a pty that is not
        there); the client need not be attached to it, now or ever."""
        pty_id = event.get("pty")
        if self._reach_pty(pty_id) is None:
            return
        self.reach.offer(client, pty_id, event.get("net"), event.get("routes") or [], event.get("exec"))

    def reach_offer_unread(self, pty_id: object, client: Client) -> None:
        """A `reach.offer` from *client* that the table refused (the
        transport's word: such an event never becomes a `Message`). It is
        not dropped as other refused events are: it withdraws the client's
        offer for the pty it names, and every offer of the client's when
        it names none that can be read, so a withdrawal is never lost to a
        field that did not fit."""
        readable = isinstance(pty_id, int) and not isinstance(pty_id, bool)
        readable = readable and 1 <= pty_id <= protocol.U32_MAX
        self._reach_tell("offer_unread", client, pty_id if readable else None)

    def _ev_reach_result(self, event: protocol.Message, client: Client) -> None:
        self.reach.result(client, event.get("stream"), event.get("ok"), event.get("reason"))

    def _ev_reach_credit(self, event: protocol.Message, client: Client) -> None:
        self.reach.credit(client, event.get("stream"), event.get("bytes"))

    def _ev_reach_close(self, event: protocol.Message, client: Client) -> None:
        self.reach.close(client, event.get("stream"), event.get("reason"), event.get("code"))

    def reach_frame(self, stream: int, flags: int, data: bytes, client: Client) -> None:
        """A `0x05` frame from a client's reach channel: a stream's bytes."""
        self._reach_tell("frame", client, stream, flags, data)

    # -- a session's own variables (docs/api/sessions.md, Session environment)

    def _env_session(self, message: protocol.Message) -> dict | None:
        """The refusal of a request about a session nobody here knows, one
        that is only launched included: the id a launch is given is another
        when its line is typed again, and no trash ever names one that got no
        transcript, so lines kept under it would be read by nobody and removed
        by nothing."""
        if self.state is not None and blobs_mod.known_session(self, message.get("session")):
            return None
        return protocol.refuse(message.id, protocol.ERROR_GONE, NO_SUCH_SESSION_MSGID)

    def _req_env_get(self, message: protocol.Message, client: Client) -> dict:
        if refusal := self._env_session(message):
            return refusal
        session_id = message.get("session")
        port = next(
            (
                record.session.env_port
                for record in self._records()
                if record.session.env_port and self._env_session_id(record) == session_id
            ),
            0,
        )
        return protocol.reply(message.id, lines=self.state.session_env(session_id), port=port)

    def _req_env_set(self, message: protocol.Message, client: Client) -> dict:
        """Keep a session's own variables, bounded and held to the grammar
        here whatever the client made of them. What was dropped goes back to
        the client that sent it and nowhere else: it may be a secret."""
        if refusal := self._env_session(message):
            return refusal
        lines, dropped = self.state.set_session_env(message.get("session"), message.get("lines"))
        return protocol.reply(
            message.id, lines=lines, dropped=[line[: protocol.ENV_DROPPED_MAX] for line in dropped]
        )

    def _req_reach_restart(self, message: protocol.Message, client: Client) -> dict:
        """Exit a session's CLI and resume it in the same pty, able to
        route to a client's network or no longer, as `ready` says
        (`Session.restart_reach`), and record that for its later resumes. A
        pty that is gone is `gone` (the router's KeyError). `refused`:
        `ready: true` where `service.status`'s `reach` is not "available",
        and a session that can't be restarted (`Session.can_restart`; a
        panel shell is no session). A refusal records nothing."""
        pty_id = message.get("pty")
        self.ptys.get(pty_id)
        status = self.reach_status()
        if message.get("ready") and status != "available":
            return protocol.refuse(
                message.id, protocol.ERROR_REFUSED, REACH_RESTART_UNAVAILABLE_MSGID, {"reason": status}
            )
        record = self.sessions.get(pty_id)
        if record is None or not record.session.can_restart():
            return protocol.refuse(message.id, protocol.ERROR_REFUSED, REACH_RESTART_REFUSED_MSGID)
        session, ready = record.session, bool(message.get("ready"))
        if session.session_id and self.state is not None:
            self.state.set_reach_session(session.session_id, ready)
        session.restart_reach(ready)
        return protocol.reply(message.id)

    # -- the e2e probe's reach streams (debug only: `debug.sandbox`, target
    # `core`): a check stands in for the session's end with a `BufferEnd`.

    def _debug_reach_end(self) -> tuple[int, reach.BufferEnd]:
        handle = max(self._debug_reach, default=0) + 1
        end = self._debug_reach[handle] = reach.BufferEnd()
        return handle, end

    def debug_reach_open_tcp(self, pty_id: int, host: str, port: int) -> int:
        """Ask *pty_id*'s serving client for a connection to *host*:*port*
        (`ReachRelay.open_tcp`); the handle the other `debug_reach_*`
        calls name the stream's session end by."""
        handle, end = self._debug_reach_end()
        self.reach.open_tcp(pty_id, host, port, end)
        return handle

    def debug_reach_open_exec(self, pty_id: int, argv: list) -> int:
        """Ask *pty_id*'s serving client to run *argv* (`open_exec`)."""
        handle, end = self._debug_reach_end()
        self.reach.open_exec(pty_id, argv, end)
        return handle

    def debug_reach_read(self, handle: int) -> dict | None:
        """What the session end *handle* has seen (`BufferEnd.take`: its
        state, the refusal's reason, the exit code, and the bytes that
        arrived since the last read, as hex)."""
        end = self._debug_reach.get(handle)
        return end.take() if end is not None else None

    def debug_reach_write(self, handle: int, data_hex: str) -> bool:
        """Bytes from the session end toward the client. False when the
        stream is not open (the relay's callbacks are gone)."""
        end = self._debug_reach.get(handle)
        if end is None or end.on_data is None:
            return False
        end.on_data(bytes.fromhex(data_hex))
        return True

    def debug_reach_eof(self, handle: int) -> bool:
        """The session end will write no more."""
        end = self._debug_reach.get(handle)
        if end is None or end.on_eof is None:
            return False
        end.on_eof()
        return True

    def debug_reach_close(self, handle: int) -> bool:
        """The session end went away (its socket closed)."""
        end = self._debug_reach.get(handle)
        if end is None or end.on_closed is None:
            return False
        end.on_closed()
        return True

    def debug_reach_queued(self, handle: int, queued: int) -> bool:
        """Say the session end still holds *queued* bytes it was handed
        (nothing is credited back to the client meanwhile); 0 says it
        drained."""
        end = self._debug_reach.get(handle)
        if end is None:
            return False
        end.queued = max(0, int(queued))
        if end.queued == 0 and end.on_drained is not None:
            end.on_drained()
        return True

    def debug_reach_forget(self, handle: int) -> None:
        self._debug_reach.pop(handle, None)

    def debug_reach_forwarder(self, pty_id: int, on: bool = True) -> None:
        """Register (or take away) a forwarder for *pty_id* that only
        records the routes it is pushed: the pty reads `ready` meanwhile, and
        as after any forwarder's loss once it is taken away."""
        if not on:
            self._debug_reach_routes.pop(pty_id, None)
            self._reach_forwarder(pty_id, None)
            return
        if self._reach_pty(pty_id) is None:
            raise KeyError(pty_id)
        pushes = self._debug_reach_routes[pty_id] = []

        class _Recorder:
            @staticmethod
            def set_routes(routes: list[str]) -> None:
                pushes.append(list(routes))

        self._reach_forwarder(pty_id, _Recorder())

    def debug_reach_holder(self, pty_id: int, pid: int) -> None:
        """Take the process *pid* for the holder of *pty_id*'s namespace, as
        the forwarder that registers is: a shell may be opened in it."""
        start = proctree.process_start_time(pid)
        if self._reach_pty(pty_id) is None or start is None:
            raise KeyError(pty_id)
        self._reach_holders[pty_id] = (pid, start)

    def debug_reach_routes(self, pty_id: int) -> list[list[str]]:
        """Every route list the recording forwarder was pushed, in order."""
        return [list(routes) for routes in self._debug_reach_routes.get(pty_id, [])]

    def debug_reach_snapshot(self, pty_id: int) -> dict:
        """*pty_id*'s `reach` event as it would be sent now."""
        return self.reach.snapshot(pty_id)

    def _tool_client(self, session) -> Client | None:
        """A screen for the session (D20): of the subscribed clients, the
        one whose device the session's agent pty was last sized for, else
        the one that subscribed last. It goes by the device's name, so it
        may not be attached to the session at all, and a client with no name
        is never matched: this is who `pty.show` goes to, and a tool that
        needs only a screen when no subscriber is attached to the session
        (`_send_tool`); one that needs the session's tab goes to
        `_tab_client`."""
        if not self._subscribers:
            return None
        device = None
        for record in self.sessions.values():
            if record.session is session:
                pty = record.pty()
                device = (pty.sized_for or None) if pty is not None else None
                break
        if device:
            for client in reversed(self._subscribers):
                if client.device == device:
                    return client
        return self._subscribers[-1]

    def _tab_client(self, session) -> Client | None:
        """The client that has *session*'s tab: of the subscribed clients,
        one attached to the session's agent pty, the pty's active client
        before another and otherwise the one that attached last. None when
        no subscriber is attached to it, however many windows are open."""
        record = next((r for r in self.sessions.values() if r.session is session), None)
        pty = record.pty() if record is not None else None
        held = self._reach_sinks.get(pty.id) if pty is not None else None
        if not held:
            return None
        ranked = sorted(
            pty.attachments.items(), key=lambda at: (at[0] == pty.active, at[1].attached), reverse=True
        )
        for key, _attachment in ranked:
            client = held[key][1] if key in held else None
            if any(c is client for c in self._subscribers):
                return client
        return None

    def _send_tool(self, session, event: dict, tab: bool = True) -> Client | None:
        """Hand a `tool` event to a client: the one with the session's tab;
        with *tab* false that one too when there is one, else any screen
        (`_tool_client`). Which took it."""
        client = self._tab_client(session)
        if client is None and not tab:
            client = self._tool_client(session)
        if client is None:
            return None
        checked = protocol.validate(dict(event), protocol.SERVICE)
        if isinstance(checked, protocol.Refusal):
            log.error("tools: a tool event the protocol refuses: %s", checked.msgid)
            return None
        client.deliver(event)
        return client

    def _ev_tool_reply(self, event: protocol.Message, client: Client) -> None:
        if self.tools is not None:
            self.tools.reply(event.get("call"), event.get("ok"), event.get("text"), client)

    def _tool_shells(self, session) -> list[ptyserver.Pty]:
        """The live panel shells a session's terminal tools may reach with no
        tab on any client, by ordinal: those filed under its id and those that
        belong to its agent's pty. A session with no id yet has the latter
        alone, and so has a fork that wears its origin's, whose shells are
        another session's."""
        owner = self._pty_of_session(session)
        ids = {session.session_id} if session.session_id and not session.fork else set()
        return self.shells.of_session(ids, {owner} - {None})

    def _spawn_tool_shell(self, session, sandboxed: bool) -> int | None:
        """A panel shell for run_in_terminal with no tab on any client: the
        user's shell in the session's directory, filed under its session's id
        (`PanelShells.key_for`: under none while it has none of its own) and
        ending as any other of its session does (`panelshells`); a
        sandboxed session's in its own box, on the plan its records hold.
        Raises `_HeldError` where none may start right now."""
        shell = os.environ.get("SHELL") or "/bin/bash"
        cwd = session.current_agent_cwd() or session.cwd
        if not cwd:
            return None
        argv, box, plan = [shell], None, None
        if sandboxed:
            box = session.sandbox_box
            plan = self._sandbox_plan(box) if box else None
            if not plan:
                return None
            argv = providers.sandboxed_shell_argv(plan, shell)
        owner = self._pty_of_session(session)
        if owner is None:
            return None  # it ended while its call was on the way: a shell of nobody's
        key = self.shells.key_for(owner)
        try:
            pty_id = self._spawn_pty(
                "shell",
                argv,
                cwd,
                self._spawn_env(sandboxed=sandboxed, extra=self._session_env(self.sessions.get(owner))),
                session=key,
                box=box,
                plan=plan,
                progress=False,
                history=key,
                ordinal=self.shells.ordinal_for(None, key, owner),
                owner=owner,
            )
        except _HeldError:
            raise
        except (OSError, ValueError):
            log.exception("tools: a shell for run_in_terminal failed to start")
            return None
        self.ptys.get(pty_id).handle = session.handle
        self.shells.opened(self.ptys.get(pty_id))
        if plan:
            self._enter_cwd_in_box(pty_id, plan, cwd)
        return pty_id

    # -- client events

    def _ev_resize(self, event: protocol.Message, client: Client) -> None:
        pty_id = event.get("pty")
        self.ptys.resize(pty_id, event.get("cols"), event.get("rows"), sink=client.sink_for(pty_id))

    def _ev_focus(self, event: protocol.Message, client: Client) -> None:
        pty_id = event.get("pty")
        self.ptys.focus(pty_id, client.sink_for(pty_id), bool(event.get("focused")))

    def _ev_theme(self, event: protocol.Message, client: Client) -> None:
        """A client's terminal: its own (its sinks answer `term` from it),
        so a pty's queries are answered with its active client's colours
        (§3.3), the last one seen standing in while none is active."""
        term = dict(event.get("term") or {})
        client.term = term
        self.ptys.set_term(term)

    # -- input

    def input(self, pty_id: int, data: bytes, client: Client) -> None:
        """A `0x02` frame: what the client's VTE committed — typed into the
        pty, and on its way to the tracker's echo gate for an agent's."""
        record = self.sessions.get(pty_id)
        if record is not None and self.activity is not None:
            # Told before the write: a "\r" re-arms the resolver and takes
            # the baseline's snapshot while the pty is still pristine.
            try:
                self.activity.on_input(record, data)
            except Exception:  # noqa: BLE001 - the tracker's failure is not the keystroke's
                log.exception("pty %d: the tracker failed on an input frame", pty_id)
        try:
            self.ptys.write(pty_id, data, sink=client.sink_for(pty_id))
        except KeyError:
            return

    # -- the panel history (§3.15)

    def _req_panel_history(self, message: protocol.Message, client: Client) -> dict:
        """The tab's three saves (a draft save, the tab's close, the quit):
        `write_panel_history` as a request (PR-1.12b)."""
        shells: dict[int, int | str] = {}
        keep: set[int] = set()
        for entry in message.get("shells") or []:
            if entry.get("keep"):
                keep.add(int(entry["ordinal"]))
            elif "pty" in entry:
                shells[int(entry["ordinal"])] = int(entry["pty"])
            else:
                shells[int(entry["ordinal"])] = str(entry.get("text") or "")
        self.write_panel_history(
            str(message.get("key")), shells, keep=keep, partial=bool(message.get("partial"))
        )
        return protocol.reply(message.id)

    def write_panel_history(
        self, key: str, shells: dict[int, int | str], keep: set[int] = frozenset(), partial: bool = False
    ) -> None:
        """Write a session's panel history (spec §3.15): each shell under
        its ordinal, from its pty's live model when *shells* names a pty id
        (one that has just ended with its session: what it wrote as it did,
        `PanelShells.last_text`; one gone that wrote nothing has its file
        cleared), else the text given (a shell with no pty: what its widget
        shows).
        The mapping is the keep-set: files under ordinals it does not name
        are dropped, as `panelhistory.save_all` does; the path and the cap
        are panelhistory's. The tab decides the key (the session id, or
        the draft id of a new-chat screen) and the moment (a draft save,
        the tab's close, the app's quit, each before its shells end) and
        asks with `panel.history`."""
        texts: dict[int, str] = {}
        for ordinal, source in shells.items():
            if isinstance(source, str):
                texts[ordinal] = source
            else:
                texts[ordinal] = self.shells.last_text(int(source))
        if partial:
            # Only what is named is written; the keep-set went before.
            for ordinal, text in texts.items():
                panelhistory.save(key, text, ordinal)
            return
        panelhistory.save_all(key, texts, keep=keep)

    # -- the e2e probe's write spy (D27; served through debug.sandbox target core)

    def debug_spy_writes(self, pty_id: int) -> None:
        """Record every byte written to *pty_id* from now on
        (`debug_written` reads them): what a check cannot read by
        wrapping `PtyServer.write` in its own process."""
        if getattr(self, "_write_spy", None) is None:
            self._write_spy: dict[int, list[str]] = {}
            real_write = self.ptys.write

            def spy(pty_id, data, sink=None, launch=False):
                written = self._write_spy.get(pty_id)
                if written is not None:
                    written.append(bytes(data).hex())
                return real_write(pty_id, data, sink=sink, launch=launch)

            self.ptys.write = spy
        self._write_spy[pty_id] = []

    def debug_patch(self, module: str, attr: str, value) -> object:
        """Set *attr* of the service's *module* to *value* (a JSON value:
        a limit a check lowers, a flag) and return the old one, JSON-shaped
        or None: what a check patched in its own process while the service
        ran there (D27, debug only)."""
        import importlib

        target = importlib.import_module(module)
        old = getattr(target, attr, None)
        setattr(target, attr, value)
        return _jsonable(old)

    def debug_find_handle(self, pid: int) -> str | None:
        """The handle of the session the shim at *pid* descends from
        (`SessionTools.find`; D27), or None."""
        if self.tools is None:
            return None
        session = self.tools.find(int(pid))
        return getattr(session, "handle", None) if session is not None else None

    def debug_tools_list(self, pid: int) -> list[str]:
        """The names of the tools the session at *pid* is offered, as the
        MCP socket serves them (`SessionTools.list_tools`; D27)."""
        if self.tools is None:
            return []
        return [tool["name"] for tool in self.tools.list_tools(int(pid))]

    def debug_tools_dispatch(self, pid: int, tool: str, args: dict):
        """One tool call as the dispatcher sees it arrive from *pid*, through
        every gate (`SessionTools.dispatch`; D27): ``[ok, text]``, or
        ``{"deferred": id}`` for a reply that waits on a client (a UI-bound
        tool: the asking check is that client, so it polls
        `debug_tools_result` from its own loop rather than blocking here)."""
        if self.tools is None:
            return [False, "no tools"]
        result = self.tools.dispatch(int(pid), str(tool), dict(args or {}))
        if isinstance(result, tuple):
            return [bool(result[0]), str(result[1])]
        deferred = getattr(self, "_debug_deferred", None)
        if deferred is None:
            deferred = self._debug_deferred = {}
        call_id = f"d-{len(deferred) + 1}"
        deferred[call_id] = result
        return {"deferred": call_id}

    def debug_tools_handle(self, pid: int, tool: str, args: dict, sandboxed: bool = False):
        """The tool's handler alone, for the session at *pid* and with
        *sandboxed* as the check says it: past the switches and what the
        session is offered, which `debug_tools_dispatch` goes through
        (D27). The same answer shapes."""
        session = self.tools.find(int(pid)) if self.tools is not None else None
        if session is None:
            return [False, "no session"]
        handler = self.tools._handler(str(tool))
        result = tools_mod._settled(handler(session, dict(args or {}), bool(sandboxed)))
        if isinstance(result, tuple):
            return [bool(result[0]), str(result[1])]
        deferred = getattr(self, "_debug_deferred", None)
        if deferred is None:
            deferred = self._debug_deferred = {}
        call_id = f"d-{len(deferred) + 1}"
        deferred[call_id] = result
        return {"deferred": call_id}

    def debug_start_queue(self) -> dict[str, int]:
        """The start_session spawns waiting per project root, the one in
        flight counted (D27)."""
        starter = getattr(self, "_starter", None)
        return {root: len(queue) for root, queue in starter._chains.items()} if starter else {}

    def debug_tools_result(self, call_id: str):
        """A deferred tool call's settled ``[ok, text]``, or None while it
        waits."""
        result = getattr(self, "_debug_deferred", {}).get(str(call_id))
        if result is None or not result.resolved:
            return None
        ok, text = result.result()
        return [bool(ok), str(text)]

    def debug_written(self, pty_id: int) -> list[str]:
        """The hex of every write recorded for *pty_id* since the spy."""
        return list(getattr(self, "_write_spy", {}).get(pty_id, []))

    # -- the pty table as the subscription carries it (PR-1.12c, §3.21)

    def agent_pty_sessions(self, include_finished: bool = False) -> dict[int, str | None]:
        """Every live agent pty whose CLI runs, and the session it runs: the
        id a resume or a resolved fresh spawn runs under; for a fork, the
        forked conversation's id once its resolver found it, else None (a
        fork's pty is no view of the session it forked from); None for a
        fresh spawn that has not resolved yet. A pty whose CLI has exited
        (the shell alone, or the CLI not up yet) is no running session and
        is left out (`cli_changed`, the /proc poll's word); *include_finished*
        (the exit's own read) takes every agent pty, finished or not."""
        table: dict[int, str | None] = {}
        for pty_id, pty in self.ptys.ptys.items():
            if pty.kind == "shell" or (getattr(pty, "_finished", False) and not include_finished):
                continue
            record = self.sessions.get(pty_id)
            if not include_finished and record is not None and not self._cli_running.get(pty_id):
                continue
            if record is None:
                table[pty_id] = pty.session or None
            elif record.session.fork:
                table[pty_id] = getattr(record, "forked", None)
            else:
                table[pty_id] = record.session.session_id or None
        return table

    def running_sessions(self) -> set[str]:
        """The session ids an agent pty on the service runs right now
        (each item's `running` field)."""
        return {sid for sid in self.agent_pty_sessions().values() if sid}

    def unseen_command(self, session_id: str) -> bool:
        """Whether a command runs in a shell of a session no client shows, for
        the row *session_id* (each item's `unseen_command`): its own shells, or
        those of a later id this row alone speaks for (`_own_ids`)."""
        unseen = self.shells.unseen
        if not unseen:
            return False
        if session_id in unseen:
            return True
        if unseen & self._own_ids([session_id]):
            self._unseen_spoken.add(session_id)
            return True
        return False

    def unseen_changed(self, session_ids: Iterable[str]) -> None:
        """`PanelShells.unseen` moved for these ids: every subscriber that knows
        their rows is told, and so is every row last said to have one for a
        later id, which none of these need be. Asked in the middle of an attach,
        a detach or an exit, none of which a mark may fail."""
        if self.feed is None:
            return
        spoken, self._unseen_spoken = self._unseen_spoken, set()
        try:
            self.feed.refresh_running(set(session_ids) | spoken)
        except Exception:
            log.exception("store: the sessions with an unseen command could not be told")

    # -- whose pty is whose, for a session that is put away

    def _listed(self, session_id: str) -> bool:
        """Whether the store lists a session by this id, with a row of its own."""
        return self.store is not None and self.store.get_session(session_id) is not None

    def _agents(self) -> dict[int, _AgentFacts]:
        """Every agent pty that may still run or write, its CLI up or not, and
        what it runs: the live ones, and those that have left the table with
        their CLI's group hung up and not gone yet (`PtyServer.stopping`)."""
        stopping = {entry.pty_id for entry in self.ptys.stopping()}
        for pty_id in [pty_id for pty_id in self._stopping_facts if pty_id not in stopping]:
            del self._stopping_facts[pty_id]
        table = dict(self._stopping_facts)
        for pty_id, session in self.agent_pty_sessions(include_finished=True).items():
            pty = self.ptys.ptys[pty_id]
            if getattr(pty, "_finished", False):
                continue
            record = self.sessions.get(pty_id)
            agent_cwd = record.session.current_agent_cwd() if record is not None else None
            table[pty_id] = _AgentFacts(session, pty.minted, pty.cwd, agent_cwd, pty.started)
        return table

    def session_ptys(self, session_ids: list[str]) -> list[int]:
        """The agent ptys that run one of these sessions, or are still being
        killed with one: what putting them away ends. A session's own, or one
        a CLI was launched with this id for and is not bound to yet
        (`Pty.minted`: the store can list the transcript first), or a later id
        its conversation went on under and this row alone stands for
        (`AppState.own_chain`). Never an earlier id, never a fork (the table
        never says a fork runs its origin), never a session this one
        started."""
        wanted = self._own_ids(session_ids)
        return [
            pty_id for pty_id, facts in self._agents().items() if (facts.session or facts.minted) in wanted
        ]

    def _own_ids(self, session_ids: Iterable[str]) -> set[str]:
        """The ids the rows *session_ids* speak for (`AppState.own_chain`)."""
        wanted: set[str] = set()
        for session_id in session_ids:
            if self.state is not None:
                wanted.update(self.state.own_chain(session_id, self._listed))
            else:
                wanted.add(session_id)
        return wanted

    def session_shells(self, session_ids: Iterable[str], agents: Iterable[int] = ()) -> list[int]:
        """The panel shells of these sessions, whether or not they run, and
        those of the agent ptys *agents*: what putting them away ends beside
        `session_ptys`. One already being closed is in it too, to be waited
        for."""
        found = self.shells.of_session(self._own_ids(session_ids), set(agents), closing=True)
        return [pty.id for pty in found]

    def project_ptys(self, project: str) -> list[int]:
        """The agent ptys of *project*: each whose session the store files
        there, and each whose session it does not know, or that has none yet,
        whose directory is the project's."""
        found = []
        for pty_id, facts in self._agents().items():
            session_id = facts.session or facts.minted
            session = self.store.get_session(session_id) if session_id else None
            if session is not None:
                name = session.project_name
            else:
                name = sessions.project_name_for_cwd(facts.cwd or "")
            if name == project:
                found.append(pty_id)
        return found

    def unnamed_writer(self, session: sessions.Session) -> str | None:
        """Why *session*'s transcript may be the one a running CLI writes
        though no fact says so, as a msgid; None when nothing suggests it. A
        fork's id is never learned, a `/clear` goes on in a new file under the
        old id, and a new session is nameless for a moment. This is evidence,
        good for leaving a file where it is and for nothing else: **no pty is
        ever ended on it**."""
        if session.session_id in self.held_session_ids():
            return HELD_TRANSCRIPT_MSGID
        path = Path(session.jsonl_path)
        try:
            written = path.stat().st_mtime
        except OSError:
            return None  # nothing there to take from anybody
        now = time.time()
        agents = self._agents()
        near = {
            pty_id: facts
            for pty_id, facts in agents.items()
            if written >= facts.started - UNNAMED_SLACK_S or now - facts.started < UNNAMED_YOUNG_S
        }
        if not near:
            return None
        provider = providers.get_provider(session.provider)
        named = {facts.session or facts.minted for facts in agents.values()} - {None, ""}
        if named.intersection(provider.transcript_origins(path)):
            return CLEARED_INTO_MSGID
        for pty_id, facts in near.items():
            if facts.session or facts.minted:
                continue
            record = self.sessions.get(pty_id)
            if record is not None and not (
                self._cli_running.get(pty_id) or record.session.has_running_command()
            ):
                continue  # a shell alone writes no transcript
            if any(path in provider.transcripts_for_cwd(cwd) for cwd in {facts.cwd, facts.agent_cwd} if cwd):
                return UNNAMED_WRITER_MSGID
        return None

    def runs_in(self, path: str) -> bool:
        """Whether a session's CLI runs in the directory *path* or below it:
        where its shell started, or where the agent is now."""
        for record in self._records():
            pty = self.ptys.ptys.get(record.pty_id)
            if pty is None or not (self._cli_running.get(pty.id) or record.session.has_running_command()):
                continue
            places = {pty.cwd, record.session.current_agent_cwd()}
            if any(sessions.path_within(path, cwd) for cwd in places if cwd):
                return True
        return False

    def shares_directory(self, session_id: str, path: str) -> bool | None:
        """Whether an agent pty that is not *session_id*'s own works in *path*
        or below it, its CLI up or not, a nameless one and a dying one
        included; None when a keeper nobody can read may hold one."""
        own = set(self.session_ptys([session_id]))
        real = os.path.realpath(path)
        for pty_id, facts in self._agents().items():
            for cwd in {facts.cwd, facts.agent_cwd} - {None, ""} if pty_id not in own else ():
                if sessions.path_within(path, cwd) or sessions.path_within(real, os.path.realpath(cwd)):
                    return True
        return None if self.keeper_unread else False

    def _entering_worktrees(self) -> list[str]:
        """Where each agent pty was started whose CLI has been asked for a
        worktree and is in none yet. One whose CLI has left enters none."""
        return [
            record.session.cwd
            for record in self._records()
            if record.session.cwd
            and not (record.cli_ever_ran and not record.session.has_running_command())
            and record.session.entering_worktree()
        ]

    def _stopping_in(self, path: str) -> bool:
        """Whether a job a close hung up is still dying in *path*."""
        self._agents()  # prunes the facts
        places = {entry.cwd for entry in self.ptys.stopping()}
        places.update(facts.agent_cwd for facts in self._stopping_facts.values())
        return any(sessions.path_within(path, cwd) for cwd in places if cwd)

    def _when_free(self, path: str) -> Callable[[], None]:
        """What a worktree's trash waits for on its job's thread: the jobs
        still dying in *path* gone (looked at here, on the main loop), then
        no session's CLI running there."""
        landed = threading.Event()
        free = [False]

        def look() -> bool:
            if self._stopping_in(path):
                return GLib.SOURCE_CONTINUE
            free[0] = not self.runs_in(path)
            landed.set()
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(250, look, priority=GLib.PRIORITY_DEFAULT)

        def wait() -> None:
            if not landed.wait(LANDING_WAIT_S) or not free[0]:
                raise jobs.JobRefused(WORKTREE_IN_USE_MSGID)

        return wait

    def table_row(self, pty_id: int) -> dict | None:
        """The `pty` event a subscriber is sent for one row of the pty
        table (``table: true``: the sidebar's, never a view's); None for a
        pty that is gone."""
        pty = self.ptys.ptys.get(pty_id)
        if pty is None or getattr(pty, "_finished", False):
            return None
        if pty.kind != "shell" and pty_id in self.sessions and not self._cli_running.get(pty_id):
            return None  # its CLI is not running: no row (cli_changed)
        event: dict = {
            "t": "pty",
            "pty": pty_id,
            "kind": pty.kind or "agent",
            "cols": pty.cols,
            "rows": pty.rows,
            "table": True,
        }
        if pty.cwd:
            event["cwd"] = pty.cwd
        session = pty.session if pty.kind == "shell" else self.agent_pty_sessions().get(pty_id)
        if session:
            event["session"] = session
        pid = pty.child_pid()
        if pid:
            event["pid"] = pid
        return event

    def cli_changed(self, record: hosting.SessionRecord, running: bool) -> None:
        """The session's CLI came up or went (the facts' `running_command`,
        re-read by the /proc poll and on a foreground flip): its pty joins
        the table, or leaves it with the table's word (a `pty-exited` with
        ``table: true``; the pty itself lives on, the shell alone), and the
        item's `running` follows (PR-1.12c review).

        *running* is any program in the foreground, and zsh runs those of a
        startup file there. So whether the CLI ever ran (the record's
        `cli_ever_ran`, which ends the startup hold) is the agent's own
        recorded word, `agent_running`, and any other program seen is the
        shell still starting: the hold is counted from it."""
        pty_id = record.pty_id
        if pty_id is None or pty_id not in self.ptys.ptys:
            return
        running = bool(running)
        ran_before = self._cli_running.get(pty_id, False)
        if running and record.agent_running():
            if not record.cli_ever_ran:
                self._reach_first_seen(record)
            record.cli_ever_ran = True  # a shell alone from here on is the CLI's leaving, not a startup
            self._reach_expected(record)
        elif (running or ran_before) and not record.cli_ever_ran:
            record.spawned_at = time.monotonic()
        # Before the return below: the CLI can come up, and give way to another
        # program, with no change of *running*. The agent seen now, not
        # `cli_ever_ran`: an editor in the shell it left is no session to resume.
        self.ptys.set_cli(self.ptys.ptys[pty_id], running and record.agent_running())
        if ran_before == running:
            return
        if not running:
            ran = self.agent_pty_sessions().get(pty_id)
        self._cli_running[pty_id] = running
        if running:
            self.publish_pty(pty_id)
            return
        if self._reach_watch.settle(pty_id):
            # Its launcher went with it: nobody is owed a forwarder.
            self._reach_tell("set_reason", pty_id, reach.REASON_OFF)
        if self.activity is not None:
            # The agent is gone: `busy` must not outlive it under a standing
            # progress hint (§5 ruling 39).
            self.activity.cli_left(record)
        self._broadcast({"t": "pty-exited", "pty": pty_id, "status": None, "table": True})
        if self.feed is not None and ran:
            self.feed.refresh_running({ran})
        # The CLI left a pty no client shows (detached, then the agent
        # quit by itself): the shell alone is closed, not kept for good. A
        # startup file's program that left has the hold instead.
        record.close_if_orphan_shell("the CLI left with no client attached")

    def publish_pty(self, pty_id: int) -> None:
        """An agent pty spawned or resolved: every subscriber is sent its
        row, and the item of the session it runs its `running`."""
        event = self.table_row(pty_id)
        if event is None:
            return
        self._broadcast(event)
        if self.feed is not None and event.get("session"):
            self.feed.refresh_running({event["session"]})

    # -- restart when idle (§3.10 item 1, PR-1.12c)

    # How often a restart that waits for every session to be idle looks.
    RESTART_POLL_MS = 2000

    def restart_when_idle(self, restart: Callable[[], None]) -> None:
        """Call *restart* once no session is busy (the tracker's
        `busy_count`): looked at now, then every `RESTART_POLL_MS`. A
        second ask replaces the first; `cancel_restart` calls it off."""
        from gi.repository import GLib

        self.cancel_restart()
        self._restart_waiting = restart
        if self._restart_tick():
            self._restart_source = GLib.timeout_add(self.RESTART_POLL_MS, self._restart_tick)

    def _restart_tick(self) -> bool:
        busy = self.activity.busy_count() if self.activity is not None else 0
        if busy:
            return True
        restart, self._restart_waiting = self._restart_waiting, None
        self._restart_source = 0
        if restart is not None:
            log.info("restart when idle: no session is busy; restarting")
            try:
                restart()
            except Exception:
                log.exception("restart when idle: the restart failed")
        return False

    def cancel_restart(self) -> bool:
        """Call off a restart waiting for the sessions to be idle; True
        when one was waiting."""
        from gi.repository import GLib

        waiting = self._restart_waiting is not None
        self._restart_waiting = None
        if self._restart_source:
            GLib.source_remove(self._restart_source)
            self._restart_source = 0
        return waiting

    @property
    def restart_pending(self) -> bool:
        """Whether a restart waits for the sessions to be idle."""
        return self._restart_waiting is not None

    # -- stopping (§3.10 item 1)

    def stop_sessions(
        self, done: Callable[[], None] | None = None, only: set[int] | None = None
    ) -> list[str]:
        """End every session the way *Stop sessions and quit* does (§3.10
        item 1): the ids of the agent sessions whose CLI runs (`Pty.cli_runs`:
        not a shell an agent left, nor a fork that wears its origin's id) are
        recorded as `resume_on_start`, and in this run's own record, where the
        next start reads what a machine that was shut down took
        (`_note_interruption`); each agent session runs its graceful close
        flow (the provider's exit keystrokes, the
        nudges, the worktree dialog answered, its budget, then the pty
        closed: SIGHUP, and SIGKILL after `CLOSE_GRACE_MS`); once every
        agent pty has exited, or `STOP_BOUND_S` has passed, `shutdown()`
        closes what is left and *done* is called. The main loop keeps
        running meanwhile (the flows and the grace are its timers). With
        *only* (pty ids) just those sessions end and are recorded, nothing
        else is shut: the unkept ptys of a stop whose keeper holds the rest
        (S1 of the review of PR 629), the caller going on with `suspend`.
        Returns the ids recorded."""
        chosen = [r for r in self._records() if only is None or r.pty_id in only]
        ids: list[str] = []
        for record in chosen:
            session_id = getattr(record.session, "session_id", None)
            pty = self.ptys.ptys.get(record.pty_id)
            if session_id and pty is not None and pty.cli_runs:
                ids.append(str(session_id))
        if self.state is not None:
            try:
                self.state.set_resume_on_start(ids)
            except Exception:
                log.exception("could not record the sessions to resume")
        self._update_run(ended=ids)
        for record in chosen:
            self._end_record(record)
        deadline = time.monotonic() + STOP_BOUND_S

        def settled() -> bool:
            live = [
                r for r in self._records()
                if r.pty_id in self.ptys.ptys and (only is None or r.pty_id in only)
            ]
            if live and time.monotonic() < deadline:
                return GLib.SOURCE_CONTINUE
            if live:
                log.warning(
                    "stop: %d session(s) still up after %.0f s; closing them", len(live), STOP_BOUND_S
                )
            if only is None:
                self.shutdown()
            else:
                for record in live:
                    self.force_close(record.pty_id)
            if done is not None:
                done()
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(100, settled)
        return ids

    def _end_record(self, record: hosting.SessionRecord) -> None:
        """End one session with nobody left to ask: the provider's exit
        keystrokes and the close flow that goes with them, forced by the
        service itself when its budget runs out; at once where there are no
        keystrokes, or no CLI to take them."""
        pty_id = record.pty_id
        if pty_id is None or pty_id not in self.ptys.ptys:
            return
        session = record.session
        exit_text = None
        try:
            exit_text = session.provider.graceful_exit()
        except Exception:  # noqa: BLE001 - a provider's failure is not the stop's
            log.exception("stop: no exit keystrokes for %s", record.handle)
        force = self._force_close_for(pty_id)
        if exit_text and session.has_running_command():
            try:
                session.begin_close(exit_text, False, force)
                return
            except Exception:  # noqa: BLE001
                log.exception("stop: the close flow of %s failed", record.handle)
        force()

    def end_sessions(
        self,
        pty_ids: list[int],
        done: Callable[[set[int]], None] | None = None,
        sessions: Iterable[str] = (),
    ) -> None:
        """End the agent ptys *pty_ids*, whose sessions a person put away
        (archived, trashed or deleted): each as `stop_sessions` ends one
        (`_end_record`), but nothing is recorded to resume. One already
        closing is left to that close. The panel shells of *sessions* (the
        same sessions, and those of them that do not run) end as well: at once
        where no agent of theirs is left, else once it has gone, as in a
        session that is stopped (`PanelShells.agent_exited`). What is still
        there after `END_BOUND_S`
        is closed by force. *done* is called once, with what is left: with
        nothing as soon as the last one has gone, else with those still there
        when even the force's own grace has passed. A service that stops
        meanwhile never calls it (`_stop_services`): its ptys leave the table
        because the keeper has them, not because they ended."""
        shells = self.session_shells(sessions, pty_ids)
        wanted = frozenset((*pty_ids, *shells))
        waited_for = set()  # the agents whose exit ends their shells
        for pty_id in pty_ids:
            record = self.sessions.get(pty_id)
            if pty_id not in self.ptys.ptys:
                continue  # hung up already: only waited for
            if record is None:
                self.force_close(pty_id)
                continue
            record.stopped = record.put_away = True
            waited_for.add(pty_id)
            if not record.session.closing:
                log.info("session %s: put away; ending it", record.handle)
                self._end_record(record)
        for pty in self.shells.without(shells, waited_for):
            self.shells.end(pty, "its session was put away")
        if not wanted:
            if done is not None:
                done(set())
            return
        deadline = time.monotonic() + END_BOUND_S
        give_up = deadline + ptyserver.CLOSE_GRACE_MS / 1000 + 1
        forced = False
        source = 0

        def look() -> bool:
            nonlocal forced
            stopping = {entry.pty_id for entry in self.ptys.stopping()}
            alive = {pty_id for pty_id in wanted if pty_id in self.ptys.ptys or pty_id in stopping}
            now = time.monotonic()
            if alive and not forced and now >= deadline:
                forced = True
                log.warning("%d pty(s) of sessions put away still up; closing them", len(alive))
                for pty_id in alive & set(self.ptys.ptys):
                    self.force_close(pty_id)
            if alive and now < give_up:
                return GLib.SOURCE_CONTINUE
            self._endings.pop(source, None)
            if done is not None:
                done(alive)
            return GLib.SOURCE_REMOVE

        source = GLib.timeout_add(END_POLL_MS, look)
        self._endings[source] = wanted

    def force_close(self, pty_id: int) -> None:
        """End agent pty *pty_id* now: its session's close poll stopped and
        the pty closed (SIGHUP, the master closed, SIGKILL after the grace).
        What a graceful close whose budget ran out comes to — `stop_sessions`'
        force, and `SessionRecord.close_budget`'s when no client is attached
        to answer the `close` event."""
        record = self.sessions.get(pty_id)
        if record is not None:
            record.session.end_close()
            record.budget_spent = False
        try:
            self.ptys.close(pty_id)
        except KeyError:
            pass

    def _force_close_for(self, pty_id: int) -> Callable[[], None]:
        return lambda: self.force_close(pty_id)

    def shutdown(self) -> None:
        self._stop_services()
        self.ptys.shutdown()
        self._stop_grants()

    def suspend(self, keep_resume: bool = False) -> int:
        """§3.10 item 2: the keeper holds every pty, so a stopping service
        ends no session. Every model is saved and every master closed with
        no signal to any child (`PtyServer.suspend`); the rows stay in the
        pty table and the plan files and leases on disk for the next
        service's adoption; `resume_on_start` is emptied (nothing is to be
        resumed: the sessions run on) unless *keep_resume*, when the
        unkept sessions `stop_sessions(only=…)` just ended are recorded
        there (S1). The live grants are unmounted cleanly (the bindfs
        servers die with this process anyway; the next service mounts them
        again). Returns how many ptys were left to the keeper."""
        self._stop_services()
        if self.state is not None and not keep_resume:
            try:
                self.state.set_resume_on_start([])
            except Exception:
                log.exception("could not clear the sessions to resume")
        kept = len(self.ptys.ptys)
        self.ptys.suspend()
        self.sessions.clear()
        self._cli_running.clear()
        self._stop_grants()
        return kept

    def _stop_starter(self) -> None:
        """A prompt start_session has not typed yet is kept as a draft: the
        session may run on, and the next service knows nothing of the call.
        Nothing is left for a second time."""
        starter = getattr(self, "_starter", None)
        if starter is None:
            return
        try:
            starter.stop()
        except Exception:
            log.exception("the prompts start_session still held could not be kept")

    def _stop_services(self) -> None:
        self.stop_resume()
        self.cancel_restart()
        self.shells.stop()
        # Nothing that waits for a session to end goes on: a suspend empties
        # the pty table with every session still running in the keeper, and a
        # transcript would be trashed under one.
        for source in self._endings:
            GLib.source_remove(source)
        self._endings.clear()
        if self._archived_look:
            GLib.source_remove(self._archived_look)
            self._archived_look = 0
        self._stop_starter()
        # Every reach stream ends with the service, the stop's and the
        # suspend's alike (the clients are disconnected by then, so there
        # is nobody to tell): a kept session finds its client again
        # through the next service.
        self._reach_tell("stop_all", "gone")
        # Then the socket they were asked for on: nothing opens another.
        server, self.reach_server = self.reach_server, None
        self.reach_bin = None
        if server is not None:
            try:
                server.stop()
            except Exception:
                log.exception("stopping the client reach socket failed")
        for source in (self._reach_shells_poll, self._reach_shells_again):
            if source:
                GLib.source_remove(source)
        self._reach_shells_poll = self._reach_shells_again = 0
        self._reach_holders.clear()
        self._reach_sinks.clear()
        self._debug_reach.clear()
        self._debug_reach_routes.clear()
        self.git.shutdown()
        self.files.shutdown()
        if self.background is not None:
            self.background.stop()
        if self._sweep_source:
            GLib.source_remove(self._sweep_source)
            self._sweep_source = 0
        if self.activity is not None:
            self.activity.stop()

    def _stop_grants(self) -> None:
        if self.sandbox_grants is not None:
            # Every directory mounted into a running box, unmounted; the
            # bindfs servers would go with the process anyway
            # (PR_SET_PDEATHSIG), this leaves nothing to chance.
            self.sandbox_grants.shutdown()
            self.sandbox_grants = None


class InflightCopies:
    """`projectfiles.InflightRecorder` over the core's state (PR-3.6, §8):
    `begin` lands the row on the main loop (the state is written there)
    and waits for it, bounded, so the row is on disk before the tree is
    built; `end` clears it the same way. Called on a paste's worker."""

    WAIT_S = 2.0

    def __init__(self, core: ServiceCore) -> None:
        self.core = core

    def _land(self, call: Callable[[], None]) -> None:
        done = threading.Event()

        def landed() -> bool:
            try:
                call()
            except Exception:
                log.exception("the copies-in-flight row could not be written")
            finally:
                done.set()
            return GLib.SOURCE_REMOVE

        GLib.idle_add(landed, priority=GLib.PRIORITY_DEFAULT)
        done.wait(self.WAIT_S)

    def begin(self, dest: str, name: str) -> tuple[str, str] | None:
        state = self.core.state
        if state is None:
            return None
        self._land(lambda: state.add_inflight_copy(dest, name))
        return (dest, name)

    def end(self, token: tuple[str, str] | None) -> None:
        state = self.core.state
        if token is None or state is None:
            return
        dest, name = token
        self._land(lambda: state.remove_inflight_copy(dest, name))


class _HeldError(ptyserver.SpawnError):
    """Nothing was started, for *msgid* (`ServiceCore.held_msgid`): a
    background agent is being stopped, and the CLI may delete its worktree."""

    def __init__(self, msgid: str, cwd: str) -> None:
        super().__init__(0, english(msgid), cwd)
        self.msgid = msgid


def _spawn_refusal(message: protocol.Message, exc: ptyserver.SpawnError) -> dict:
    if isinstance(exc, _HeldError):
        return protocol.refuse(message.id, protocol.ERROR_REFUSED, exc.msgid)
    return protocol.refuse(
        message.id,
        protocol.ERROR_FAILED,
        "failed to start shell: {msg}",
        {"msg": f"{exc.strerror}: {exc.filename}"},
    )


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _readable_entry(entry: object) -> bool:
    """Whether an entry of the keeper's list names a pty this service can
    adopt."""
    return isinstance(entry, dict) and all(_is_int(entry.get(key)) for key in ("id", "pid", "fd"))


def spawn_cwd(cwd: object) -> str:
    """Where a `spawn` starts its shell (D39): *cwd* when it is a directory
    on this machine, else this machine's home. The service's check, in
    place of the four `Path.is_dir` reads the client made of its own disk
    before PR-2.8; the reply and the pty's row say which it was."""
    if isinstance(cwd, str) and cwd and os.path.isdir(cwd):
        return cwd
    return str(Path.home())


def transcript_path_allowed(path: object) -> bool:
    """Whether *path* is a transcript the service may tail for a client
    (rule 5): a `.jsonl` under the CLI's projects directory
    (`COLLINS_PROJECTS_DIR`) or the chats directory, after symlinks."""
    if not isinstance(path, str) or not path.endswith(".jsonl"):
        return False
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        return False
    for root in (sessions.CLAUDE_PROJECTS_DIR, chats.CHATS_DIR):
        try:
            base = os.path.realpath(str(root))
        except (OSError, ValueError):
            continue
        if real.startswith(base.rstrip(os.sep) + os.sep):
            return True
    return False


def _jsonable(value):
    """*value* as the probe's reply carries it: JSON as it is, a set or a
    tuple as a list, a path as text, a dataclass as its fields, anything
    else None."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (set, frozenset)):
        return [_jsonable(v) for v in sorted(value, key=str)]
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "__dataclass_fields__"):
        import dataclasses

        return {k: _jsonable(v) for k, v in dataclasses.asdict(value).items()}
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return None
    return value


def _within(root: str, path: str) -> bool:
    """Whether *path* is *root* itself or something under it. Purely lexical."""
    root, path = os.path.normpath(root), os.path.normpath(path)
    return path == root or path.startswith(root + os.sep)
