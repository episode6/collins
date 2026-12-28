---
name: collins-session-mcp-tools
description: >-
  How the Collins MCP server works — the tools every launched Claude Code
  session can call back into the app with (set_session_title, open_in_editor,
  show_diff, diff_context, annotate_diff, highlight_diff, clear_diff_marks,
  show_image, notify_user, attach_pr, start_session, read_terminal,
  run_in_terminal): the stdlib-only stdio shim (mcp_shim.py), the GTK-free
  tool table, validation, framing and runtime paths (mcptools.py), the Gio
  socket service (mcpserver.py), the dispatcher and handlers on the service
  (service/tools.py) with their client halves (toolclient.py), session
  identity via the shim pid, deferred replies and the active-client tool
  events, the per-tool Preferences switches, plus the
  lightbox and the attachments gallery that show_image feeds. Use when adding
  or changing a session tool, debugging "Collins is not running" from an
  agent, or touching the lightbox/attachments panel.
---

# Session MCP tools

Every session Collins starts gets `--mcp-config <file>` naming one stdio
server, `python3 -m collins.mcp_shim`, so the agent sees a `collins` server in
`/mcp` with the tools the user left on. Fifteen tools today; each has an
on/off switch in Preferences → Built-in MCP tools (`mcp_tool_<name>`, derived
from the tool table by `mcptools.default_tool_settings()` so a new tool can't
ship without a switch). **A sandboxed session is offered seven of them by
default** (`mcptools.SANDBOX_DEFAULT_TOOLS`), by a second set of switches
(`sandbox_tool_<name>`, Preferences → Sandbox) and its own box's
(`state.sandbox_tools`, the Sandboxed chip): a new tool is **off** inside
a box until it is put on that list — see `collins-sandboxed-sessions`.
The config file itself is per app id under
`~/.local/share/collins/<app id>/`; the socket is
`$XDG_RUNTIME_DIR/collins/<app id>/mcp.sock`. Every tool's definition rides in
each session's context, which is why the Token use disclosure lists them.

**With no `tools` family** (server-side spec D5): `tool` events are still heard
and `tool-reply` only ever answers one; the attachments handle is hidden; `PUT
/api/upload` and the `file` and `remote` blobs go nowhere (`remoteuploads.upload`,
`blobcache.fetch`), and a drop is refused with a toast. `show_diff` with no `git`
answers "This service has no git" and opens no page.

## The three modules

**`mcp_shim.py` — stdlib only, imports nothing from `collins`.** It is spawned
by the CLI, not by Collins, and must never break a session: Collins gone
(quit, crashed, stale config) degrades to an empty tool list and clean
"Collins is not running" errors; the MCP handshake always succeeds. It
relays `tools/list` and `tools/call` over the Unix socket named by
`COLLINS_MCP_SOCKET`, one newline-delimited JSON frame each way. The
connection opens at the handshake (the `instructions` op) and is kept, so a
service restart while it sits idle leaves it hung up: before each send a
reused connection is peeked (`MSG_PEEK` with the socket set non-blocking
first — on a socket with a timeout Python waits that long before it reads,
and a live connection would read as a `TimeoutError`; EOF or stray bytes
mean the far end is done) and redialled, so the first call after a restart
reaches the new service instead of failing with "Collins is not running". A
round trip that fails after its request left marks the connection dead and
the next request reconnects; it is never re-sent (a `start_session` must not
run twice). Wire
constants (`_MAX_LINE` = 1 MiB, `_CALL_TIMEOUT` = 15 s) are mirrored by hand.
Debug output goes to `COLLINS_SHIM_LOG` — stdout is protocol bytes only.
Error strings are agent-facing English, untranslated. `initialize` is the
one handshake step that asks Collins anything: `_instructions(link)` sends
the `instructions` op with a 1 s bound (`_INSTRUCTIONS_TIMEOUT`) and puts
the answer in the reply's `instructions` field. Every failure is "none" and
the key is left out: no socket, a wedged service, a service from before the
op (it hangs up on an op it doesn't know, and the next request reconnects),
an answer that is not a string, is blank, or is over `_INSTRUCTIONS_MAX`
(4096 characters: dropped, never truncated). The handshake still always
succeeds, at worst one connect and that one timeout late. A miss on the
bound is the one case logged (`! no instructions: …` in `COLLINS_SHIM_LOG`):
that launch runs without the text, and the next one asks again. It is also
why `check_show_diff.py`'s stub sends `initialize` up to five times: the
shim asks just as the service is busy starting that session.

**`mcptools.py` — GTK-free.** `TOOLS` is the table served verbatim to
`tools/list`, in MCP's own shape with JSON schemas; `validate_args` checks
calls against them (strings with min/max length, integers with `maximum`,
booleans, enums; `additionalProperties: False`). `run_tool_call(tool, args,
find_tab, handlers, is_enabled, is_sandboxed, is_offered)` is the validate →
switch → identity → offered → handler
skeleton, so its branching is unit-tested (`is_offered(found, tool)` is the
caller's own list: a sandboxed session's, by its box). Also here: `encode_message` /
`decode_message` (framing shared with the shim), `runtime_dir` / `socket_path`
/ `config_path` / `write_config`, `infrastructure_cmdlines()` (the shim's
cmdline for the process-baseline that keeps it from reading as work),
`inherited_permission_mode` (a caller's transcript mode passes through;
`bypassPermissions` caps to `acceptEdits`), `terminal_reply` (shrinks
`read_terminal` output to fit one frame), and `DeferredResult`.
`SERVER_NAME` (`"collins"`) is the server's key in the config file and so
the prefix of every tool name the CLI shows (`mcp__collins__<tool>`).
`session_instructions(is_offered, is_told=None)` is the server's MCP `instructions` for
one session: `INSTRUCTIONS_PREAMBLE`, then the `INSTRUCTION_PARTS` entry of
every tool the session is offered (today three: a new session means
`start_session`; a pull request that becomes part of the session is
registered with `attach_pr`; `collins-client` runs a command on the user's
machine once they allowed it, `client_access`. A sandboxed session is
offered the last two by default, so it is told those parts and not the
first). `is_told` is a condition of the service's on top of the offer:
`SessionTools` leaves the `client_access` part out where `serves_commands`
is False (`ServiceCore.reach_bin` is None: an old kernel, a socket that was
not bound), since no `PATH` there holds a `collins-client`; the tool stays
offered and answers `commands: false`. `reach_exec` is not part of it: it
can be switched on under a conversation that is told once. **No part, no text**, not even the preamble, and the
reason is the CLI (below): an announcement about nothing would be the one a
conversation gets. A part points a request at its tool and forbids nothing
(`test_session_instructions_forbid_nothing`): "a new session means
start_session" must never read as "don't use subagents".

**`mcpserver.py` — Gio only.** `SessionToolService` listens on the socket;
protocol is `hello` (carrying the shim's pid), then `list`, `call` and
`instructions` correlated by id (`instructions` answers the injected
`instructions(pid)` callable's text for the kernel's pid, `""` when there
is none, it raises or it returns something that is no string;
`SessionTools.instructions` is the service's: the session's own offer,
`""` for a caller no session owns). Everything runs on the GLib main loop with Gio async
sockets (no threads); per connection strictly read → reply → read, so a peer
that stops reading stalls only itself. (`listen_on(path)`, the bind with
its stale-file and path-length rules, and `peer_pid(connection)` are the
module's functions, shared with the client reach socket,
`service/reachserver.py`, `sock/reach.sock` beside this one. That one
also bounds its connections and pins its peer with a pidfd, which this
one does not.) Every frame is untrusted: a malformed
hello or broken framing disconnects the peer, and the pid that authorizes
the connection is **`SO_PEERCRED`, never the declared one** — the declared
pid only has to be shaped like a pid. It used to have to match; a shim
inside a PID namespace (a bubblewrap sandbox, see
`~/specs/collins/sandboxed-sessions.md` and `scripts/spike_sandbox.py`) can
only report its namespace-local pid while the kernel translates
`SO_PEERCRED` into ours, so the two disagree by construction and the
kernel's answer is the one the `/proc` walk needs. A peer with no
credentials is still dropped. `start()` refuses socket paths over 107 bytes: Gio
silently truncates longer ones and listens on the wrong path (bit a scratch
tree with a long tmpdir prefix).

## The twin: `collins/api/protocol.py` (the service/client API)

The split into `collins-service` and a GTK client
(`~/specs/collins/split-service-and-client.md`, §3.2) gets a table of its
own, modelled on `mcptools` and kept here until the split has a skill.
**GTK-free and stdlib only** (`json`, `math`, `re`, `struct`,
`dataclasses`), pinned by `tests/test_protocol.py`, since both halves
import it. It holds:

- `TYPES`: every message type, each with a request form (always client →
  service, with the fields of its ok reply) and/or an event form (either
  way, the sender recorded). `state.set` and `seen` have both. The set of
  names is pinned against the spec's list; a new type is a
  deliberate edit there, and ships behind a name in `CAPABILITIES`.
- Field specs (`Field`: kind, bounds, pattern, choices, nested shapes).
  Every string is bounded, every list and map capped, free JSON (state
  values, PR records, tool arguments) bounded by depth and node count.
  Unknown fields are dropped at every depth of a closed shape; free JSON
  is kept whole for its receiver to re-validate.
- **The contract**: `validate(message, sender)` returns a `Message` (type,
  kind, id, the kept fields) or a `Refusal` (`re`, `error`, `msgid`,
  `args`). A refusal with an `re` is answered with `to_message()`; one
  without (an event, a frame with no usable id) is dropped. Responses go
  through `response_id` then `validate_response(message, request_type)`.
  Error codes are `ERRORS` (`unknown` for a type nobody knows, `invalid`,
  `direction` for a type from the wrong peer, `protocol`, `sequence`,
  `gone`, `refused`, `failed`); a receiver accepts any code-shaped string.
  `msgid` is an English source string with `{name}` placeholders, for the
  client's `i18n._()` and `format_map`.
- Files over the API (§3.23, PR-2.3; the `files` cap): `fs.read {path,
  max}` answers a file's `text`, `encoding` (`utf-8` or `latin-1`),
  `mtime` (microseconds), `size` and `binary`; `fs.write {path, text,
  expect_mtime, encoding}` is refused `stale` with nothing written when
  the file's mtime moved from `expect_mtime` (null writes regardless);
  `fs.watch {path, kind, handle, mtime}` / `fs.unwatch {handle}` are
  per-client `Gio.FileMonitor`s on the service (at most 512 a client)
  pushing `file-changed {handle, path, mtime, size, gone}`, debounced
  300 ms; the first stat is compared against the client's `mtime` seed,
  so a change between the client's read and its watch is an event at
  once; the watch's confinement resolves on a worker like the read's and
  the write's, and its reply is a `Deferred`. The handlers are
  `service/files.py`'s `Files`, the client's `remotefiles.py`. A message
  over the frame cap is chunked **either way**: `split_message` /
  `join_message` on the first of `CHUNKED_FIELDS` (`stdout`, `text`) a
  message holds, as `TAG_BLOB` frames under the request id ahead of a slim
  message saying `<field>_chunked` / `<field>_bytes`; the server joins a
  chunked request (`join_request`) before validating it, the client's link
  a chunked reply (`join_reply`).
- Framing: `encode` (refuses over `MAX_FRAME`, 1 MiB, and NaN / lone
  surrogates) and `decode` (refuses over `MAX_INCOMING`, 16 MiB, NaN,
  non-objects, nesting Python can't parse). The binary header is
  `tag:u8 flags:u8 reserved:u16 stream:u32 offset:u64`, big endian, 16
  bytes: `pack_header` / `unpack_header` / `pack_frame` / `unpack_frame`
  and `check_frame` (tag 0x01 output from the service with REDRAW 0x01 /
  REDRAW_END 0x02, 0x02 input from the client, 0x03 blob chunks either
  way, 0x05 a reach stream's bytes either way with ERR 0x01 from the
  client only and EOF 0x02, never stream 0, 0x04 left unassigned;
  `reserved` is reported, never refused).
- **A form either peer sends.** A type's event form names one sender,
  except the two of a reach stream that are symmetric as its frames are:
  `reach.credit` and `reach.close` have sender `EITHER`, which `validate`
  takes from both peers (the generator prints "either way";
  `tests/test_protocol.py` pins the set). The `reach` family
  (`docs/api/sessions.md`, *Client reach*) also has a third channel name,
  `CHANNEL_REACH`, and a second cap that names no family, `reach-exec`.
  `reach.offer`'s `routes` are held loosely on purpose (any list of up to
  `REACH_OFFER_LIST_MAX` scalars; the `reach` event's are the strict
  ones): the server cleans them entry by entry (`reach.clean_routes`),
  where a tight bound would drop the whole offer for one bad entry and
  leave the older, wider one standing. And a `reach.offer` the table
  still refuses is the one refused event that is not just dropped:
  `Connection._offer_unread` → `ServiceCore.reach_offer_unread` →
  `ReachRelay.offer_unread` withdraws the client's offer for the pty it
  names (every offer of the client's when the pty is unreadable too), so
  a withdrawal is never lost to a field that did not fit. An offer is
  read from the primary alone (`Connection._event`): one that comes on
  the sync channel, readable or not, grants nothing and withdraws the
  same way; one on a reach channel is dropped with everything there that
  is no stream's. (The client's side: `SocketLink._on_text` drops an
  event of a type the table does not know at debug level, as the index
  page tells every client to; one the table knows and refuses warns.)
  `SocketClient.send_reach` encodes before it answers, so an event that
  fits no frame is False (not sent) and the relay ends the stream;
  `has_reach()` is whether the reach channel is open (a client without
  one serves nothing: `ReachRelay._serving`, re-picked by
  `channel_opened` and by `client_gone(offers=False)`), and
  `reach_exec` whether the client's primary hello listed `reach-exec`
  (only such a client is asked to run a command, and its later channels'
  hellos never list what its primary's did not). The window's end of the
  channel is `reachclient.ReachClient` (`collins-client-reach`).
- **Versioning is additive.** `PROTOCOL` and `MIN_PROTOCOL` (both 1,
  pinned) bound what a peer speaks; the window is at most two wide, so an
  upgraded client still talks to a service with running agents.
  `negotiate(own, own_min, peer, peer_min)` gives both sides the same
  answer, None being the mismatch dialog. Also here: `QUEUE_BYTES` (4 MiB),
  the keepalive pair (10 s, 10 s), `LOCAL_PROOF_BYTES`.
- **The module is MIT and the API is published.** `docs/api/index.md` is
  the prose spec, `docs/api/messages.md` the reference
  `scripts/gen_api_reference.py` renders from `TYPES` (every type under
  the heading of its `# -- section` comment, the text up to the first
  colon with the §/PR/D references stripped; `_TITLES` renames the odd
  one). After any edit to the table run the script and commit the page:
  `tests/test_api_reference.py` fails on a stale copy. The same test pins
  the SPDX tag on exactly the MIT files (the pages: `index.md`,
  `messages.md`, `terminal.md` and `sessions.md`, the session-facts contract and its
  appendix on Claude Code, written from the spec and from the CLI as
  observed, its header's record of sources saying what its author had
  read when; the generator; `protocol.py` and `sshremote.py`): a new
  module under `collins/api/` is GPL, and nothing
  of the private design spec belongs in a `MessageType.summary`, which
  the public page prints verbatim. The reference also prints what the
  free fields name: `GIT_BUILDERS`, `STATE_KEYS`, `SERVICE_SETTINGS` and
  `OPTIONAL_TYPES` in `protocol.py`, pinned by the same test to
  `gitops.BUILDERS` and `state`; a new builder, shared key or service
  setting fails it until listed, and regenerating the page follows.
- **Every type has a `family` and a `level`** (required keywords on
  `MessageType`): `FAMILY_CORE` at level 0, 1 or 2, or a cap's name at
  `LEVEL_FAMILY` (3). `OPTIONAL_TYPES` is what a client may leave out and
  `family` what a server may; `CONFORMANCE_LEVELS` and
  `CONFORMANCE_FAMILIES` say what each covers inside a message (a field, a
  mode, a blob kind) and which state keys and fields of `service.status`,
  `session` and `item` are its own: each key and field has exactly one
  home. A new type names both, and `tests/test_protocol.py`'s `LEVELS` /
  `FAMILIES` table fails until it is written down there too
  (`STATE_KEY_HOMES`, `STATUS_FIELD_HOMES`, `SESSION_FIELD_HOMES`,
  `ITEM_FIELD_HOMES` for a new key or field); a type the design names
  nowhere is `internal`.
  `service/core.py` answers every type today, and `api/server.py`'s hello
  lists every cap (`debug` only with the debug API on) and `IMPLEMENTATION`.
  A refusal sentence a client matches (`ALREADY_RUNNING_MSGID`,
  `PTY_GONE_MSGID`, `FOLDER_GONE_MSGID`) is a constant here and listed by
  the generator's `MATCHED_MSGIDS`.

The module docstring's "Shapes the spec left to this module" records each
field shape chosen beyond the spec's text; read it before adding a field.

PR-2.8's additions: `store.transcript-export {session}` (reply `text`,
at most `TRANSCRIPT_EXPORT_MAX` characters, which is `CHUNKED_MAX // 4`
so the text always fits a chunked field in UTF-8; `text_chunked` /
`text_bytes` set by the transport), and `cwd` in the replies of `spawn`
and `pty.info`: where the service started the pty (D39), the request's
cwd or the service's fallback. Both are optional reply fields, so an
older service's reply still validates.

## Identity and dispatch (`service/tools.py`, `toolclient.py`)

The dispatcher is the service's: `SessionTools` (built by
`ServiceCore.start_tools`; the core also runs the MCP socket, `start_mcp`,
so `mcp.sock` belongs to the `collins-service` process and an agent keeps its
tools with no window open; the window's half is `app.tool_client`). There is no session id in an MCP server's
environment. `SessionTools.find(pid)` walks the shim's `/proc` ancestry
(`proctree.ancestor_pids`) and asks every `Session` the service holds
`owns_pid_ancestors` (`ServiceCore.sessions`: a `hosting.SessionRecord`
per live agent pty) — so a tool acts on the session whose shell the
CLI descends from, the pid being the kernel's (`SO_PEERCRED`), never the
shim's word. Anything not launched from a session's pty (a daemon-hosted
`/bg` job, whose ancestry tops out at systemd; an ended session) gets a
clean "not from a Collins session" error. `list_tools`, `tool_enabled` and
`tool_offered` are over the Session (§5 of the
split spec: nothing a sandboxed session is offered or refused changes;
`tests/test_service_tools.py` pins the parity), reading the service's
settings.

**Where a tool runs** (the split spec's §3.7 table, in the module
docstring): `set_session_title` (the service store renames; the tab's
title follows the name through the state mirror), `attach_pr`
(`Session.attach_pr`), `client_access` (the relay's snapshot) and
`start_session` (below) run on the service
whoever is attached (`service.tools.SERVICE_TOOLS`). Every other
tool is **UI-bound**: a `tool` event (`call`, `session`, `handle`, `name`,
`arguments`, and `sandboxed`: the service's reading of the caller) to one
client, and a `DeferredResult` settled by the client's `tool-reply` or at
`TOOL_BOUND_S` (14 s, under the shim's 15 s). **Which client** is `_forward`'s
`tab` flag:

- `tab=True` (the default, every tool but one): the tool needs the session's
  **tab**, so it goes to `ServiceCore._tab_client`: a *subscribed* client
  attached to the session's agent pty, the pty's active client first, else
  the one that attached last. Who is attached is read off the pty table
  through `_reach_sinks`, which holds every agent attach whether or not the
  client offered reach anything. **A window open on another session is no
  tab**: with nobody attached the service answers headless, however many
  windows are subscribed (`scripts/check_tabless_tools.py`).
- `tab=False` (`open_in_browser`): it needs the user's machine and no tab, so
  it goes to `_tab_client`'s pick when there is one, else to `_tool_client`'s
  (D20: the subscriber whose device the pty was last sized for, else the last
  to subscribe), where the client half runs over the main window (`found =
  (window, None)`). `_tool_client` alone only approximates the active client
  by its device's name (none, or one two windows share, and it misses);
  `pty.show` still picks by it.

`client_access` picks nobody: it answers from the relay, whose own rule says
who serves (`collins-client-reach`). Over the socket the client
answers inside the event, so a call that finishes at once still returns
`(ok, text)` at once (`_settled`) — the e2e checks rely on it. The client
half is `toolclient.ToolClient` (`app.tool_client`): it finds the tab by
the Session's `handle` (an unresolved session is still found) and runs
`<tool>(found, args, sandboxed)` with `found = (window, tab)` —
`_ShowDiff`. `NOT_FROM_TAB_ERROR` from there is only a race now (the tab
closed after the service chose the client: every switch of session is such a
close), or a tool newer than the window. Nothing ran then, so the service
answers the call headless after all (`_Call.fallback`, set by `_handler`'s own
road for a tool with a `_headless_*` half; never `show_image`'s or
`open_in_browser`'s, which have halves of the same name and are passed the
refusal), in what is left of the call's `TOOL_BOUND_S` (`_settle_in_time`: a
`show_diff` that waits for a tab says "queued" then).
It goes by that exact text, so nothing that did run may answer it;
an `open_in_browser` that finds no main window at all (the app is quitting)
answers `BROWSER_NEEDS_CLIENT`. **With no tab on any client**
each tool does what §3.7 says (`_headless_<tool>`):
`open_in_editor` replies that the session is open in no window; `show_image` records the
attachment; `notify_user` records an unread row in the service's history
and flags the session (an open window announces the row:
`collins-notifications-and-tray`, *A session with no tab*); `show_diff` records the session's pending load
(`state.pending_diffs`), waits up to 10 s for a client to attach to the
session, then answers "queued" (`apply_pending_diffs(client, session_id)`
from `_req_attach`, after the `session` snapshot that names the tab's
handle, hands over that session's record alone; the call at subscribe time
finds only sessions that client is already attached to; which client is
handed it is `_tab_client`'s pick, below); the diff tools work on the
service's `diffnotes` store over its own read of the diff (`service/
diffs.py`); `read_terminal` / `run_in_terminal` reach the session's shell
ptys on the pty server (`run_in_terminal` opens at most one shell of its
own per session, reused and refused when busy, closed when the session's
agent pty exits). With a
client, the tab is found by the event's `handle`
(`ToolClient.found_for_handle`, `found_for_pid` through
`SessionTools.find`).

**A pending `show_diff` is cleared by an answer from a tab, not by being
sent.** A tab closed before it answered never showed the diff, so every
attach is handed the record, an earlier handover in flight or not, and
`_handover_landed` decides when the outcome lands (a `tool-reply`, the 14 s
bound, `client_gone`): `ok: true` clears it; `ok: false` clears it only from
the latest handover (`_handovers`) and only while the client that took it is
still `_tab_client`'s pick (a bad ref is refused once, not at every attach);
otherwise it is kept, the agent's waiting call hears `DIFF_QUEUED`, and the
next attach gets it. The reply's text never decides (it is the client's),
and need not: a tab's detach is a blocking request, processed before that
tab's `ok: false`. A record rewritten meanwhile is left alone, a `show_diff`
forwarded directly drops the queued one, and a restart forgets only
`_handovers` (the record is in `state.json`).

**`start_session` is the service's alone** (`service/startsession.py`'s
`SessionStarter`, handed to the dispatcher as `session_starter`;
`START_UNAVAILABLE` is only a dispatcher built without one). No `tool`
event goes to a client for it and `toolclient` has no half of it. The
service reads its own disk, `trust` and state for the rules (the cwd and
its `~`, the collapse to the project root, the sibling's sandbox and the
derived plan, mode / model / effort, the missing CLI, folder trust as a
refusal, the worktree default and `trust_launch_dir`); makes the two
requests a window used to make (`sandbox.derive`, `spawn`) of the core
itself (`ServiceCore.ask`: only the types in `core.ASKABLE`, validated
as a client's and routed through `handle` with no client, so the session
is built by the one road); polls the new `Session` (`takes_prompt` →
`inject_prompt_unfocused`, the bound id, the pty gone) under a 12 s
deadline of its own timer; and holds the one per-root queue
(`SessionStarter._chains`). `begin` and the poll are guarded: a failure
answers the call and frees the queue (rule 4). **The window's only part**
is a tab, and only when one is attached: right after the spawn the
service sends the caller's active client `pty.show {pty, cwd, handle}`
(`ServiceCore.show_pty`; an `internal` event a client may ignore), and
`ToolClient._on_pty_show` opens `MainWindow.open_running_pty(pty,
background=True, cwd=...)` in the caller's window: attached, never
spawned, taking neither selection, focus nor view, and not waiting for
the pty's row (which the table gets only once the CLI is up). **Under one
session tab a window it opens nothing while the window shows a tab**
(`SINGLE_SESSION_TAB`): the sibling is a running row, and only an empty
window opens it, in front. With no client the sibling runs with nobody attached, a
running row in the next window (`_unshown_ptys` while it has no id). On
the deadline the session is kept, never closed.

**A session not at its box by the deadline is late, not lost.** The caller
hears `STILL_STARTING` (`NO_ID` is for a prompt typed and no id yet), and the
same poll goes on, so nothing can be typed twice; the prompt is typed at the
first empty box, up to `HOLD_MS` (10 minutes) after the call.
`_Spawn._poll_late` is what else can
become of it, and every other end is a **draft** (`_keep_prompt`): a turn or an
id with ours untyped is a person's own prompt; `Session.shell_is_idle` for 10 s
in a row, or the pty gone, is an agent that isn't coming; an idle shell somebody
has typed in, after its CLI ran (`cli_ever_ran`), is a person who left it, and
the CLI they start there next can be on an old conversation (a `/resume` inside
the CLI gives no sign, so only `HOLD_MS` bounds that one). A stopping service
files every prompt not typed yet, a call's still waiting or queued too, since
the next one knows nothing of them: `ServiceCore.stop_mcp` runs
`SessionStarter.stop` **before** the tools' socket goes, so that those callers
hear `STOPPED` and not the shim's "Collins is not running", which reads as
"try again". The draft's text is `session.plain_text`, the paste's own cleaning:
the new-chat Send types a draft as keystrokes, outside the box a sandboxed
caller is in (`hold_new_chat_prompt` cleans again, `state.json` being
untrusted). A late box somebody has typed in (`Pty.inputs`) must
stay empty 2 s first (`TOUCHED_MS`), counted again from every look that finds
they have typed since the last (`_typed`): an empty box is also what a turn
draws, and the box may have been empty for long before, the prompt waiting for
`may_send`. Nor is it typed into while `Session.turn_pending` (a phone's turn,
not known for one yet). **An error of our own with the session up**
(`_Spawn._broke`) files the prompt too, before the answer as after it, unless
it was typed; the caller hears `NOT_SENT` or `SENT_NO_ID`, both saying not to
start it again. A window that could not be told (`show_pty`) stops nothing. The
draft is a
`new_chat_drafts` entry, **not `SessionHost.stash_draft`, which is an event to
an attached window and loses the text where there is none**. A window shows one
it did not write through `Sidebar.sync_drafts`.

**What keeps siblings' ids apart**, where the CLI takes no `--session-id` (with
it each is bound by name), **is one rule: no two sessions of a root that
were sent their prompt and have no id** (`SessionStarter.may_send`, for at most
`DEADLINE_MS` after the typing), with the resolver's own two (one nothing was
typed into claims nothing; a late one takes its baseline again right before the
typing, `Session.rebaseline_resolver`, or it would claim the transcript of a
sibling that began after it and has ended). The queue could not be it: it moves on at the answer,
since a caller left waiting behind a late session would time out unanswered.
So the late prompt stays in the `_Spawn`, never in `Session.new_chat_prompt`: a
prompt held there counts as sent, and the late session would claim its
sibling's transcript. **The web interface starts sessions here too**
(`start_unparented`: no parent, the choices given, an answer callable in place of the
deferred reply), in the same queues, and a prompt of its is kept as a draft on every
road that does not type it (`_Spawn._unsent`; `collins-web-interface`), and one that
asked for a sandbox and has none is ended (`strict_sandbox`, False for a call of
start_session, which goes on without).
`tests/test_startsession.py` has all of this on a fake
clock.

`tests/test_core.py`'s
`start_session` tests run it against real ptys;
`scripts/check_start_session.py` with a window attached,
`check_start_session_worktree.py` for the reply's sentences, and
`check_start_session_headless.py` against a service with a link that
never subscribes (no display needed). The checks call it through the
service (`e2e_service.call_tool`: `debug_tools_dispatch`, or
`debug_tools_handle` for the handler alone with a forced `sandboxed`),
and a check's calling session must have its id first, as a real caller
has: an unresolved caller's own resolver would take the sibling's
transcript.

**Deferred replies.** The whole dispatch runs on the main loop, so a handler
that blocks freezes the window. Return `mcptools.DeferredResult` and resolve
it later from the main loop; `mcpserver` holds that connection's reply
(read → reply → read, stretched). Budget well under the shim's 15 s
(`remoteimages` caps at 10 s / 25 MB, now on the service), **always** resolve — even on an
unexpected exception — or the connection goes silent forever, and expect the
late reply to land on a gone connection (`_send` no-ops). A reply larger than
`MAX_LINE` doesn't degrade, it closes the connection; `terminal_reply` halves
tails until the JSON-encoded size fits with a 16 KiB margin.

## The tools

- `set_session_title` — writes Collins' manual name slot (beats generated and
  CLI titles).
- `open_in_editor` — resolves a path against the tab's live cwd and editor
  root (`ToolClient.resolve_file`: every trial, at most two, is the
  service's `fs.stat`, D54 (7); a `~` path is expanded there with the
  service's home, PR-3.0 item 4), opens it at a
  line (`window.open_in_tab_editor`, which honours the pop-out rule).
- `show_diff` — opens the git page quietly on the working tree / index /
  branch / a commit (`open_git_page(focus=False)`), waits for the read to
  settle (`toolclient._ShowDiff` polls `page.settled()` up to
  `gitloads.SHOW_DIFF_DEADLINE_S`), then `GitPage.reveal(path, hunk, side,
  line, focus=False)`; the reply names what loaded and what was revealed
  (a line no hunk holds lands on the nearest hunk and the reply says so;
  a file the files filter hides is revealed with the filter cleared). The
  not-a-repo card ends the poll only while `page.opening` is False — a
  page that stood on the card when the tree turned up shows it until its
  open lands. Decisions in `gitloads.show_diff_load` / `diff_file_path`.
  **The `file` is resolved on the service** before any client sees the
  call (`service.diffs.resolve_tool_files` in the dispatcher, the headless
  half too; show_diff's `file` and the `file` of every annotate_diff /
  highlight_diff entry, PR-3.0 item 5, D54 (6)): a `~` expanded with the
  service's home, and a relative path that is only there against the
  agent's cwd (an agent that `cd`ed into `sub/`) made absolute;
  `diff_file_path` then takes the rest against the repository root and
  asks no disk.
  `side` (`old`/`new`) and `hunk` (1-based, exclusive with `line`; past
  the file's count → `mcptools.hunk_refusal`, never a silent hunk 1)
  joined the schema in PR 5; `line`, `hunk` and `side` all need `file`.
  The reply is `mcptools.reveal_reply` (the load, then the file, the
  spot, the hunk count and the 1-based hunk landed on).
- `diff_context`, `annotate_diff`, `highlight_diff`, `clear_diff_marks` —
  the page-reading and marking half of the diff tools, all behind
  `ToolClient._on_diff_page(tab, act)`: refused with `mcptools.PAGE_NOT_OPEN`
  (which names `show_diff`) when the tab has no page or one that is
  neither `opened` nor `opening`; run at once on a settled page; and
  otherwise waited for behind a `DeferredResult` through
  `toolclient._await_page_settled` (the one settle poll `_ShowDiff` uses too —
  the watch or the footer's tick may have a reload out), so an agent
  calling right after an edit isn't flaky. `diff_context` is
  `mcptools.diff_context_reply(page.context(), files, patch, notes)`:
  **one JSON object** (hunks 1-based with header / old / new ranges — a
  side the hunk has no lines on, a new file's old side, is `null`, not
  the view's padded `[0, 0]` — the current file + hunk, the selection's
  spans and text, the files, the patches under
  `DIFF_CONTEXT_PATCH_BYTES` (200 kB, a file that doesn't fit is
  `patch_omitted` and so are the later ones), the notes and highlights),
  shrunk stepwise — patches, then the hunk lists (`hunks_omitted` +
  `hunk_count` per file), then notes, then the file list, then the
  selection's text (`text_omitted`) — with a `truncated` key so it always
  fits one frame. **The measure is the framed reply**, `json.dumps(text)`
  as `encode_message` will escape it (indent-1 JSON doubles every newline
  and quote on the wire; a raw-bytes measure passed replies that closed
  the connection) with the same 16 KiB margin as `terminal_reply`.
  `mcptools.NOTE_MAX_CHARS` (diffnotes') is the schema's `maxLength` for
  a summary and a rationale. `annotate_diff` /
  `highlight_diff` shape their batches with `mcptools.note_specs` /
  `highlight_specs` (each refuses a non-repo path by index, `notes[1]
  (x.py)`, and a note with both or neither of `line` / `hunk`; the path
  resolver, `ToolClient._diff_path_resolver(tab, page)`, works against
  `page.repo_root` — the diff the agent sees — not the tab's live cwd,
  which the agent may have `cd`ed out of since `show_diff`; the cwd only
  breaks a relative path's tie, and a page on its card answers
  `PAGE_NOT_OVER_A_REPO`) and hand
  them to `page.add_notes(specs, focus, source=diffnotes.AGENT)` /
  `add_highlights(specs, focus)` — the `diffnotes.MarkStore` lands the
  batch whole or not at all and its reason names the first bad address
  (`line 99 (new) of a.txt is not in a hunk of the loaded diff`); the
  replies are prefixed `No notes added: ` / `No highlights added: `.
  Highlight offsets are code points (diffnotes' rule; the schema says
  so). `clear_diff_marks`' flags are read by `mcptools.clear_targets`:
  neither given clears both, one alone names the kind (`notes: true` the
  notes only, `notes: false` the highlights only), both false is refused
  (`CLEAR_NOTHING`) — an explicit false beside an omitted key once
  cleared nothing and answered `Cleared .`; `user` only widens the notes;
  two `clear_marks` calls so the reply (`mcptools.clear_reply`) counts
  each. The switch labels are in
  `tokensettings._MCP_TOOL_LABELS`.
- `show_image` — a local path or an `http(s)` URL, **prepared on the
  service** (PR-2.7, `SessionTools._ui_show_image`): a path is resolved
  there (`resolve_file`, the agent's cwd then the launch dir), refused
  when it is no image, and **admitted for the session** in
  `service.blobs.ImageRegistry` (by id and by handle, 512 per session,
  oldest dropped; D38) before the `tool` event carries it absolute; a URL
  is downloaded there first (`RemoteBlobs.download_then`: `remoteimages.
  fetch`, stdlib urllib, redirects to http(s) only, size and content-type
  gated, 25 MiB, into the service's `remote-images` cache; localhost is
  deliberately allowed) behind a `DeferredResult`, its failure the agent's
  words, the download's time off the forwarded call's bound. The client
  half (`ToolClient.show_image`) resolves nothing: for a path it asks the
  service whether the file is inside the tab's project
  (`ask_can_open_in_editor`, PR-2.4: only the lightbox's "Open in Editor"
  button hangs on it; a URL is never asked), then records the
  attachment and calls `lightbox.show_image(tab, key, session=…)`, which
  fetches the blob (`kind=file` / `kind=remote`) and answers "Image shown."
  once the lightbox decoded it, a failure when it didn't. With no client the
  path is resolved and admitted the same way and recorded.
- `notify_user` — routes through `MainWindow.notify_session` → the
  notification center's delivery table (card + sound in Collins, desktop
  notification away; a message to the selected tab is a read history row);
  flashes the tab and row, flags unread, and the reply tells the agent where
  it went (`notifycenter.tool_reply`).
- `attach_pr` — puts a PR the transcript never mentioned (one a subagent
  opened) on the session: `Session.attach_pr`, whose next read lands it on the
  footer and saves it (the tab, or the service while there is none; the
  pull-requests skill). A `/pull/` URL attaches bare when `gh` can't answer.
- `start_session` — the service's own (`service/startsession.py`, above).
  Its `cwd` is read on the service's disk (a `~` its home, a relative one
  against the caller's agent cwd), and a missing CLI is the service's own
  lookup (`ServiceCore.cli_found`: the login shell's PATH with
  `claude_cli_path` appended, never a window's PATH, which on a
  desktop-launched window has no `~/.local/bin`). It spawns a sibling
  session from the caller's **project root** (`worktree_project_root(cwd)
  or cwd` — launching inside the caller's worktree broke the resolver's
  follow) at the caller's grid (else 120x40; a window's tab resizes it to
  its own), inheriting the caller's transcript permission mode, model and
  effort (`inherited_effort` passes only one of
  `claudemodels.EFFORT_LEVELS`; the schema's enum gates an explicit pick),
  types the prompt unfocused, and answers with the new session id once the
  resolver binds it (12 s deadline, past which the prompt is still typed; an
  exit fails fast, the session kept on failure). An attached window that shows no tab opens it (`pty.show`);
  one that shows a session leaves it a running row. **The reply reports what happened**
  (`mcptools.start_session_reply`), read off the `Session` itself: where
  the agent is now (`current_agent_cwd`, live, so a `-w` session bound
  between two ticks of the 2 s cwd poll is still placed right), "isn't a
  git checkout" from the service's own look at `.git`, and "a worktree
  couldn't be created" from the flag the session dropped after the CLI
  refused (`check_start_session_worktree.py` holds the poll off and pins
  each). Spawns **serialize per project root** on the service
  (`SessionStarter._chains`) so two siblings of a CLI without `--session-id`
  can't claim each other's transcript (with it each has its own by name:
  `collins-terminal-tab`). The
  sibling is sandboxed whenever
  its parent is (`mcptools.sibling_sandboxed` — never an unsandboxed
  sibling from a sandboxed parent), else per the project's default
  (`SessionStarter.sandbox_default`, the window's rule); a sandboxed parent's sibling runs
  on the parent's *launched* plan re-issued for its directory and for a
  box of its own — the service host's `derive` (the `sandbox.derive`
  request) returns (plan file, box id, reason), records the parent's launch-time grants as the sibling's
  own list (grants are a session's: nothing the parent holds live or is
  allowed later reaches the sibling, and it takes no project defaults),
  and both ride in the options (`sandbox_plan`,
  `sandbox_box`) — and a cwd
  outside that plan's workspace or grants is refused
  (`mcptools.sibling_cwd_refusal`) — one inside a directory the parent
  holds only *live* included (`derive(..., live=grants.live_paths(parent
  box))` on the service: "restart the parent session to start a sibling
  there"). Every refusal past the derive drops
  both (`SessionStarter.drop_box`). `bypassPermissions` is granted —
  explicit or inherited — only to a sandboxed sibling
  (`inherited_permission_mode(..., sandboxed=True)`); otherwise it is
  refused; the trust dialog becomes a refusal. See
  `collins-sandboxed-sessions`.
  `client_network` is the spawn's `reach`, over the caller's `reach_asked` and
  the setting; left out, a caller launched able to route hands that on. `true`
  on a service that can't (`Session.reach_refused`) is said in the reply. The
  window lends a child launched plainly no network (`collins-client-reach`).
- `open_in_browser` — an http(s) URL in the **client's** default browser
  (`Gtk.UriLauncher` over the tab's window: a DEVICE launcher site, not a
  local extra, since a web address names nothing of the service's
  machine). The URL is held to `mcptools.browser_url_refusal` on the
  service (`SessionTools._ui_open_in_browser`, before any client sees
  it) and again in `ToolClient.open_in_browser`; it goes to the client with
  the session's tab, else to another one, and with no client at all it is
  `mcptools.BROWSER_NEEDS_CLIENT`. The reply waits for the launch and is
  `mcptools.browser_reply(url, apilink.is_local())`: over ssh it says the
  browser is on the user's machine, and that a loopback URL went there.
  A launch a portal's app chooser holds past `BROWSER_CONFIRM_S` (8 s,
  under the service's 14 s bound) is answered `BROWSER_HANDED_OVER`, so
  the agent doesn't read the bound's "no answer" as a failure and open
  it twice; a late failure is only logged. The rule also refuses a
  backslash (browsers read it as `/`, `urlsplit` doesn't) and any
  userinfo. A window older than the tool answers its `tool` event with
  `NOT_FROM_TAB_ERROR` (the name isn't in its table): fail-soft, if
  misleading, and the same for any tool added after a client was built.
  Off in a box by default (the host's browser carries the user's logins).
  `scripts/check_open_in_browser.py` swaps `Gtk.UriLauncher` for a
  recorder in the check's process, so no browser opens.
  **It is also the shells' browser** (`redirect_browser_opens`, a service
  setting, on): `ServiceCore.start_mcp` writes `browser-bin/xdg-open` and
  `browser-bin/collins-open-url` beside `mcp.json`
  (`mcptools.write_browser_bin`, each `exec <python> -I -c …
  collins.browser_shim <socket> "$@"`: `-I` so the project's cwd can't
  shadow the package), and `_spawn_env` puts that directory first on an
  **unsandboxed** pty's `PATH` with `BROWSER` naming the second script
  (`mcptools.browser_environment`, keeping the old `BROWSER` in
  `COLLINS_BROWSER_FALLBACK`; another instance's redirect in the
  incoming environment is replaced, its directory off `PATH`, its record
  kept). `browser_shim.py` (stdlib only, imports only `mcp_shim`'s
  `_AppLink`) sends one http(s) URL to `open_in_browser` unless its host
  is this machine (`is_loopback` mirrors
  `mcptools.browser_url_is_loopback`: keep the two in step) or a query
  value is such a URL (an OAuth `redirect_uri`), and hands everything
  else, and every refusal, to the real `xdg-open` with the environment
  put back (`fallback_environment`: every directory holding a
  `collins-open-url` leaves `PATH`, a Collins opener is never restored
  as `BROWSER`, `COLLINS_BROWSER_REDIRECTED` ends any loop); with no
  opener it prints the URL. A program under the agent is
  found as the shim is; one in a panel shell by its shell's **owner**
  (`SessionTools.find_shell_owner`: the kind-shell ptys whose child is in
  the caller's ancestry, and the session on the one agent pty their
  `Pty.owner` names), for `tools.SHELL_TOOLS` (`open_in_browser`) only;
  the client reach socket asks the same function. Never go from a shell
  to its session by the history key: that is a session id, and a fork
  can run under its origin's (a CLI with no `--session-id`). A shell with no owner (a client that sent no
  `handle`) is nobody's. A sandboxed session's
  Ctrl+J shell gets the opener but is held to the session's box policy
  (off by default), so it falls back.
- `client_access` — what a client lends the calling session, off
  `ReachRelay.snapshot` of its agent pty (`ServiceCore._reach_of_session`,
  `mcptools.client_access_reply`: `network`, `ready`, `routes`,
  `commands`, `device`). It reads and changes nothing, so a box is offered
  it. **It is not how a command is run**: that is `collins-client`
  (`reachexec.py`), a program, so that pipes, scripts and
  `rsync -e 'collins-client --ssh'` can use it. The program is on every
  pty's `PATH` and asks on the client reach socket, whose caller is found
  as `open_in_browser`'s is. So a program that leaves its shell's process
  tree before it connects is no session's: `sshfs` forks twice before it
  runs its ssh command and is refused (measured with 3.7.3). It reads the
  socket whatever its own output does (a writer thread; slowly past
  `HOLD_MAX`), since the service drops a reader that takes nothing for
  10 s after a clean end, and it never half-closes: the end of its input
  is a record. Every refusal is a sentence (`_REFUSALS`, any other reason
  named in one), a socket it cannot connect to is a service that is stopped
  or restarting, and a standard stream found non-blocking is waited on and
  **never set blocking**: the flag is the open file's, so the shell's too.
- Every client half is `ToolClient.<name>(found, args, sandboxed)`: the
  third argument is the service's reading of the calling session
  (`run_tool_call`'s `is_sandboxed=lambda session: session.sandboxed`,
  carried on the `tool` event), and the three
  host-reaching tools apply the sandbox policy on it — `read_terminal` and
  `run_in_terminal` through `mcptools.tool_shells` (a sandboxed session
  reaches only *Sandboxed shell* pages, opening one via
  `tab.open_panel_shell(sandboxed=True)`, never the user's own Ctrl+J
  shell), `start_session` as above.
- `read_terminal` — dumps the Ctrl+J panel shells' scrollback
  (`capture_contents`, tailed to `lines`, max 2000).
- `run_in_terminal` — types a command into an idle panel shell behind
  `shellinput.shell_command`'s line reset, opening one (quietly, `focus=False`)
  when none exists or all are busy; refuses a busy shell. `PanelTerminal.run_
  command` queues input until the pty exists. Multi-line input feeds each
  newline as Enter — `sudo` then eats the next line as its password, so
  privileged sequences must be one `a && b` line.
- **A Network terminal is a shell like the others until its network is over.**
  Both roads (the window's `ToolClient`, the service's `_headless_*` over
  `Pty.reach` / `reach_ended`) then leave it out of the pick with no `terminal`,
  since a command would fail there for no reason the agent can see; it stays
  listed, read, and typed into by its number. Every sentence about a shell that
  exists names its kind by `mcptools.shell_kind`; the "No terminal numbered N"
  refusal keeps the session's word. One that waits has no shell and is no shell
  of theirs at all (`tool_shells`).
- The panel shell is a client view of a `shell` pty on the service:
  the handlers route through it. `capture_contents()` is
  the service's screen model of the shell's pty, `has_running_command()`
  the pty server's foreground read, `run_command` input frames to the
  service, and a shell opened for the call is spawned there (a sandboxed
  one on its box's plan).
- **A page the service refused a shell for is no terminal of the tools'**
  (`PanelTerminal.spawn_refused`; `tool_shells` leaves it out for either
  caller): a command queued in it would never run. The page stays, with the
  reason in it, and the next call that finds nothing free tries it again
  (`retry_spawn`) before it opens another, or dead pages would pile up. A call
  that gets no shell reveals and types nothing and says why
  (`mcptools.no_terminal`: the service's sentence, one bounded line). The retry
  is by the caller's kind and never a Network terminal, which would run a plain
  command in the session's network. A page that waits is not refused, and
  neither is one whose shell started but could not be attached: the next
  `reattach` shows it. `scripts/check_terminal_tools.py`.
- **With no tab on any client** both work on the session's shells as
  `ServiceCore._tool_shells` lists them (`PanelShells.of_session`, by ordinal,
  the order a returning tab opens their pages in): by the session's id and its
  agent's pty, by the pty alone for a session with no id yet and for a fork that
  wears its origin's. With none free another is opened, up to `TOOL_SHELLS_MAX`
  (8) live ones of the session, whoever opened them and whether or not the call
  can reach them: a sandboxed session's shells of an earlier launch count (each
  launch has a plan of its own, so relaunches would add up without an end), and
  so does an ended Network terminal, which is never picked by itself. The
  refusal has a text for each of the three. The attached half has no bound. The
  reply ends with
  `mcptools.RAN_UNSEEN`. The numbers are positions in that list, not the tab's
  title numbers.
- **A shell just typed into is busy** (`SessionTools._busy`): its foreground is
  the shell's own until it has read the line and forked, so two calls in one
  turn would share it. It is held for `mcptools.TOOL_TYPED_HOLD_S` (1 s), and
  up to `TOOL_TYPED_HOLD_MAX_S` (30 s) while what was typed is unread
  (`Pty.input_pending`: a shell still running its rc files), for the pick, for
  a shell named by its number and in the refusal's counts; `read_terminal` goes
  by the foreground alone. A test that types twice into one shell patches both
  to 0. The attached half (`toolclient._tool_busy`) holds one for the 1 s, by
  `PanelTerminal.tool_typed_at`, and as long as a command waits in the page for
  a shell to be up (`has_pending_input`: a Sandboxed shell with no plan yet),
  the 1 s counting from when it is typed. A client has no read of what is
  unread, so a shell slower than that to start can still be given two commands
  there.
- **The shell typed into last is marked for the next client** (`Pty.front` by
  `PanelShells.typed_unseen`, one of a session at most, in memory only):
  `panel.list` says `front` on its entry until a client attaches to that shell
  (`_req_attach`), and nothing else clears it. What the client does with it is
  `collins-panel-dock`'s (*The front*).
- A shell opened that way is a panel shell of the session like any other: it
  ends when those do (`collins-panel-dock`, *What ends one*), so not with an
  agent that left by itself, and a resumed session finds it. A sandboxed
  session's finds only the shells of the plan it runs on now.

A tool that ends or hands off its own session (an `archive_session` was
prototyped) can't land inside its own call — the reply would never reach the
shim — so it should arm and ride the busy→idle finish edge
(`service.tracking.ServiceActivity._on_finished`, judged by `service/finish.py`).

## What the CLI does with a server's instructions (measured, 2.1.332)

Measured 2026-11-30 with `claude -p` against a fake API that records the
request (`~/specs/collins/session-instructions.md`, §2.2; the scripts are
in `~/specs/collins/assets/session-instructions/`). Headless only.

- **MCP tools are deferred.** The request carries a tool's *name*
  (`mcp__collins__start_session`) and nothing else until the model calls
  the CLI's tool search, so a hint in a tool's description is invisible on
  the turn that needs it. The server's `instructions` are in context from
  the first turn; that is why the "new session" hint lives there, with one
  sentence in the description for the search to match.
- **Instructions are not in the system prompt.** They ride in a
  `system`-role message under `# MCP Server Instructions` / `## collins`,
  recorded in the transcript as an `attachment` of type
  `mcp_instructions_delta` (`addedNames`, `addedBlocks`).
- **Announced once per server name per conversation.** A server never
  announced is announced at the next launch, a resume included, so
  conversations from before the feature are told at their next resume. One
  already announced is never announced again: changed text does not arrive,
  and removed text stays (a session told about `start_session` keeps the
  text after the switch goes off; its call is then refused with
  `disabled_error`, which names the switch). `--system-prompt-snapshot off`
  changes none of it.
- **Cut at 4096 characters**, ending `… [truncated]`. Collins' own ceiling
  is `INSTRUCTIONS_MAX_CHARS` (2000).
- A server with instructions and an empty tool list is still announced.

## Adding a tool

1. Append to `mcptools.TOOLS` with a tight schema and an agent-facing
   description that says when to call it. The setting key follows — and
   so does `sandbox_tool_<name>`, which is **off**: decide whether a
   sandboxed session should be offered the tool (it runs on the host,
   outside the box) and add it to `SANDBOX_DEFAULT_TOOLS` only if so.
   A tool that needs standing guidance (when the user's words should mean
   this tool) gets an `INSTRUCTION_PARTS` entry and a mention in
   `tokensettings.MCP_DESCRIPTION`: it is context in every session offered
   the tool. Most tools need none; the description says when to call it.
2. Decide where it runs (§3.7): a tool a session's own data serves goes in
   `service.tools.SERVICE_TOOLS` with a `SessionTools._tool_<name>`; a
   UI-bound one gets a `ToolClient.<name>(found, args, sandboxed)` half
   and a `SessionTools._headless_<name>` for no tab on any client (one that
   needs a screen and no tab forwards with `tab=False`). Keep
   decisions in a GTK-free module (as `gitloads` does for `show_diff`).
3. If it opens or changes panels: `focus=False`, and a beat's delay if it runs
   from inside another cascade.
4. Add the tool to `prefslayout` if the switch group's order is pinned, to
   the README's "Tools the session itself can call" bullet, `docs/guide`, and
   the `docs/guide/how-it-works.md` token-use list.
5. An e2e check with a real `App`: either call the client half directly
   (`app.tool_client.<name>(found, args)`: `scripts/check_terminal_tools.py`,
   `check_start_session.py`) or the service's dispatcher through the probe door
   (`debug_tools_list` / `debug_tools_dispatch` / `debug_tools_result` on
   the core, served only to a service started with `COLLINS_DEBUG_API=1`,
   which every check's service is: `check_sandbox_policy.py`; a UI-bound
   tool answers a deferred id the check polls, since the check is the
   client). A tool's canned data inside the service (gh, models) is
   `scripts/e2e_stubs.py`, never a monkeypatch in the check's process: the
   service is another process. Or go
   the whole way through the socket as `check_show_diff.py` does — its
   `claude` stub spawns the real `collins.mcp_shim` from the tab's
   `--mcp-config` file (so the shim's ancestry reaches the tab and the
   pid lookup finds the caller), speaks JSON-RPC to it, and relays
   `tools/list` / `tools/call` requests the script drops as files; that
   is how a `tools/list` reflecting a switch, a schema refusal at the
   door and a `DeferredResult` crossing the socket are proven. The
   protocol itself is unit-tested with a fake service
   (`tests/test_mcpserver.py`, `test_mcp_shim.py`).
6. The acceptance pass with the real CLI (the spec's "a real session
   calling each tool"): a throwaway `App` behind the headless display
   with `HOME` moved to a scratch dir carrying *copies* of `~/.claude.json`
   and `~/.claude/.credentials.json` (delete the dir afterwards — it holds
   a token) and a scratch `~/.claude/settings.json` of `{"permissions":
   {"allow": ["mcp__collins"]}}` so no permission prompt blocks the turn;
   `trust.trust_dir(repo)` against `COLLINS_CLAUDE_CONFIG` (the copy) —
   a nested temp repository is its own project and inherits nothing;
   `win.start_background_session(repo, options=SessionOptions(model=
   "haiku"))`, `inject_prompt_unfocused` once `takes_prompt()`, then read
   the `tool_use` / `tool_result` blocks off the scratch transcript. The
   diff tools passed it on 2026-09-06 (CLI 2.1.261): seven calls, 28 s.

## The lightbox and attachments

`lightbox.py`: a singleton shade over the window's full-window overlay
(`MainWindow.lightbox_overlay`); a second `present_over` closes the first. It
takes focus onto itself and a CAPTURE-phase controller claims Esc and arrows
(gallery navigation via an injected callback, rules in
`editorfiles.gallery_step`) and swallows other keys except Tab/Enter/Space so
its buttons stay keyboardable. Zoom/pan math is `editorfiles.lightbox_zoom_
slot`; window resizes are followed via the surface's `notify::width/height`
(a `do_size_allocate` on a `Gtk.Box` is never called). Every image loads
through `animatedimage.load` (GIFs animate via `GdkPixbuf.PixbufAnimation`,
the only decoder in the stack; the frame clock stops itself when nothing
draws the paintable).

**Every picture is a blob** (PR-2.7, split-service spec §3.23). The client
opens no image file of the project's: `lightbox.show_image(parent, key,
session=…, on_shown=…)` takes a path on the service's machine or a URL,
drops `pictures`' run cache for it (a rewritten file shows anew), fetches it
(`pictures.fetch`, whose default fetcher is `blobcache.fetch_image`: `GET
/api/blob?kind=file&path=&session=` or `kind=remote&url=`) and floats the
lightbox on the landing — the newest call wins, an older landing is
dropped — or its "Couldn't display image" page with the fetch's reason.
`present_image_lightbox(parent, file)` floats a file already in the blob
cache (a PR body's picture, a diff's side). The decoders read bytes through
`blobcache.read`, which refuses any path outside the cache
(`animatedimage.load_bytes`: `Gdk.Texture.new_from_bytes`, a GIF by its
signature through a `PixbufLoader`; `pictures.thumbnail` sizes the decode
in the loader's `size-prepared`). "Open With…" hands another app the
cache's copy — the service's own file when the link is `local`.

**`kind=file`'s confinement** (`service.blobs.FileBlobs`, D38): a path
inside a root the service knows (`files.roots`), inside the asking
session's upload directory or `_pending/` (`uploads.inside`; a pending
upload only for the device that sent it, `uploads.PendingOwners` on the
core as `pending_owners`, recorded by `UploadBlobs.put` from
`blobs.pending_owner`: the client's hello `device`, or its `client_id`
when it named none; self-declared, a scoping and no boundary; empty
after a restart, PR-3.5), or one the
**session's own agent** named — a show_image path in the registry, or an
image the service's transcript scan of that live session found
(`Session.transcript.attachments`) — or anything for a `local` client. The
asking session is the URL's `session` (the tab's `image_session()`: its id,
or its handle while unresolved). A client therefore reads only what a root
or that session's agent exposed, never an arbitrary path: a remote client's
show_image of a `/tmp` screenshot works because the call admitted it, while
a clicked `/tmp` reference no tool call named is refused (403, the
stand-in) — the click gate is PR-2.6's. The registry is the service's run;
after a restart an old session's `/tmp` attachments are readable again once
its transcript is scanned. Only image suffixes are served (400 otherwise),
at most 50 MiB (413), tagged `"<mtime µs>-<size>"` (304 free).

**`kind=remote`** (`RemoteBlobs`): the service's cache
(`~/.cache/collins/remote-images/<sha1 of url><suffix>`, a day) answers a
PR body's image or a gallery row, downloading on a miss (502 when the fetch
fails); show_image's `download` replaces the copy first. The client's copy
is named by the answer's content type (`blobcache.fetch(url, None)`). Any attached client can therefore have the service GET any http(s) URL,
localhost included (a body image is enough): deliberate for show_image and
acceptable for one user's service whose clients already have a shell
(§3.16); only image content types are answered. A show_image download is
bounded from the call's start (`TOOL_BOUND_S` armed before the fetch: a
dripping server answers "Timed out…", its late landing dropped), and
`remoteimages` reads with `read1` so its 10 s deadline is checked between
drips. The registry holds resolved paths only, and the GET compares the
resolved path: a link swapped in at an admitted path is refused.

`attachrecords.py` (GTK-free) is the per-session log of every image the
session put on screen — lightbox showings (with captions, which always win),
transcript mentions (`scan`: text blocks of non-sidechain, non-`isMeta`
user/assistant messages only — skill text injected as `isMeta` once produced
phantom rows), and `SendUserFile` deliveries (the one tool input scanned;
files of any kind) — persisted in `state.json` like `session_prs`, capped at
100 with **tombstones** (`hidden=True`) because a removed entry would come
back from the transcript otherwise. Sightings are dated by the message
timestamp, not the poll. `attachpanel.py` shows them oldest-top in a column
that can float over the terminal or dock as `page_kind="attachments"`;
every row's picture — a path or a URL alike — is a blob (`pictures.fetch`
with the view's `session_key()`, `kind=file` / `kind=remote`, PR-2.7), its
thumbnail decoded at display size via `pictures.thumbnail` (a
`PixbufLoader` sized on `size-prepared`, never upscaling) one row per idle
turn; activating a picture hands the record's key to the host's lightbox
(`TerminalTab._show_attachment` → `lightbox.show_image`). The file rows'
Open and Open With are for every client (D51, PR-2.8): `_with_file` hands
the launcher the file itself on the service's machine (`_with_local_file`,
a local extra, with Show in Folder, which is hidden elsewhere) and this
device's cached copy anywhere else (`_with_cached_copy`: a picture
through `fetch_image`, any other file through `blobcache.fetch_file`,
i.e. `GET /api/blob?kind=file&as=file`). The service answers `as=file`
only for a client that is not `local`, only for a request that names
a session the service knows (`blobs.names_a_session`: a live session's
id, its handle only while it has none, or an id the store lists; with
no `session` a file that is no picture is `400`, with one that names
nobody neither the uploads folders, the delivered set nor the show_image
registry count (the registry admits under the id and the handle, both
keys always, so without that rule a resolved session's handle still
named its pictures: the 2026-10-18 pass's N2) and it
is `403`. A pending picture is still served to any request, and a
pending non-picture to a request naming any known session: the pending
folder is not per session) and only for a file
the session's agent **named**: inside its uploads, a path a tool call registered
(`ImageRegistry`), or a delivered file's record of its live transcript
(`DeliveredFiles`, noted by `ServiceCore.session_transcript_landed` and
resolved on a thread), each by the path it resolved to **when the service
first saw it**, so a link swapped in afterwards is refused on both roads
(a request that beats the resolve is refused, and the panel asks afresh
on every open: `pictures.forget` before the fetch); a file merely inside
a root is `400` (`fs.read`
is the reader of project text), and without `as=file` the GET serves
pictures only, as before, so no decoder is ever handed anything else. A
delivered file stays admitted for the service's run once its record has
landed (a closed session's too); a row whose record this run has not
scanned yet (before the first landing, after a service restart or an
eviction past the registry's bounds) answers "couldn't fetch that file"
until it has. The cached copy is
`<sha1 of the url><suffix>`, 0600, never executable; the suffix is the
only part taken from the service's path and `blobcache.file_suffix`
replaces a missing, odd or runnable one (`.desktop`, `.sh`, `.AppImage`,
`.py`, `.exe`, …) with `.bin`. **What goes to an app is an allow-list**
(PR-3.0 item 6, D54 (4)): `blobcache.DOCUMENT_SUFFIXES` — the picture
suffixes the service already serves (`editorfiles.IMAGE_SUFFIXES`: png,
jpg, jpeg, gif, webp, svg, bmp, ico, tiff, tif, avif) plus pdf, txt, md,
csv, json and log — checked by `blobcache.hands_to_an_app` on the key
before a fetch and on the copy that landed. Why these: they are what an
agent hands a user to *look at*, a viewer opens each without running
anything — except that an SVG handed to a desktop whose `image/svg+xml`
handler is a browser runs its `<script>` in a `file://` origin (no read
of this device's other files, but it runs and it reaches the network:
the same exposure as a clicked web link, which every client has; SVG
stays on the list as a picture the service already serves, the Fable
review of PR 622, S3) — and the list is the one rule that can be stated truthfully (a
deny-list of what a desktop might run, like `_RUNNABLE_SUFFIXES`, is
never complete). A row whose file is anything else has **no Open With…
row** (hidden, not disabled: `attachpanel._copy_may_open`), is not
fetched, and activating it says why (`_not_a_document`); the lightbox
offers its cached copy only under the same rule. A `.bin` copy is never
handed to an app any more; a web image's copy is named by its content
type and checked when it lands (an `.img` goes nowhere). A local
client's own file (the service's, on this machine) is a local extra the
list does not touch. **Saving is not opening**: a client that is not
`local` has a save button beside every row (`_Row._save_btn`,
`AttachmentsView.save`), any suffix allowed; the chooser names a file of
this device's, the blob is fetched as above (`_fetch_copy`) and its bytes
written there on a thread (`_write_copy`, a temporary moved into place), kept going by `weakly.landing`
if the panel closes. The
"new images" handle badge needs both an announced-set and a moving timestamp
baseline; a lightbox showing suppresses its own echo by key
(`_attachments_beheld`). The panel docks itself once per tab when a column is
free (`dock_attachments_when_room`).

Related: `collins-terminal-tab`, `collins-panel-dock`, `collins-git-page`,
`collins-notifications-and-tray`, `collins-testing`.
