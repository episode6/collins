# SPDX-License-Identifier: MIT
# Copyright (c) 2026 episode6, Inc.
#
# New in the ghackett fork of agent-session-manager. Unlike the rest of
# Collins (GPL-3.0-or-later), this module is MIT-licensed, together with the
# published API specification it defines (docs/api/) and the script that
# renders the message reference from it (scripts/gen_api_reference.py), so
# that another development environment can vendor it to talk to
# collins-service. Keep it standard-library only for the same reason.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.
"""The message table of the service/client API, kept free of GTK.

What `mcptools` is for the session MCP tools, this module is for the API
between `collins-service` and its clients (spec §3.2,
~/specs/collins/split-service-and-client.md): the table of message types
with the fields each carries and their bounds, `validate` and
`validate_response`, the JSON framing, the 16-byte binary header, the
protocol version window, the capability names, the error codes and the
transport's numbers (frame and queue sizes, keepalive). It imports nothing
but the standard library, so the unit suite tests all of it, and so do both
halves: the service validates what clients send and every client validates
what the service sends. Rule 5 holds in both directions: every frame is
foreign content.

Frames
------

Text frames are JSON objects::

    request   {"t": "<type>", "id": <int>, ...}            client -> service
    response  {"re": <id>, "ok": true, ...}                 service -> client
              {"re": <id>, "ok": false, "error": "<code>", "msgid": "...", "args": {...}}
    event     {"t": "<type>", ...}                          either way, no id

A request always goes client -> service and is answered by exactly one
response; an event is never answered. Which peer may send each type, and in
which form, is in `TYPES`: a type arriving from the wrong peer is refused
with `direction`, a type nobody knows with `unknown`. Fields a type does not
list are dropped (versioning is additive), at every depth of a closed shape.
A refusal's `msgid` is an English source string with `{name}` placeholders
and `args` fills them; the client translates it with `i18n._()` and
`str.format_map` (§3.14).

Binary frames carry bytes behind a 16-byte big-endian header,
``tag:u8 flags:u8 reserved:u16 stream:u32 offset:u64``: tag 0x01 is pty
output (service -> client, flags REDRAW 0x01 and REDRAW_END 0x02), 0x02 pty
input (client -> service), 0x03 a blob chunk (either way), 0x05 the bytes of
a reach stream (either way, flags ERR 0x01 and EOF 0x02). For output and
input `stream` is the pty's number; for a blob it names the transfer, for a
reach frame the stream `reach.open` opened.

Versioning
----------

`PROTOCOL` is bumped only for a change no capability can express. New types
and fields arrive behind a name in the hello reply's `caps`. A peer speaks
every protocol from its `MIN_PROTOCOL` to its `PROTOCOL`, and the window is
at most two wide (a client speaks the service's protocol or the one before
it, D13), so an upgraded client keeps talking to a service with running
agents. Both sides call `negotiate` with their own and the peer's numbers
and arrive at the same answer; None is the mismatch dialog of §3.10.

Conformance
-----------

Every type has a `family` and a `level`: `FAMILY_CORE` at level 0 (the wire),
1 (sessions and terminals) or 2 (the store), or a cap's name at `LEVEL_FAMILY`.
A server states the families it serves in `caps` and answers a type outside
them `unknown`, promptly and with nothing changed. `OPTIONAL_TYPES` says what a
client may leave out; `family` says what a server may leave out, and
`CONFORMANCE_LEVELS` and `CONFORMANCE_FAMILIES` what each covers inside a
message. A newer client of an older service sees no family it did not already
know, which is acceptable while no release has shipped this table as stable.

Error codes
-----------

The codes this module and the service send (`ERRORS`); a receiver accepts
any code shaped like one, since a newer peer may add codes behind a cap:

- ``unknown``: a message type, or a named operation a known type selects by a
  field (a `git.run` builder), this peer does not know.
- ``invalid``: the type is known and the message is not a valid one of it
  (a missing or ill-typed field, a bound exceeded, a request without an id).
- ``direction``: a known type from the peer that may not send it.
- ``protocol``: hello's protocol window does not meet this peer's.
- ``sequence``: a request this connection may not make yet (anything
  before hello, a second hello, a sync channel before its primary). An
  input frame for a pty the client has not attached is not one: it is
  written to the pty all the same (docs/api/terminal.md).
- ``gone``: what the request names does not exist (any more): a pty, a
  session, a tool call.
- ``refused``: the service understood and declined (a prompt that would not
  land, a path a sandbox will not take); `msgid` says why.
- ``failed``: the service tried and it went wrong; `msgid` says how.

Shapes the spec left to this module
-----------------------------------

The spec names the types and their gist; these choices are this module's,
each taken from the code the message replaces:

- Request ids are integers 0..2**53-1, so a future JavaScript client reads
  them exactly.
- A pty is named by an integer 1..2**32-1, the same number the binary
  frames carry as `stream` (output and input frames name their pty by it).
- Session, client, service, box, notification and tool-call ids share one
  shape: 1..128 of ``[A-Za-z0-9._:-]``, starting alphanumeric (uuids, box
  ids, ``green:<id>``, ``update:<version>``, ``placeholder-3`` all fit).
- Every path is absolute, at most 4096 characters, with no NUL (§3.11:
  every path is the service machine's).
- Text payloads (a prompt, a paint, a cut's text, a tool reply) are at most
  1 MiB of characters; `encode` refuses a frame over 1 MiB of bytes, which
  is the tighter limit in practice and the sender's to respect.
- Colours are ``#rrggbb``, the form the spec's hello shows.
- `hello` also carries an optional `min_protocol` (default: its
  `protocol`), so a service can agree on an older protocol with a newer
  client instead of only refusing it.
- `subscribe`'s snapshot arrives as ordinary events (`item`, `pty`, `pr`,
  `state.set`, `notify`) sent before the reply, and the reply, carrying the
  counts of `item` and `pty` events sent, marks the snapshot complete. That
  keeps every frame under the 1 MiB send cap with no paging of its own.
- `attach`'s reply carries the grid the redraw is painted at, whether this
  client is the pty's active client and, when not, `sized_for`, the active
  client's device for the "Sized for <device>" bar (§3.3).
- `resize`, `focus` and `theme` are events: fire and forget, and frequent.
  `focus` carries `focused`; `theme` carries `term`, hello's shape.
- `spawn` carries `SessionOptions`' fields (bar `sandbox_plan`, which the
  service writes), `kind` (``agent`` or ``shell``, required), `session` (the session an
  agent resumes, the session a shell belongs to), the prompt, and the
  client's grid; its reply names the new pty and its grid.
- `mention` carries `TerminalTab.add_file_to_chat`'s path and line range;
  `cut` is answered with the box's text (a paste Collins can't read is a
  `refused`); `close` carries a required mode: ``exit`` (the graceful exit),
  ``background`` (the /bg handoff) or ``kill`` (the force close). Hide is a
  client gesture and never reaches the service.
- `paint` carries the text to insert into the pty's output stream, as
  `feed_message` takes it.
- `state.set` and `state.get` name a top-level key (``settings``, ``names``,
  ...) and optionally an `entry` inside a dict-valued key (a setting's name,
  a session id); `state.set`'s `value` is any bounded JSON value, null
  removing an entry. The service decides which keys a client may write.
  `state.set` is also the service's event for a change, in the same shape.
  The keys are `state.SHARED_KEYS`: a map key changes entry by entry, the
  rest whole, and the snapshot sends a large map entry by entry too, so no
  value nears the frame cap. A client may write every key but
  ``service_id``, ``ptys`` and ``pty_next_id``, and ``settings`` only one
  service setting at a time: a device setting is ``refused``.
- `item` carries a `SessionItem`'s bindable properties and the `Session`
  facts the sidebar reads, every one optional but `session`, plus
  `removed`. `pty` is a row of the pty table (§3.8) as a client needs it.
- The store (§3.15, PR-1.10). `item` also carries `path` (the transcript)
  and `forward` (the row's forward state: "", "moved" or "syncing", which
  reads the service's disk), so a client holds the session as a
  `sessions.Session`; after the first, an `item` carries only the fields
  that changed. `rows` is the projection after each refresh (the row
  order, the groups with their counts, the empty project headers, the
  resolved project order, and the counts the sidebar's footer and the
  archived actions read) and is `SessionStore`'s `refreshed`; `put-away` is
  its `archived`. A subscription carries the sessions with rows; the ones
  kept out of sight are paged in by `store.page-archived`, or one at a time
  by `store.lookup`, and a session once sent is kept current until it is
  `removed`. The store's mutations are `store.*` requests named after
  `SessionStore`'s methods, bulk ones carrying up to `ROWS_MAX` sessions;
  `store.flags` carries what the person did at a client's screen (a row's
  `status`, `unread`), and the service sets it and sends it back as an
  `item` field; `busy`, `backgrounding` and `can_background` stay in its
  shape for an older client and are refused (the tracker and the
  background agents are the service's, PR-1.12a and PR-1.12d, whose
  verdicts arrive as `item` fields, `background` among them).
  The ``worktree.check`` job reads the worktree a session's transcript
  still records (the archive's ask), ``agent.check`` what a person is told
  before a background agent is stopped (``{job, cwd, worktree, dirty,
  shared, finished, can_stop}``, and ``error``) and ``agent.stop`` stops it
  (``{worktree_removed}``), started only on that person's word.
  `store.forget` lets go of what the service kept for a session whose
  transcript went; `forgotten` tells the clients the service did that by
  itself (the archive sweep).
  `trust.check` and `trust.grant` are the CLI's folder trust
  (`trust.py`), which only the service's machine can read and write.
- `pr` carries a session's PR records in `prstatus.to_record`'s shape, as
  bounded JSON objects: `prstatus.from_record` re-validates them on arrival.
  It is the service's `PrStore` seen from a client (§3.15, PR-1.11): sent
  for every session with records in the subscribe snapshot and after every
  change of a session's list, with `attached` naming the URLs that joined
  the list for the first time (the hub's ``pr-attached``). `pr-status` is
  its ``status-changed``: a PR's fetched status by URL, as the fetch
  cache's entry; the subscribe snapshot sends one for every status held,
  after the `pr` events. Every write and every `gh` call is a request on the
  service's machine: `pr.set` (a session's list: as a change to the one
  the writer started from when it names that one's URLs as `base`,
  wholesale when it does not), `pr.fetch` (re-read the statuses of some
  URLs), `pr.sweep` (the sidebar's sweep), `pr.detail` and `pr.threads`
  (the PR page's data, `prdetail`'s, as JSON objects), `pr.blob` (an image in
  the Files view: the gates checked and the URL of its blob GET
  answered, ``GET /api/blob?kind=pr``, PR-2.2: its
  reply's `file` became `url`, the one non-additive change of Phase 2 so
  far, made without a `PROTOCOL` bump because no release has shipped the
  split — no service or client of another build speaks `pr.blob`) and
  the actions:
  `pr.action` (`practions.perform`'s keys), `pr.comment`, `pr.review` and
  `pr.thread` (reply in a review thread, or resolve it). Each names the PR
  by its record, from which the service rebuilds it with
  `prstatus.from_record`; a refusal's or a failure's words come back as
  the reply's `error`, `practions`' own.
- `notify` carries a `notifycenter.Notification` record with the body as
  `msgid` and `args` (§3.13, §3.14); the record's id rides as
  `notification`, since `id` on any frame makes it a request. The
  producers send msgid and args (the client translates with `i18n._()`
  and `str.format_map`), and text an agent supplied (`notify_user`)
  crosses as its own `msgid` with no `args`, which `_()` returns
  unchanged and which is never formatted. `removed` says a row left the
  history. The service owns the history and the unread set; a client asks
  for a row with `notify.post` (the service mints its id and time,
  coalesces a bell, and answers with the id), and for the rest with
  `notify.remove`, `notify.clear`, `notify.green` (the synthetic row of a
  finished run, on or off) and `notify.rekey` (a placeholder's rows moving
  to the session that resolved). `notify.test` runs the `command`
  it carries (the text in Preferences' box, §3.13) once, with or without a
  client attached and with test values in its environment, and answers
  with exactly one of its exit `status` or the `error` that kept it from
  running or finishing; an empty command, or one `shlex` cannot split, is
  `invalid`. `seen` carries notification ids and/or a
  session, or `all`, from a client as a request and from the service to
  every other client as an event, so unread is one number everywhere.
- `job.start` starts a long-running operation on the service (a clone, the
  repository list a clone picks from, a worktree's trash or restore, a
  chat folder's trust, an icon's generation, a login repair, a background
  agent's stop) and answers with its id at once; `job` events then report
  it to the client that started it: `state` (``running``, then one of ``done``, ``failed``,
  ``refused`` or ``cancelled``), the progress or the failure as `msgid`
  and `args`, and the `result` (a JSON object; a ``running`` event may
  carry a partial one, such as the repositories listed so far).
  `job.cancel` ends one early. The kinds are closed (`JOB_KINDS`).
- `usage.get`, `models.get` and `models.defaults` are the token-use reads
  of §3.15: the usage panel's snapshot (or why there is none), the model
  catalog as the service's cache has it (`refresh` fetches it again), and
  the CLI's default model and effort for a directory. `icon.save` writes a
  generated project icon. They are requests a client makes from a worker
  thread, as the git transport of §3.15 will be: blocking that thread on
  the reply is the shape the code had when it called the module itself.
- `spawn`'s `history` and `ordinal` name the panel-history file a shell's
  scrollback is written to (`panelhistory`'s key, the session id or a
  new-chat draft id, and the shell's ordinal); `panel.key` re-files a
  shell's pty under a new key (the resolver bound the tab) or none (the
  shell's page closed for good, so its history goes with it). The service
  writes a shell's history from its model when its child exits, before the
  model is dropped (§3.15). It is the authority on ordinals: two live shells
  of one session never have the same one, and the reply's `ordinal` is what
  the shell was filed under. `panel.list` answers with a session's live
  shells, each under its ordinal.
- `tool` is a UI-bound tool call the service hands one client (one attached
  to the session's pty; for `open_in_browser` any subscribed one will do):
  `call` (its id), the session, the tool's name and its arguments, a JSON
  object bounded here and re-validated against `mcptools.validate_args` by
  the client, and `handle`: the service's name for the calling session,
  which a session has before its id resolves (`service.session.Session.
  handle`), and `sandboxed`, the service's own reading of whether the
  caller runs in a box, which the client's half applies the policy on.
  `tool-reply` is the client's event back, `call`, `ok` and
  `text`, `mcptools.run_tool_call`'s ``(ok, text)``.
- The `sandbox.*` requests name the session's box (`box`, required: what
  the service's records are keyed by) and its pty.
  `sandbox.grants` answers with what the chip draws, each
  grant in ``sandboxgrants.Delivery``'s shape (path, status, inside,
  linked, reason: why a grant is pending, the grant tag's tooltip),
  the grants the launched plan binds (`launched`), the project's defaults,
  the tools the box is offered with which of them exist on this machine
  (`available`) and whether the box overrides the defaults (`overridden`).
  `inside` must be absolute, so the service omits it where `Delivery`
  holds ``""`` (a pending grant) rather than sending the empty string.
  `sandbox.allow` and `sandbox.revoke` take a required `scope`,
  ``session`` (this session's box) or ``project`` (the project's defaults
  for new sessions); `sandbox.tools` sets switches (`tools`, name -> on)
  or `reset`s them. The `sandbox` event says something changed, and
  carries a grant's `delivery`, the same shape, for the toast.
- `diff.notes` is a session's notes and highlights on its diff (the
  service's `diffnotes.MarkStore`, §3.7, §3.8): sent whole whenever they
  change (and in the subscribe snapshot, every session's that has any),
  each mark as a JSON object (`diffnotes.mark_record`), keyed by the
  session's id, or by its `handle` before the id resolves. `diff.set-notes` is a client's write of them,
  in the same shape and whole: the page's own store is the mirror, every
  change (a note typed into the view, an edit, a remove, a clear, the
  prune a reload makes, the marks an agent's tool call landed while the
  page was open) is applied there first against the diff the page has
  loaded, and the result sent; the service's echo is the event.
- `service.restart` takes a required `when`, ``now`` or ``idle`` (§3.10's
  *Restart when idle*); `service.status` answers with the version, the protocol and
  the counts of ptys, busy sessions and clients, and `keeper` (the keeper's
  pid, PR-3.6) when a restart keeps every pty.
- The session on the service (PR-1.12a, §3.19). `spawn` for an agent
  carries what `service.session.Session` is built from (`fork`,
  `continue_recent`, `jsonl_path`, `sandbox_plan`, `fork_resolve`, the
  new chat's `prompt`) and answers with the session's `handle`; a shell's
  `spawn` names its agent's `handle` so the service re-files its history
  when the session resolves. The `session` event is the facts a client
  reads off its tab, every field optional but `pty` and `handle`, sent
  whole on `attach` and as changed fields after (`_SESSION_FIELDS`; the
  transcript's `model`, `effort` and `permission_mode` are null while
  unknown; `landed`, `reset`, `finished` and `forked` are one-shots).
  `cut` is a request answered with the cut's `handle` and an event by that
  handle (`seeded` with the text, `refused`, `cancelled`); `cut.cancel`,
  `draft.restore`, `write`, `send` (reply `sent`), `close` with the exit
  keystrokes (`text`) or `force`, `close.nudge`, `close.end`,
  `resolver.arm`, `transcript.update` / `set` / `relocate`,
  `prs.restore`, `cwd.settle` (reply the follow scope's name),
  `shells.follow`, `finish.witness`, `baseline.absorb`,
  `baseline.cmdlines` and `restart.worktreeless` are the requests a tab
  makes of its session (`prompt` with `when_empty` is re-checked against
  the live box and refused when it isn't empty); `composer`, `shells`,
  `focus.terminal` (the session asks the active client to put the
  keyboard in the terminal; `focus` stays the client's own event) and
  `close` (`budget` or `exited`) are the events the session sends. `pty.info` and
  `pty.capture` are a panel shell's reads. `sandbox.derive`,
  `sandbox.drop` and `sandbox.forget` are the sandbox host's three calls
  the client still makes; the `sandbox` event's `box` is optional for the
  probe's verdict (`what: "probe"`, `reason`). The `term` carries the
  sixteen-colour `palette`, for the dim judgement the service makes. The
  `debug.*` family (D27) is served only with `COLLINS_DEBUG_API=1`.
- Git over the API (§3.23, PR-2.1, D33; behind the ``git`` cap). `git.run`
  names one of gitops' argv builders (its registry's Python name) and the
  builder's keyword *args* as a bounded JSON object: the wire never carries
  an argv, and the service runs what its own builder makes of the args. The
  reply is `GitResult`'s shape with git's exit *status* (null: unreachable),
  the client's runner deciding which statuses are ok. A reply the frame cap
  can't hold travels as `split_reply` says: the stdout as TAG_BLOB frames on
  the asking connection ahead of a slim reply (``stdout_chunked``,
  ``stdout_bytes``), joined back by the receiver (`join_reply`). `git.info`
  answers every `.git` read gitinfo makes at once (the root, the branch,
  the trunk, the GitHub page, HEAD, the index's mtime, the in-progress
  markers and operation, the refs digest, and the heads when the client's
  ``known_refs`` digest differs; with ``changes`` the `git status` of
  has_changes / change_summary; with ``state`` the watch's tree-state
  digest), `git.sizes` the on-disk size of repository paths, `git.watch` /
  `git.unwatch` install the page's directory monitors on the service (one
  watch per client and ``handle``, the page's own name for it) and
  `git-changed` is their event, `git.plan` carries a gitpatch plan out on
  the service, refused ``stale`` when a stable key it names is no longer in
  the fresh patch, and `fs.trash` is §3.23's trash. A handler that must
  not block the main loop answers with a `Deferred` the transport settles
  later: exactly one response per request, on the connection that asked,
  which may take longer; `tests/inproc.py` pumps the loop until it does.
  ``GET /api/blob?kind=git`` on the same socket is a blob's bytes
  (`api.server`), never a path on the wire; ``kind=pr`` is a PR file's
  (PR-2.2), at the URL `pr.blob` answers.
- Files over the API (§3.23, PR-2.3; behind the ``files`` cap). `fs.read`
  answers a file's text with the encoding it was decoded as (UTF-8, or
  latin-1 for bytes that are not UTF-8, so the save writes them back the
  same way), its mtime in microseconds and its size, or ``binary``;
  `fs.write` takes the text and ``expect_mtime``, the mtime the client's
  last read or write answered, and is refused ``stale`` with nothing
  written when the file's mtime moved (null writes regardless: the
  Overwrite the user confirmed); `fs.watch` / `fs.unwatch` name a watch by
  the client's ``handle`` (one client may watch a path twice) and
  `file-changed` is its event, the file's stat after the service's 300 ms
  debounce, ``gone`` when it is no more. A file is at most FILE_TEXT_MAX
  (5 MiB), so its text may exceed a frame: `split_request` / `join_request`
  chunk a request the way `split_reply` chunks a reply, on the first of
  CHUNKED_FIELDS the message holds (``stdout``, ``text``), the server
  joining a request's chunks before it validates the request.
- The tree, quick open and roots (§3.23, PR-2.4; the same ``files`` cap).
  `fs.stat` answers what is at a path (any path: a stat leaks nothing a
  shell could not) and whether it resolves inside a root, the asking
  editor's when it names one; `fs.list` a directory's entries in the
  tree's order with the ignored names marked, at most FS_LIST_MAX and
  ``truncated``; `fs.walk` a root's files, relative, at most FS_WALK_MAX;
  `fs.watch` with ``kind: dir`` a directory's entries, `dir-changed` its
  event (no stat: the client lists again). The walk's ``paths`` and the
  listing's ``entries`` are CHUNKED_JSON_FIELDS: past a frame they travel
  as their JSON in TAG_BLOB frames, as a file's text does.
- File operations (§3.23, PR-2.5; the same ``files`` cap). `fs.rename`
  renames an entry in place (``target`` is the same directory's; a
  refusal carries the rule it broke as ``reason``, one of
  FS_RENAME_REASONS) and answers the renamed file's ``mtime`` (null for a
  folder) so an editor holding it open can take it; `fs.paste` copies
  (or moves, when ``cut``) ``entries`` into the folder ``target``, never
  over anything (``results``, one per entry in the request's order: where
  it landed, the landed file's ``mtime``, or its ``error``, an open string
  the client maps through FS_PASTE_ERRORS and anything newer to
  ``failed``; a CHUNKED_JSON_FIELD, since a thousand deep paths echoed
  twice take the reply past a frame); `fs.mkdir` makes one folder. Each
  names the ``root`` the operation is confined to (the asking editor's),
  and the paste's sources must be inside a root the service knows unless
  the client is ``local``. A paste takes at most FS_PASTE_MAX entries, one
  request's wire bound: a longer clipboard goes in slices (D42).
- Links and root names (§3.23, PR-2.6; the same ``files`` cap). `fs.names`
  answers a root's non-directory names (at most FS_NAMES_MAX, and
  ``truncated``; a root the client may not name is refused unless it is
  `local`; ``names`` is a CHUNKED_JSON_FIELD, so 5000 long names travel
  as TAG_BLOB frames past a frame), re-asked on the `dir-changed` of the
  watch the client holds on the root. `store.transcript-tail` answers the links of a session's
  transcript's last 2 MiB, bounded as TRANSCRIPT_LINKS_MAX says: the
  client never opens the transcript.
- The Markdown export (§3.23, PR-2.8). `store.transcript-export` answers a
  session's transcript rendered as Markdown (``text``, at most
  TRANSCRIPT_EXPORT_MAX characters, a CHUNKED_FIELD: past a frame it
  travels as TAG_BLOB frames, as a file's text does); the service reads
  the transcript its own store names and renders it, and the client
  writes the text to a file of its device's. A render over the bound is
  refused `refused`.
- Enumerations a client sends are closed (`choices`) and, where a request
  carries one, required: no choice has an unstated default. Strings the service
  sends that a later service may extend (a status, a notification kind, a
  grant status) are bounded strings, mapped by the receiver.
"""

from __future__ import annotations

import json
import math
import re
import struct
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

# ---- versions and capabilities ----------------------------------------------

# The protocol this build speaks, and the oldest it still speaks. Bumped only
# for a change no capability can express; pinned by tests/test_protocol.py.
PROTOCOL = 1
MIN_PROTOCOL = 1

# Capability names a service may list in its hello reply. A new type or field
# ships behind a new name here; a peer uses it only when the other lists it.
CAP_LOCAL = "local"  # the service offers the local-extras proof (§3.2)
CAP_DEBUG = "debug"  # the service runs with COLLINS_DEBUG_API=1 and serves debug.* (D27)
CAP_GIT = "git"  # git over the API: git.*, git-changed, GET /api/blob?kind=git (PR-2.1)
# Files over the API: fs.read, fs.write, fs.watch / fs.unwatch, file-changed (PR-2.3); fs.stat,
# fs.list, fs.walk, a directory's fs.watch and dir-changed (PR-2.4); fs.rename, fs.paste,
# fs.mkdir (PR-2.5), on the same cap: no release shipped an earlier set alone. Every fs.* is
# here, fs.trash and the path picker's fs.dirs and fs.newdir included.
CAP_FILES = "files"
# The rest of the families (server-side spec D1): a server lists what it
# serves, and answers every type of a family it does not list `unknown`.
CAP_PRS = "prs"  # pr.*, pr, pr-status, prs.restore, GET /api/blob?kind=pr
CAP_SANDBOX = "sandbox"  # sandbox.*, the sandbox event, spawn's sandbox fields
CAP_TOOLS = "tools"  # tool, tool-reply, diff.*, kind=file and kind=remote blobs, PUT /api/upload
CAP_JOBS = "jobs"  # job.start, job.cancel, job
CAP_USAGE = "usage"  # usage.get, models.*, icon.save
CAP_BACKGROUND = "background"  # close's background mode, store.forward, the item's background fields
CAP_SHELLS = "shells"  # spawn's shell kind, panel.*, clear
CAP_COMPOSER = "composer"  # cut, cut.cancel, composing, draft.restore, send, switch, mention, composer
CAP_INTERNAL = "internal"  # what the Collins service keeps for its own window
# Client reach: a session routes to a network of one of its clients, or runs a
# command on that client's machine, over streams the service opens to the
# client (reach.*, the reach event, the reach channel and its 0x05 frames).
CAP_REACH = "reach"
# Names no family, as `local` does not: a server that lists it may open `exec`
# streams, and one that does not opens only `tcp` ones.
CAP_REACH_EXEC = "reach-exec"
# Names no family either: a `reach` server that lists it runs a panel shell in
# its session's network when a `spawn` of one says `reach`, and refuses the
# spawn where it cannot. A client asks only where it is listed: a server that
# does not know the field starts an ordinary shell.
CAP_REACH_SHELL = "reach-shell"
# Names no family either: a `shells` server that lists it keeps a session's
# shells until the session is stopped or put away, and serves `panel.list`. A
# client leaves a shell running on purpose only where it is listed: nothing
# would ever end it elsewhere.
CAP_SHELLS_KEPT = "shells-kept"
CAP_ENV = "env"  # env.*: the variables a session and its terminals start with
CAP_WEB = "web"  # web.*: the server's pages for a phone's browser
CAPABILITIES = frozenset(
    {
        CAP_LOCAL,
        CAP_DEBUG,
        CAP_GIT,
        CAP_FILES,
        CAP_PRS,
        CAP_SANDBOX,
        CAP_TOOLS,
        CAP_JOBS,
        CAP_USAGE,
        CAP_BACKGROUND,
        CAP_SHELLS,
        CAP_COMPOSER,
        CAP_INTERNAL,
        CAP_REACH,
        CAP_REACH_EXEC,
        CAP_REACH_SHELL,
        CAP_SHELLS_KEPT,
        CAP_ENV,
        CAP_WEB,
    }
)

# A message type's `family`: one of the caps above, or this for the types every
# server serves at its level. `local` names no family (its request is core),
# and neither do `reach-exec` (it says what a `reach` server may ask),
# `reach-shell` (it says where a `reach` server can start a shell) and
# `shells-kept` (it says how long a `shells` server keeps a shell).
FAMILY_CORE = "core"
# A `MessageType.level` for the types of a family behind a cap. The core's are
# 0 (the wire), 1 (sessions and terminals) and 2 (the store).
LEVEL_FAMILY = 3

# What a server calls itself in its hello reply (`implementation`): a name to
# log and show, on which no client may change its behaviour.
IMPLEMENTATION = "collins-service"
IMPLEMENTATION_MAX = 64

# The client's second connection (D26): a hello carrying ``channel: "sync"``
# opens the channel `Link.call` blocks on; the primary (the default) carries
# the subscription, the attaches and every event.
CHANNEL_PRIMARY = "primary"
CHANNEL_SYNC = "sync"
# A third connection, for a client that offers its network or its machine:
# it carries the stream events (`reach.open`, `reach.result`, `reach.credit`,
# `reach.close`) and the TAG_REACH frames and nothing else, so a stream's
# events and bytes keep their order and never queue ahead of terminal output.
CHANNEL_REACH = "reach"
CHANNELS = frozenset({CHANNEL_PRIMARY, CHANNEL_SYNC, CHANNEL_REACH})

# The client acks live output every ACK_BYTES fed to its VTE, or ACK_MS after
# the last unacked frame, whichever first (§3.20); the service hands a sink
# at most ACK_WINDOW unacked bytes before holding the rest in the sink's own
# pending list.
ACK_BYTES = 64 * 1024
ACK_MS = 100
ACK_WINDOW = 1024 * 1024

# The local-extras proof: random bytes in a 0600 file the service names.
LOCAL_PROOF_BYTES = 32
LOCAL_PROOF_MAX = 4096

# ---- the transport's numbers -------------------------------------------------

MAX_FRAME = 1024 * 1024  # never send a frame over this; larger transfers are chunked
MAX_INCOMING = 16 * 1024 * 1024  # libsoup's max-incoming-payload-size, both ends
QUEUE_BYTES = 4 * 1024 * 1024  # one client's send queue per pty; overflow means a redraw
KEEPALIVE_INTERVAL_S = 10  # libsoup keepalive-interval, both ends (F15)
KEEPALIVE_PONG_TIMEOUT_S = 10  # libsoup keepalive-pong-timeout, both ends

# ---- the binary header -------------------------------------------------------

HEADER = struct.Struct(">BBHIQ")  # tag flags reserved stream offset, big endian
HEADER_SIZE = HEADER.size  # 16
MAX_PAYLOAD = MAX_FRAME - HEADER_SIZE

TAG_OUTPUT = 0x01  # pty output, filtered, live: service -> client
TAG_INPUT = 0x02  # what the client's VTE committed: client -> service
TAG_BLOB = 0x03  # part of a transfer named by `stream`: either way
# 0x04 is left for a tag of its own to another family still being designed.
TAG_REACH = 0x05  # a reach stream's bytes, named by `stream`: either way

FLAG_REDRAW = 0x01  # output: part of a redraw (§3.3 "Attach")
FLAG_REDRAW_END = 0x02  # output: the redraw's last frame
FLAG_REACH_ERR = 0x01  # reach, client -> service, an `exec` stream only: the payload is stderr
FLAG_REACH_EOF = 0x02  # reach: the sender sends no more on this stream (the payload may be empty)

# Client reach's numbers. A frame carries at most REACH_FRAME_MAX payload
# bytes; a sender has at most REACH_WINDOW payload bytes of a stream
# unacknowledged, per direction, and the receiver's `reach.credit` gives them
# back. A pty has at most REACH_STREAMS_MAX live streams, REACH_EXEC_MAX of
# them commands; an offer names at most REACH_ROUTES_MAX subnets (a server
# reads up to REACH_OFFER_LIST_MAX entries of its `routes`, drops the ones
# that are no network it can use and takes the first REACH_ROUTES_MAX of the
# rest); a client
# answers `reach.open` within REACH_DIAL_S seconds; a command is at most
# REACH_ARGV_MAX arguments of at most REACH_ARG_MAX bytes of UTF-8 each (the
# table bounds each argument's characters, which that bound implies, and the
# whole `reach.open` still has to fit a frame).
REACH_FRAME_MAX = 64 * 1024
REACH_WINDOW = 256 * 1024
REACH_STREAMS_MAX = 64
REACH_EXEC_MAX = 8
REACH_ROUTES_MAX = 32
REACH_OFFER_LIST_MAX = 256
REACH_DIAL_S = 10
REACH_ARGV_MAX = 256
REACH_ARG_MAX = 32 * 1024
REACH_TCP = "tcp"
REACH_EXEC = "exec"
REACH_KINDS = frozenset({REACH_TCP, REACH_EXEC})

U8_MAX = 0xFF
U32_MAX = 0xFFFF_FFFF
U64_MAX = 0xFFFF_FFFF_FFFF_FFFF

# ---- peers, forms, errors ----------------------------------------------------

CLIENT = "client"
SERVICE = "service"
PEERS = frozenset({CLIENT, SERVICE})
# Every form has one sender: `focus` is the client's focus report and
# `focus.terminal` the service asking the active client to focus a
# terminal (PR-1.12a; an either-peer `focus` was overruled in review).
# The two exceptions are events of a reach stream, which is symmetric as
# its frames are: `reach.credit` and `reach.close` mean the same thing
# from either end, and their form's sender is EITHER.
EITHER = "either"

REQUEST = "request"
EVENT = "event"

ERROR_UNKNOWN = "unknown"
ERROR_INVALID = "invalid"
ERROR_DIRECTION = "direction"
ERROR_PROTOCOL = "protocol"
ERROR_SEQUENCE = "sequence"
ERROR_GONE = "gone"
ERROR_REFUSED = "refused"
ERROR_FAILED = "failed"
# What the request was planned against has moved since (PR-2.1): a git
# plan whose stable keys the fresh patch no longer holds, later a write
# whose expected mtime moved (§3.23). The client reloads and asks again.
ERROR_STALE = "stale"
ERRORS = frozenset(
    {
        ERROR_UNKNOWN,
        ERROR_INVALID,
        ERROR_DIRECTION,
        ERROR_PROTOCOL,
        ERROR_SEQUENCE,
        ERROR_GONE,
        ERROR_REFUSED,
        ERROR_FAILED,
        ERROR_STALE,
    }
)

# The fields the transport may carry outside the text frame
# (`split_reply` / `join_reply`, `split_request` / `join_request`):
# `git.run`'s stdout, which a whole diff can take past MAX_FRAME (PR-2.1),
# `fs.read`'s / `fs.write`'s text, a file of up to FILE_TEXT_MAX
# (PR-2.3), `fs.walk`'s paths / `fs.list`'s entries (PR-2.4), lists
# that 20 000 deep paths take past a frame, and `fs.paste`'s results
# (PR-2.5: a thousand entries echoing source and target). The field
# travels as TAG_BLOB frames whose `stream` is the
# request's id (masked to 32 bits, STREAM_MASK) ahead of the message,
# which then says `<field>_chunked` and `<field>_bytes`; a request's
# chunks go ahead of the request on the connection that carries it and
# the service joins them before it validates. One field per message is
# ever chunked: the first of CHUNKED_FIELDS the message holds as text (or,
# for CHUNKED_JSON_FIELDS, as a list: `pr.sweep`'s `results`, a map, is
# never chunked).
CHUNKED_FIELD = "stdout"
CHUNKED_FIELDS = ("stdout", "text", "paths", "entries", "results", "names")
# Of CHUNKED_FIELDS, the lists (PR-2.4: `fs.walk`'s paths, `fs.list`'s
# entries; PR-2.5: `fs.paste`'s results; PR-2.6: `fs.names`' names):
# chunked as their compact JSON, decoded back on joining.
CHUNKED_JSON_FIELDS = frozenset({"paths", "entries", "results", "names"})
CHUNKED_MAX = 64 * 1024 * 1024  # the most bytes a chunked field runs to, either way
STREAM_MASK = 0xFFFF_FFFF

# A `spawn` refused because the service runs that session already (its
# args name the running `pty`): the client attaches to it instead (D31).
ALREADY_RUNNING_MSGID = "This session is already running in the Collins service"

# `fs.list` / `fs.walk` refused ``gone`` because the folder is not there
# (PR-2.4): the tree drops the folder's rows on it, and only on it — a
# ``gone`` for a lost connection leaves them as they were.
FOLDER_GONE_MSGID = "The folder is not there"

# A request naming a pty refused ``gone`` because no such pty exists (its args
# name the `pty`): a client takes the pty as ended, and only on this, since a
# ``gone`` for a lost connection says nothing about the pty.
PTY_GONE_MSGID = "no such pty"

# Which peer may send each binary tag.
FRAME_SENDERS: Mapping[int, frozenset[str]] = {
    TAG_OUTPUT: frozenset({SERVICE}),
    TAG_INPUT: frozenset({CLIENT}),
    TAG_BLOB: frozenset({CLIENT, SERVICE}),
    TAG_REACH: frozenset({CLIENT, SERVICE}),
}

# ---- bounds ------------------------------------------------------------------

REQUEST_ID_MAX = 2**53 - 1
TYPE_MAX = 64
ID_MAX = 128
PATH_MAX = 4096
# A blob URL (`/api/blob?kind=…`): a path and a ref percent-encoded (PR-2.2).
BLOB_URL_MAX = 4 * PATH_MAX
TEXT_MAX = 1024 * 1024  # characters: prompt, paint, cut, tool reply
NAME_MAX = 1024  # a title, a project's name, a display name
HOST_MAX = 255  # a hostname, a device's name
VERSION_MAX = 64
# A hello's `build`: opaque, room for a SHA-256 commit and a suffix.
BUILD_MAX = 80
SHORT_MAX = 32  # a status, a kind, a mode, a permission mode, an effort
# The mode re-assertions an attach reply lists: what termstream's tracker
# can hold at most (every known private and ANSI mode off its default, the
# unknown-mode allowance, the kitty base and stack, modifyOtherKeys), with
# room; tests/test_termstream.py pins the worst case under it.
MODES_MAX = 512
MODE_MAX = 16  # one of them, as the preamble sends it (CSI stripped): "?1004h"
MODEL_MAX = 128
PREVIEW_MAX = 4096
MSGID_MAX = 4096
ARGS_MAX = 32  # entries in a msgid's args
ARG_TEXT_MAX = 4096
KEY_MAX = 64  # a state key
CAPS_MAX = 64
ADD_DIRS_MAX = 64
PRS_MAX = 100
SEEN_MAX = 200  # notifycenter.ROW_CAP: the most rows a history holds
GRANTS_MAX = 256
TOOLS_MAX = 64
PANEL_SHELLS_MAX = 64  # the shells `panel.list` answers with, the lowest ordinals
ROWS_MAX = 10_000  # sessions a store message names: the sidebar's rows, a bulk mutation
MAX_COLS = 2000
MAX_ROWS = 1000
VTE_VERSION_MAX = 99_999_999
LINE_MAX = 2**31 - 1
PID_MAX = 2**31 - 1
COUNT_MAX = 2**31 - 1
SIZE_MAX = 2**53 - 1
# A session's own variables: the most lines a list holds, and the longest line a
# request carries, past what a variable may be, so that a server can say which
# line it dropped where a tighter bound would refuse them all.
ENV_LINES_MAX = 256
ENV_LINE_MAX = 8192
# A dropped line is said back no longer than this.
ENV_DROPPED_MAX = 256
JSON_MAX_DEPTH = 32  # a free JSON value's nesting
JSON_MAX_NODES = 100_000  # a free JSON value's values, all depths together

_TYPE_RE = re.compile(r"[a-z][a-z0-9.-]{0,63}")
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
_ARG_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_CAP_RE = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_CODE_RE = re.compile(r"[a-z][a-z-]{0,31}")
_COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")
_HEX_RE = re.compile(rf"(?:[0-9a-f]{{2}}){{1,{LOCAL_PROOF_MAX}}}")
_LOCALE_RE = re.compile(r"[A-Za-z0-9_.@-]{1,64}")
_TOOL_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
# A review thread's id (prdetail.THREAD_ID's alphabet).
_THREAD_RE = re.compile(r"[A-Za-z0-9+/=_-]{1,200}")

# The long-running operations a client starts with `job.start` (see the
# module docstring), and the states a `job` event reports.
JOB_KINDS = frozenset(
    {
        "clone",
        "clone.repos",
        "worktree.trash",
        "worktree.restore",
        "chats.trust",
        "icon",
        "login.repair",
        # A row's link to its background agent, repaired, and the worktree
        # an archive would trash, read off the transcript (PR-1.12d).
        "session.repair",
        "worktree.check",
        # What a person is told before the CLI's background agent of a row is
        # stopped, and its stop.
        "agent.check",
        "agent.stop",
    }
)
JOB_RUNNING = "running"
JOB_DONE = "done"
JOB_FAILED = "failed"
JOB_REFUSED = "refused"
JOB_CANCELLED = "cancelled"
JOB_STATES = frozenset({JOB_RUNNING, JOB_DONE, JOB_FAILED, JOB_REFUSED, JOB_CANCELLED})

# When the service starts by itself (`service.status`'s `autostart`): with the
# machine, when its person logs in, or not at all, so with the first window.
AUTOSTART_BOOT = "boot"
AUTOSTART_LOGIN = "login"
AUTOSTART_WINDOW = "window"
AUTOSTARTS = (AUTOSTART_BOOT, AUTOSTART_LOGIN, AUTOSTART_WINDOW)

# The notification kinds a client may post (a finished run's row is
# `notify.green`'s).
POST_KINDS = frozenset({"message", "bell", "update"})

# The most marks a session's diff holds (diffnotes.MAX_NOTES and
# MAX_HIGHLIGHTS, pinned by tests/test_protocol.py).
NOTES_MAX = 1000
HIGHLIGHTS_MAX = 5000

# ---- field specs -------------------------------------------------------------

# The kinds a field can be. "json" is any JSON value within the depth and
# node bounds; "object" is a closed shape whose unknown fields are dropped;
# "map" is a dict of free keys to one kind of value; "scalar" is a string,
# number, bool or null (a msgid's arg).
K_STR = "string"
K_INT = "integer"
K_NUM = "number"
K_BOOL = "boolean"
K_LIST = "list"
K_OBJ = "object"
K_MAP = "map"
K_JSON = "json"
K_JSON_OBJECT = "json-object"
K_PATH = "path"
K_HOME_PATH = "home-path"
K_URL = "url"
K_SCALAR = "scalar"


@dataclass(frozen=True)
class Field:
    """One field's kind and bounds.

    `low` / `high` bound a string's length, a number's value, or a list's or
    map's size. `pattern` must match a whole string; `choices` closes it.
    `item` is a list's items or a map's values, `fields` an object's shape
    (with `one_of`: at least one of those must be present). `key` bounds a
    map's keys.
    """

    kind: str
    required: bool = False
    nullable: bool = False
    low: int | float | None = None
    high: int | float | None = None
    pattern: re.Pattern | None = None
    choices: frozenset[str] | None = None
    item: Field | None = None
    fields: Mapping[str, Field] | None = None
    one_of: tuple[str, ...] = ()
    key: re.Pattern | None = None


def _s(high: int, low: int = 0, **kw) -> Field:
    return Field(K_STR, low=low, high=high, **kw)


def _i(low: int, high: int, **kw) -> Field:
    return Field(K_INT, low=low, high=high, **kw)


def _req(spec: Field) -> Field:
    """*spec*, required."""
    return replace(spec, required=True)


def _null(spec: Field) -> Field:
    """*spec*, which may also be null."""
    return replace(spec, nullable=True)


_ID = Field(K_STR, low=1, high=ID_MAX, pattern=_ID_RE)
_PTY = _i(1, U32_MAX)
_COLS = _i(1, MAX_COLS)
_ROWS = _i(1, MAX_ROWS)
_PATH = Field(K_PATH)
# An absolute path, or one led by `~` (`~` alone or `~/…`): a path in the
# service's home, which the service expands with its own (PR-3.0 item 4,
# `service.files.expand_home`); a client never expands it with its own.
_HOME_PATH = Field(K_HOME_PATH)
_TEXT = _s(TEXT_MAX)
_NAME = _s(NAME_MAX)
_HOST = _s(HOST_MAX)
_SHORT = _s(SHORT_MAX)
_BOOL = Field(K_BOOL)
_NUM = Field(K_NUM)
# The claude CLI's location (cli.check, service.status): as typed, so
# neither absolute nor non-empty is required.
_CLI_PATH = _s(PATH_MAX)
# clisetup's verdicts on a path (OK, MISSING, BAD_NAME, VERSIONED,
# VERSION_MANAGED), held to clisetup's by tests/test_protocol.py.
CLI_STATUSES = frozenset({"ok", "missing", "bad-name", "versioned", "version-managed"})
_COUNT = _i(0, COUNT_MAX)
_MSGID = _s(MSGID_MAX, low=1)
_ARGS = Field(K_MAP, high=ARGS_MAX, key=_ARG_KEY_RE, item=Field(K_SCALAR))
_JSON = Field(K_JSON)
_TOOL_NAME = Field(K_STR, low=1, high=64, pattern=_TOOL_RE)
_CODE = Field(K_STR, low=1, high=32, pattern=_CODE_RE)
# A session field the service fills before the id has resolved: may be "".
_SESSION_OR_EMPTY = Field(K_STR, high=ID_MAX, pattern=re.compile(f"(?:{_ID_RE.pattern})?"))

# Client reach. A stream is named by an integer both peers put in the binary
# header's `stream`. A route is an IPv4 network as `a.b.c.d/n`. What a
# server says (the `reach` event) is held to that length and to
# REACH_ROUTES_MAX entries. What a client offers is held to much less: a
# server drops the entries of an offer it cannot use and keeps the rest, and
# an offer the table refused would be an offer (or a withdrawal) lost whole,
# so `reach.offer` takes any list of plain values up to REACH_OFFER_LIST_MAX
# and the server's cleaning picks the networks out of it. A `reach.open`
# names its `tcp` destination by a literal IPv4 address, never a name.
_STREAM = _i(1, U32_MAX)
REACH_ROUTE_MAX = 18
REACH_HOST_MAX = 15
_REACH_ROUTES = Field(K_LIST, high=REACH_ROUTES_MAX, item=_s(REACH_ROUTE_MAX))
_REACH_OFFERED = Field(K_LIST, high=REACH_OFFER_LIST_MAX, item=Field(K_SCALAR))
_REACH_HOST = Field(K_STR, high=REACH_HOST_MAX, pattern=re.compile(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}"))
_REACH_ARGV = Field(K_LIST, low=1, high=REACH_ARGV_MAX, item=_s(REACH_ARG_MAX))

# The web interface (the `web` cap): the pages a server offers a phone's
# browser. A problem a client does not know is shown as it is.
WEB_PROBLEMS = frozenset(
    {"bind", "port", "no-sources", "sources", "nonlocal-bind", "openssl", "cert", "listen",
     "cert-address"}
)
WEB_FINGERPRINT_MAX = 95  # 32 pairs of hex digits and their colons
WEB_DEVICES_MAX = 20
WEB_QR_MAX = 177  # modules a side: the largest QR code there is
WEB_CODE_MAX = 16
# Why a `web.pair` or a `web.renew-cert` is `refused`: its args' `reason`.
WEB_NOT_LISTENING = "not-listening"
WEB_EVERY_DEVICE = "all"  # what `web.revoke` takes in place of an id
_WEB_DEVICE = Field(
    K_OBJ,
    fields={
        "id": _req(_ID),
        "name": _req(_NAME),
        "created": _req(_NUM),
        "last_seen": _req(_NUM),
        "source": _req(_HOST),
    },
)

# Git over the API (§3.23, D33). A builder is named by its Python name in
# gitops' registry; its args are a bounded JSON object the service hands
# the builder as keyword arguments (a builder that refuses them is
# `invalid`). A whole diff's stdout may run to diffmodel.MAX_PATCH_CHARS;
# stderr is cut at GIT_STDERR_MAX. The ops are gitpatch.OPS, pinned by
# tests/test_protocol.py; MAX_PATH is diffmodel.MAX_PATH_CHARS.
_BUILDER = Field(K_STR, low=1, high=64, pattern=re.compile(r"[a-z][a-z0-9_]{0,63}"))
GIT_TIMEOUT_MAX = 3600.0
GIT_ENV_DEFAULT = "default"
GIT_ENV_NO_EDITOR = "no_editor"
GIT_ENV_NO_PROMPT = "no_prompt"
GIT_ENVS = frozenset({GIT_ENV_DEFAULT, GIT_ENV_NO_EDITOR, GIT_ENV_NO_PROMPT})
GIT_OUTPUT_MAX = 64 * 1024 * 1024
GIT_STDERR_MAX = 64 * 1024
REFS_MAX = 4096
MAX_PATH = 512
REPO_PATHS_MAX = 4000
_SHA = Field(K_STR, high=40, pattern=re.compile(r"[0-9a-f]{40}"))
_REFS_MAP = Field(K_MAP, high=REFS_MAX, item=_SHA)
_REPO_PATHS = Field(K_LIST, high=REPO_PATHS_MAX, item=_s(MAX_PATH, low=1))
PLAN_OPS = frozenset(
    {"add", "reset", "apply-cached", "apply-cached-reverse", "apply-worktree-reverse", "checkout", "trash"}
)
# Files over the API (§3.23, PR-2.3). A file the editor opens is at most
# FILE_TEXT_MAX bytes (editorfiles' open cap); its text crosses chunked
# (CHUNKED_FIELDS) when it does not fit a frame. An mtime is microseconds
# since the epoch, as git.info's index_mtime is. A watch is named by the
# client's handle, so one client may watch the same path twice (two
# editors on it). The encodings are the two a read answers: UTF-8, or
# latin-1 for bytes that are not UTF-8 (flagged, so the save writes them
# back the same way).
FILE_TEXT_MAX = 5 * 1024 * 1024
FILE_ENCODING_UTF8 = "utf-8"
FILE_ENCODING_LATIN1 = "latin-1"
FILE_ENCODINGS = frozenset({FILE_ENCODING_UTF8, FILE_ENCODING_LATIN1})
WATCH_FILE = "file"
WATCH_DIR = "dir"
WATCH_KINDS = frozenset({WATCH_FILE, WATCH_DIR})
_HANDLE = Field(K_STR, low=1, high=64, pattern=_ID_RE)
_FILE_TEXT = _s(FILE_TEXT_MAX)
_MTIME = _i(0, SIZE_MAX)
_ENCODING = Field(K_STR, choices=FILE_ENCODINGS, high=SHORT_MAX)
# The tree, quick open and roots (§3.23, PR-2.4). `fs.stat`'s kind follows
# a symlink to what it names: a file, a directory, something else (a FIFO,
# a device), ``symlink`` for a link that names nothing (dangling, or a
# loop), ``missing`` for nothing there at all. An `fs.list` entry is a
# file, a directory, or ``symlink``: a link to a directory inside the
# root, shown as a folder and never expanded (a link to a file inside it
# is a file; one leaving the root is not listed). A listing is cut at
# FS_LIST_MAX entries (editorfiles' old cap), a walk at FS_WALK_MAX files;
# both answer `truncated`. A name is one path component.
FS_STAT_KINDS = frozenset({"file", "dir", "symlink", "missing", "other"})
FS_ENTRY_KINDS = frozenset({"file", "dir", "symlink"})
FS_LIST_MAX = 5000
FS_WALK_MAX = 20_000
FS_NAME_MAX = 1024
# The links' two reads (§3.23, PR-2.6). `fs.names` answers a root's
# non-directory names for the bare root-name links (a name over
# FS_NAME_MAX, or one that is not text, is left out; past FS_NAMES_MAX
# names it is cut and says `truncated`). `store.transcript-tail` answers
# the URL- and path-shaped tokens of the last 2 MiB of a session's
# transcript: the most recent TRANSCRIPT_LINKS_MAX (and at most
# TRANSCRIPT_LINKS_BYTES of them) in order of first appearance, each at
# most TRANSCRIPT_LINK_MAX characters.
FS_NAMES_MAX = 5000
TRANSCRIPT_LINKS_MAX = 1000
TRANSCRIPT_LINK_MAX = 1024
TRANSCRIPT_LINKS_BYTES = 512 * 1024
# The Markdown export's text (§3.23, PR-2.8), in characters: a character
# is at most four bytes of UTF-8, so the bound always fits CHUNKED_MAX.
TRANSCRIPT_EXPORT_MAX = CHUNKED_MAX // 4
_FS_ENTRY = Field(
    K_OBJ,
    fields={
        "name": _req(_s(FS_NAME_MAX, low=1)),
        "kind": _req(Field(K_STR, choices=FS_ENTRY_KINDS, high=SHORT_MAX)),
        # Ignored by the repository (a check-ignore the service runs in the
        # listing's directory): the tree dims the row.
        "ignored": _req(_BOOL),
    },
)
# One row of `fs.dirs`, the path picker's listing (PR-3.2, D60): a
# subdirectory's name, and whether it is a symlink to one.
_FS_DIR_ENTRY = Field(
    K_OBJ,
    fields={
        "name": _req(_s(FS_NAME_MAX, low=1)),
        "symlink": _req(_BOOL),
    },
)
# File operations (§3.23, PR-2.5): the rule a refused rename or mkdir
# broke (`projectfiles.RenameError` / `MkdirError`), carried as the
# refusal's ``reason``; the rule a paste entry broke
# (`projectfiles.PasteError`), carried in its result's ``error``: the
# values this build knows, for the client's mapping (the field itself is
# open: a string the service sends, bounded, never `choices`). A paste
# takes at most FS_PASTE_MAX entries per request (one request's wire
# bound, like FS_LIST_MAX: the client sends a longer clipboard in slices).
FS_RENAME_REASONS = frozenset({"empty", "not_a_name", "exists", "missing", "outside"})
FS_MKDIR_REASONS = frozenset({"not_a_name", "exists", "outside", "no_parent"})
FS_PASTE_ERRORS = frozenset(
    {"missing", "outside", "source_outside", "not_a_dir", "into_itself", "no_room", "failed"}
)
FS_PASTE_MAX = 1000
_FS_PASTE_RESULT = Field(
    K_OBJ,
    fields={
        "source": _req(_PATH),
        # Where it landed (the name it got, "(copy)" when the name was taken),
        # or null with `error` saying why not.
        "target": _req(_null(_PATH)),
        # The landed file's mtime (null for a folder, or nothing landed):
        # an editor holding a moved file open takes it.
        "mtime": _req(_null(_MTIME)),
        "error": _req(_null(_s(SHORT_MAX))),
        # The OS's words for a `failed` one.
        "message": _s(ARG_TEXT_MAX),
    },
)

_TERM = Field(
    K_OBJ,
    fields={
        "vte": _i(0, VTE_VERSION_MAX),
        "fg": Field(K_STR, pattern=_COLOR_RE, high=7),
        "bg": Field(K_STR, pattern=_COLOR_RE, high=7),
        "scheme": Field(K_STR, choices=frozenset({"light", "dark"}), high=8),
        # The sixteen-colour palette the client draws in (PR-1.12a): what
        # the screen model's dim-tail read judges a faint run against.
        "palette": Field(K_LIST, low=16, high=16, item=Field(K_STR, pattern=_COLOR_RE, high=7)),
    },
)

_DELIVERY = Field(
    K_OBJ,
    fields={
        "path": _req(_PATH),
        "status": _req(_SHORT),
        "inside": _PATH,  # omitted, never "", while the grant is pending
        "linked": _BOOL,
        "reason": _NAME,  # why the grant is pending; "" or absent otherwise
    },
)

_SEEN = {
    "ids": Field(K_LIST, high=SEEN_MAX, item=_ID),
    "session": _ID,
    "all": _BOOL,
}

# A PR as a request names it: its record (prstatus.to_record's shape).
_PR_RECORD = Field(K_JSON_OBJECT)
_PR_RECORDS = Field(K_LIST, high=PRS_MAX, item=Field(K_JSON_OBJECT))
# What a gh call that may fail answers: its words, "" or absent on success.
_PR_ERROR = {"error": _s(ARG_TEXT_MAX)}
# One session of the sidebar's sweep: its PRs and the directory a PR is
# discovered from.
_SWEEP_TARGET = Field(
    K_OBJ,
    fields={"session": _req(_ID), "prs": _PR_RECORDS, "cwd": _PATH},
)
# A session's marks on its diff, as `diff.notes` and `diff.set-notes` carry
# them (diffnotes.mark_record).
_MARKS = {
    # Whose: the session's id once it resolved (what the marks are kept
    # under), its handle before.
    "handle": _ID,
    "session": _ID,
    "notes": _req(Field(K_LIST, high=NOTES_MAX, item=Field(K_JSON_OBJECT))),
    "highlights": _req(Field(K_LIST, high=HIGHLIGHTS_MAX, item=Field(K_JSON_OBJECT))),
}
# The box a sandbox request is about, and the session asking (its handle:
# boxes are per session, but a restart is the asking session's own).
_SANDBOX_TARGET = {"box": _req(_ID), "pty": _PTY, "handle": _ID}

_SESSIONS = Field(K_LIST, low=1, high=ROWS_MAX, item=_ID)
# Sessions in a reply, each record what an `item` event for it would carry, so
# that a client holds them when the reply lands, whichever connection it asked
# on. A client validates each one as an `item` and drops what does not fit.
_ITEM_RECORDS = Field(K_LIST, high=ROWS_MAX, item=Field(K_JSON_OBJECT))
_PROJECT = _s(NAME_MAX, low=1)  # a project's name: the group's identity in the sidebar

# A sidebar group, as the `rows` event lists them: its kind (``fav``,
# ``chats`` or ``proj``, a string a later service may extend), the
# project's name for ``proj``, the label it is shown under, and how many of
# the rows (in order) are its.
_GROUP = Field(
    K_OBJ,
    fields={
        "kind": _req(_s(SHORT_MAX, low=1)),
        "name": _NAME,
        "label": _NAME,
        "count": _req(_i(1, ROWS_MAX)),
    },
)
# A project with no rows under its header (all archived or favorited, or a
# kept folder): the same identity, and its directory when one is known.
_EMPTY_GROUP = Field(
    K_OBJ,
    fields={
        "kind": _req(_s(SHORT_MAX, low=1)),
        "name": _NAME,
        "label": _NAME,
        "cwd": _PATH,
    },
)

# A panel shell in its session's network (`reach-shell`): in it, or that network
# is over and the shell runs on with none, which is never undone. Absent, an
# ordinary shell.
_REACH_SHELL = Field(K_STR, choices=frozenset({"joined", "ended"}), high=8)

_DEBUG_NAME = Field(K_STR, low=1, high=256, pattern=re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,255}"))
_DEBUG_ARGS = Field(K_LIST, high=16, item=_null(_JSON))
_DEBUG_KWARGS = Field(K_JSON_OBJECT)

# The `session` event (§3.19): the facts a client reads synchronously off
# its tab's session, sent whole on attach and as single changed fields after.
# Every field but `pty` and `handle` is optional; the one-shots (`landed`,
# `reset`, `finished`, `forked`) are sent true once and never false.
# The box's text is a preview (§3.19): what the composer's cut seeds is the
# `cut` event's, not this.
_ENTERED = Field(K_OBJ, fields={"text": _req(_s(PREVIEW_MAX)), "rows_below": _req(_i(0, MAX_ROWS))})
# A panel the agent's CLI draws beside its conversation: the columns it takes,
# out of how many the screen had when it was read.
_SIDE_PANEL = Field(K_OBJ, fields={"columns": _req(_COLS), "of": _req(_COLS)})
_SESSION_FIELDS = {
    "pty": _req(_PTY),
    "handle": _req(_ID),
    # identity and the launch
    "session": _null(_ID),
    "fork": _BOOL,
    "provider": _SHORT,
    "options": _null(Field(K_JSON_OBJECT)),
    "continue_recent": _BOOL,
    "cwd": _null(_PATH),
    "agent_cwd": _null(_PATH),
    "pid": _null(_i(1, PID_MAX)),
    "resolver_cwd": _null(_PATH),
    "initial_command": _null(_s(PATH_MAX)),
    "worktree_launch": _BOOL,
    # A preview of the held prompt (the whole text is the spawn's `prompt`).
    "new_chat_prompt": _null(_s(PREVIEW_MAX)),
    "shells_follow_armed": _BOOL,
    "closing": _BOOL,
    # the sandbox
    "sandboxed": _BOOL,
    "sandbox_box": _s(ID_MAX),
    "sandbox_plan_path": _null(_PATH),
    "defaults_owed": _BOOL,
    "can_restart": _BOOL,
    # the box reads and the process questions
    "takes_prompt": _BOOL,
    "entered": _null(_ENTERED),
    "prompt_block": _s(MSGID_MAX),
    "unstarted": _BOOL,
    "foreign_paste": _BOOL,
    "agent_running": _BOOL,
    "running_command": _BOOL,
    "side_panel": _null(_SIDE_PANEL),
    # (The paste-back's record, `pasted_back` and `paste_back_pending`, is
    # the service's alone: no client reads it, and 256 x TEXT_MAX of text
    # would not fit a frame. The e2e checks read it through `debug.*`.)
    # the transcript tail
    "model": _null(_s(MODEL_MAX)),
    "effort": _null(_SHORT),
    "permission_mode": _null(_SHORT),
    "transcript_path": _null(_PATH),
    "prs": _PR_RECORDS,
    "lookup_empty": _BOOL,
    # The sender fits `prs`, `touched_files` and `attachments` under byte
    # budgets as well (SESSION_LIST_BYTES): their item bounds alone could
    # pass a frame.
    "touched_files": Field(K_LIST, high=64, item=_PATH),
    "attachments": Field(K_LIST, high=1000, item=Field(K_JSON_OBJECT)),
    "ledger_armed": _BOOL,
    "landed": _BOOL,
    "reset": _BOOL,
    # activity, keyed by the session's handle (the placeholder row's)
    "busy": _BOOL,
    "finished": _BOOL,
    # a sandboxed fork's resolver found the forked conversation's id (with a
    # CLI that takes no id for a fork; else it is the fork's own `session`)
    "forked": _ID,
}

SESSION_FIELDS = _SESSION_FIELDS  # the `session` event's fields, for the service's fitter

# The byte budgets the `session` event's lists are fitted under by their
# sender (`fit_list_bytes`), as `encode` measures them: a list of records
# read off a transcript is foreign content (rule 5), and 100 PR records or
# 1000 attachment records of TEXT_MAX strings each would pass MAX_FRAME.
# With these, a `session` event carrying every field at its bound encodes
# under MAX_FRAME (tests/test_protocol.py pins it).
SESSION_LIST_BYTES = {
    "prs": 128 * 1024,
    "touched_files": 64 * 1024,
    "attachments": 256 * 1024,
}
# What the one text field of an event may weigh once encoded, for the
# events that carry a TEXT_MAX string beside a few small fields (the `cut`
# event's seed, the `composer` event's stash): the frame less room for the
# rest. The sender fits the text to it (`fit_text_bytes`).
EVENT_TEXT_BYTES = MAX_FRAME - 4096

_STATE_FIELDS = {
    "key": Field(K_STR, required=True, low=1, high=KEY_MAX, pattern=_KEY_RE),
    "entry": _s(PATH_MAX, low=1),
}

# ---- the message table -------------------------------------------------------


@dataclass(frozen=True)
class Shape:
    """One form of a type: who sends it, its fields, and for a request the
    fields of its ok reply. `one_of`: at least one of these fields must be
    present."""

    sender: str
    fields: Mapping[str, Field] = field(default_factory=dict)
    one_of: tuple[str, ...] = ()
    reply: Mapping[str, Field] | None = None


@dataclass(frozen=True)
class MessageType:
    """A message type: as a request (always client -> service), as an event
    (either way), or both (`state.set`, `seen`). `family` and `level` say who
    must serve it: `FAMILY_CORE` at level 0, 1 or 2, or a cap's name at
    `LEVEL_FAMILY`, served only by a server that lists that cap."""

    name: str
    summary: str
    request: Shape | None = None
    event: Shape | None = None
    family: str = field(kw_only=True)
    level: int = field(kw_only=True)


def _request(fields=None, reply=None, one_of=()) -> Shape:
    return Shape(CLIENT, dict(fields or {}), tuple(one_of), dict(reply or {}))


def _event(sender: str, fields=None, one_of=()) -> Shape:
    return Shape(sender, dict(fields or {}), tuple(one_of))


_TABLE: tuple[MessageType, ...] = (
    # -- connecting (§3.2)
    MessageType(
        "hello",
        "The client introduces itself; the service answers with its own facts.",
        family=FAMILY_CORE, level=0,
        request=_request(
            {
                "protocol": _req(_i(0, 65535)),
                "min_protocol": _i(0, 65535),
                "version": _req(_s(VERSION_MAX, low=1)),
                "client_id": _req(_ID),
                "device": _HOST,
                "locale": Field(K_STR, high=64, pattern=_LOCALE_RE),
                "term": _TERM,
                "channel": Field(K_STR, choices=CHANNELS, high=8),
            },
            reply={
                "protocol": _req(_i(0, 65535)),
                "min_protocol": _req(_i(0, 65535)),
                "version": _req(_s(VERSION_MAX, low=1)),
                "service_id": _req(_ID),
                "host": _HOST,
                # The server's product name, for a log line and a settings
                # row. Nothing may be gated on it (D2).
                "implementation": _s(IMPLEMENTATION_MAX),
                # Which exact build the server runs, opaque (a commit, say),
                # for a client to say that two builds of one version differ.
                # Nothing may be gated on it either.
                "build": _s(BUILD_MAX, low=1),
                "caps": Field(K_LIST, high=CAPS_MAX, item=Field(K_STR, high=64, pattern=_CAP_RE)),
                "local_proof": Field(
                    K_OBJ,
                    fields={
                        "path": _req(_PATH),
                        "length": _req(_i(1, LOCAL_PROOF_MAX)),
                    },
                ),
            },
        ),
    ),
    MessageType(
        "local",
        "The client proves it shares the service's filesystem and uid.",
        family=FAMILY_CORE, level=0,
        request=_request({"proof": _req(Field(K_STR, high=2 * LOCAL_PROOF_MAX, pattern=_HEX_RE))}),
    ),
    MessageType(
        "subscribe",
        "Send the snapshot as events, then answer, then keep sending events.",
        family=FAMILY_CORE, level=0,
        request=_request(reply={"items": _COUNT, "ptys": _COUNT}),
    ),
    # -- terminals (§3.3)
    MessageType(
        "attach",
        "Show a pty: a redraw, then live output.",
        family=FAMILY_CORE, level=1,
        request=_request(
            {"pty": _req(_PTY), "cols": _req(_COLS), "rows": _req(_ROWS)},
            reply={
                "cols": _req(_COLS),
                "rows": _req(_ROWS),
                "active": _req(_BOOL),
                "sized_for": _HOST,
                "reach": _REACH_SHELL,
                # The mode tracker's re-assertions, as the redraw's preamble
                # sends them: "?1004h" and the like, so a client knows what
                # the redraw turned on without reading its frames.
                "modes": Field(K_LIST, high=MODES_MAX, item=_s(MODE_MAX, low=1)),
            },
        ),
    ),
    MessageType(
        "detach",
        "Stop showing a pty; it keeps running.",
        family=FAMILY_CORE, level=1,
        request=_request({"pty": _req(_PTY)}),
    ),
    MessageType(
        "resize",
        "The client's grid for a pty changed.",
        family=FAMILY_CORE, level=1,
        event=_event(CLIENT, {"pty": _req(_PTY), "cols": _req(_COLS), "rows": _req(_ROWS)}),
    ),
    MessageType(
        "focus",
        "A client's view of a pty gained or lost focus.",
        family=FAMILY_CORE, level=1,
        event=_event(CLIENT, {"pty": _req(_PTY), "focused": _req(_BOOL)}),
    ),
    MessageType(
        "focus.terminal",
        "The session asks its active client to put the keyboard in the terminal.",
        family=CAP_INTERNAL, level=3,
        event=_event(SERVICE, {"pty": _req(_PTY)}),
    ),
    MessageType(
        "pty.show",
        "The service started a session for another one and asks the caller's active client to show it.",
        family=CAP_INTERNAL, level=3,
        # `cwd`: where it started. `handle`: the session that asked for it.
        event=_event(SERVICE, {"pty": _req(_PTY), "cwd": _PATH, "handle": _ID}),
    ),
    MessageType(
        "theme",
        "The client's terminal colours or scheme changed.",
        family=FAMILY_CORE, level=1,
        event=_event(CLIENT, {"term": _req(_TERM)}),
    ),
    MessageType(
        "ack",
        "The client has fed this much of a pty's live output to its terminal (flow control).",
        family=FAMILY_CORE, level=1,
        event=_event(CLIENT, {"pty": _req(_PTY), "offset": _req(_i(0, U64_MAX))}),
    ),
    MessageType(
        "spawn",
        "Start a session or a panel shell in a new pty.",
        family=FAMILY_CORE, level=1,
        request=_request(
            {
                "kind": _req(Field(K_STR, choices=frozenset({"agent", "shell"}), high=8)),
                "cwd": _req(_PATH),
                "session": _ID,
                # Which CLI the agent runs. Claude Code is the only one: an
                # id a service does not know reads as that.
                "provider": _SHORT,
                "prompt": _TEXT,
                "model": _s(MODEL_MAX),
                "effort": _SHORT,
                "permission_mode": _SHORT,
                "add_dirs": Field(K_LIST, high=ADD_DIRS_MAX, item=_PATH),
                "worktree": _BOOL,
                "worktree_name": _s(ID_MAX),
                "sandbox": _BOOL,
                "sandbox_box": _ID,
                # Launch the session able to route to a client's network
                # (the `reach` family): absent, the service decides (its
                # setting for a new session, what it recorded for a resume).
                # A shell's (`reach-shell`): run it in the network of the
                # session `handle` names, or refuse the spawn. Absent, it is
                # an ordinary shell.
                "reach": _BOOL,
                # The rest of what an agent's `Session` is built from
                # (PR-1.12a, §3.19): the session forked (its own from the
                # start, with a CLI that takes an id for it), a --continue of
                # the newest conversation in `cwd` (`continue_recent`: the
                # service assembles every command itself from its own
                # claude, PR-3.0 item 1; no client sends a command), the
                # transcript to tail, a sibling's derived plan, a sandboxed
                # fork's resolver mode.
                "fork": _BOOL,
                "continue_recent": _BOOL,
                "jsonl_path": _PATH,
                "sandbox_plan": _PATH,
                "fork_resolve": _BOOL,
                # A shell's: the session it belongs to, by its handle. What
                # a server acts for when a program in the shell asks
                # something of it, and how a shell opened ahead of its
                # session is filed once the session has its id. A handle
                # the server does not know names nobody.
                "handle": _ID,
                "cols": _COLS,
                "rows": _ROWS,
                # A shell's panel history: the key its file is under (the
                # session's id) and its ordinal, which tells the shells of
                # one session apart. The server settles the ordinal: none
                # asked for, or one that a live shell of the session has,
                # gets the next free one (the reply's `ordinal`).
                "history": _ID,
                "ordinal": _i(0, 65535),
            },
            # `handle` is the service's name for an agent's session: opaque,
            # minted for that one session, unique for the service's life and
            # never one an earlier run of the service gave out.
            # `cwd` is where the pty was started (D39): the request's, or,
            # when that is no directory on the service's machine, what the
            # service fell back to (its `$HOME`; for an agent whose worktree
            # is gone, the repository first). The pty's row says the same,
            # and the tab and its shells take it from here.
            # `ordinal` is a shell's: the one it was filed under. `reach` is
            # there for a shell that was started in its session's network.
            reply={
                "pty": _req(_PTY),
                "cols": _req(_COLS),
                "rows": _req(_ROWS),
                "handle": _ID,
                "cwd": _PATH,
                "ordinal": _i(0, 65535),
                "reach": Field(K_STR, choices=frozenset({"joined"}), high=8),
            },
        ),
    ),
    MessageType(
        "panel.key",
        "File a shell's panel history under a new key, or under none; name the session it belongs to.",
        family=CAP_SHELLS, level=3,
        # `handle`: the session the shell belongs to from now on, as in
        # `spawn`: what a server acts for when a program in the shell asks
        # something of it, and how a shell opened before its session was
        # spawned (a new-chat screen's) has its history filed when the
        # session resolves. One the server does not know names nobody; with
        # none, the shell stays whose it was. A shell in its session's network
        # stays that session's: what would move it to another is answered and
        # left out.
        request=_request({"pty": _req(_PTY), "history": _req(_null(_ID)), "handle": _ID}),
    ),
    MessageType(
        "panel.list",
        "The live shells of a session, by its id or by its agent's pty (one of the two), lowest ordinal "
        "first.",
        family=CAP_SHELLS, level=3,
        # Served where `shells-kept` is listed. The shells filed under the
        # id and those that belong to the session on the agent pty, whichever
        # of the two the request names. An id or a pty the server does not
        # know is an empty list; a live pty that is no agent's is refused.
        request=_request(
            {"session": _ID, "pty": _PTY},
            reply={
                "shells": _req(
                    Field(
                        K_LIST,
                        high=PANEL_SHELLS_MAX,
                        item=Field(
                            K_OBJ,
                            fields={
                                "pty": _req(_PTY),
                                "ordinal": _req(_i(0, 65535)),
                                "sandboxed": _req(_BOOL),
                                # Where the server started it, as in `pty.info`.
                                "cwd": _PATH,
                                "cols": _req(_COLS),
                                "rows": _req(_ROWS),
                                "running_command": _req(_BOOL),
                                "reach": _REACH_SHELL,
                                # `true` on one entry at most, absent on the
                                # others: a tool of the session typed into it
                                # last with no client attached, and none has
                                # attached to it since.
                                "front": _BOOL,
                            },
                        ),
                    )
                )
            },
            one_of=("session", "pty"),
        ),
    ),
    MessageType(
        "panel.history",
        "Write a session's panel history: each shell's scrollback, from its pty's model or as text.",
        family=CAP_SHELLS, level=3,
        request=_request(
            {
                "key": _req(_ID),
                "shells": _req(
                    Field(
                        K_LIST,
                        high=64,
                        item=Field(
                            K_OBJ,
                            # `keep`: the ordinal is named (kept) and nothing is
                            # written for it, so a text too large for this frame
                            # can follow in a `partial` request of its own.
                            fields={
                                "ordinal": _req(_i(0, 10_000)),
                                "pty": _PTY,
                                "text": _TEXT,
                                "keep": _BOOL,
                            },
                        ),
                    )
                ),
                # `partial`: write only the shells named; an ordinal absent is
                # left alone (the keep-set was sent whole in an earlier request).
                "partial": _BOOL,
            }
        ),
    ),
    MessageType(
        "pty.info",
        "A pty's process facts: its child, its shell, the foreground, the shell's cwd, its plan.",
        family=FAMILY_CORE, level=1,
        request=_request(
            {"pty": _req(_PTY)},
            reply={
                "kind": _req(_s(SHORT_MAX, low=1)),
                "child_pid": _null(_i(1, PID_MAX)),
                "shell_pid": _null(_i(1, PID_MAX)),
                "foreground_pgrp": _null(_i(-1, PID_MAX)),
                "running_command": _req(_BOOL),
                "process_cwd": _null(_PATH),
                # Where the service started the pty (its row's `cwd`, D39):
                # the spawn's, or the fallback when that was no directory.
                "cwd": _PATH,
                "plan": _null(_PATH),
                # Its grid now: what a tab that attaches to a running pty
                # starts its terminal at, so the attach paints the screen
                # as it stands and no row is cut short (PR-1.12c, D19).
                "cols": _COLS,
                "rows": _ROWS,
                "reach": _REACH_SHELL,
            },
        ),
    ),
    MessageType(
        "pty.capture",
        "A pty's text, scrollback and screen, from the service's model.",
        family=FAMILY_CORE, level=1,
        request=_request({"pty": _req(_PTY)}, reply={"text": _req(_TEXT)}),
    ),
    MessageType(
        "prompt",
        "Type text into the agent's box and submit it.",
        family=FAMILY_CORE, level=1,
        request=_request(
            {
                "pty": _req(_PTY),
                "text": _req(_s(TEXT_MAX, low=1)),
                # Whether to put the keyboard in the terminal too (default
                # True: `inject_prompt`; False is the unfocused, bracketed
                # paste of a background spawn's prompt).
                "focus": _BOOL,
                # Only into an empty box: the service re-reads `takes_prompt`
                # off the live screen and refuses (PROMPT_BLOCK_MSGID) when
                # it isn't, rather than trusting the client's mirror.
                "when_empty": _BOOL,
            }
        ),
    ),
    MessageType(
        "switch",
        "Post a model and/or effort switch to the agent.",
        family=CAP_COMPOSER, level=3,
        request=_request(
            {
                "pty": _req(_PTY),
                "model": _s(MODEL_MAX, low=1),
                "effort": _s(SHORT_MAX, low=1),
                # The client fact the switch's road depends on (§3.19).
                "composer_open": _BOOL,
            },
            one_of=("model", "effort"),
        ),
    ),
    MessageType(
        "write",
        "Type raw keystrokes into the agent's pty.",
        family=FAMILY_CORE, level=1,
        request=_request(
            {
                "pty": _req(_PTY),
                "text": _req(_s(TEXT_MAX, low=1)),
                # The text is a mention token (a drop's): the service puts
                # the space in front of it that a half-written sentence in
                # the box wants, as `mention` does (dropimages.leading_space).
                "mention": _BOOL,
            }
        ),
    ),
    MessageType(
        "send",
        "The composer's send: submit its draft, now or once a cut has settled.",
        family=CAP_COMPOSER, level=3,
        request=_request(
            {"pty": _req(_PTY), "text": _req(_s(TEXT_MAX, low=1)), "composer_open": _BOOL},
            # Whether it went now (the composer empties) or waits on a cut
            # still settling (a `composer resend` event follows).
            reply={"sent": _req(_BOOL)},
        ),
    ),
    MessageType(
        "mention",
        "Type a file's mention token into the agent's box.",
        family=CAP_COMPOSER, level=3,
        request=_request(
            {
                "pty": _req(_PTY),
                "path": _req(_PATH),
                "start_line": _i(0, LINE_MAX),
                "end_line": _i(0, LINE_MAX),
            }
        ),
    ),
    MessageType(
        "cut",
        "Begin the composer's open-cut; `cut` events say what it found.",
        family=CAP_COMPOSER, level=3,
        request=_request({"pty": _req(_PTY)}, reply={"handle": _req(_ID)}),
        event=_event(
            SERVICE,
            {
                "pty": _req(_PTY),
                "handle": _req(_ID),
                "state": _req(
                    Field(K_STR, choices=frozenset({"seeded", "refused", "cancelled"}), high=16)
                ),
                "text": _TEXT,
            },
        ),
    ),
    MessageType(
        "cut.cancel",
        "Call a cut off: the composer closed, or the box holds its text again.",
        family=CAP_COMPOSER, level=3,
        request=_request({"pty": _req(_PTY), "handle": _ID}),
    ),
    MessageType(
        "composing",
        "A person has begun to write to this session at this client, in a box of the client's own: nothing "
        "of it has reached the pty. A client says it once per pty and connection, and never for text it put "
        "in that box by itself.",
        family=CAP_COMPOSER, level=3,
        request=_request({"pty": _req(_PTY)}),
    ),
    MessageType(
        "draft.restore",
        "A closing composer's draft goes back into the agent's box, in pieces.",
        family=CAP_COMPOSER, level=3,
        request=_request(
            {"pty": _req(_PTY), "text": _req(_s(TEXT_MAX, low=1))},
            reply={"restored": _req(_BOOL)},
        ),
    ),
    MessageType(
        "clear",
        "Wipe a shell's screen and scrollback. On an agent pty Collins' service erases the input box; no "
        "client sends that and it is not promised.",
        family=CAP_SHELLS, level=3,
        request=_request({"pty": _req(_PTY)}),
    ),
    MessageType(
        "paint",
        "Insert text into a pty's output stream, past the filter: the screen model takes it and every "
        "attached client sees it. The pty itself is not written.",
        family=FAMILY_CORE, level=1,
        request=_request({"pty": _req(_PTY), "text": _req(_s(TEXT_MAX, low=1))}),
    ),
    MessageType(
        "close",
        "End a pty's session: `exit` types the agent's own exit keys, `background` its handoff "
        "command, `kill` forces it; `text` is keystrokes to type instead of the server's own. A "
        "`background` close of a session that cannot be handed off is refused.",
        family=FAMILY_CORE, level=1,
        request=_request(
            {
                "pty": _req(_PTY),
                "mode": _req(Field(K_STR, choices=frozenset({"exit", "background", "kill"}), high=16)),
                # The keystrokes to type instead of the server's own
                # (optional): a bare `exit` types the agent's exit keys and a
                # bare `background` its handoff command, as the server knows
                # them; `force` is the window's answer to a budget event (the
                # same as mode ``kill``).
                "text": _s(256),
                "force": _BOOL,
            }
        ),
        # The close poll's word: a budget ran out (the window answers with
        # a forced close or a dialog). The shell's exit is not a `close`
        # state: it reaches a client as `pty-exited`.
        event=_event(
            SERVICE,
            {
                "pty": _req(_PTY),
                "state": _req(Field(K_STR, choices=frozenset({"budget"}), high=16)),
                "phase": _SHORT,
            },
        ),
    ),
    MessageType(
        "close.nudge",
        "Feed the exit keystroke again to a CLI parked on a screen.",
        family=CAP_INTERNAL, level=3,
        request=_request({"pty": _req(_PTY)}),
    ),
    MessageType(
        "close.end",
        "The page is gone: the close poll stops.",
        family=CAP_INTERNAL, level=3,
        request=_request({"pty": _req(_PTY)}),
    ),
    # -- the session on the service (§3.19, PR-1.12a)
    MessageType(
        "session",
        "An agent session's facts, whole on attach and as changed fields after.",
        family=FAMILY_CORE, level=1,
        event=_event(SERVICE, _SESSION_FIELDS),
    ),
    MessageType(
        "composer",
        "The session asks the active client's composer for something.",
        family=CAP_COMPOSER, level=3,
        event=_event(
            SERVICE,
            {
                "pty": _req(_PTY),
                "what": _req(Field(K_STR, choices=frozenset({"refocus", "resend", "stash"}), high=16)),
                "text": _TEXT,
            },
        ),
    ),
    MessageType(
        "shells",
        "The session says something about the panel shells beside it.",
        family=CAP_INTERNAL, level=3,
        event=_event(
            SERVICE,
            {"pty": _req(_PTY), "what": _req(Field(K_STR, choices=frozenset({"stale"}), high=16))},
        ),
    ),
    MessageType(
        "resolver.arm",
        "A client mapped the tab: the transcript resolver's background budget starts over.",
        family=FAMILY_CORE, level=1,
        request=_request({"pty": _req(_PTY)}),
    ),
    MessageType(
        "transcript.update",
        "Re-read the transcript now; with `discover`, ask the branch which PR it has.",
        family=CAP_INTERNAL, level=3,
        request=_request({"pty": _req(_PTY), "discover": _BOOL}),
    ),
    MessageType(
        "transcript.set",
        "Tail another transcript (or none).",
        family=CAP_INTERNAL, level=3,
        request=_request({"pty": _req(_PTY), "path": _req(_null(_PATH))}),
    ),
    MessageType(
        "transcript.relocate",
        "Follow the session's transcript to where the CLI moved it.",
        family=CAP_INTERNAL, level=3,
        request=_request({"pty": _req(_PTY), "path": _req(_PATH)}),
    ),
    MessageType(
        "prs.restore",
        "Re-adopt the pull requests saved for the session.",
        family=CAP_PRS, level=3,
        request=_request({"pty": _req(_PTY), "records": _req(_PR_RECORDS)}),
    ),
    MessageType(
        "cwd.settle",
        "Whether the agent has moved, as the editor rooted at `root` should see it.",
        family=CAP_INTERNAL, level=3,
        request=_request(
            {
                "pty": _req(_PTY),
                # `~`-led: the service's home (PR-3.0 item 4).
                "cwd": _null(_HOME_PATH),
                "root": _req(_PATH),
                # Judge the move now, with none of the settling (PR-2.4): a
                # move the editor queued while its follow dialog was up,
                # judged again from wherever the pane ended up.
                "judge": _BOOL,
            },
            reply={"scope": _SHORT},
        ),
    ),
    MessageType(
        "shells.follow",
        "Whether the shells beside a new chat are owed the offer to follow its worktree.",
        family=CAP_INTERNAL, level=3,
        request=_request({"pty": _req(_PTY), "armed": _req(_BOOL)}),
    ),
    MessageType(
        "finish.witness",
        "What the transcript says right now, for the finish ledger.",
        family=CAP_INTERNAL, level=3,
        request=_request(
            {"pty": _req(_PTY)},
            reply={
                "stamp": _req(Field(K_LIST, low=2, high=2, item=_i(0, COUNT_MAX))),
                "size": _req(_null(_i(0, SIZE_MAX))),
            },
        ),
    ),
    MessageType(
        "baseline.absorb",
        "Fold what runs under a pristine fresh spawn into its plumbing baseline.",
        family=CAP_INTERNAL, level=3,
        request=_request({"pty": _req(_PTY)}, reply={"capturing": _req(_BOOL)}),
    ),
    MessageType(
        "baseline.cmdlines",
        "The cmdlines running directly below the session's agent right now.",
        family=CAP_INTERNAL, level=3,
        request=_request(
            {"pty": _req(_PTY)},
            reply={"cmdlines": _req(Field(K_LIST, high=1000, item=_s(ARG_TEXT_MAX)))},
        ),
    ),
    MessageType(
        "restart.worktreeless",
        "Type the new-session command again with the worktree dropped.",
        family=CAP_INTERNAL, level=3,
        request=_request({"pty": _req(_PTY)}),
    ),
    # -- the e2e probe (D27): served only with COLLINS_DEBUG_API=1
    MessageType(
        "debug.session.get",
        "An attribute of a session, JSON-encoded (a method answers `callable`).",
        family=CAP_DEBUG, level=3,
        request=_request(
            {"pty": _req(_PTY), "name": _req(_DEBUG_NAME)},
            reply={"value": _null(_JSON), "callable": _BOOL},
        ),
    ),
    MessageType(
        "debug.session.set",
        "Set an attribute of a session.",
        family=CAP_DEBUG, level=3,
        request=_request({"pty": _req(_PTY), "name": _req(_DEBUG_NAME), "value": _req(_null(_JSON))}),
    ),
    MessageType(
        "debug.session.call",
        "Call a method of a session with JSON arguments; its result JSON-encoded.",
        family=CAP_DEBUG, level=3,
        request=_request(
            {"pty": _req(_PTY), "name": _req(_DEBUG_NAME), "args": _DEBUG_ARGS, "kwargs": _DEBUG_KWARGS},
            reply={"value": _null(_JSON)},
        ),
    ),
    MessageType(
        "debug.screen",
        "A pty's screen model, as the checks read it.",
        family=CAP_DEBUG, level=3,
        request=_request(
            {"pty": _req(_PTY)},
            reply={
                "rows": _req(Field(K_LIST, high=MAX_ROWS, item=_s(MAX_COLS * 4))),
                "cursor": _req(Field(K_LIST, low=2, high=2, item=_i(0, MAX_COLS))),
                "columns": _req(_COLS),
                "row_count": _req(_ROWS),
                "capture": _req(_TEXT),
            },
        ),
    ),
    MessageType(
        "debug.pty",
        "A pty's process facts, as the checks read them.",
        family=CAP_DEBUG, level=3,
        request=_request(
            {"pty": _req(_PTY)},
            reply={
                "child_pid": _req(_null(_i(1, PID_MAX))),
                "foreground_pgrp": _req(_null(_i(-1, PID_MAX))),
                "shell_pid": _req(_null(_i(1, PID_MAX))),
                "process_cwd": _req(_null(_PATH)),
            },
        ),
    ),
    MessageType(
        "debug.local",
        "Set whether the service treats the asking client as local (a check's stand-in for ssh).",
        family=CAP_DEBUG, level=3,
        request=_request({"local": _req(_BOOL)}),
    ),
    MessageType(
        "debug.sandbox",
        "Call a method of the service's sandbox host, its live grants, or the core.",
        family=CAP_DEBUG, level=3,
        request=_request(
            {
                "target": _req(Field(K_STR, choices=frozenset({"host", "grants", "core"}), high=8)),
                "name": _req(_DEBUG_NAME),
                "args": _DEBUG_ARGS,
                "kwargs": _DEBUG_KWARGS,
            },
            reply={"value": _null(_JSON)},
        ),
    ),
    # -- state (§3.8)
    MessageType(
        "state.set",
        "Write a [shared state key](#state-keys) (request), or a key changed (event).",
        family=FAMILY_CORE, level=1,
        request=_request({**_STATE_FIELDS, "value": _req(_null(_JSON))}),
        event=_event(SERVICE, {**_STATE_FIELDS, "value": _req(_null(_JSON))}),
    ),
    MessageType(
        "state.get",
        "Read a [shared state key](#state-keys).",
        family=FAMILY_CORE, level=1,
        request=_request(_STATE_FIELDS, reply={"value": _req(_null(_JSON))}),
    ),
    # -- the store (§3.15)
    MessageType(
        "item",
        "A session row appeared, changed or went away.",
        family=FAMILY_CORE, level=1,
        event=_event(
            SERVICE,
            {
                "session": _req(_ID),
                "removed": _BOOL,
                "project": _s(PATH_MAX),
                "cwd": _null(_PATH),
                # Where a resume of the session starts, worked out on the
                # service (`sessions.resume_cwd`'s rule: the transcript's last
                # cwd while it is a directory, else `cwd`; PR-3.0 item 3).
                "resume_cwd": _null(_PATH),
                "display_name": _NAME,
                "cli_title": _NAME,
                "subtitle": _s(256),
                "preview": _s(PREVIEW_MAX),
                "provider": _SHORT,
                "favorite": _BOOL,
                "status": _SHORT,
                "state": _SHORT,
                "busy": _BOOL,
                "unread": _BOOL,
                "syncing": _BOOL,
                "backgrounding": _BOOL,
                "can_background": _BOOL,
                # The row's conversation runs as a background agent (PR-1.12d,
                # §3.22): "running" when the agent list says so, "pending"
                # while a /bg waits for it to, "" otherwise.
                "background": _SHORT,
                # An agent pty on the service names this session (PR-1.12c,
                # §3.21): the row of a session nobody here shows is a
                # running row, and opening it attaches.
                "running": _BOOL,
                # A program runs in the foreground of one of the session's
                # panel shells while no client is attached to any of its ptys.
                # Sent where `shells-kept` is listed; the server's own word,
                # so no field of `store.flags`.
                "unseen_command": _BOOL,
                "mtime": _NUM,
                "created": _NUM,
                "size": _i(0, SIZE_MAX),
                "path": _PATH,
                "forward": _SHORT,
            },
        ),
    ),
    MessageType(
        "rows",
        "The sidebar's rows after a refresh: their order, groups and counts.",
        family=FAMILY_CORE, level=1,
        event=_event(
            SERVICE,
            {
                "rows": _req(Field(K_LIST, high=ROWS_MAX, item=_ID)),
                "groups": Field(K_LIST, high=ROWS_MAX, item=_GROUP),
                "empty": Field(K_LIST, high=ROWS_MAX, item=_EMPTY_GROUP),
                "order": Field(K_LIST, high=ROWS_MAX, item=_NAME),
                "order_changed": _BOOL,
                "show_archived": _BOOL,
                "total": _COUNT,
                "hidden": _COUNT,
                "size": _i(0, SIZE_MAX),
                "projects": Field(K_LIST, high=ROWS_MAX, item=_NAME),
                "chats": _COUNT,
            },
        ),
    ),
    MessageType(
        "put-away",
        "A session was archived: whatever it still asked of the user goes with it.",
        family=FAMILY_CORE, level=2,
        event=_event(SERVICE, {"session": _req(_ID)}),
    ),
    MessageType(
        "forgotten",
        "A session's transcript went (the archive sweep): what a client kept for it goes too.",
        family=FAMILY_CORE, level=2,
        event=_event(SERVICE, {"session": _req(_ID)}),
    ),
    MessageType(
        "store.lookup",
        "Send one session's item, archived or not (a session the client was never sent), and answer with it.",
        family=FAMILY_CORE, level=2,
        request=_request({"session": _req(_ID)}, reply={"found": _req(_BOOL), "sessions": _ITEM_RECORDS}),
    ),
    MessageType(
        "store.page-archived",
        "Send the sessions kept out of sight as items, keep them current, and answer with them. "
        "Asked again, with those that changed since.",
        family=FAMILY_CORE, level=2,
        request=_request(reply={"items": _COUNT, "sessions": _ITEM_RECORDS}),
    ),
    MessageType(
        "store.refresh",
        "Rescan the transcripts.",
        family=FAMILY_CORE, level=2,
        request=_request({"force": _BOOL}),
    ),
    MessageType(
        "store.show-archived",
        "Draw the rows kept out of sight (Show archived sessions).",
        family=FAMILY_CORE, level=2,
        request=_request({"show": _req(_BOOL)}),
    ),
    MessageType(
        "store.rename",
        "Name a session; an empty name clears the manual one.",
        family=FAMILY_CORE, level=2,
        request=_request({"session": _req(_ID), "name": _req(_NAME)}),
    ),
    MessageType(
        "store.regenerate-name",
        "Title a session again with the title model, over a manual name.",
        family=FAMILY_CORE, level=2,
        request=_request({"session": _req(_ID)}),
    ),
    MessageType(
        "store.favorite",
        "Add sessions to the favorites, or take them out.",
        family=FAMILY_CORE, level=2,
        request=_request({"sessions": _req(_SESSIONS), "favorite": _req(_BOOL)}),
    ),
    MessageType(
        "store.archive",
        "Archive sessions, or restore them; archiving ends the ones that run.",
        family=FAMILY_CORE, level=2,
        request=_request({"sessions": _req(_SESSIONS), "archived": _req(_BOOL)}),
    ),
    MessageType(
        "store.archive-project",
        "Archive a whole project, or restore it; archiving ends its running sessions.",
        family=FAMILY_CORE, level=2,
        request=_request({"project": _req(_PROJECT), "archived": _req(_BOOL)}),
    ),
    MessageType(
        "store.trash",
        "Move sessions' transcripts to the trash, each ended first; the ones that failed, with why.",
        family=FAMILY_CORE, level=2,
        request=_request(
            {"sessions": _req(_SESSIONS)},
            reply={"errors": Field(K_MAP, high=ROWS_MAX, key=_ID_RE, item=_s(ARG_TEXT_MAX))},
        ),
    ),
    MessageType(
        "store.delete",
        "Delete a session's transcript for good, the session ended first; why it failed, when it did.",
        family=FAMILY_CORE, level=2,
        request=_request({"session": _req(_ID)}, reply={"error": _s(ARG_TEXT_MAX)}),
    ),
    MessageType(
        "store.forward",
        "A session continued under a new id (a /bg fork): carry its records over.",
        family=CAP_BACKGROUND, level=3,
        request=_request({"session": _req(_ID), "to": _req(_ID)}),
    ),
    MessageType(
        "store.add-project",
        "Put a folder in the sidebar before a session has run there.",
        family=FAMILY_CORE, level=2,
        request=_request({"cwd": _req(_PATH)}),
    ),
    MessageType(
        "store.keep-projects",
        "Keep projects in the sidebar after their sessions go.",
        family=FAMILY_CORE, level=2,
        request=_request({"projects": _req(Field(K_LIST, low=1, high=ROWS_MAX, item=_PROJECT))}),
    ),
    MessageType(
        "store.forget-project",
        "Drop a kept project from the sidebar.",
        family=FAMILY_CORE, level=2,
        request=_request({"project": _req(_PROJECT)}),
    ),
    MessageType(
        "store.move-project",
        "Move a project in the sidebar order, before another or to the end.",
        family=FAMILY_CORE, level=2,
        request=_request({"project": _req(_PROJECT), "before": _null(_PROJECT)}),
    ),
    MessageType(
        "store.forget",
        "A session's transcript went: its panel history, records and box go too.",
        family=FAMILY_CORE, level=2,
        request=_request({"session": _req(_ID)}),
    ),
    MessageType(
        "store.flags",
        "What the person did at a client's screen, for a session's row: its status, unread off.",
        family=FAMILY_CORE, level=1,
        request=_request(
            {
                "session": _req(_ID),
                "status": _SHORT,
                "busy": _BOOL,
                "unread": _BOOL,
                "backgrounding": _BOOL,
                "can_background": _BOOL,
            },
            one_of=("status", "busy", "unread", "backgrounding", "can_background"),
        ),
    ),
    MessageType(
        "store.transcript-tail",
        "The links in the tail of a session's transcript, for finishing a wrapped link.",
        family=FAMILY_CORE, level=2,
        request=_request(
            {"session": _req(_ID)},
            reply={
                "links": _req(
                    Field(K_LIST, high=TRANSCRIPT_LINKS_MAX, item=_s(TRANSCRIPT_LINK_MAX, low=1))
                ),
            },
        ),
    ),
    MessageType(
        "store.transcript-export",
        "A session's transcript rendered as Markdown, for the client to save to a file of its own.",
        family=FAMILY_CORE, level=2,
        request=_request(
            {"session": _req(_ID)},
            reply={
                "text": _req(_s(TRANSCRIPT_EXPORT_MAX)),
                # Set by the transport when the text went ahead as TAG_BLOB
                # frames (CHUNKED_FIELDS): the client joins them back.
                "text_chunked": _BOOL,
                "text_bytes": _i(0, SIZE_MAX),
            },
        ),
    ),
    MessageType(
        "trust.check",
        "Whether the CLI trusts a folder already, and the folder a trust is recorded on.",
        family=FAMILY_CORE, level=2,
        request=_request({"path": _req(_PATH)}, reply={"trusted": _req(_BOOL), "root": _PATH}),
    ),
    MessageType(
        "trust.grant",
        "Record the CLI's folder trust: on the folder's root, or on a launch directory.",
        family=FAMILY_CORE, level=2,
        request=_request(
            {
                "path": _req(_PATH),
                "scope": _req(Field(K_STR, choices=frozenset({"root", "launch"}), high=8)),
            },
            reply={"written": _req(_BOOL)},
        ),
    ),
    MessageType(
        "pty",
        "A pty appeared or changed (a row of the pty table).",
        family=FAMILY_CORE, level=1,
        event=_event(
            SERVICE,
            {
                "pty": _req(_PTY),
                "kind": _req(_s(SHORT_MAX, low=1)),
                "session": _ID,
                "cwd": _PATH,
                "pid": _i(1, PID_MAX),
                "cols": _COLS,
                "rows": _ROWS,
                "sandboxed": _BOOL,
                "box": _ID,
                "active": _BOOL,
                "sized_for": _HOST,
                "reach": _REACH_SHELL,
                # A row of the pty table as the subscription carries it
                # (the snapshot, an agent's spawn, its resolve): for the
                # sidebar's running rows, never for a view of the pty
                # (PR-1.12c, §3.21).
                "table": _BOOL,
            },
        ),
    ),
    MessageType(
        "pty-exited",
        "A pty's child exited and the pty is gone; status is null when it is unknown (a keeper crash). "
        "With `table` true it is the subscription's word that an agent's row left the pty table instead: "
        "the CLI exited, the pty lives on with its shell, and status is null.",
        family=FAMILY_CORE, level=1,
        event=_event(
            SERVICE,
            {
                "pty": _req(_PTY),
                "status": _req(_null(_i(-(2**31), 2**31 - 1))),
                # The subscription's word that an agent's row left the pty
                # table (PR-1.12c), beside the one its views are sent.
                "table": _BOOL,
            },
        ),
    ),
    MessageType(
        "pr",
        "A session's linked pull requests, as prstatus records.",
        family=CAP_PRS, level=3,
        event=_event(
            SERVICE,
            {
                "session": _req(_ID),
                "prs": _req(_PR_RECORDS),
                # The URLs that joined the session's list for the first time
                # (the hub's pr-attached), in the list's order.
                "attached": Field(K_LIST, high=PRS_MAX, item=Field(K_URL)),
            },
        ),
    ),
    MessageType(
        "pr-status",
        "A pull request's fetched status, by URL (the fetch cache's entry): on a change, "
        "and in the snapshot for each one held.",
        family=CAP_PRS, level=3,
        event=_event(SERVICE, {"url": _req(Field(K_URL)), "status": _req(Field(K_JSON_OBJECT))}),
    ),
    MessageType(
        "pr.set",
        "Write a session's saved pull requests: with `base`, as a change to the list "
        "the writer started from; without it, in place of the saved list.",
        family=CAP_PRS, level=3,
        request=_request(
            {
                "session": _req(_ID),
                "prs": _req(_PR_RECORDS),
                # The URLs of the list the writer started from. With it the
                # service keeps what joined the saved list since and leaves
                # out what left it; absent, `prs` replaces the list.
                "base": Field(K_LIST, high=PRS_MAX, item=Field(K_URL)),
            }
        ),
    ),
    MessageType(
        "pr.fetch",
        "Fetch pull requests' statuses again (dropping what is cached, when asked).",
        family=CAP_PRS, level=3,
        request=_request(
            {
                "urls": _req(Field(K_LIST, low=1, high=PRS_MAX, item=Field(K_URL))),
                "invalidate": _BOOL,
            }
        ),
    ),
    MessageType(
        "pr.sweep",
        "The sidebar's sweep: fetch and discover the pull requests of sessions.",
        family=CAP_PRS, level=3,
        request=_request(
            {"targets": _req(Field(K_LIST, low=1, high=ROWS_MAX, item=_SWEEP_TARGET))},
            reply={"results": Field(K_MAP, high=ROWS_MAX, key=_ID_RE, item=_PR_RECORDS)},
        ),
    ),
    MessageType(
        "pr.detail",
        "A pull request's page: everything gh says about it.",
        family=CAP_PRS, level=3,
        request=_request(
            {"url": _req(Field(K_URL))},
            reply={"detail": Field(K_JSON_OBJECT)},
        ),
    ),
    MessageType(
        "pr.threads",
        "A pull request's review threads.",
        family=CAP_PRS, level=3,
        request=_request(
            {"url": _req(Field(K_URL))},
            reply={"threads": Field(K_LIST, high=1000, item=Field(K_JSON_OBJECT))},
        ),
    ),
    MessageType(
        "pr.blob",
        "Name the blob URL of one file of a repository at a commit (an image the Files view shows).",
        family=CAP_PRS, level=3,
        request=_request(
            {
                "repository": _req(_s(NAME_MAX, low=1)),
                "ref": _req(_s(256, low=1)),
                "path": _req(_s(PATH_MAX, low=1)),
            },
            # The blob GET's URL (`GET /api/blob?kind=pr&…`, PR-2.2), never
            # a path: the client's blobcache fetches it.
            reply={"url": _s(BLOB_URL_MAX), **_PR_ERROR},
        ),
    ),
    MessageType(
        "pr.action",
        "Run one of a pull request's actions through gh (practions.perform).",
        family=CAP_PRS, level=3,
        request=_request(
            {"pr": _req(_PR_RECORD), "key": _req(_s(SHORT_MAX, low=1))},
            reply=_PR_ERROR,
        ),
    ),
    MessageType(
        "pr.comment",
        "Comment on a pull request.",
        family=CAP_PRS, level=3,
        request=_request(
            {"pr": _req(_PR_RECORD), "body": _req(_s(TEXT_MAX, low=1))}, reply=_PR_ERROR
        ),
    ),
    MessageType(
        "pr.review",
        "Review a pull request: approve, or request changes.",
        family=CAP_PRS, level=3,
        request=_request(
            {"pr": _req(_PR_RECORD), "verdict": _req(_s(SHORT_MAX, low=1)), "body": _TEXT},
            reply=_PR_ERROR,
        ),
    ),
    MessageType(
        "pr.thread",
        "Reply in a pull request's review thread, or resolve it.",
        family=CAP_PRS, level=3,
        request=_request(
            {
                "pr": _req(_PR_RECORD),
                "thread": _req(Field(K_STR, low=1, high=200, pattern=_THREAD_RE)),
                "body": _s(TEXT_MAX, low=1),
                "resolved": _BOOL,
            },
            reply=_PR_ERROR,
            one_of=("body", "resolved"),
        ),
    ),
    # -- notifications (§3.13)
    MessageType(
        "notify",
        "A notification record, its body as msgid and args.",
        family=FAMILY_CORE, level=2,
        event=_event(
            SERVICE,
            {
                "notification": _req(_ID),
                "kind": _req(_s(SHORT_MAX, low=1)),
                "session": _SESSION_OR_EMPTY,
                "title": _NAME,
                "project": _NAME,
                "msgid": _MSGID,
                "args": _ARGS,
                "when": _req(_NUM),
                "read": _BOOL,
                "count": _i(1, COUNT_MAX),
                "url": Field(K_URL),
                "removed": _BOOL,
            },
        ),
    ),
    MessageType(
        "notify.post",
        "Add a row to the notification history (the service mints it).",
        family=FAMILY_CORE, level=2,
        request=_request(
            {
                "kind": _req(Field(K_STR, choices=POST_KINDS, high=SHORT_MAX)),
                "session": _SESSION_OR_EMPTY,
                "title": _NAME,
                "project": _NAME,
                "msgid": _req(_MSGID),
                "args": _ARGS,
                "read": _BOOL,
                "url": Field(K_URL),
                # The row's id, for a kind whose id is fixed (an update's).
                "key": _ID,
            },
            reply={"notification": _req(_ID)},
        ),
    ),
    MessageType(
        "notify.remove",
        "Drop rows from the notification history.",
        family=FAMILY_CORE, level=2,
        request=_request(
            {"ids": _req(Field(K_LIST, low=1, high=SEEN_MAX, item=_ID))},
            reply={"removed": _COUNT},
        ),
    ),
    MessageType(
        "notify.clear",
        "Drop every row of the notification history but the finished runs'.",
        family=FAMILY_CORE, level=2,
        request=_request(reply={"removed": _COUNT}),
    ),
    MessageType(
        "notify.green",
        "A finished run's row: raise it (unread) or take it down.",
        family=FAMILY_CORE, level=2,
        request=_request(
            {"session": _req(_ID), "on": _req(_BOOL), "title": _NAME, "project": _NAME},
            reply={"changed": _req(_BOOL)},
        ),
    ),
    MessageType(
        "notify.rekey",
        "File a placeholder's rows under the session it resolved to.",
        family=FAMILY_CORE, level=2,
        request=_request({"session": _req(_ID), "to": _req(_ID)}, reply={"moved": _COUNT}),
    ),
    MessageType(
        "notify.test",
        "Run a notify command as given, whether or not a client is attached.",
        family=FAMILY_CORE, level=2,
        request=_request(
            # The text in Preferences' box, not the saved setting: judged
            # `invalid` when empty or when shlex cannot split it.
            {"command": _req(_s(ARG_TEXT_MAX))},
            reply={
                # The command's exit status (negative: the signal that
                # ended it); exactly one of the two comes back.
                "status": _i(-255, 255),
                # Why it did not run or did not finish, in the service's
                # English: the OS's words, or the 10 s timeout.
                "error": _s(ARG_TEXT_MAX),
            },
        ),
    ),
    MessageType(
        "seen",
        "Notifications or a session were seen: a client says so, the service tells the rest.",
        family=FAMILY_CORE, level=2,
        request=_request(_SEEN, one_of=("ids", "session", "all")),
        event=_event(SERVICE, _SEEN, one_of=("ids", "session", "all")),
    ),
    # -- long-running operations
    MessageType(
        "job.start",
        "Start a long-running operation; its progress and outcome arrive as job events.",
        family=CAP_JOBS, level=3,
        request=_request(
            {
                "kind": _req(Field(K_STR, choices=JOB_KINDS, high=SHORT_MAX)),
                "args": Field(K_JSON_OBJECT),
            },
            reply={"job": _req(_ID)},
        ),
    ),
    MessageType(
        "job.cancel",
        "End a job early.",
        family=CAP_JOBS, level=3,
        request=_request({"job": _req(_ID)}),
    ),
    MessageType(
        "job",
        "A job's progress, or how it ended.",
        family=CAP_JOBS, level=3,
        event=_event(
            SERVICE,
            {
                "job": _req(_ID),
                "kind": _req(_s(SHORT_MAX, low=1)),
                "state": _req(_s(SHORT_MAX, low=1)),
                "msgid": _MSGID,
                "args": _ARGS,
                "result": Field(K_JSON_OBJECT),
            },
        ),
    ),
    # -- token use (§3.15)
    MessageType(
        "usage.get",
        "The plan's usage, as the usage panel shows it, or why there is none.",
        family=CAP_USAGE, level=3,
        request=_request(
            reply={
                "snapshot": Field(K_JSON_OBJECT),
                "kind": _SHORT,
                "error": _s(ARG_TEXT_MAX),
            }
        ),
    ),
    MessageType(
        "models.get",
        "The model catalog: the service's cache, fetched again when asked.",
        family=CAP_USAGE, level=3,
        request=_request(
            {"fetch": _BOOL, "refresh": _BOOL},
            reply={
                "models": Field(K_LIST, high=256, item=Field(K_JSON_OBJECT)),
                "cached": _BOOL,
                "fetched_at": _NUM,
                "failed": _BOOL,
            },
        ),
    ),
    MessageType(
        "models.defaults",
        "The CLI's default model for a directory, and its effort for a model.",
        family=CAP_USAGE, level=3,
        request=_request(
            {"cwd": _PATH, "model": _s(MODEL_MAX)},
            reply={"model": _s(MODEL_MAX), "effort": _SHORT},
        ),
    ),
    MessageType(
        "icon.save",
        "Write a generated project icon into the project.",
        family=CAP_USAGE, level=3,
        request=_request(
            {"cwd": _req(_PATH), "svg": _req(_s(TEXT_MAX, low=1))},
            reply={"path": _PATH},
        ),
    ),
    # -- session tools (§3.7)
    MessageType(
        "tool",
        "A UI-bound tool call, sent to one client: one attached to the session's pty, or for "
        "`open_in_browser` any subscribed one when none is attached.",
        family=CAP_TOOLS, level=3,
        event=_event(
            SERVICE,
            {
                "call": _req(_ID),
                "session": _SESSION_OR_EMPTY,
                "handle": _ID,
                "name": _req(_TOOL_NAME),
                "arguments": _req(Field(K_JSON_OBJECT)),
                # The service's reading of the caller: whether it runs in a
                # box (the sandbox policy is applied on it, never the
                # caller's word).
                "sandboxed": _BOOL,
            },
        ),
    ),
    MessageType(
        "tool-reply",
        "The client's answer to a tool call.",
        family=CAP_TOOLS, level=3,
        event=_event(CLIENT, {"call": _req(_ID), "ok": _req(_BOOL), "text": _req(_TEXT)}),
    ),
    MessageType(
        "diff.notes",
        "A session's notes and highlights on its diff, whole.",
        family=CAP_TOOLS, level=3,
        event=_event(SERVICE, _MARKS, one_of=("handle", "session")),
    ),
    MessageType(
        "diff.set-notes",
        "Write a session's notes and highlights on its diff, whole.",
        family=CAP_TOOLS, level=3,
        request=_request(_MARKS, one_of=("handle", "session")),
    ),
    # -- sandboxed sessions (§3.9)
    MessageType(
        "sandbox.plan",
        "The plan a sandboxed session's box was launched with.",
        family=CAP_SANDBOX, level=3,
        request=_request(_SANDBOX_TARGET, reply={"plan": _req(Field(K_JSON_OBJECT))}),
    ),
    MessageType(
        "sandbox.grants",
        "What the Sandboxed chip draws: grants, defaults, tools, staleness.",
        family=CAP_SANDBOX, level=3,
        request=_request(
            _SANDBOX_TARGET,
            reply={
                "grants": Field(K_LIST, high=GRANTS_MAX, item=_DELIVERY),
                "launched": Field(K_LIST, high=GRANTS_MAX, item=_PATH),
                "defaults": Field(K_LIST, high=GRANTS_MAX, item=_PATH),
                "tools": Field(K_MAP, high=TOOLS_MAX, key=_TOOL_RE, item=_BOOL),
                "available": Field(K_MAP, high=TOOLS_MAX, key=_TOOL_RE, item=_BOOL),
                "overridden": _BOOL,
                # Whether this machine runs sandboxed sessions at all (a
                # host): what the chip's allow and pins are offered on.
                "hosted": _BOOL,
                "stale": _BOOL,
                "can_restart": _BOOL,
            },
        ),
    ),
    MessageType(
        "sandbox.allow",
        "Allow a directory to a session's box, or make it a project default.",
        family=CAP_SANDBOX, level=3,
        request=_request(
            {
                **_SANDBOX_TARGET,
                "path": _req(_PATH),
                "scope": _req(Field(K_STR, choices=frozenset({"session", "project"}), high=8)),
            },
            # Whether the running box is being told (a `sandbox` event
            # follows with what became of it), or the grant waits for the
            # session's restart.
            reply={"live": _BOOL},
        ),
    ),
    MessageType(
        "sandbox.revoke",
        "Take a directory back from a session's box, or from the project defaults.",
        family=CAP_SANDBOX, level=3,
        request=_request(
            {
                **_SANDBOX_TARGET,
                "path": _req(_PATH),
                "scope": _req(Field(K_STR, choices=frozenset({"session", "project"}), high=8)),
            },
            reply={"live": _BOOL},
        ),
    ),
    MessageType(
        "sandbox.tools",
        "Set which session tools a sandboxed session is offered, or reset them.",
        family=CAP_SANDBOX, level=3,
        request=_request(
            {
                **_SANDBOX_TARGET,
                "tools": Field(K_MAP, low=1, high=TOOLS_MAX, key=_TOOL_RE, item=_BOOL),
                "reset": _BOOL,
            },
            reply={"tools": Field(K_MAP, high=TOOLS_MAX, key=_TOOL_RE, item=_BOOL)},
            one_of=("tools", "reset"),
        ),
    ),
    MessageType(
        "sandbox.restart",
        "Exit a sandboxed session and resume it with the current plan.",
        family=CAP_SANDBOX, level=3,
        request=_request(_SANDBOX_TARGET),
    ),
    MessageType(
        "sandbox.derive",
        "A sibling's plan, derived from a box's launched one for its directory.",
        family=CAP_SANDBOX, level=3,
        request=_request(
            {**_SANDBOX_TARGET, "cwd": _req(_PATH)},
            reply={"plan": _PATH, "box": _s(ID_MAX), "reason": _s(ARG_TEXT_MAX)},
        ),
    ),
    MessageType(
        "sandbox.drop",
        "A derived plan and its box, let go of: nothing will launch from them.",
        family=CAP_SANDBOX, level=3,
        request=_request({**_SANDBOX_TARGET, "plan": _PATH}),
    ),
    MessageType(
        "sandbox.forget",
        "A session's transcript went: its box, and what it was allowed, go too.",
        family=CAP_SANDBOX, level=3,
        request=_request(_SANDBOX_TARGET),
    ),
    MessageType(
        "sandbox",
        "A sandboxed session's grants or plan changed; a delivery for the toast; the probe's verdict.",
        family=CAP_SANDBOX, level=3,
        event=_event(
            SERVICE,
            {
                # Absent for the probe's verdict (`what`: "probe"), which is
                # about this machine, not a box.
                "box": _ID,
                "what": _SHORT,
                "reason": _s(ARG_TEXT_MAX),
                "pty": _PTY,
                "session": _ID,
                # The grant the event is about, what became of it in the
                # running box, and whether it was taken back.
                "path": _PATH,
                "delivery": _DELIVERY,
                "revoked": _BOOL,
            },
        ),
    ),
    # -- git over the API (§3.23, PR-2.1, D33)
    MessageType(
        "git.run",
        "Run one of the [git builders](#git-builders), by name and keyword args, on the service's git.",
        family=CAP_GIT, level=3,
        request=_request(
            {
                "cwd": _req(_PATH),
                "builder": _req(_BUILDER),
                "args": Field(K_JSON_OBJECT),
                # The bytes on git's stdin, as text (check-ignore's names);
                # a plan's patch travels in `git.plan`.
                "stdin": _TEXT,
                "timeout": Field(K_NUM, low=0.1, high=GIT_TIMEOUT_MAX),
                # Which environment the run gets: the service's own, one
                # with no editor (the continue runners'), or one that
                # also answers no prompt (the sidebar's pull).
                "env": Field(K_STR, choices=GIT_ENVS, high=SHORT_MAX),
            },
            reply={
                # git's exit status; null when git couldn't be run at all
                # (`unreachable`, with the reason as `stderr`). The client's
                # runner decides which statuses are ok.
                "status": _req(_null(_i(-1, COUNT_MAX))),
                "stdout": _s(GIT_OUTPUT_MAX),
                "stderr": _s(GIT_STDERR_MAX),
                "unreachable": _BOOL,
                # Set by the transport when stdout went ahead as TAG_BLOB
                # frames (CHUNKED_FIELD): the client joins them back.
                "stdout_chunked": _BOOL,
                "stdout_bytes": _i(0, SIZE_MAX),
            },
        ),
    ),
    MessageType(
        "git.info",
        "Everything gitinfo reads off a repository's .git, at once (the client's per-cwd mirror).",
        family=CAP_GIT, level=3,
        request=_request(
            {
                "cwd": _req(_PATH),
                # With `changes`, the service runs `git status` too (the
                # on-demand has_changes / change_summary; never on a tick).
                "changes": _BOOL,
                # With `state`, gitops.tree_state_signature's digest too (the
                # watch's seed, sampled by the page's read worker).
                "state": _BOOL,
                # The refs digest the client holds: the heads are sent
                # only when the service's differs.
                "known_refs": _s(64),
            },
            reply={
                # Absent fields mean "not a repository" (root null).
                "root": _req(_null(_PATH)),
                "git_dir": _null(_PATH),
                "branch": _null(_NAME),
                "default_branch": _null(_NAME),
                "github_url": _null(Field(K_URL, high=2048)),
                "index_mtime": _null(_i(0, SIZE_MAX)),
                "head": _null(_s(64)),
                "markers": Field(K_LIST, high=8, item=_s(32)),
                "operation": _null(_s(32)),
                "refs": _null(_s(64)),
                "remotes": Field(K_LIST, high=REFS_MAX, item=_NAME),
                "heads": _REFS_MAP,
                "remote_heads": _REFS_MAP,
                "changes": _null(Field(K_OBJ, fields={"staged": _req(_BOOL), "unstaged": _req(_BOOL)})),
                "state": _null(_s(64)),
            },
        ),
    ),
    MessageType(
        "git.sizes",
        "The size on disk of repository paths (the read's too-large gate for untracked and unmerged files).",
        family=CAP_GIT, level=3,
        request=_request(
            {"cwd": _req(_PATH), "paths": _req(_REPO_PATHS)},
            reply={"sizes": _req(Field(K_MAP, high=REPO_PATHS_MAX, item=_null(_i(0, SIZE_MAX))))},
        ),
    ),
    MessageType(
        "git.watch",
        "Watch a tree for this client: the page's directory monitors and its 2 s tick, on the service.",
        family=CAP_GIT, level=3,
        request=_request(
            {
                "cwd": _req(_PATH),
                # The client's name for this watch (a page's): two pages
                # on one tree are two watches, and an unwatch names one.
                # The same handle again replaces that watch.
                "handle": _req(_s(64, low=1)),
                "files": Field(K_LIST, high=REPO_PATHS_MAX, item=_s(MAX_PATH)),
                # The tree-state digest the page's read sampled: the
                # watch's first compare is against it.
                "state": _null(_s(64)),
                # False (PR-2.2): a commit, range or branch load's watch,
                # the index, HEAD and the refs on the 2 s tick alone — no
                # monitors, no state digest. Absent is true.
                "working_tree": _BOOL,
            }
        ),
    ),
    MessageType(
        "git.unwatch",
        "Stop one watch of this client's, by its handle.",
        family=CAP_GIT, level=3,
        request=_request({"handle": _req(_s(64, low=1))}),
    ),
    MessageType(
        "git-changed",
        "A watched working tree moved: the three signatures, each a short digest.",
        family=CAP_GIT, level=3,
        event=_event(
            SERVICE,
            {"cwd": _req(_PATH), "tree": _req(_s(64)), "refs": _req(_s(64)), "state": _req(_null(_s(64)))},
        ),
    ),
    MessageType(
        "git.plan",
        "Carry a gitpatch plan out on the service, refused stale when its keys moved.",
        family=CAP_GIT, level=3,
        request=_request(
            {
                "cwd": _req(_PATH),
                "load": _req(Field(K_JSON)),
                "path": _req(_s(MAX_PATH, low=1)),
                "previous_path": _null(_s(MAX_PATH)),
                "parent_target": _null(_s(256)),
                "op": _req(Field(K_STR, choices=PLAN_OPS, high=SHORT_MAX)),
                "paths": _req(_REPO_PATHS),
                "patch": _null(_TEXT),
                "three_way": _BOOL,
                # The stable keys (diffmodel.stable_key) the plan was made
                # against: every one must still be in the fresh patch.
                "keys": Field(K_LIST, high=REPO_PATHS_MAX, item=_s(1024)),
            },
            reply={
                # `ok` is the envelope's: the plan's outcome is `applied`.
                "applied": _req(_BOOL),
                "stdout": _s(GIT_STDERR_MAX),
                "stderr": _s(GIT_STDERR_MAX),
                "unreachable": _BOOL,
                "three_way": _BOOL,
                "conflicts": _BOOL,
            },
        ),
    ),
    MessageType(
        "fs.trash",
        "Move files to the trash on the service's machine. Confined to the service's roots for a client "
        "that has not proved local.",
        family=CAP_FILES, level=3,
        request=_request(
            {"paths": _req(Field(K_LIST, low=1, high=REPO_PATHS_MAX, item=_PATH))},
            reply={
                "trashed": Field(K_LIST, high=REPO_PATHS_MAX, item=_PATH),
                "removed": Field(K_LIST, high=REPO_PATHS_MAX, item=_PATH),
            },
        ),
    ),
    # -- files over the API (§3.23, PR-2.3): the editor's files
    MessageType(
        "fs.read",
        "A file's text off the service's machine, with the mtime the save that follows expects. "
        "Unconfined: any regular file, for every client.",
        family=CAP_FILES, level=3,
        request=_request(
            {
                "path": _req(_PATH),
                # Refused `refused` over this many bytes (FILE_TEXT_MAX when
                # left out).
                "max": _i(1, FILE_TEXT_MAX),
            },
            reply={
                # Empty for a binary file (`binary`: a NUL in its first 8 KiB).
                "text": _req(_FILE_TEXT),
                "encoding": _req(_ENCODING),
                "mtime": _req(_MTIME),
                "size": _req(_i(0, SIZE_MAX)),
                "binary": _req(_BOOL),
                # Set by the transport when the text went ahead as TAG_BLOB
                # frames (CHUNKED_FIELDS): the client joins them back.
                "text_chunked": _BOOL,
                "text_bytes": _i(0, SIZE_MAX),
            },
        ),
    ),
    MessageType(
        "fs.write",
        "Write a file's text on the service's machine, refused stale when its mtime moved. Confined to the "
        "service's roots for a client that has not proved local.",
        family=CAP_FILES, level=3,
        request=_request(
            {
                "path": _req(_PATH),
                "text": _req(_FILE_TEXT),
                # The mtime the client's last read or write of the file
                # answered: a file whose mtime differs now is refused
                # `stale` and left as it is. Null writes regardless (the
                # Overwrite the user confirmed, or a file that is new).
                "expect_mtime": _req(_null(_MTIME)),
                # How the text is written back: the read's encoding; UTF-8
                # when left out, and when latin-1 cannot carry the text.
                "encoding": _ENCODING,
                # Set by the transport when the text went ahead as TAG_BLOB
                # frames (CHUNKED_FIELDS): the service joins them back.
                "text_chunked": _BOOL,
                "text_bytes": _i(0, SIZE_MAX),
            },
            reply={"mtime": _req(_MTIME), "size": _req(_i(0, SIZE_MAX)), "encoding": _req(_ENCODING)},
        ),
    ),
    MessageType(
        "fs.watch",
        "Watch a file (file-changed) or a directory's entries (dir-changed) for this client, on the "
        "service. A file watch is unconfined; a directory watch is confined to the service's roots for "
        "a client that has not proved local.",
        family=CAP_FILES, level=3,
        request=_request(
            {
                "path": _req(_PATH),
                "kind": _req(Field(K_STR, choices=WATCH_KINDS, high=SHORT_MAX)),
                # The client's name for the watch: what `file-changed`
                # carries back and what `fs.unwatch` names. A handle
                # watched again replaces its earlier watch.
                "handle": _req(_HANDLE),
                # The mtime the client's last read or write of the file
                # answered: the watch's first stat (on a thread) is
                # compared against it, and a file that differs already is
                # one `file-changed` at once (a change between the read
                # and the watch, or while the client was disconnected).
                # Null seeds the watch from the file as it is.
                "mtime": _null(_MTIME),
            }
        ),
    ),
    MessageType(
        "fs.unwatch",
        "Stop a watch of this client's, by its handle. Confined to the service's roots for a client that "
        "has not proved local.",
        family=CAP_FILES, level=3,
        request=_request({"handle": _req(_HANDLE)}),
    ),
    MessageType(
        "file-changed",
        "A watched file moved: its stat now (null when gone), debounced 300 ms on the service.",
        family=CAP_FILES, level=3,
        event=_event(
            SERVICE,
            {
                "handle": _req(_HANDLE),
                "path": _req(_PATH),
                "mtime": _req(_null(_MTIME)),
                "size": _req(_null(_i(0, SIZE_MAX))),
                "gone": _req(_BOOL),
            },
        ),
    ),
    MessageType(
        "dir-changed",
        "Something changed in a watched directory, debounced 300 ms on the service: list it again.",
        family=CAP_FILES, level=3,
        event=_event(SERVICE, {"handle": _req(_HANDLE), "path": _req(_PATH)}),
    ),
    # -- the tree, quick open and roots (§3.23, PR-2.4)
    MessageType(
        "fs.stat",
        "What is at a path on the service's machine, whether it is inside a root, and whether a folder is "
        "empty. Any path, for any client.",
        family=CAP_FILES, level=3,
        request=_request(
            {
                # `~`-led paths are the service's home's (PR-3.0 item 4).
                "path": _req(_HOME_PATH),
                # `inside` is of this root (the asking editor's) when given,
                # else of every root the service knows (`files.roots`).
                "root": _PATH,
                # Ask whether a folder is empty (the reply's `empty`): a
                # read of the folder that no other stat pays for.
                "check_empty": _BOOL,
            },
            reply={
                "kind": _req(Field(K_STR, choices=FS_STAT_KINDS, high=SHORT_MAX)),
                "size": _req(_null(_i(0, SIZE_MAX))),  # a file's; null for anything else
                "mtime": _req(_null(_MTIME)),  # null when nothing (or a dangling link) is there
                # The path resolves (through its symlinks) inside the root.
                "inside": _req(_BOOL),
                # Only when the request set `check_empty`, and a folder's
                # alone: true when it holds no entry at all, dotted names
                # counted. Absent for anything that is no folder, for a
                # folder that cannot be read, and from an older service.
                "empty": _BOOL,
                # The path stat'ed: the request's, a `~` expanded with the
                # service's home (PR-3.0 item 4).
                "path": _PATH,
            },
        ),
    ),
    MessageType(
        "fs.list",
        "A directory's entries in the tree's order, with the ignored names marked. Confined to the "
        "service's roots for a client that has not proved local.",
        family=CAP_FILES, level=3,
        request=_request(
            {
                "path": _req(_PATH),
                # Dotfiles listed too (the editor_show_hidden_files setting).
                "hidden": _req(_BOOL),
                # The tree's root: the path must resolve inside it, and a
                # symlink resolving outside it is not listed.
                "root": _req(_PATH),
            },
            reply={
                "entries": _req(Field(K_LIST, high=FS_LIST_MAX, item=_FS_ENTRY)),
                "truncated": _req(_BOOL),
                # Set by the transport when the entries went ahead as
                # TAG_BLOB frames (CHUNKED_JSON_FIELDS).
                "entries_chunked": _BOOL,
                "entries_bytes": _i(0, SIZE_MAX),
            },
        ),
    ),
    MessageType(
        "fs.walk",
        "Every file under a root, relative and breadth-first, for quick open. Confined to the service's "
        "roots for a client that has not proved local.",
        family=CAP_FILES, level=3,
        request=_request(
            {"root": _req(_PATH), "hidden": _req(_BOOL)},
            reply={
                "paths": _req(Field(K_LIST, high=FS_WALK_MAX, item=_s(PATH_MAX, low=1))),
                "truncated": _req(_BOOL),
                "paths_chunked": _BOOL,
                "paths_bytes": _i(0, SIZE_MAX),
            },
        ),
    ),
    # -- file operations (§3.23, PR-2.5)
    MessageType(
        "fs.rename",
        "Rename a file or folder in place on the service's machine, never over anything. Confined to the "
        "service's roots for a client that has not proved local.",
        family=CAP_FILES, level=3,
        request=_request(
            {
                "path": _req(_PATH),
                # The new path: the same directory's (a rename never moves
                # things elsewhere; a paste of a cut does). A target that is
                # there already is refused `refused` with reason `exists`.
                "target": _req(_PATH),
                # The editor's root both paths must resolve inside.
                "root": _req(_PATH),
            },
            reply={
                # The renamed file's mtime after the rename (a rename keeps
                # the inode's, but an editor holding the file open takes
                # what the service answers); null for a folder.
                "mtime": _req(_null(_MTIME)),
            },
        ),
    ),
    MessageType(
        "fs.paste",
        "Copy (or move, for a cut) files into a folder on the service's machine, never over anything. "
        "Confined to the service's roots for a client that has not proved local.",
        family=CAP_FILES, level=3,
        request=_request(
            {
                "entries": _req(Field(K_LIST, low=1, high=FS_PASTE_MAX, item=_PATH)),
                # The folder they land in: inside `root`.
                "target": _req(_PATH),
                # A cut: the entries are moved, not copied.
                "cut": _req(_BOOL),
                "root": _req(_PATH),
            },
            reply={
                # One per entry, in the request's order: where it landed (and
                # the landed file's mtime), or why not.
                "results": _req(Field(K_LIST, high=FS_PASTE_MAX, item=_FS_PASTE_RESULT)),
                # Set by the transport when the results went ahead as
                # TAG_BLOB frames (CHUNKED_JSON_FIELDS).
                "results_chunked": _BOOL,
                "results_bytes": _i(0, SIZE_MAX),
            },
        ),
    ),
    MessageType(
        "fs.mkdir",
        "Make one folder on the service's machine, inside a root, never over anything. Confined to the "
        "service's roots for a client that has not proved local.",
        family=CAP_FILES, level=3,
        request=_request({"path": _req(_PATH), "root": _req(_PATH)}),
    ),
    MessageType(
        "fs.names",
        "The non-directory names in a root, for the bare root-name links. Confined to the service's roots "
        "for a client that has not proved local.",
        family=CAP_FILES, level=3,
        request=_request(
            {"root": _req(_PATH)},
            reply={
                "names": _req(Field(K_LIST, high=FS_NAMES_MAX, item=_s(FS_NAME_MAX, low=1))),
                "truncated": _req(_BOOL),
                # Set by the transport when the names went ahead as
                # TAG_BLOB frames (CHUNKED_JSON_FIELDS).
                "names_chunked": _BOOL,
                "names_bytes": _i(0, SIZE_MAX),
            },
        ),
    ),
    # -- the path picker's two (§3.23, §3.24; PR-3.2, D60): unconfined, on
    # `fs.stat`'s ground, and never a field that unconfines a confined one
    MessageType(
        "fs.dirs",
        "A folder's subfolders on the service's machine, anywhere: the path picker's listing. Unconfined: "
        "the whole filesystem, for every client.",
        family=CAP_FILES, level=3,
        request=_request(
            {
                # `~`-led paths are the service's home's, as `fs.stat`'s.
                "path": _req(_HOME_PATH),
                # Dotted names listed too (the picker's Show hidden).
                "hidden": _req(_BOOL),
            },
            reply={
                # The folder listed: `~` expanded and normalised, never
                # resolved through its links.
                "path": _req(_PATH),
                "entries": _req(Field(K_LIST, high=FS_LIST_MAX, item=_FS_DIR_ENTRY)),
                "truncated": _req(_BOOL),
                # Set by the transport when the entries went ahead as
                # TAG_BLOB frames (CHUNKED_JSON_FIELDS).
                "entries_chunked": _BOOL,
                "entries_bytes": _i(0, SIZE_MAX),
            },
        ),
    ),
    MessageType(
        "fs.newdir",
        "Make one folder on the service's machine under any folder that is there: the picker's New folder. "
        "Unconfined: the whole filesystem, for every client.",
        family=CAP_FILES, level=3,
        request=_request(
            {"path": _req(_HOME_PATH)},
            # The folder made: `~` expanded and normalised.
            reply={"path": _req(_PATH)},
        ),
    ),
    # -- session environment
    MessageType(
        "env.get",
        "A session's own variables, and the port that is `{port}` in them.",
        family=CAP_ENV, level=3,
        request=_request(
            {"session": _req(_ID)},
            reply={
                "lines": _req(Field(K_LIST, high=ENV_LINES_MAX, item=_s(ENV_LINE_MAX))),
                # 0 while the session has been given none.
                "port": _req(_i(0, 65535)),
            },
        ),
    ),
    MessageType(
        "env.set",
        "Replace a session's own variables. New terminals start with them, and the agent at its next start.",
        family=CAP_ENV, level=3,
        request=_request(
            {
                "session": _req(_ID),
                "lines": _req(Field(K_LIST, high=ENV_LINES_MAX, item=_s(ENV_LINE_MAX))),
            },
            reply={
                "lines": _req(Field(K_LIST, high=ENV_LINES_MAX, item=_s(ENV_LINE_MAX))),
                # The lines that were not kept, a long one cut short.
                "dropped": _req(Field(K_LIST, high=ENV_LINES_MAX, item=_s(ENV_DROPPED_MAX))),
            },
        ),
    ),
    # -- client reach
    MessageType(
        # An offer is per client and per agent pty, for any live one: the
        # client need not be attached to it. It stands until it says neither
        # kind, the client's primary closes, or the pty exits; a detach
        # forgets nothing.
        "reach.offer",
        "What this client will serve for a session: its network, its machine.",
        family=CAP_REACH, level=3,
        event=_event(
            CLIENT,
            {
                "pty": _req(_PTY),
                "net": _req(_BOOL),
                # Loosely held on purpose (`_REACH_OFFERED`): the networks
                # are picked out by the server, the rest dropped.
                "routes": _REACH_OFFERED,
                "exec": _req(_BOOL),
            },
        ),
    ),
    MessageType(
        # Sent to the clients attached to the pty and to those holding an
        # offer for it, whole at an attach and at an unattached client's
        # first offer.
        "reach",
        "A session's client access: whether it can route, who serves it, what is open.",
        family=CAP_REACH, level=3,
        event=_event(
            SERVICE,
            {
                "pty": _req(_PTY),
                "session": _ID,
                # Whether the session was launched able to route, and when
                # not, why: "" (it is), "off", "starting" (it is on its way:
                # `ready`, "failed", or "off" as the agent leaves, follows),
                # "unavailable" or "failed".
                "ready": _BOOL,
                "reason": _SHORT,
                # Whether a client serves each kind now, the serving
                # client's `device` (the network's when both are served)
                # and the subnets the network's serving client offered.
                "net": _BOOL,
                "exec": _BOOL,
                "device": _HOST,
                "routes": _REACH_ROUTES,
                # Live streams, and how many of them are commands.
                "streams": _COUNT,
                "commands": _COUNT,
                # The first event of a session that another session's
                # `start_session` made: that session's agent pty. Such an
                # event goes to the clients holding an offer for the parent
                # too; no later one carries it.
                "parent": _PTY,
            },
        ),
    ),
    MessageType(
        "reach.restart",
        "Exit a session and resume it able (or no longer able) to route to a client's network.",
        family=CAP_REACH, level=3,
        request=_request({"pty": _req(_PTY), "ready": _req(_BOOL)}),
    ),
    MessageType(
        "reach.open",
        "Dial this address, or run this command, and join it to the stream.",
        family=CAP_REACH, level=3,
        event=_event(
            SERVICE,
            {
                "stream": _req(_STREAM),
                "pty": _req(_PTY),
                "kind": _req(Field(K_STR, choices=REACH_KINDS, high=8)),
                # A `tcp` stream's destination.
                "host": _REACH_HOST,
                "port": _i(1, 65535),
                # An `exec` stream's command.
                "argv": _REACH_ARGV,
            },
        ),
    ),
    MessageType(
        "reach.result",
        "The client's answer to a stream.",
        family=CAP_REACH, level=3,
        event=_event(CLIENT, {"stream": _req(_STREAM), "ok": _req(_BOOL), "reason": _SHORT}),
    ),
    MessageType(
        "reach.credit",
        "The receiver took this many bytes.",
        family=CAP_REACH, level=3,
        event=_event(EITHER, {"stream": _req(_STREAM), "bytes": _req(_i(1, U32_MAX))}),
    ),
    MessageType(
        "reach.close",
        "The stream is over.",
        family=CAP_REACH, level=3,
        event=_event(EITHER, {"stream": _req(_STREAM), "reason": _SHORT, "code": _i(0, U8_MAX)}),
    ),
    # -- the service itself (§3.10)
    MessageType(
        "service.restart",
        "Restart the service: now, or once no session is busy; or call a waiting restart off.",
        family=CAP_INTERNAL, level=3,
        request=_request(
            {"when": _req(Field(K_STR, choices=frozenset({"now", "idle", "cancel"}), high=8))},
        ),
    ),
    MessageType(
        "service.status",
        "What the service is running.",
        family=FAMILY_CORE, level=0,
        request=_request(
            reply={
                "version": _req(_s(VERSION_MAX, low=1)),
                "protocol": _req(_i(0, 65535)),
                "ptys": _COUNT,
                "busy": _COUNT,
                "clients": _COUNT,
                "started": _NUM,
                # The sandbox probe's verdict: "" when a box can be built here
                # (absent until the probe has run), and the live grants'
                # (sandboxgrants.GrantMounts.capable: "" when a directory
                # allowed while a session runs reaches it at once, else why
                # not; absent where the service runs no live grants).
                "sandbox": _s(ARG_TEXT_MAX),
                "live": _s(ARG_TEXT_MAX),
                "pid": _i(1, PID_MAX),
                # Whether the service's gh is there to be used (ghsetup's
                # word: "ready", "missing", "logged-out"); absent until the
                # service has asked (PR-1.12d).
                "gh": _SHORT,
                # The keeper's pid (PR-3.6, §3.10 item 2): present when a
                # keeper holds the ptys, so a restart of the service keeps
                # every session running; absent when a restart ends them.
                # `unkept`: the agent ptys forked while the keeper was away,
                # which a restart still ends and resumes. `keeper_mismatch`:
                # a keeper of another protocol holds that many ptys and the
                # service runs without one (stop it to go on with a keeper).
                "keeper": _i(1, PID_MAX),
                "unkept": _COUNT,
                "keeper_mismatch": _COUNT,
                # `keeper_unread`: a keeper exists that the service could not
                # read or speak to at start, so nothing was adopted and the
                # pty table's rows wait; `keeper_held` how many sessions those
                # rows name (each refused a second spawn meanwhile).
                "keeper_unread": _BOOL,
                "keeper_held": _COUNT,
                # Where the service's `claude` lookup lands ("" when it
                # finds none): what the welcome gate asks (welcomegate).
                # Absent from an older service, which the client reads as
                # found, so nothing asks.
                "cli": _CLI_PATH,
                # The service's home folder (`Path.home()` on its machine):
                # what a client abbreviates the service's paths with and
                # where a shell row with no cwd starts (PR-3.0 item 3).
                "home": _PATH,
                # When the service starts by itself: one of AUTOSTARTS, absent
                # where that can't be told.
                "autostart": _SHORT,
                # Whether a session can be launched able to route to a
                # client's network on this machine (the `reach` family):
                # "available", or the reason it is not.
                "reach": _s(ARG_TEXT_MAX),
            }
        ),
    ),
    MessageType(
        "cli.check",
        "The service's claude CLI: where it is, where it might be, and a path's verdict.",
        family=CAP_INTERNAL, level=3,
        request=_request(
            # A path as the user typed it (unexpanded: "~/.local/bin/claude"
            # is the usual answer), judged on the service's machine.
            {"path": _CLI_PATH},
            reply={
                # Where the service's `claude` lookup lands now, "" for none.
                "found": _req(_CLI_PATH),
                # clisetup.detect's pre-fill, when no path was asked about.
                "detected": _CLI_PATH,
                # clisetup.validate's verdict on *path*, when one was.
                "status": Field(K_STR, choices=CLI_STATUSES, high=SHORT_MAX),
            },
        ),
    ),
    # -- the web interface
    MessageType(
        "web.status",
        "Whether the server's pages for a phone's browser are being served, where, and with which "
        "certificate.",
        family=CAP_WEB, level=3,
        request=_request(
            reply={
                # Whether it is switched on (the setting `web_enabled`), and
                # whether it is listening now.
                "enabled": _req(_BOOL),
                "listening": _req(_BOOL),
                # The address to open in a browser; "" when not listening.
                "url": _req(_s(PATH_MAX)),
                # What is wrong, one of `WEB_PROBLEMS`, "" for nothing.
                # `detail` is the system's own words on it, "" for none.
                "problem": _req(_SHORT),
                "detail": _req(_s(ARG_TEXT_MAX)),
                # The certificate a phone has to trust, which signed the one it
                # serves: its SHA-256 fingerprint as a phone shows it (pairs of
                # upper-case hex digits with colons), and when it expires. "" and 0 before there is one.
                "cert_sha256": _req(_s(WEB_FINGERPRINT_MAX)),
                "cert_expires": _req(_NUM),
                # Only when this certificate took another's place, so that
                # every phone has to trust it again: when that was, 0 where
                # it is not known.
                "cert_replaced": _NUM,
                # The phones that are paired, each with the address it was
                # paired from and when it was paired and last seen (to within
                # an hour).
                "devices": _req(Field(K_LIST, high=WEB_DEVICES_MAX, item=_WEB_DEVICE)),
                # Whether a phone that was unpaired is not yet so on the
                # server's disk: it is out, and the server tries again.
                "devices_unsaved": _req(_BOOL),
            }
        ),
    ),
    MessageType(
        "web.pair",
        "A code that pairs one phone's browser with the server's pages.",
        family=CAP_WEB, level=3,
        request=_request(
            reply={
                # The code, as a person types it: `XXXX-XXXX`, digits and
                # upper-case letters. Good once, and until `expires`.
                "code": _req(_s(WEB_CODE_MAX, low=1)),
                # The address that carries the code to the pairing page, and
                # the same as a QR code: a string per row of modules, "1" a
                # dark one and "0" a light one, the light border included.
                "url": _req(_s(PATH_MAX, low=1)),
                "qr": _req(Field(K_LIST, low=1, high=WEB_QR_MAX, item=_s(WEB_QR_MAX, low=1))),
                "expires": _req(_NUM),
                # The seconds for which no code is taken, because too many
                # wrong ones were tried; 0 normally. The code's own time runs
                # meanwhile.
                "paused": _req(_i(0, COUNT_MAX)),
            }
        ),
    ),
    MessageType(
        "web.revoke",
        "Unpair a phone, or every phone.",
        family=CAP_WEB, level=3,
        request=_request(
            # The `id` of one of `web.status`'s `devices`, or `all`.
            {"device": _req(_ID)},
            # How many were unpaired.
            reply={"revoked": _req(_COUNT)},
        ),
    ),
    MessageType(
        "web.renew-cert",
        "Make another certificate for the same address, which every phone has to trust again.",
        family=CAP_WEB, level=3,
        request=_request(),
    ),
)

TYPES: Mapping[str, MessageType] = {entry.name: entry for entry in _TABLE}

# ---- what the table's free fields name ----------------------------------------
#
# `git.run` names a builder, `state.get` and `state.set` a key, and those
# fields are free strings on the wire. These tables say what they may name, for
# the reference; tests/test_api_reference.py holds each to the code that serves
# it, so a new builder, key or setting fails there until it is listed here.


@dataclass(frozen=True)
class GitBuilder:
    """One `git.run` builder: its keyword arguments (``name: type``, with
    ``name?: type`` for an optional one) and what it runs."""

    args: tuple[str, ...]
    runs: str


GIT_BUILDERS: Mapping[str, GitBuilder] = {
    # The index and commits.
    "commit_argv": GitBuilder(("summary: string", "body?: string"), "`commit -q -m <summary> [-m <body>]`"),
    "fixup_argv": GitBuilder(
        ("sha: string",), "`commit -q -m \"fixup! <sha>\"`: the index as a fixup of a commit",
    ),
    "stage_all_argv": GitBuilder((), "`add -A`"),
    "unstage_all_argv": GitBuilder((), "`reset -q`"),
    "add_paths_argv": GitBuilder(("paths: list of string",), "`add -A -- <paths>`"),
    "reset_paths_argv": GitBuilder(("paths: list of string",), "`reset -q -- <paths>`"),
    "remove_paths_argv": GitBuilder(("paths: list of string",), "`rm -q -- <paths>`"),
    "checkout_paths_argv": GitBuilder(("paths: list of string",), "`checkout -q -- <paths>`"),
    "checkout_side_argv": GitBuilder(
        ("side: string", "paths: list of string"),
        "`checkout -q --<side> -- <paths>`, with `side` `ours` or `theirs`",
    ),
    "checkout_branch_argv": GitBuilder(("branch: string",), "`checkout <branch>`"),
    "pull_argv": GitBuilder((), "`pull --no-edit`"),
    "apply_argv": GitBuilder(
        ("cached: boolean", "reverse: boolean", "three_way?: boolean"),
        "`apply --recount --unidiff-zero [--cached] [--reverse] [--3way] -`, the patch in `stdin`",
    ),
    "revert_argv": GitBuilder(
        ("sha: string", "commit: boolean"),
        "`revert --no-edit <sha>` when `commit` is true, else `revert --no-commit <sha>`",
    ),
    "revert_quit_argv": GitBuilder((), "`revert --quit`"),
    "continue_argv": GitBuilder(
        ("kind: string",),
        "`<kind> --continue`, with `kind` one of `rebase`, `am`, `merge`, `cherry-pick`, `revert`",
    ),
    "abort_argv": GitBuilder(("kind: string",), "`<kind> --abort`, the same kinds"),
    # Reading history.
    "log_argv": GitBuilder(
        ("range_args: list of string", "limit: integer"),
        "`log --no-decorate --format=%H%x00%h%x00%s%x1e -n <limit> <range_args> --`",
    ),
    "unpushed_argv": GitBuilder((), "`rev-list HEAD --not --remotes --`"),
    "stack_walk_argv": GitBuilder(
        ("lower: string or null", "upper: string", "limit: integer"),
        "`rev-list --topo-order -n <limit> <lower>..<upper> --`",
    ),
    "commit_subject_argv": GitBuilder(("ref: string",), "`log -1 --format=%s <ref>^{commit} --`"),
    "commit_message_argv": GitBuilder(
        ("ref: string",), "`log -1 --format=%H%x00%an%x00%aI%x00%s%x00%b <ref>^{commit} --`"
    ),
    "resolve_commit_argv": GitBuilder(("ref: string",), "`rev-parse --verify --quiet <ref>^{commit}`"),
    "rev_parse_argv": GitBuilder(("rev: string",), "`rev-parse --verify --quiet <rev>`"),
    "head_abbrev_argv": GitBuilder((), "`rev-parse --short HEAD`"),
    "merge_base_argv": GitBuilder(("a: string", "b: string"), "`merge-base <a> <b>`"),
    "branch_tips_argv": GitBuilder((), "`for-each-ref --format=%(objectname) %(refname:short) refs/heads`"),
    "has_remote_tracking_argv": GitBuilder(
        (), "`for-each-ref --count=1 --format=%(refname) refs/remotes/`"
    ),
    # Reading the working tree.
    "status_argv": GitBuilder((), "`--no-optional-locks status --porcelain=v2 -z --untracked-files=all`"),
    "status_porcelain_argv": GitBuilder((), "`--no-optional-locks status --porcelain`"),
    "staged_paths_argv": GitBuilder((), "`diff --cached --name-only -z`"),
    "unmerged_stages_argv": GitBuilder(("path: string",), "`ls-files -u -z -- <path>`"),
    "check_ignore_argv": GitBuilder(
        (), "`--no-optional-locks check-ignore -z --stdin`, the paths in `stdin`",
    ),
    # Reading diffs. A load is what the Git builders section of the reference says.
    "diff_argv": GitBuilder(
        (
            "load: load",
            "parent_target?: string",
            "untracked?: boolean",
            "pathspecs?: list of string",
            "excludes?: list of string",
        ),
        "`diff --no-ext-diff --find-renames --no-color <revisions> -- <paths>` for the load, or "
        "`show_argv`'s "
        "command for a commit. `untracked` changes nothing here",
    ),
    "numstat_argv": GitBuilder(
        ("load: load", "parent_target?: string", "pathspecs?: list of string"),
        "The same load with `--numstat -z`",
    ),
    "show_argv": GitBuilder(
        ("ref: string", "pathspecs?: list of string", "excludes?: list of string"),
        "`show --format= --no-ext-diff --find-renames --no-color <ref> -- <paths>`",
    ),
    "untracked_diff_argv": GitBuilder(
        ("path: string",),
        "`diff --no-color --no-ext-diff --no-index -- /dev/null <path>`: a new file as a diff",
    ),
    "conflict_diff_argv": GitBuilder(
        ("paths: list of string",), "`diff --no-ext-diff --find-renames --no-color --ours -- <paths>`"
    ),
    "file_at_argv": GitBuilder(
        ("ref: string", "path: string"), "`show <ref>:<path>`; an empty `ref` is the index",
    ),
}


@dataclass(frozen=True)
class StateKey:
    """One shared state key: its form, whether a client may write it, and
    what it holds."""

    form: str  # "map", "set", "list" or "scalar"
    writable: bool
    summary: str


STATE_KEYS: Mapping[str, StateKey] = {
    "service_id": StateKey("scalar", False, "This service's id, as the hello reply names it."),
    "names": StateKey("map", True, "Session id to the name a person gave it."),
    "generated_names": StateKey("map", True, "Session id to its generated title."),
    "cli_titles": StateKey("map", True, "Session id to the title the CLI gave it."),
    "emojis": StateKey("map", True, "Session id to its tab emoji."),
    "favorites": StateKey("set", True, "The favorite sessions' ids."),
    "archived": StateKey("set", True, "The archived sessions' ids. `store.archive` is the way to change it."),
    "archived_at": StateKey("map", True, "Session id to when it was archived, in seconds."),
    "archived_projects": StateKey("set", True, "The archived projects."),
    "project_worktree": StateKey("map", True, "Project to whether its new sessions start in a worktree."),
    "project_sandbox": StateKey("map", True, "Project to whether its new sessions start sandboxed."),
    "sandboxed_sessions": StateKey("map", True, "Session id to its sandbox's box id."),
    "sandbox_grants": StateKey(
        "map", True, "Box id to its directory grants. Use `sandbox.allow` and `sandbox.revoke`.",
    ),
    "sandbox_project_grants": StateKey("map", True, "Project to the grants its new sessions start with."),
    "sandbox_tools": StateKey("map", True, "Box id to the session tools it is offered. Use `sandbox.tools`."),
    "reach_sessions": StateKey(
        "map", False, "Session id to whether it launches able to route to a client's network.",
    ),
    "session_envs": StateKey(
        "map", False, "Session id to the lines of its own variables. Use `env.set`.",
    ),
    "project_order": StateKey(
        "list", True, "The projects in sidebar order. `store.move-project` is the way to change it.",
    ),
    "virtual_projects": StateKey("map", True, "Project name to its folder, for one kept with no sessions."),
    "expanded_groups": StateKey(
        "set", False, "Sidebar groups once open. No longer written; a device keeps its own.",
    ),
    "session_prs": StateKey("map", True, "Session id to its pull request records."),
    "session_attachments": StateKey("map", True, "Session id to its attachment records."),
    "session_drafts": StateKey("map", True, "Session id to its unsent prompt."),
    "new_chat_drafts": StateKey(
        "map",
        True,
        "Draft id to a new chat not started yet. A record's `web: true` marks text written from the web "
        "interface that no client has shown.",
    ),
    "process_baselines": StateKey(
        "map", True, "Session id to the processes that don't count as it being busy.",
    ),
    "session_forwards": StateKey("map", True, "A session id to the id it continued under."),
    "pending_detaches": StateKey("map", True, "Session id to a background handoff still to be replayed."),
    "resume_on_start": StateKey(
        "list", False, "The sessions the last stop ended, for want of a keeper to leave them to.",
    ),
    "ptys": StateKey("map", False, "The pty table, by app id."),
    "pty_next_id": StateKey("map", False, "The next pty id, by app id."),
    "inflight_copies": StateKey("list", False, "The tree copies `fs.paste` has in flight."),
    "service_runs": StateKey("map", False, "The service's last run, by app id."),
    "interruptions": StateKey(
        "map", False, "The sessions that a crash, a reboot or a kill interrupted, by app id.",
    ),
    "auto_resumed": StateKey("map", False, "Session id to when the service last resumed it by itself."),
    "notifications": StateKey("list", False, "The notification history. Use the `notify.*` requests."),
    "diff_notes": StateKey("map", False, "Session id to the marks on its diff. Use `diff.set-notes`."),
    "pending_diffs": StateKey("map", False, "Session id to a `show_diff` asked for with nobody attached."),
    "settings": StateKey("map", True, "The service's settings, written one entry at a time (below)."),
}

# The session tools, each with two settings: `mcp_tool_<tool>` (offered at all)
# and `sandbox_tool_<tool>` (offered to a sandboxed session by default).
SESSION_TOOLS: tuple[str, ...] = (
    "set_session_title",
    "open_in_editor",
    "show_diff",
    "diff_context",
    "annotate_diff",
    "highlight_diff",
    "clear_diff_marks",
    "show_image",
    "notify_user",
    "attach_pr",
    "start_session",
    "read_terminal",
    "run_in_terminal",
    "open_in_browser",
    "client_access",
)


@dataclass(frozen=True)
class ServiceSetting:
    """One entry of the `settings` key: the JSON type its value must have,
    and what it does."""

    kind: str  # "boolean", "integer", "string" or "list" (of strings)
    summary: str


SERVICE_SETTINGS: Mapping[str, ServiceSetting] = {
    "claude_cli_path": ServiceSetting("string", "Where the CLI is when the service's `PATH` doesn't say."),
    "notify_command": ServiceSetting(
        "string", "A command run for a notification when no client is attached, "
        "and always for sessions left stopped, or not told to go on, because they kept going down.",
    ),
    "notify_finish_delay": ServiceSetting(
        "integer", "Seconds a finished session stands idle before its notification command runs.",
    ),
    "title_model": ServiceSetting(
        "string", "The `--model` for generated session titles; empty is automatic.",
    ),
    "icon_model": ServiceSetting("string", "The `--model` for generated project icons; empty is automatic."),
    "auto_renew_login": ServiceSetting("boolean", "Repair an expired CLI login with one headless run."),
    "resume_interrupted_sessions": ServiceSetting(
        "string",
        "What becomes of the sessions a crash or a reboot took: `off` leaves them stopped, `reopen` and "
        "`continue` resume them, and `continue` also sends those that were at work, or waiting on "
        "background work, a message to go on, which spends tokens with nobody watching.",
    ),
    "worktree_new_sessions": ServiceSetting("boolean", "Start new sessions in a git worktree."),
    "clone_directory": ServiceSetting("string", "Where a cloned repository goes by default."),
    "sandbox_new_sessions": ServiceSetting("boolean", "Start new sessions sandboxed."),
    "sandbox_bypass_permissions": ServiceSetting(
        "boolean", "Sandboxed sessions default to bypassing permissions.",
    ),
    "sandbox_share_gh": ServiceSetting("boolean", "Share the GitHub CLI login with sandboxed sessions."),
    "sandbox_share_ssh": ServiceSetting("boolean", "Share the ssh agent with sandboxed sessions."),
    "sandbox_settings_editable": ServiceSetting(
        "boolean", "Let sandboxed sessions write the CLI's settings.",
    ),
    "reach_new_sessions": ServiceSetting(
        "boolean", "Start new sessions able to route to a client's network.",
    ),
    "reach_exec": ServiceSetting("boolean", "Let a client offer its machine to a session for commands."),
    "session_env": ServiceSetting("list", "Variables every session starts with."),
    "reach_session_env": ServiceSetting(
        "list", "Variables a session able to route to a client's network starts with.",
    ),
    "web_enabled": ServiceSetting("boolean", "Serve the web interface."),
    "web_bind": ServiceSetting(
        "string",
        "The address it listens on: an IPv4 or IPv6 address of a private network, `*` for every address of "
        "the server's machine, or `0.0.0.0` for every IPv4 one.",
    ),
    "web_port": ServiceSetting("integer", "Its TCP port, 1024 to 65535."),
    "web_allowed_sources": ServiceSetting(
        "string",
        "The addresses and ranges that may connect to it, separated by spaces or commas; `*` is every "
        "address. An address of the server's own machine has to be listed by itself, not by a range or `*`.",
    ),
    "web_names": ServiceSetting("string", "Further names its certificate is for, separated by spaces."),
    "attach_prompt_prs": ServiceSetting("boolean", "Attach pull requests a session's first prompt links to."),
    "pr_title_sessions": ServiceSetting("boolean", "Title a session after its newest pull request."),
    "cli_title_sessions": ServiceSetting("boolean", "Show the titles the CLI gives its sessions."),
    "refresh_prs_on_launch": ServiceSetting("boolean", "Refresh pull requests once when a client starts."),
    "archive_running_session": ServiceSetting(
        "string", "Archiving or trashing a running session: `ask` first, or `exit` without asking."
    ),
    "archive_worktree": ServiceSetting(
        "string", "A session's worktree on archive: `ask`, `always` or `never`.",
    ),
    "archive_on_claude_ai": ServiceSetting("boolean", "Mirror archiving to the session's claude.ai page."),
    "auto_delete_archived_after": ServiceSetting(
        "integer", "Trash archived sessions after this many units; 0 is never.",
    ),
    "auto_delete_archived_unit": ServiceSetting("string", "That unit: `days`, `weeks`, `months` or `years`."),
    "background_status_poll": ServiceSetting("boolean", "Poll background agents' status on a timer as well."),
    "progress_termprop": ServiceSetting("boolean", "Read busy from the CLI's own progress announcements."),
    "redirect_browser_opens": ServiceSetting(
        "boolean", "Send the http(s) pages a session's programs open to the client's browser.",
    ),
    "git_parent_branch": ServiceSetting(
        "string", "The branch a session's branch is measured against when none is found.",
    ),
    "git_untracked": ServiceSetting("boolean", "Include untracked files in working-tree reviews."),
    "git_log_page": ServiceSetting("integer", "Commits per page of a commit list."),
    "welcome_seen": ServiceSetting("boolean", "The first-run welcome has been answered."),
    "gh_welcome_dismissed": ServiceSetting("boolean", "The GitHub CLI notice has been dismissed for good."),
}

# What another client may leave out or ignore, and why. The window sends the
# requests for its own surfaces or its own timing; the rest of a session works
# without them, and tests/test_api_reference.py pins the ones it never sends.
_REACH_OPTIONAL = "Only for a client that offers its network or its machine."
_ENV_OPTIONAL = "Only for a client that shows or edits a session's variables."
OPTIONAL_TYPES: Mapping[str, str] = {
    "composer": "Asks a client with a composer for something. Without one, ignore it.",
    "shells": "About shells beside a session. A client that opens none can ignore it.",
    "focus.terminal": "Asks for the keyboard to go to the terminal. A client can ignore it.",
    "pty.show": (
        "Asks a client to show a session a tool call started. A client can ignore it: the session runs "
        "either way and is in the pty table."
    ),
    "resolver.arm": (
        "The window sends this when a tab is first shown. The service binds a session to its id without it."
    ),
    "transcript.update": (
        "The window's footer asks for a read sooner. The service follows each transcript itself."
    ),
    "transcript.set": "No Collins client sends this. The service finds each session's transcript itself.",
    "transcript.relocate": "No Collins client sends this. The service follows a transcript the CLI moved.",
    "prs.restore": (
        "Shows a session's saved pull requests before the next read. Pull requests in the transcript come "
        "back "
        "on their own; one found only by a branch lookup is saved nowhere else."
    ),
    "cwd.settle": "Only for a file view that follows the agent's directory.",
    "shells.follow": "Only for a client with shells beside a new chat.",
    "panel.key": "Only for a client that keeps its shells' scrollback between runs.",
    "panel.list": "Only for a client that finds a session's running shells again.",
    "panel.history": "Only for a client that keeps its shells' scrollback between runs.",
    "finish.witness": "No Collins client sends this; only the test suite does.",
    "baseline.absorb": "No Collins client sends this; only the test suite does.",
    "baseline.cmdlines": "No Collins client sends this; only the test suite does.",
    "sandbox.forget": "No Collins client sends this. `store.forget` already does it.",
    "reach.offer": _REACH_OPTIONAL,
    "reach": _REACH_OPTIONAL,
    "reach.restart": _REACH_OPTIONAL,
    "reach.open": _REACH_OPTIONAL,
    "reach.result": _REACH_OPTIONAL,
    "reach.credit": _REACH_OPTIONAL,
    "reach.close": _REACH_OPTIONAL,
    "env.get": _ENV_OPTIONAL,
    "env.set": _ENV_OPTIONAL,
    "web.status": "Only for a client that shows or changes the web interface's settings.",
    "web.pair": "Only for a client that shows or changes the web interface's settings.",
    "web.revoke": "Only for a client that shows or changes the web interface's settings.",
    "web.renew-cert": "Only for a client that shows or changes the web interface's settings.",
}

# What a server must serve: `OPTIONAL_TYPES` above is the client's reading of
# the table, and these are the server's. Each type's `family` and `level` name
# whole messages; what a level or a family covers inside a message (a field, a
# mode, a state key, a blob kind) is here, and the reference prints it.
SPAWN_CORE_FIELDS: tuple[str, ...] = (
    "kind",
    "cwd",
    "session",
    "prompt",
    "model",
    "effort",
    "permission_mode",
    "cols",
    "rows",
    "provider",
)
SPAWN_SANDBOX_FIELDS: tuple[str, ...] = ("sandbox", "sandbox_box", "sandbox_plan")
SPAWN_REACH_FIELDS: tuple[str, ...] = ("reach",)


def _codes(names: tuple[str, ...]) -> str:
    return ", ".join(f"`{name}`" for name in names)


@dataclass(frozen=True)
class Conformance:
    """One level or family: its name, what serving it gives a client, what
    it covers beyond the message types that name it, and the state keys and
    the fields of `service.status`, `session` and `item` that are its own.
    Every key and field is one level's or one family's."""

    title: str
    summary: str
    notes: tuple[str, ...] = ()
    state_keys: tuple[str, ...] = ()
    status_fields: tuple[str, ...] = ()
    session_fields: tuple[str, ...] = ()
    item_fields: tuple[str, ...] = ()


CONFORMANCE_LEVELS: Mapping[int, Conformance] = {
    0: Conformance(
        "The wire",
        "Enough for a client to connect and show an empty list.",
        (
            "`subscribe`'s snapshot may be empty: no `item` and no `pty`, then a `rows` with an empty list.",
            "`service.status` needs only `version` and `protocol`.",
            "A server with no local proof leaves `local_proof` out of its hello and refuses `local` "
            "`refused`. The client then stays remote, which is correct.",
            "A server should send `implementation`. A hello with neither that nor any family is the shape "
            "of a service from before families, and a client may offer to restart it.",
            "`service.status`: `autostart` says when the server starts by itself: "
            f"`{AUTOSTART_BOOT}` with its machine, `{AUTOSTART_LOGIN}` when its person logs in there, "
            f"`{AUTOSTART_WINDOW}` not before a client starts it. A client reads any other word, or none, "
            "as unknown.",
        ),
        status_fields=(
            "version", "protocol", "ptys", "busy", "clients", "started", "pid", "cli", "home", "autostart",
        ),
    ),
    1: Conformance(
        "Sessions and terminals",
        "Enough to run a Claude Code session in a terminal, with its list row, whether it is busy or "
        "unread, its model and effort, a prompt typed into it, and closing it.",
        (
            f"`spawn`: `kind: \"agent\"` with {_codes(SPAWN_CORE_FIELDS[1:])}, which every server accepts. "
            "An unknown `provider` reads as Claude.",
            "`spawn`: a field whose value asks for nothing (an empty `add_dirs`, a false `worktree` with a "
            "`worktree_name` beside it, a false `sandbox`) is accepted and ignored.",
            "`spawn`: a server refuses `refused`, with a `msgid` saying why, only a value that asks for a "
            "feature it lacks: `sandbox: true`, `sandbox_box` or `sandbox_plan` without `sandbox`; `history` "
            "or `ordinal` without `shells`; `reach: true` without `reach`; `worktree: true`, a non-empty "
            "`add_dirs`, `fork`, "
            "`continue_recent` or another optional field when it can't honour them.",
            "`close`: the modes `exit` and `kill`.",
            "`store.flags`: `status` and `unread`.",
            "`state.set`: as an event, the `settings` key, with the server's defaults; a setting left out "
            "reads as the client's default. As a request, a server may refuse every write `refused`.",
            "`state.get`: answers every key the server emits `state.set` for, and refuses any other `gone`.",
            "`resolver.arm`: answer `ok`. A server with no resolver ignores it.",
            "`item`: `project`, `cli_title`, `provider`, `state` and `syncing` are optional, and a missing "
            "one reads as absent.",
            "The input frames, `resize`, `focus`, `theme` and `ack` are honoured.",
            "`service.status`: a Level 1 server should send `cli` and `home`. A client reads a missing `cli` "
            "as unknown, and without `home` it can't abbreviate paths or start a path picker at home.",
        ),
        state_keys=("settings", "service_id"),
        session_fields=(
            "pty",
            "handle",
            "session",
            "cwd",
            "agent_cwd",
            "pid",
            "takes_prompt",
            "agent_running",
            "running_command",
            "busy",
            "finished",
            "model",
            "effort",
            "permission_mode",
            "transcript_path",
            "landed",
            "reset",
        ),
        item_fields=(
            "session",
            "path",
            "cwd",
            "resume_cwd",
            "display_name",
            "subtitle",
            "preview",
            "mtime",
            "created",
            "size",
            "status",
            "busy",
            "unread",
            "running",
            "removed",
            "project",
            "cli_title",
            "provider",
            "state",
            "syncing",
        ),
    ),
    2: Conformance(
        "The store",
        "A list a person can organise: names, favorites, archives, projects, trash, the transcript's "
        "links and export, folder trust and the notification history. Levels 1 and 2 together are the "
        "*sessions* profile, the one to aim for first.",
        state_keys=(
            "names",
            "generated_names",
            "cli_titles",
            "emojis",
            "favorites",
            "archived",
            "archived_at",
            "archived_projects",
            "project_order",
            "virtual_projects",
            "project_worktree",
            "session_drafts",
            "new_chat_drafts",
            "expanded_groups",
            "notifications",
        ),
        item_fields=("favorite",),
    ),
}

CONFORMANCE_FAMILIES: Mapping[str, Conformance] = {
    CAP_GIT: Conformance(
        "Git",
        "The git page and everything else that asks about a repository.",
        ("`GET /api/blob?kind=git`.", "The [git builders](#git-builders), each with git's own semantics."),
    ),
    CAP_FILES: Conformance(
        "Files",
        "The editor's files, the file tree, quick open, the path picker and a project's icon.",
        (
            "`GET /api/blob?kind=icon`.",
            "Every path an `fs.*` request of a client that has not proved local names is confined to the "
            "roots the server knows (its sessions' directories) and refused `refused` outside them, except "
            "`fs.dirs` and `fs.newdir`, which browse the whole filesystem, and `fs.read` and a file's "
            "`fs.watch`, which read any regular file.",
        ),
        session_fields=("touched_files",),
    ),
    CAP_PRS: Conformance(
        "Pull requests",
        "What a session's pull requests are and every action on one.",
        ("`GET /api/blob?kind=pr`.",),
        state_keys=("session_prs",),
        status_fields=("gh",),
        session_fields=("prs",),
    ),
    CAP_SANDBOX: Conformance(
        "Sandboxed sessions",
        "Sessions in a filesystem sandbox, and the grants that widen one.",
        (
            f"`spawn`: the fields {_codes(SPAWN_SANDBOX_FIELDS)}.",
            "`pty`: the fields `sandboxed` and `box`.",
            "`pty.info`: the field `plan`.",
        ),
        state_keys=(
            "project_sandbox",
            "sandboxed_sessions",
            "sandbox_grants",
            "sandbox_project_grants",
            "sandbox_tools",
        ),
        status_fields=("sandbox", "live"),
        session_fields=("sandboxed", "sandbox_box", "sandbox_plan_path", "defaults_owed", "can_restart"),
    ),
    CAP_TOOLS: Conformance(
        "Session tools",
        "The tools a running agent calls that need a screen, the marks on a diff, and files handed "
        "between a client and a session.",
        ("`GET /api/blob?kind=file` and `kind=remote`.", "`PUT /api/upload`."),
        state_keys=("session_attachments", "diff_notes", "pending_diffs"),
        session_fields=("attachments",),
    ),
    CAP_JOBS: Conformance(
        "Long-running operations",
        "Work that outlasts a request, such as a clone, a worktree's trash or restore, a login repair or an "
        "icon's generation. `JOB_KINDS` lists them all.",
    ),
    CAP_USAGE: Conformance(
        "Token use",
        "The usage panel, the model catalog, the CLI's defaults and saving a generated icon.",
    ),
    CAP_BACKGROUND: Conformance(
        "Background agents",
        "Handing a session to the CLI's background agents and following it there.",
        ("`close`: the mode `background`.", "`job.start`: the kinds `agent.check` and `agent.stop`."),
        state_keys=("session_forwards", "pending_detaches"),
        item_fields=("background", "backgrounding", "can_background", "forward"),
    ),
    CAP_SHELLS: Conformance(
        "Panel shells",
        "Plain shells beside a session, and their history. How long a shell lives is in "
        "[Panel shells](./sessions#panel-shells).",
        (
            "`spawn`: `kind: \"shell\"`, the fields `history`, `ordinal` and `handle`, and the reply's "
            "`ordinal`.",
            "`shells-kept` in `caps`: this server keeps a session's shells until the session is stopped or "
            "put away, serves `panel.list`, and says in an `item`'s `unseen_command` that a command runs in "
            "a shell of a session no client shows. It names no family; a server that leaves it out may leave "
            "a shell running for good when its client goes, so a client ends its shells itself there, and "
            "never sends `unseen_command`.",
        ),
        item_fields=("unseen_command",),
    ),
    CAP_COMPOSER: Conformance(
        "The composer",
        "Lifting the text out of the CLI's input box and putting it back, switching the model or effort, "
        "and mentioning a file. When a client says `composing` is in "
        "[A prompt being written](./sessions#a-prompt-being-written).",
        session_fields=("entered", "foreign_paste", "prompt_block"),
    ),
    CAP_INTERNAL: Conformance(
        "The Collins service's own",
        "What the Collins service does for its own window's timing and its own test suite. Another "
        "server need not serve it.",
        state_keys=(
            "process_baselines", "resume_on_start", "ptys", "pty_next_id", "inflight_copies", "service_runs",
            "interruptions", "auto_resumed",
        ),
        status_fields=("keeper", "keeper_mismatch", "keeper_unread", "keeper_held", "unkept"),
        session_fields=(
            "fork",
            "forked",
            "provider",
            "options",
            "continue_recent",
            "resolver_cwd",
            "initial_command",
            "worktree_launch",
            "new_chat_prompt",
            "shells_follow_armed",
            "closing",
            "unstarted",
            "lookup_empty",
            "ledger_armed",
            "side_panel",
        ),
    ),
    CAP_REACH: Conformance(
        "Client reach",
        "A session reaching a network of one of its clients, or running a command on that client's "
        "machine, over streams the server opens to the client. The rules are in "
        "[Client reach](./sessions#client-reach).",
        (
            f"`spawn`: the field {_codes(SPAWN_REACH_FIELDS)}. A server that cannot launch the session "
            "that way launches it plainly and says so in the `reach` event.",
            "`reach-shell` in `caps`: this server runs a panel shell in its session's network when a "
            "`spawn` of kind `shell` says `reach`, and refuses the spawn when it cannot. It names no "
            "family; a server that leaves it out takes no notice of the field and starts an ordinary shell.",
            "The `reach` channel: a hello with `channel: \"reach\"`, which carries `reach.open`, "
            "`reach.result`, `reach.credit`, `reach.close` and the `0x05` frames, and nothing else.",
            "`reach-exec` in `caps`: this server may open `exec` streams. It names no family; a server "
            "that leaves it out opens only `tcp` ones.",
        ),
        state_keys=("reach_sessions",),
        status_fields=("reach",),
    ),
    CAP_ENV: Conformance(
        "Session environment",
        "The variables a session and its terminals start with. The rules are in "
        "[Session environment](./sessions#session-environment).",
        ("The settings `session_env` and `reach_session_env`.",),
        state_keys=("session_envs",),
    ),
    CAP_WEB: Conformance(
        "The web interface",
        "Pages the server itself offers a phone's browser on the local network. The settings whose names "
        "start with `web_` configure it, and this family says how it is doing, lets a phone in and puts one "
        "out.",
        (
            "The [service settings](#service-settings) `web_enabled`, `web_bind`, `web_port`, "
            "`web_allowed_sources` and `web_names`.",
            "`web.status`: `url` is an `https` address exactly while `listening` is true, and switched off "
            "(`enabled` false) nothing listens and nothing is a problem.",
            "`web.status`: a `problem` with nothing listening is `bind` (the address is none, or not of a "
            "private network), `port` (out of range), `openssl` (none is installed, and it makes the "
            "certificate), `cert` (it could not make one) or `listen` (the system refused: the port is "
            "taken, or the address is not this machine's; the server tries again by itself).",
            "`web.status`: a `problem` while it listens is `no-sources` (none is listed) or `sources` (the "
            "list does not parse), when nobody is let in, or `nonlocal-bind` (the system lets a program "
            "use any address, so no range lets anybody in and only addresses listed one by one do), or "
            "`cert-address` (listening on every address, the certificate is not for the one in `url`, "
            "which `detail` has: a `web.renew-cert` makes one that is). "
            "`openssl` or `cert` while it listens is a `web.renew-cert` that failed: the certificate it had "
            "is still the one it serves.",
            "`web.pair`: a phone gets no page but the pairing one, and the certificate's, until its browser "
            "is paired with a code, and this request is the only way to one. With nothing listening it is "
            f"refused `refused`, `args.reason` `{WEB_NOT_LISTENING}` and `args.problem` what `web.status` "
            "says.",
            "`web.pair`: `code` is two groups of four digits and upper-case letters, `XXXX-XXXX`. It is good "
            "once, and until `expires` (seconds since the epoch). `url` is under `web.status`'s and carries "
            "the code to the pairing page.",
            "`web.pair`: `qr` is `url` as a square QR code: a string for each row of modules, `1` a dark one "
            "and `0` a light one, its light border included.",
            "`web.pair`: `paused` is the seconds for which no code is taken, a right one included, because "
            "too many wrong ones were tried; 0 when pairing is open. A code can be had meanwhile, and its "
            "time runs.",
            "`web.revoke`: from the reply on, the phone is refused like one that was never paired, whatever "
            "page it has open. An id that is no device's is refused `invalid`; `all` with none paired "
            "answers 0. Refused `failed`, the phone is out all the same, but the server could not save that "
            "yet, and `web.status`'s `devices_unsaved` is true until it has. It tries again by itself, and "
            "at once when the same id is asked for again, which is `failed` again or answers 1. A server "
            "that stops before then forgets every phone, so that none it unpaired comes back; only one that "
            "is killed in between, or cannot do that either, may let the phone in again.",
            "`web.renew-cert`: answered at once. The new certificate is served when `web.status`'s "
            "`cert_sha256` is another; phones warn until they trust it, and stay paired. With no address to "
            f"make one for it is refused `refused`, `args.reason` `{WEB_NOT_LISTENING}` and `args.problem` "
            "what `web.status` says: the pages are switched off, or its `problem` is `bind` or `port`.",
            "A phone being paired, and pairing being paused after too many wrong codes, each add a "
            "`notify` row of kind `web`, which names no session.",
        ),
    ),
    CAP_DEBUG: Conformance(
        "The debug probe",
        "Collins' own test probe, served only with the service's debug API on. No other client or server "
        "should rely on it.",
    ),
}

# Names a message's own fields can't take: the envelope's. A response is told
# apart by `re` and no `t`, so `ok`, `msgid` and `args` are a response's only
# there, and a type may carry them as fields (`tool-reply`, `notify`).
ENVELOPE = frozenset({"t", "id", "re"})


def type_names() -> tuple[str, ...]:
    """Every message type, in the table's order."""
    return tuple(TYPES)


# ---- validated messages and refusals ----------------------------------------


@dataclass(frozen=True)
class Message:
    """A request or event that passed `validate`: its fields bounded and
    shaped, the ones its type doesn't list dropped. `id` is None for an
    event."""

    type: str
    kind: str  # REQUEST | EVENT
    id: int | None
    fields: dict

    def get(self, name: str, default=None):
        return self.fields.get(name, default)


@dataclass(frozen=True)
class Response:
    """A response that passed `validate_response`. On ok, `fields` holds the
    reply's fields; on a refusal, `error`, `msgid` and `args`."""

    re: int
    ok: bool
    fields: dict
    error: str = ""
    msgid: str = ""
    args: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Refusal:
    """Why a message was not accepted. `re` is the id to answer with
    `to_message()`, or None when there is nobody to answer (an event, a
    response, a message with no usable id): the receiver drops it then."""

    re: int | None
    error: str
    msgid: str
    args: dict = field(default_factory=dict)

    def to_message(self) -> dict | None:
        if self.re is None:
            return None
        return refuse(self.re, self.error, self.msgid, self.args)


class RequestRefused(Exception):
    """A request the service refused, as a client sees it: `error` (one of
    `ERRORS`, or a newer code shaped like one), the `msgid` and its
    `details` (the msgid's args; not `args`, which is `BaseException`'s
    tuple), for the client to translate."""

    def __init__(self, error: str, msgid: str, details: dict | None = None) -> None:
        super().__init__(error, msgid)
        self.error = error
        self.msgid = msgid
        self.details = dict(details or {})


class _Invalid(Exception):
    def __init__(self, msgid: str, **args) -> None:
        super().__init__(msgid)
        self.msgid = msgid
        self.args_ = args


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _check_text(name: str, value: str) -> None:
    """A string must survive being encoded: json.loads takes lone
    surrogates that UTF-8 can't carry on."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _Invalid("{field} is not valid text", field=name) from None


def fit_field(name: str, value, spec: Field) -> tuple[bool, object]:
    """*value* as *spec* would keep it (what `validate` does per field),
    for a sender fitting its own facts before they go out: a string over
    its bound is cut to it, an integer clamped to its range, a list's
    items fitted one by one (the unfit dropped, never the list), an
    object's fields each fitted; what still doesn't fit is reported.
    Returns (True, the kept value) or (False, why it doesn't fit)."""
    try:
        return True, _check(name, value, spec)
    except _Invalid as first:
        closer = _fit_closer(name, value, spec)
        if closer is _UNFIT:
            return False, first.msgid.format_map(first.args_)
        try:
            return True, _check(name, closer, spec)
        except _Invalid as again:
            return False, again.msgid.format_map(again.args_)


_UNFIT = object()


def json_bytes(value) -> int:
    """How many bytes *value* takes in a frame, as `encode` writes it. A
    lone surrogate (which `encode` refuses, and `validate` with it) is
    counted as its three bytes rather than raised on: a measure never
    fails, the frame's refusal is the sender's to meet later."""
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    return len(text.encode("utf-8", "surrogatepass"))


def fit_text_bytes(text: str, budget: int) -> str:
    """The longest prefix of *text* that encodes in at most *budget* bytes
    (`json_bytes`, the quotes included): a sender's bound on the one text
    field of an event whose character bound (TEXT_MAX) alone could pass
    MAX_FRAME once escaped and encoded."""
    if json_bytes(text) <= budget:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if json_bytes(text[:mid]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


def fit_list_bytes(items: list, budget: int) -> list:
    """The longest prefix of *items* that encodes as a list in at most
    *budget* bytes: a sender's bound on a list of records whose item
    bounds alone could pass MAX_FRAME (the `session` event's lists)."""
    used = 2  # the brackets
    kept: list = []
    for item in items:
        used += json_bytes(item) + (1 if kept else 0)
        if used > budget:
            break
        kept.append(item)
    return kept


def _fit_closer(name: str, value, spec: Field):
    """*value* brought toward *spec* (see fit_field), or _UNFIT when there
    is no bringing it closer."""
    kind = spec.kind
    if kind == K_STR and isinstance(value, str) and spec.high is not None and len(value) > spec.high:
        return value[: int(spec.high)]
    if kind == K_INT and _is_int(value):
        if spec.high is not None and value > spec.high:
            return int(spec.high)
        if spec.low is not None and value < spec.low:
            return int(spec.low)
    if kind == K_LIST and isinstance(value, list) and spec.item is not None:
        kept = []
        for index, item in enumerate(value):
            ok, fitted = fit_field(f"{name}[{index}]", item, spec.item)
            if ok:
                kept.append(fitted)
        if spec.high is not None:
            kept = kept[: int(spec.high)]
        return kept
    if kind == K_OBJ and isinstance(value, dict) and spec.fields:
        out = {}
        for field_name, field_spec in spec.fields.items():
            if field_name in value:
                ok, fitted = fit_field(f"{name}.{field_name}", value[field_name], field_spec)
                if ok:
                    out[field_name] = fitted
        return out
    return _UNFIT


def _check_string(name: str, value, spec: Field) -> str:
    if not isinstance(value, str):
        raise _Invalid("{field} must be a string", field=name)
    low = spec.low or 0
    if len(value) < low:
        if low == 1:
            raise _Invalid("{field} must not be empty", field=name)
        raise _Invalid("{field} must be at least {min} characters", field=name, min=low)
    if spec.high is not None and len(value) > spec.high:
        raise _Invalid("{field} must be at most {max} characters", field=name, max=spec.high)
    if spec.choices is not None and value not in spec.choices:
        raise _Invalid(
            "{field} must be one of: {choices}",
            field=name,
            choices=", ".join(sorted(spec.choices)),
        )
    if spec.pattern is not None and not spec.pattern.fullmatch(value):
        raise _Invalid("{field} is not well formed", field=name)
    _check_text(name, value)
    return value


def _check_json(name: str, value, depth: int, budget: list[int]):
    budget[0] -= 1
    if budget[0] < 0:
        raise _Invalid("{field} holds too much", field=name)
    if depth > JSON_MAX_DEPTH:
        raise _Invalid("{field} is nested too deeply", field=name)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if not _is_number(value):
            raise _Invalid("{field} must be a finite number", field=name)
        return value
    if isinstance(value, str):
        if len(value) > TEXT_MAX:
            raise _Invalid("{field} must be at most {max} characters", field=name, max=TEXT_MAX)
        _check_text(name, value)
        return value
    if isinstance(value, list):
        return [_check_json(name, item, depth + 1, budget) for item in value]
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise _Invalid("{field} must have text keys", field=name)
            if len(key) > PATH_MAX:
                raise _Invalid("{field} has a key that is too long", field=name)
            _check_text(name, key)
            out[key] = _check_json(name, item, depth + 1, budget)
        return out
    raise _Invalid("{field} must be a JSON value", field=name)


def _check(name: str, value, spec: Field):
    """*value* checked against *spec*, as it is kept: a closed object's
    unknown fields dropped. Raises _Invalid."""
    if value is None:
        if spec.nullable or spec.kind == K_SCALAR:
            return None
        raise _Invalid("{field} must not be null", field=name)
    kind = spec.kind
    if kind == K_STR:
        return _check_string(name, value, spec)
    if kind == K_PATH:
        if not isinstance(value, str):
            raise _Invalid("{field} must be a string", field=name)
        if len(value) > PATH_MAX:
            raise _Invalid("{field} must be at most {max} characters", field=name, max=PATH_MAX)
        if not value.startswith("/") or "\0" in value:
            raise _Invalid("{field} must be an absolute path", field=name)
        _check_text(name, value)
        return value
    if kind == K_HOME_PATH:
        if not isinstance(value, str):
            raise _Invalid("{field} must be a string", field=name)
        if len(value) > PATH_MAX:
            raise _Invalid("{field} must be at most {max} characters", field=name, max=PATH_MAX)
        home_led = value == "~" or value.startswith("~/")
        if not (value.startswith("/") or home_led) or "\0" in value:
            raise _Invalid("{field} must be an absolute path", field=name)
        _check_text(name, value)
        return value
    if kind == K_URL:
        if not isinstance(value, str):
            raise _Invalid("{field} must be a string", field=name)
        if len(value) > PATH_MAX:
            raise _Invalid("{field} must be at most {max} characters", field=name, max=PATH_MAX)
        if value and not value.lower().startswith(("https://", "http://")):
            raise _Invalid("{field} must be an http(s) URL", field=name)
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
            raise _Invalid("{field} must be an http(s) URL", field=name)
        _check_text(name, value)
        return value
    if kind == K_INT:
        if not _is_int(value):
            raise _Invalid("{field} must be an integer", field=name)
        if (spec.low is not None and value < spec.low) or (
            spec.high is not None and value > spec.high
        ):
            raise _Invalid(
                "{field} must be between {min} and {max}", field=name, min=spec.low, max=spec.high
            )
        return value
    if kind == K_NUM:
        if not _is_number(value):
            raise _Invalid("{field} must be a finite number", field=name)
        return value
    if kind == K_BOOL:
        if not isinstance(value, bool):
            raise _Invalid("{field} must be true or false", field=name)
        return value
    if kind == K_SCALAR:
        if value is None or isinstance(value, bool) or _is_number(value):
            return value
        if isinstance(value, str):
            if len(value) > ARG_TEXT_MAX:
                raise _Invalid(
                    "{field} must be at most {max} characters", field=name, max=ARG_TEXT_MAX
                )
            _check_text(name, value)
            return value
        raise _Invalid("{field} must be text, a number, true, false or null", field=name)
    if kind == K_LIST:
        if not isinstance(value, list):
            raise _Invalid("{field} must be a list", field=name)
        if spec.high is not None and len(value) > spec.high:
            raise _Invalid("{field} must hold at most {max} items", field=name, max=spec.high)
        if spec.low is not None and len(value) < spec.low:
            raise _Invalid("{field} must hold at least {min} items", field=name, min=spec.low)
        return [_check(f"{name}[{index}]", item, spec.item) for index, item in enumerate(value)]
    if kind == K_MAP:
        if not isinstance(value, dict):
            raise _Invalid("{field} must be an object", field=name)
        if spec.high is not None and len(value) > spec.high:
            raise _Invalid("{field} must hold at most {max} items", field=name, max=spec.high)
        if spec.low is not None and len(value) < spec.low:
            raise _Invalid("{field} must hold at least {min} items", field=name, min=spec.low)
        out = {}
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > PATH_MAX:
                raise _Invalid("{field} has a key that is not well formed", field=name)
            if spec.key is not None and not spec.key.fullmatch(key):
                raise _Invalid("{field} has a key that is not well formed", field=name)
            _check_text(name, key)
            out[key] = _check(f"{name}.{key}", item, spec.item)
        return out
    if kind == K_OBJ:
        if not isinstance(value, dict):
            raise _Invalid("{field} must be an object", field=name)
        return _check_fields(value, spec.fields or {}, spec.one_of, prefix=f"{name}.")
    if kind == K_JSON:
        return _check_json(name, value, 0, [JSON_MAX_NODES])
    if kind == K_JSON_OBJECT:
        if not isinstance(value, dict):
            raise _Invalid("{field} must be an object", field=name)
        return _check_json(name, value, 0, [JSON_MAX_NODES])
    raise AssertionError(f"unknown field kind {kind!r}")  # the table's bug


def _check_fields(
    message: dict, fields: Mapping[str, Field], one_of: tuple[str, ...], prefix: str = ""
) -> dict:
    out = {}
    for name, spec in fields.items():
        if name not in message:
            if spec.required:
                raise _Invalid("{field} is missing", field=prefix + name)
            continue
        out[name] = _check(prefix + name, message[name], spec)
    if one_of and not any(name in out for name in one_of):
        raise _Invalid(
            "One of {fields} is required", fields=", ".join(prefix + name for name in one_of)
        )
    return out


def _peer_name(sender: str) -> str:
    return "client" if sender == CLIENT else "service"


def validate(message: object, sender: str) -> Message | Refusal:
    """*message*, a decoded text frame from *sender* (CLIENT or SERVICE), as
    a `Message`, or the `Refusal` to send back (or, with no id, to drop).

    A request is a frame with an `id`, an event one without; each type
    lists the forms it takes and which peer may send each. Fields the form
    does not list are dropped; responses go through `validate_response`.
    """
    if sender not in PEERS:
        raise ValueError(f"unknown sender {sender!r}")
    if not isinstance(message, dict):
        return Refusal(None, ERROR_INVALID, "A message must be a JSON object")
    request_id = None
    if "id" in message:
        request_id = message["id"]
        if not _is_int(request_id) or not 0 <= request_id <= REQUEST_ID_MAX:
            return Refusal(
                None,
                ERROR_INVALID,
                "The id must be an integer between 0 and {max}",
                {"max": REQUEST_ID_MAX},
            )
    name = message.get("t")
    if not isinstance(name, str) or not _TYPE_RE.fullmatch(name):
        if "re" in message and name is None:
            return Refusal(None, ERROR_INVALID, "A response needs the request it answers")
        return Refusal(request_id, ERROR_INVALID, "A message needs a type")
    entry = TYPES.get(name)
    if entry is None:
        return Refusal(request_id, ERROR_UNKNOWN, "Unknown message type: {type}", {"type": name})
    kind = REQUEST if request_id is not None else EVENT
    shape = entry.request if kind == REQUEST else entry.event
    if shape is None:
        if kind == EVENT:
            return Refusal(None, ERROR_INVALID, "{type} is a request and needs an id", {"type": name})
        return Refusal(
            request_id, ERROR_INVALID, "{type} is an event and takes no id", {"type": name}
        )
    if shape.sender not in (sender, EITHER):
        return Refusal(
            request_id,
            ERROR_DIRECTION,
            "{type} can't come from the {peer}",
            {"type": name, "peer": _peer_name(sender)},
        )
    try:
        fields = _check_fields(message, shape.fields, shape.one_of)
    except _Invalid as invalid:
        return Refusal(request_id, ERROR_INVALID, invalid.msgid, invalid.args_)
    return Message(name, kind, request_id, fields)


def response_id(message: object) -> int | None:
    """The request id a response answers, or None when *message* is not
    shaped like a response: what a receiver looks its pending request up by
    before calling `validate_response`."""
    if not isinstance(message, dict) or "t" in message:
        return None
    re_id = message.get("re")
    if _is_int(re_id) and 0 <= re_id <= REQUEST_ID_MAX:
        return re_id
    return None


def validate_response(message: object, request_type: str) -> Response | Refusal:
    """*message*, a response from the service to a *request_type* request,
    as a `Response`, or a `Refusal` (never answered: the receiver fails the
    pending request instead). An ok reply is checked against the type's
    reply fields; a refusal against the envelope (`error` any code shaped
    like one, since a newer service may add codes)."""
    entry = TYPES.get(request_type)
    if entry is None or entry.request is None:
        raise ValueError(f"{request_type!r} is not a request type")
    re_id = response_id(message)
    if re_id is None:
        return Refusal(None, ERROR_INVALID, "A response needs the request it answers")
    ok = message.get("ok")
    if not isinstance(ok, bool):
        return Refusal(None, ERROR_INVALID, "{field} must be true or false", {"field": "ok"})
    try:
        if ok:
            fields = _check_fields(message, entry.request.reply or {}, ())
            return Response(re_id, True, fields)
        envelope = _check_fields(
            message,
            {"error": _req(_CODE), "msgid": _req(_MSGID), "args": _ARGS},
            (),
        )
    except _Invalid as invalid:
        return Refusal(None, ERROR_INVALID, invalid.msgid, invalid.args_)
    return Response(
        re_id,
        False,
        {},
        error=envelope["error"],
        msgid=envelope["msgid"],
        args=envelope.get("args", {}),
    )


# ---- building messages -------------------------------------------------------
#
# The frames as dicts, for `encode`. The leading parameters are positional
# only, so a type's own fields may share their names (`tool` has a `name`).


def request(name: str, request_id: int, /, **fields) -> dict:
    return {"t": name, "id": request_id, **fields}


def event(name: str, /, **fields) -> dict:
    return {"t": name, **fields}


def reply(re_id: int, /, **fields) -> dict:
    return {"re": re_id, "ok": True, **fields}


def refuse(re_id: int, error: str, msgid: str, args: Mapping | None = None) -> dict:
    return {"re": re_id, "ok": False, "error": error, "msgid": msgid, "args": dict(args or {})}


class Deferred:
    """A reply that arrives later (PR-2.1). A request handler that must
    not block the service's main loop (one that runs git) returns one
    instead of a reply dict; the transport answers the request when
    `settle` is called with the reply (`reply` / `refuse`'s dict), on the
    main loop. The contract is unchanged for the peer: exactly one
    response per request, on the connection that asked, a reply that
    may simply take longer. `then` registers the transport's callback;
    one registered after the settle runs at once."""

    __slots__ = ("reply", "_callbacks", "settled")

    def __init__(self) -> None:
        self.reply: dict | None = None
        self.settled = False
        self._callbacks: list = []

    def then(self, callback) -> None:
        if self.settled:
            callback(self.reply)
            return
        self._callbacks.append(callback)

    def settle(self, reply: dict) -> None:
        if self.settled:
            return
        self.settled = True
        self.reply = reply
        callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            callback(reply)


def chunked_field(message: dict) -> str | None:
    """The one field of *message* that may travel in TAG_BLOB frames: the
    first of CHUNKED_FIELDS it holds as text (a list, for the
    CHUNKED_JSON_FIELDS)."""
    for name in CHUNKED_FIELDS:
        value = message.get(name)
        if isinstance(value, list) if name in CHUNKED_JSON_FIELDS else isinstance(value, str):
            return name
    return None


def chunk_stream(message_id) -> int | None:
    """The TAG_BLOB stream a chunked message's frames travel under: its
    id (a request's ``id``, a reply's ``re``) masked to 32 bits."""
    return (message_id & STREAM_MASK) if _is_int(message_id) else None


def split_message(message: dict, id_key: str) -> tuple[list[bytes], dict]:
    """*message* as the transport sends it: unchanged when it fits a
    frame; else, when it holds one of CHUNKED_FIELDS as text and an
    integer under *id_key* (``re`` for a reply, ``id`` for a request),
    the TAG_BLOB frames that carry that field's UTF-8 (stream: the id
    masked to 32 bits, offset: the byte offset) and the message with the
    field replaced by ``<field>_chunked`` and ``<field>_bytes``. Raises
    ValueError when the message fits no frame even so, or the field runs
    past CHUNKED_MAX."""
    field = chunked_field(message)
    # A field that alone passes the frame is chunked without measuring the
    # whole message first: for a 64 MiB stdout the dump would be a second
    # serialisation of it on the service's main loop (nit 10 of PR 608's
    # review); only a message that might fit is measured.
    if field is None or len(message[field]) <= MAX_FRAME:
        text = json.dumps(message, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        if len(text.encode("utf-8", "surrogatepass")) <= MAX_FRAME:
            return [], message
    stream = chunk_stream(message.get(id_key))
    if field is None or stream is None:
        raise ValueError("message exceeds the frame limit")
    value = message[field]
    if field in CHUNKED_JSON_FIELDS:
        value = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    data = value.encode("utf-8", "replace")
    if len(data) > CHUNKED_MAX:
        raise ValueError("message exceeds the chunked limit")
    frames = [
        pack_frame(TAG_BLOB, 0, stream, offset, data[offset : offset + MAX_PAYLOAD])
        for offset in range(0, len(data), MAX_PAYLOAD)
    ]
    slim = {key: value for key, value in message.items() if key != field}
    slim[field + "_chunked"] = True
    slim[field + "_bytes"] = len(data)
    encode(slim)  # raises when the rest of the message is itself too large
    return frames, slim


def join_message(message: dict, chunks: bytes | None) -> dict | None:
    """The receiver's half of `split_message`: a message saying
    ``<field>_chunked`` gets its field back from the *chunks* collected
    for its stream (decoded with replacement); one short of
    ``<field>_bytes`` is refused as ``invalid`` by the caller (None)."""
    field = next((f for f in CHUNKED_FIELDS if message.get(f + "_chunked")), None)
    if field is None:
        return message
    joined = dict(message)
    joined.pop(field + "_chunked", None)
    wanted = joined.pop(field + "_bytes", None)
    data = chunks or b""
    if wanted is not None and len(data) != wanted:
        return None
    text = data.decode("utf-8", "replace")
    if field in CHUNKED_JSON_FIELDS:
        try:
            value = json.loads(text)
        except ValueError:
            return None
        if not isinstance(value, list):
            return None  # a CHUNKED_JSON_FIELD is a list, or the join is refused
        joined[field] = value
        return joined
    joined[field] = text
    return joined


def split_reply(reply: dict) -> tuple[list[bytes], dict]:
    """`split_message` for a reply (its id is ``re``): the service's half."""
    return split_message(reply, "re")


def join_reply(reply: dict, chunks: bytes | None) -> dict | None:
    """`join_message` for a reply: the client's half."""
    return join_message(reply, chunks)


def split_request(request: dict) -> tuple[list[bytes], dict]:
    """`split_message` for a request (its id is ``id``): the client's
    half, for a `fs.write` whose text does not fit a frame (PR-2.3)."""
    return split_message(request, "id")


def join_request(request: dict, chunks: bytes | None) -> dict | None:
    """`join_message` for a request: the service's half, before `validate`."""
    return join_message(request, chunks)


# ---- versions ----------------------------------------------------------------


def negotiate(
    own: int, own_min: int, peer: int, peer_min: int | None = None
) -> int | None:
    """The newest protocol both peers speak, or None when their windows
    don't meet. Each peer speaks every protocol from its minimum to its
    own; a peer that names no minimum speaks only its own. Both sides
    compute the same answer from the same four numbers."""
    if peer_min is None:
        peer_min = peer
    agreed = min(own, peer)
    if agreed < max(own_min, peer_min) or peer_min > peer or own_min > own:
        return None
    return agreed


# ---- framing -----------------------------------------------------------------


def _reject_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def encode(message: dict) -> str:
    """One text frame: compact JSON. Raises ValueError when it would be
    over MAX_FRAME bytes, or holds something JSON can't (NaN, a lone
    surrogate): the sender's bug to surface, never the peer's to choke on."""
    text = json.dumps(message, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as error:
        raise ValueError("message holds text UTF-8 can't carry") from error
    if size > MAX_FRAME:
        raise ValueError("message exceeds the frame limit")
    return text


def decode(frame: str | bytes) -> dict:
    """The JSON object one incoming text frame holds. Raises ValueError for
    a frame over MAX_INCOMING, malformed JSON (NaN and Infinity included),
    nesting Python can't parse, or a value that isn't an object; the
    receiver treats any of those as a broken peer."""
    if isinstance(frame, bytes):
        if len(frame) > MAX_INCOMING:
            raise ValueError("message exceeds the incoming limit")
        try:
            frame = frame.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ValueError("message is not UTF-8") from error
    elif len(frame) > MAX_INCOMING:
        raise ValueError("message exceeds the incoming limit")
    try:
        message = json.loads(frame, parse_constant=_reject_constant)
    except RecursionError as error:
        raise ValueError("message is nested too deeply") from error
    if not isinstance(message, dict):
        raise ValueError("message is not a JSON object")
    return message


@dataclass(frozen=True)
class Header:
    tag: int
    flags: int
    stream: int
    offset: int
    reserved: int = 0


def pack_header(tag: int, flags: int, stream: int, offset: int) -> bytes:
    """The 16-byte header; `reserved` is always sent as 0. Raises
    ValueError for a field out of its range."""
    for name, value, high in (
        ("tag", tag, U8_MAX),
        ("flags", flags, U8_MAX),
        ("stream", stream, U32_MAX),
        ("offset", offset, U64_MAX),
    ):
        if not _is_int(value) or not 0 <= value <= high:
            raise ValueError(f"{name} out of range: {value!r}")
    return HEADER.pack(tag, flags, 0, stream, offset)


def unpack_header(data: bytes) -> Header:
    """The header at the start of *data*. Raises ValueError when *data* is
    shorter than a header. `reserved` is reported, never refused: a newer
    peer may give it a meaning behind a cap."""
    if len(data) < HEADER_SIZE:
        raise ValueError(f"binary frame shorter than its {HEADER_SIZE}-byte header")
    tag, flags, reserved, stream, offset = HEADER.unpack_from(data)
    return Header(tag, flags, stream, offset, reserved)


def pack_frame(tag: int, flags: int, stream: int, offset: int, payload: bytes) -> bytes:
    """A whole binary frame. Raises ValueError for a payload over
    MAX_PAYLOAD: larger transfers are the sender's to chunk."""
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("payload exceeds the frame limit")
    return pack_header(tag, flags, stream, offset) + bytes(payload)


def unpack_frame(data: bytes) -> tuple[Header, bytes]:
    """The header and payload of one incoming binary frame. Raises
    ValueError for a short frame or one over MAX_INCOMING."""
    if len(data) > MAX_INCOMING:
        raise ValueError("binary frame exceeds the incoming limit")
    header = unpack_header(data)
    return header, bytes(data[HEADER_SIZE:])


def check_frame(header: Header, sender: str) -> Refusal | None:
    """None when *sender* may send a frame with *header*'s tag, else the
    refusal to log (a binary frame is never answered)."""
    if sender not in PEERS:
        raise ValueError(f"unknown sender {sender!r}")
    senders = FRAME_SENDERS.get(header.tag)
    if senders is None:
        return Refusal(None, ERROR_UNKNOWN, "Unknown frame tag: {tag}", {"tag": header.tag})
    if sender not in senders:
        return Refusal(
            None,
            ERROR_DIRECTION,
            "Frame tag {tag} can't come from the {peer}",
            {"tag": header.tag, "peer": _peer_name(sender)},
        )
    if header.stream == 0 and header.tag in (TAG_OUTPUT, TAG_INPUT):
        return Refusal(None, ERROR_INVALID, "Frame tag {tag} needs a pty", {"tag": header.tag})
    if header.tag == TAG_REACH:
        if header.stream == 0:
            return Refusal(None, ERROR_INVALID, "Frame tag {tag} needs a stream", {"tag": header.tag})
        if sender == SERVICE and header.flags & FLAG_REACH_ERR:
            # Only a command's stderr is marked, and a command runs on the client.
            return Refusal(
                None, ERROR_INVALID, "Frame tag {tag} has a flag only the client sets", {"tag": header.tag}
            )
    return None
