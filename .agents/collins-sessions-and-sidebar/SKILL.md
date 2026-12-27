---
name: collins-sessions-and-sidebar
description: >-
  How Collins finds, models, persists and lists Claude Code sessions: transcript
  discovery and parsing (sessions.py, providers.py), the SessionStore hub and
  SessionItem view-models, AppState and state.json, the sidebar's rows, groups,
  guide lines and status/busy/unread flags, session titles, worktrees and
  worktree recovery, /bg forward chains and background-agent status, folder
  trust, the Chats virtual project, project icons, and adding or cloning a
  project (clonerepo.py, clonedialog.py). Use when touching
  anything the sidebar shows, how a session is discovered or grouped, what is
  saved in state.json, archive/favorite/trash semantics, or busy/idle
  detection for a row.
---

# Sessions, the store and the sidebar

## Discovery (`sessions.py`, `providers.py`)

Claude Code writes one JSONL per session at
`~/.claude/projects/<encoded-cwd>/<uuid>.jsonl`, where the directory name is
the cwd with every non-alphanumeric character replaced by `-`.
`ClaudeProvider.discover()` walks that tree (overridable with
`COLLINS_PROJECTS_DIR`), skips the headless-run scratch projects
(`titles.is_scratch_project`), empty files, non-UUID names and metadata-only
stubs (`transcript_is_stub` — e.g. worktree agent runs that never got a
prompt), and reads a **small prefix** for `cwd`, the first user prompt and the
creation time plus a **64 KB tail** for the interrupted marker, the CLI's
own title records and the last recorded cwd (`_scan_tail_facts`; that cwd
gives `Session.resume_dir`, where a resume starts by `resume_cwd`'s rule,
worked out on the scan's worker: PR-3.0 item 3). Nothing else is read at
scan time; the store does this off the main thread and lands on
`PRIORITY_DEFAULT`.

`Provider` is the abstraction over the CLI: resume/new/continue command
strings (with the `--mcp-config` flag; assembled **on the service only**,
from `Provider.cli_path`, its lookup on the service's session PATH:
PR-3.0 items 1 and 10), graceful exit (`Ctrl+C Ctrl+C`),
background exit (`/bg`), `background_agents()` (`claude agents --json`, with
`stdin=DEVNULL` — the CLI raw-modes any tty stdin even for that subcommand),
the prompt-line grammar (`takes_prompt`, `entered_prompt`,
`clear_prompt_keys`), worktree-failure detection and `file_reference`
(`@path#L2-4`; column syntax is not parsed by the CLI). Only
`ClaudeProvider` exists and only ever will — keep the abstraction, don't
advertise it. **The client never asks its own PATH for the CLI**
(`Provider.available` and `providers.available_providers` /
`default_provider` are the service's): the window's and the sidebar's
menus read `remotecli.available_providers` / `default_provider` (every
provider unless `service.status`'s `cli` said the service has none), and
native chat's entries (`chat_variants`) are a gated local extra (D54 (3),
hidden for a client that is not local; slated for removal).

Transcript facts the data layer relies on (all undocumented, verified against
real files): the first `cwd` is **not** where a session began (a `/bg` fork
copy rewrites every `cwd` to the worktree); `resume_cwd` uses the last
recorded cwd (on the service: a client reads the `item`'s `resume_cwd`,
`Session.resume_at`, and imports `sessions.resume_cwd` no more); a `worktree-state` record says which worktree a session lived
in; `bridge-session` names a claude.ai counterpart; `ai-title` /
`custom-title` / `agent-name` records carry the CLI's names, the last of any
type winning; `pr-link` records name PRs; every user turn carries
`permissionMode`; every assistant line carries `message.model` (skip
`<synthetic>` and `isSidechain` lines) and a top-level `effort`; a slash
command the CLI ran locally is a user line whose content is
`<command-name>/x</command-name>…<command-args>…</command-args>` followed by
a user line starting `<local-command-stdout>` with what it printed.

**Worktrees.** `worktree_project_root(cwd)` maps `<repo>/.claude/worktrees/x`
back to `<repo>` — every "which project is this" question goes through it,
or the sidebar grows phantom projects named after worktree directories and
"New session" cascades into a worktree. When a `-w` session exits clean with
nothing to keep, the CLI deletes the worktree **and its branch**; on resume
the CLI re-enters the worktree whenever the directory exists, so
`sessions.recreate_worktree` puts it back from the last live `worktree-state`
before resuming (`git worktree add -f -f`: the CLI's lock outlives the
session, and a single `-f` fails silently). The CLI also *moves* a transcript
to the worktree's project directory the moment a session enters one; the
service follows it (`ServiceCore.sync_transcript_paths` on every refresh of
its store: a live session whose transcript path is gone is re-aimed at the
path the scan found), and the client hears the session's
`transcript_path` and the row's `path`, never stat-ing a transcript.

## The store (`store.py`) and the view-model (`models.py`)

`SessionStore` is the single source of truth between disk and UI: it owns the
threaded scan, `Gio.FileMonitor`s on each provider's projects dir (debounced),
grouping and ordering, and **every** state mutation (rename, favorite,
archive, trash, project order, forward chains). It reuses `SessionItem`s
across refreshes so property bindings survive; `refreshed(order_changed)` says
whether rows must be rebuilt. Every group's rows, Favorites' too, are in creation
order, newest first, so activity alone never moves one. The scan and the monitors cover
`providers.discoverable_providers()`, never `available_providers()`: the
CLI's self-update swaps its binary under `PATH`, and a scan gated on finding
it once listed no session and dropped every monitor, leaving the sidebar
empty until a manual refresh. The client's sidebar builds from the mirror's
first `rows` (`RemoteStore.applied`), not from a non-empty model, so a store
with no row still draws the Chats header.

**A transcript changed after a scan looked is followed by a scan that starts
after the change, by itself** (`tests/test_store.py`'s `scanned_store`, which
holds scans, landings and timers until the test runs them). Four rules hold it:

- **A monitor lives as long as its folder is listed** (`_monitors`, by path;
  `_setup_monitors` adds and drops, and replaces none). A cancelled
  `Gio.FileMonitor` delivers nothing, an event already under way included, so
  replacing them all at each landing lost the file written since that scan had
  looked. `_watch` is the one place that makes one; a folder it is refused for
  is asked for again at the next landing.
- **Watch, then look.** `start()` makes the monitors before its one scan, and a
  monitor made at a landing (a new project folder) asks for a scan after it.
- **A `refresh()` during a scan is one more scan after it** (`_rescan`), however
  often it is asked, also when the landing raises (`_on_scanned`'s `finally`).
  That and a monitor just made are the only reasons for a landing to start a
  scan.
- **A debounce due during a scan stays queued** (`SOURCE_CONTINUE`) and is asked
  again a debounce later. Never make it set `_rescan`: a session that writes all
  the time would run scans back to back once a scan outlasts the debounce.

A scan that raises is logged and lands None: the rows stand, the gate opens, and
nothing retries before the next event or refresh. A scan whose thread cannot
start lands nothing, so `refresh()` opens the gate itself, with the same words
for what comes after. A folder removed and made again
between two landings keeps its monitor, which is blind there for up to about 4.6 s
(GLib 2.88's poll of missing paths, measured) and then reports the folder itself
as created, which is a scan; its parent's monitor has reported it at once. So a
file written there in that time is late by seconds, never lost.

`SessionItem` properties the sidebar binds to:
`display_name`, `subtitle`, `preview`, `favorite`, `status` (`""` | `open` |
`attention` | `background`), `state` (`""` | `interrupted`), `busy`, `unread`,
`syncing`, `backgrounding`, `can_background`, `background` (`""` |
`running` | `pending`: the service's word that the row's conversation runs
as a /bg agent), `running`, `lent` (`""` | `net` | `exec`: what **this
device** lends the row's session, client reach; never an `item` field, the
app sets it through `RemoteStore.set_lent`, and the row shows a mark and offers
*Stop Client Access* while it is not empty), `unseen_command` (below: *A
command nobody sees*). `unread-changed`,
`busy-changed` and `archived` signals fire from the setters so the badge and
notification center follow without callers remembering to announce.

Two traps in `_apply`: it **deletes the item of any out-of-sight session**, so
`set_unread(id, False)` after an archive is a silent no-op — anything that
takes a row out of sight must clear what it carried first (`_put_away` is
that hook). And `display_name` is a precedence chain: manual name > CLI title
(only when `cli_title_sessions` is on) > generated title / PR title > local
first-words title. A manual rename always wins.

`store.pr_store` is the PR hub (see `collins-pull-requests`). `titles` are
requested for sessions that appear while the app runs (the backlog at launch
gets the free local title only) and persisted so each is generated once;
`prattach` reads each new session's first prompt for PR URLs the same way
(URLs only — a bare "PR 12" is not attached). `store.is_virtual_project(name)` (flagged **and** no sessions) is the
question "does this header stand for a folder with nothing in it";
`state.is_virtual_project` alone is stale data.

## The store and the state over the API (`remotestore.py`, `remotestate.py`)

**`store.lookup` and `store.page-archived` answer with the `item` records**
(`sessions`; server-side spec ruling 25), which `RemoteStore._take_records`
validates and applies before the call returns, so `get_session` and `sessions`
hold them with no drain: the reply comes on the sync channel, the `item` events
land later on the primary and merge the same fields. A call can come from inside a
landing, so nothing here may run other landings.

**A row with no transcript.** `RemoteStore._session_from` builds a `Session` for
an `item` with no `path` (`Path()`, so `Session.has_transcript` is False; every
scanned session has one): the row shows, and the row menu leaves out Details,
Replay, Export, Reveal and the two trash items (server-side spec D6). A menu
built as it opens asks `apilink.has` then; what the sidebar built at
construction follows a hello in `apply_families` (the usage panel, *Clone
repository…*, *Restart service*, the package repository item).

Collins is two processes (split-service spec §3.1): the `SessionStore` and
the `AppState` above are **the service's** (`collins-service`, a GTK-free
process). `service.core.ServiceCore` owns them (`ServiceCore.with_state()`
builds the state with `migrate=True, device=False`; `start_store()` the
store) and `service/storefeed.py` publishes them. Everything in the window
— `app.state`, `app.store`, `window.state`, `window.store`, the sidebar,
Preferences, the tabs' settings dict — holds the client's **mirrors** on one
`api.client.SocketLink` the connection manager (`connection.py`) keeps up —
to the local service, or to one on another machine through the ssh forward
of `sshforward.py` (the connect dialog's *Connect to…*, `--connect NAME`;
the terminal-tab skill has the detail). A switch of connections empties
nothing by hand: `App.switch_connection` detaches every tab, `_on_connected`
resets the mirrors and the new service's snapshot reconciles the sidebar's
rows, so the old rows stand under the "Reconnecting to <name>" banner until
it lands; `last_connection` in `ui-state.json` is what the next launch
connects to.
The link has two WebSockets: the primary carries the subscription, every
event, every output frame and `send`; the **sync channel** answers `call`,
which blocks its caller (the main thread included) for up to 10 s. Never
`call` from the link's I/O thread (its callbacks): it deadlocks on its own
reply. `subscribe` is the one `call` sent on the primary: its snapshot lands
as events ahead of the reply and the main thread drains the landing queue
while it waits, so the mirrors are filled when it returns. (A third, the
reach channel, carries nothing of the store's: `collins-terminal-tab`.) A reconnect
resubscribes and `reset()`s and refills both mirrors.

- `RemoteState` *is* an `AppState` (subclass): the same methods and
  attributes, every read local. Its `_load` reads only `ui-state.json`;
  `save()` diffs `state.SHARED_KEYS` against what was shown and sends each
  change as `state.set` (map keys per entry, the rest whole). Writes are
  **optimistic**: the mirror holds the new value at once, the key or entry
  is *pending* until the reply, and a `state.set` event for a pending
  mark only updates the confirmed copy (the optimistic value holds). On
  the reply the service's last word wins; on a refusal the mirror reverts,
  `connect_changed` listeners hear it with `reverted`, and the window's
  toast says "Not saved: <reason>". `get_setting` reads this device's
  `UiState` first for a device key. `session_drafts` is debounced 500 ms
  per draft; `flush_drafts` sends what waits (the window flushes on every
  stash, its own close, blur; the app on shutdown).
- `RemoteStore` has the store's four signals (`refreshed`,
  `unread-changed`, `busy-changed`, `archived`), a `Gio.ListStore` of
  `SessionItem`s and the store's lookups and mutators. The snapshot sends
  an `item` per row and one `rows`; each service refresh sends the items
  that moved (changed fields only) then `rows`, which is the client's
  `refreshed`. An `item` carries `resume_cwd` (where a resume starts, the
  scan's `Session.resume_dir`; the mirror's `Session.resume_at`), and the
  paths a row shows are abbreviated with the service's home
  (`service.status`'s `home`, kept on the link: `apilink.service_home`,
  read by `formatting.display_path` and `sidebar._abbreviate_path`;
  nothing is abbreviated before the service said, PR-3.0 item 3). **Busy, unread and status are the service's**:
  the tracker runs there (`service/tracking.py`, D29) and sets
  `busy` and a counted finish's `unread` on the items itself; the client
  sends `store.flags` only for what the person did at its screen —
  `status`, `unread: false` (`unread: true` is still accepted: a
  notification's flag by focus, the placeholder handoff) — and `busy`,
  `backgrounding` and `can_background` from a client are refused (the last
  two are the background agents', below). The property
  moves when the `item` comes back (a moment later, over the socket). The
  sandbox host and the live grants are the core's too
  (`ServiceCore.start_sandbox_host`); the box a resumed or forked session
  runs in is minted on the service at its spawn, and settled against the
  id when the session resolves. **Archived sessions
  are paged**: not in the snapshot; `set_show_archived(True)`,
  `archived_sessions()`, `archived_breakdown()` and the `sessions`
  attribute (every session, as before) page them in once
  (`store.page-archived`); `get_session` of an unseen id asks
  (`store.lookup`). Per-refresh readers use `known_sessions`,
  `summary()` (the footer's counts), `has_archived()` and
  `session_count()`, which never page.

**How a mutation flows.** `remotestore.RemoteStore.rename(sid, name)` →
`RemoteState.request({"t": "store.rename", ...}, mutate=lambda:
state.set_name(sid, name), applied=re-project the row)` → the mirror
changes, the mark is pending, the row's name shows → the service's
`_req_store_rename` runs `SessionStore.rename` → its save publishes
`state.set names/<sid>`, its refresh an `item` and `rows` → the reply
settles the mark. **To add one**: a `store.<verb>` type in
`api/protocol.py` (bounded fields, a sample and reply in
`tests/test_protocol.py`, the type list), a `_req_store_<verb>` in
`service/core.py` calling the store's method, and the mirror method in
`remotestore.py` — optimistic through `state.request(..., mutate=...)`
where the client can compute the state change, a plain
`state.request(msg)` or `link.call` (when the caller needs the reply)
where only the service can. A new **state key** goes in
`state.SHARED_KEYS` (attribute, form, cleaner, writable) and travels by
itself. Folder trust is `store.folder_trust` / `trust_folder`
(`trust.check` / `trust.grant`), the CLI's config being the service
machine's. `store.pr_store` is the mirror of the service store's
`PrStore` (`remoteprs.RemotePrStore`), and the sandbox host keeps
the service's own `AppState`. `notifications`, `diff_notes` and
`pending_diffs` are written by the service alone (not `writable`): the
history through its notification center, the marks through
`service/diffs.py`, the pending show_diffs by the tools.

**The service's files and the proof.** `$XDG_RUNTIME_DIR/collins/<app id>/`
holds `api.sock` (0600), `service.lock` (an `flock` held for the service's
life: the single-instance guard) and `local-proof` (32 random bytes minted
at each start; with no runtime dir, `~/.local/state/collins/<app id>/`).
The `local` capability is proven by reading that file, and **the client
computes the path for its own app id itself** (`api.client.read_local_proof`:
`O_NOFOLLOW`, a regular 0600 file of its own uid holding exactly 32 bytes,
else it sends no `local` at all): a service that names a path in its hello
is never obeyed, or a hostile remote would read `~/.ssh/id_ed25519`.
Nothing is gated on `local` yet. The window's tabs are `open_tabs` (session
ids, or `pty:<id>` for an unresolved one, in tab order) in the per-service
block of `ui-state.json`, written on every open, close and reorder, frozen
while the link is down; the active one is reopened at launch and on a
reconnect that finds no tab (attached where the CLI still runs, else resumed); a shell-only tab is never in it.

**A spawn is refused while the session runs.** A `spawn` for a session that
already has a live agent pty whose CLI runs (not to fork it, nor against a
fork that wears that id) is refused `refused` with `protocol.ALREADY_RUNNING_MSGID`
and the pty id in `args`, so two CLIs never write one transcript; the
window attaches to the named pty instead. A shell-only agent pty is closed
and the resume proceeds.

**Long-running operations are jobs**: a `job.start` request
(kind and arguments, answered with an id) and `job` events (`running`
with progress or a partial result, then `done`, `failed`, `refused` or
`cancelled`), run by `service/jobs.py`'s `JobRunner` on daemon threads and
read through `jobclient.start(kind, args, on_event)`. A job in flight when
the link is lost never reports again (the service forgets a gone client's
jobs; the reconnect is a new client), so `App._on_connection_lost` calls
`jobclient.reset(link)` and every watcher hears one final `failed`
("The connection to the service was lost"). Worktree recovery
(`worktree.trash`, `worktree.restore`: `sessions.trash_worktree` /
`restore_worktree` on the service's machine), the chat folder made and
trusted before its session starts (`chats.trust`: `chats.create_chat_dir`
then `trust_chat_dir`), the clone and the repository list it picks from
(`clone`, `clone.repos`) all go this way; the dialogs keep their
confirmations and read the events.

**The Markdown export** (PR-2.8) is `store.transcript-export {session}`:
the service takes the session, its display name and its transcript's
path from its own store (the request names only the session; the path
must pass `transcript_path_allowed`), runs `sessions.export_markdown` on
a thread (`Files._later`) and answers the text, a chunked field bounded
at `protocol.TRANSCRIPT_EXPORT_MAX` characters (a render over it is
refused, never cut). `remotestore.transcript_export(session_id)` is the
blocking call; `MainWindow._on_export_save` runs it on a worker and
writes the file the native chooser named, which is this device's. The
window opens no transcript for it.

**`app.local` and the local extras** (§3.12, PR-2.8). `apilink.
is_local()` is the one reader of the link's `local` proof (D11), which
`SocketLink.connect` clears and only that hello's `prove_local` sets;
Preferences hides its Footer apps group, from the page and its search,
when it is False (`local_only` on the group, `_apply_filter`);
`App.local`, the file clipboard's scope and a dropped file's own path
all go through it. In the sidebar it gates the session row's *Open in
Ghostty*, *Open In…* and *Reveal transcript* and the project header's
*Open In…* (`show_row_menu`, `_show_group_menu`): hidden, not greyed
out, for a window that is not on the service's machine; *Open on
GitHub* is a web link and stays. The window's `open-ghostty`,
`open-folder`, `open-folder-terminal`, `open-folder-app` and
`reveal-transcript` actions return early too. Not gated, and still a
read of the service's file on this device that the pathless walker
cannot see (they go through `sessions` / `providers` / `replaymodel`,
which the service runs too): *Details…* (`provider.parse_details`),
*Replay…* and *Open transcript file*; reported with PR-2.8 for a ruling.

## AppState (`state.py`)

Sandboxing mirrors the worktree pair exactly: `sandbox_new_sessions` +
`project_sandbox` overrides (`sandbox_for_project`, the project menu's
*New sessions are sandboxed* check, shown only when `sandboxplan.
probe_reason() == ""`), plus the sticky `sandboxed_sessions` map a resume
reads — session id → the id of its box, its own `$HOME` (`is_sandboxed`
and `sandbox_box` follow the forward chain; `forward_session` carries the
entry; saved as an object, and a list from an older build loads as ids
with no box) — `sandbox_grants` per **session**, keyed by box id (an
entry keyed by anything else is dropped on load; written on the main loop
only), and `sandbox_project_grants`, the defaults a *new* session of a
project starts with (keyed by `sandboxplan.project_key`: a worktree's
repository; copied into a box's list once, when the box is minted).
`_forget_transcript` clears a trashed session's box and has it forgotten
— its grants with it; the flag stays. See `collins-sandboxed-sessions`.

`~/.config/collins/state.json`, written synchronously and atomically on every
mutation; `DEFAULT_SETTINGS` is the settings catalogue, each key with a
comment saying what it does and where it is read. `_load` migrates old keys
(`hidden`→`archived`, `auto_title_sessions`→`title_model`, the old
`panel_states` shape). Save writes every default back, so a new key exists in
every install after its first save. Beyond settings it holds names,
generated names, CLI titles, emoji, favorites, archived sessions and
projects, project order and expansion, per-project worktree overrides,
virtual projects, forward chains and pending detaches, process baselines,
`session_prs`, `session_attachments`, composer drafts, new-chat drafts and
notifications, and `service_id`. Persisted state is untrusted input: every
reader validates shape and drops what doesn't fit.

**The state split** (the service-and-client spec, §3.8; PR-1.4). `state.json`
is the *service's* half. This device's half is `ui-state.json` beside it,
written by `uistate.UiState`, which `AppState` owns: the settings in
`state.DEVICE_SETTINGS` (appearance, geometry, keybindings, sounds, tray,
Caffeine, the composer's, editor's and git page's looks; `SERVICE_SETTINGS`
is the rest, and the two must cover `DEFAULT_SETTINGS` exactly —
`tests/test_state_split.py`), and under `services.<service id>` the
per-session `panel_layout` and `editor_states` (the `AppState.panel_layouts`
/ `editor_states` properties read that block), `last_active_session` (an
`open_tabs` entry or a draft's id; a setting in the catalogue, stored per service: `uistate.SERVICE_SCOPED_
SETTINGS`) and `open_tabs`, the tabs this device had open on that
service (`AppState.get_open_tabs` / `set_open_tabs`; written and read by
the window, see `collins-terminal-tab`). **Nothing outside `state.py`
knows the side**: `get_setting`, `set_setting`, `update_settings` and the
`get_*` / `set_*` pairs route, `AppState.settings` stays the merged dict
the window hands to `SessionOptions`, and `save()` writes `state.json`
only — a mutator of a device record calls `_save_ui()`, and
`forward_session` calls both. The first start after the split (a parsed
`state.json` with no `service_id`) copies it to `state.json.pre-split`,
moves the device keys over, mints the id and rewrites — **`ui-state.json`
first, then `state.json`**, so a crash between the two leaves a file that
migrates again; the id is the marker, so the second start does nothing;
an unparseable file is left untouched (no backup, no rewrite); an
unwritable config dir is logged, nothing is written, the merged view
stands in memory and the next start retries. **Only the app's own
instance migrates** (`AppState(migrate=True)`, in `main()` and
`App.__init__`); the throwaway readers on worker threads (titles,
tokenrefresh, updatecheck, icongen, the dialogs) read the merged view of
an unsplit file and write nothing — and if one of them does save, the
migration is committed first, so a service-side write never strips
device keys that have not reached `ui-state.json`. **A downgrade** (an
old build run on the split file) saves `state.json` back without the id,
on default device settings and empty layouts; the next start of this
build re-migrates by *merging*: it adopts the one service `ui-state.json`
knows, takes a record from the file only where the file's entry is
non-empty, takes a device setting only where it differs from its default
or `ui-state.json` never held the key (`UiState.present_keys`), and never
overwrites `state.json.pre-split` (a `.<YYYYMMDD-HHMMSS>` sibling is
written instead). Mind that `./start-debug` sets only the app id, `PYTHONPATH` and `COLLINS_LOG` (its log file aside; after
stopping any debug service and keeper already running) and shares the
real config dir: a debug launch of a split build migrates the
user's real `state.json`, and the installed pre-split build then runs on
default device settings until the merge above brings them back. A corrupt
`ui-state.json` is copied to `ui-state.json.corrupt` before the first save
overwrites it. An unknown key in `ui-state.json` stays on that side
(`_ui_only_keys`), and a service key found there is ignored. The e2e
scripts seed `state.json` without an id and are migrated on launch,
which is fine: a seeded device key reaches `get_setting` the same way.
The `app_state` fixture isolates both files (`_ui_state_file()` follows
`_CONFIG_DIR`); a test of the migration constructs `AppState(migrate=True)`.

## The sidebar (`sidebar.py`)

`SessionSidebar` is a `Gtk.ListBox` of hand-rolled two-level rows:
`GroupHeaderRow` (a project; click on the title starts a session there, the
fold zone left of the title folds — hit-tested with a claiming
`GestureClick`), `SessionRow`, `PlaceholderRow` ("New Thread" / a Draft, for
a tab whose session has no transcript yet), `NewThreadRow` (an empty group's
offer). Rows bind to `SessionItem`; the list rebuilds only on
`order_changed`. Rows arrive with a `Gtk.Revealer` slide (placeholders, Undo
restores, New Thread offers) and leave with a CSS `transform: translateX`
ghost (`.archiving`). An archive's row leaves only once the session has
stopped: `MainWindow._archive_confirmed` greys it out (`hold_for_archive`)
while the session ends, in a tab here, in another window's or in none, the pty
leaving the mirror's table slides it out, and `_land_archive` archives when the
slide has played (at once with "show archived" on; a closing window,
a quit or a switch of connections flushes what waits, and after
`ARCHIVE_STOP_WAIT_S` the archive lands anyway and the service goes on ending
it). A bulk archive and a project's take their rows out at once.

**Putting a session away ends it** (`ServiceCore.end_sessions`, on the service
for whoever asks; `scripts/check_archive_stops.py`):

- What a row's gesture ends is `session_ptys(session)`: the ptys that run one of
  `AppState.own_chain`'s ids, the row's own and those it continued under **up to
  the first with a row of its own**. Never use the whole `forward_chain` to end,
  count or refuse. Opening does follow the whole chain
  (`RemoteStore.pty_to_open`, not `pty_for`): the later row's `moved` comes a
  moment after the forward, and a click in between must attach, not start a
  second CLI.
- A pty with no id is ended by no archive of a session; a project's archive ends
  it by its directory (`project_ptys`). A fork's has none before its first prompt,
  and for its whole life where it wears its origin's id (a CLI with no
  `--session-id`, unsandboxed); otherwise its row's archive ends it like any.
- `store.trash` and `store.delete` are deferred: they end, wait until the
  processes are gone, look again (`_still_in_use`), and leave the file with a
  reason in `errors` when somebody may still write it. `unnamed_writer` is
  evidence for a **refusal** only, never for ending a pty.
- `worktree.trash` is refused while a CLI runs in the directory and waits for
  one that is stopping.
- Nothing ends a session on its own account: not the start of the service, not
  the automatic delete (which skips a running one), not a restore.
  `note_archived_running` says once per install what an older version left
  running (the ptys, then the background agents once their list has been read;
  a half it could not see is not marked as looked at, and an unread keeper
  hides both; a list that is late is told of by the poller, `on_first_read`,
  and nothing polls for it), and `win.stop-archived-running` ends it when asked, by
  `_stop_session` and never by a `store.archive`: that would write a flag of
  its own on a session only its project hides.
- One session is always the single road (`_archive_session`), picked in select
  mode too. A project that holds one stays a project's archive.
- The window's counts are for its questions. `is_busy` and `background_of`
  answer for a session with no row too, as `page_archived_again` last fetched
  them.

**A background agent is stopped only by a person's answer**
(`scripts/check_archive_agents.py`). An archive, a trash, a delete and *Stop
Them* of a session whose `background` is set go through two jobs of
`service/bgagents.py`, and no `store.*` request, setting or timer starts them:

- `agent.check {session}` reads `claude agents --json` afresh and answers `{job,
  cwd, worktree, dirty, shared, finished, can_stop[, error]}`. `job` null beside a true
  `can_stop` is "no agent runs it" (`background` is chain-wide, the check goes by
  `own_chain`): the gesture goes on as for any session.
- `agent.stop {session}` reads and judges everything again, refuses a shared
  worktree, runs `Provider.stop_background_argv` (`claude stop <job id>`, the id
  off that reading, held to `_JOB_ID`; never `kill`, `rm` or `respawn`), then
  reads the list up to three times: done means the job is gone from it or
  terminal. The CLI's exit status is documented nowhere and is not asked. A
  command that ran out of time is judged by the list too, but one still up on it
  is `unsure` then, as is a list that cannot be read after the stop.
- **Two refusals pass by themselves.** `ENTERING_MSGID` (`entering: true`): a
  session launched with `-w` in the agent's repository is in no worktree yet, and
  the CLI may be about to hand it that one (`Session.entering_worktree`, asked in
  the last look through `ServiceCore._entering_worktrees`). It counts only with no
  id yet, a CLI that has not left, its cwd in no worktree but the launch
  directory's, and for `WORKTREE_ENTER_S` (120 s) after the line was typed: one
  standing at a trust question would refuse every stop for good. **Two sessions
  it misses, both accepted**: one whose CLI stood at a question (folder trust, a
  login) for more than those two minutes and is answered while a stop runs, and
  a `-w` typed just before a service restart (the typed time is not saved, so an
  adopted session never counts). `agent.check` does not know of the refusal: it
  still says `can_stop`. The window shows it with *Close* alone. `SETTLING_MSGID` (`unsure: true`): the late hold
  below.
- **Three endings, three wordings** (`archiverules.not_stopped`): a refusal with
  a `path` is the worktree somebody works in; `unsure` in the args (`jobclient`
  puts it there too, for a connection lost with the job under way) never reads as
  "leave the agent running"; every other refusal and failure is its own words.
- **What cannot be told is not stopped.** `Provider.read_agents` is None for a
  list that could not be read; `background_agents()`'s `[]` for that would read
  as "no agent", so never use it to decide a stop. A worktree `git status` fails
  in is dirty and cannot be stopped. *Shared* counts every other listed job, a
  finished one too (the CLI keeps it to be opened again there), a foreground
  session of another terminal, and any pty of the service's in that directory.
  `finished` is a finished job as the only one: a sentence of its own, and
  *Archive Only* for an archive.
- **The worktree is held from the last look to the end of the stop**
  (`_held`): taken in that look's own landing on the main loop, so that no spawn
  falls between, and released in `agent_stop`'s `finally`. A look the job's
  thread gave up on takes none, or nobody would release it. While it is held
  `ServiceCore.held_msgid` refuses every spawn in the worktree (`_spawn_pty`,
  the one place that forks a pty), a resume whose transcript goes back into it
  (`held_transcript`: by its last 64 KB and the directory it is filed under,
  never the whole file, on the main loop),
  and a `-w` launch anywhere in its repository (`held_repository`: the CLI may
  hand it that very worktree). **Every place that types a launch into a shell
  that is up asks too** (`Session._held_off`, right before the line is
  written): a restart, a worktree put back, a `-w` whose fetch was running when
  the stop began. Refused, never made to wait. A `claude` in a terminal outside
  Collins cannot be held off.
- **A stop nobody knows the end of hands its hold on** (`_late_holds`), since the
  daemon may still take the worktree: until a job's own reading of the list
  (`_read_agent`: every `agent.check` and `agent.stop`) has neither the session
  nor the job as up, and `HOLD_UNSURE_S` (120 s, a timer) at most. **The poller's
  readings let go of nothing**: they have session ids alone, and the job may be up
  under another. Nor does a reading that failed. An agent in no worktree leaves
  no hold, and may be asked to stop again. Everything that asks `_held` asks both
  (`_holds`).
- In the window: `_check_agents` (all of a gesture's, before anything is asked),
  the dialog, what the tabs would lose (`_ask_every_window`: each window asks
  about its own, and a Cancel in any cancels all of it), then `_stop_agents`,
  one after another,
  **the stop first and the archive only after it**. `_stop_agent_first` is the
  road of one session, in front of `_set_archived` and behind a trash's own
  confirmation; several have the agents' sentence in the one dialog. A project
  is all or nothing: the first failed stop is the last one tried, and its dialog
  names the agents stopped before it. An agent the CLI lists with no session in
  Collins is neither stopped nor mentioned.
- `store.archive` from anyone leaves the agent running, and `store.trash` is
  refused while one runs as far as the poller's last reading knows
  (`BackgroundAgents.runs_as_agent`): not before a first one.

**Row menus outlive the rows.** A rebuild (`_rebuild_rows`, an archive
landing among its causes) destroys every row, and a popover parented on one
dies with it. So a right-click menu is parented on the sidebar, its click
translated at the press (`_from_row`; `_popup_menu` takes sidebar
coordinates), and `_drop_stale_menu` closes it after a rebuild only when what
it is about left the list or one of its toggles (archive, favorite) was worded
for a state that has changed.
`scripts/check_row_menu_rebuild.py` holds it.

**A dropped row is freed in the rebuild itself** (`check_widget_leak.py`'s
`sidebar_rebuild`: every kind of row, by its reference count). So nothing a row
starts may count on the row being there when it ends:

- Every handler of a row, of its buttons and controllers, and those it puts on
  the `SessionItem` and the PR hub, goes through `weakly`, and so do the callables
  its PR menu is given (`prmenu.ActionHost`, the way back from a PR's actions).
  `prmenu`'s own handlers take the popover the same way: a button in it that
  held it kept the menu, its host and the row. A row's `_sidebar` is a plain
  reference, since the sidebar outlives the rows. `do_unroot` still disconnects
  from the item and the hub at once.
- **What a row asks for lands without it.** The fetch behind a PR mark's menu
  (`_fetch_prs`) goes into the hub when the row has gone, whose signal tells the
  row that took its place; `ActionHost.refresh`, called seconds after the click
  that merged something, fetches for the session when its row has gone. A callable
  that is weak and silent there would leave a merged PR looking open.
- **A worker thread carries `weakly.ref(row)`, never the row or a bound
  method**: the last one to hold a widget finalizes it, and a worker must not.
- A menu or a dialog that waits for an answer keeps the key (`group_key`, the
  session id) and looks the row up again.

**Guide lines** are the 2px left border, ranked by CSS source order: idle
rows draw none; `.running` (a tab is open, or the session runs with none: in
the service or under `/bg`) is a still grey line (the card's own border, no
color rule) and a full-strength title;
`.interrupted` is red (the last
transcript event was the user stopping Claude — it stands until the session
moves on); `.running.busy` is the moving blue barber pole; `.unread` pulses
green. An animated property outranks later plain rules, so the unread
animation's selector excludes every status that outranks it.
A tab's close takes the row's flag off; its detach, which every switch to
another session is, leaves it (`MainWindow._sync_status`'s `detached`).

**Running rows** (spec §3.21, D31). `SessionItem.running` is
the service's word that an agent pty runs the session: an `item` field
(`StoreFeed.item_fields` asks `ServiceCore.running_sessions`, and
`refresh_running` sends it when a pty spawns, resolves or exits) and the
rows of the pty table the subscription carries (`pty` events with
`table: true` — the snapshot's, an agent's spawn and resolve — and
`pty-exited` with `table: true`; `api.client` routes a table event to the
mirrors only, never to a view). `RemoteStore` keeps the table
(`agent_ptys`, `pty_for(session)` through the forward chain,
`unresolved_ptys`, `pty_running`) and emits `running-changed`. A pty whose
session is not bound yet has no session in it: the id its CLI was launched with
is in the service's own row alone (`minted` in `state.json`). A fork's
pty is a new session's: nothing, then its own id. (With `fork` on, a CLI with no
`--session-id`, it names the forked id once a sandboxed fork's resolver found it,
else nothing: `ServiceCore.agent_pty_sessions`.) A fork's spawn is never
refused for its origin's pty, nor the origin's for a fork's. Only a pty
whose CLI runs is in the table: the facts' `running_command`
(`SessionRecord._send_changed` → `ServiceCore.cli_changed`) adds the row
when the CLI comes up and sends a table `pty-exited` (status null, the
pty alive) when it leaves, so a shell alone is no running row. A table
exit also clears the session's `running` field in the mirror. A `SessionRow` whose session
runs with no tab here takes the same `running` class as one with a tab, so
it poles and pulses alike (the service's busy and unread verdicts reach such
a row too; there is no detached look any more); an unresolved pty with no tab on this
device is a running `PlaceholderRow` "New session" keyed `pty:<id>`
(`SessionSidebar._unshown_ptys`, `pty_shown` from the window), opened by
attaching.

**A command nobody sees.** `unseen_command` is an `item` field too: a program
runs in the foreground of one of the session's panel shells and no client,
anywhere, is attached to its agent's pty or to a shell of its. The service's
word (`PanelShells.unseen`, a set of history ids; `ServiceCore.unseen_command`
reads it through `_own_ids`, so a row says it for a later id it speaks for, and
is told of every move until it no longer does: `_unseen_spoken`),
sent by `refresh_running`. `PanelShells.sync_unseen` works it out at every
`judge` (each attach, detach, re-key and owner move), at an exit, and every
`SHELL_BUSY_POLL_MS` while a shell is filed under a session: nothing reports
that a command began. A shell of a new-chat draft or of a session with no id
counts for nothing, there being no row. `store.flags` has no such field.
The row's word for it is `ShellMark`, a dim terminal icon right before the
`LentMark`, up while the property holds and with no other test: a tab here is an
attachment, so the service has said no already. No signal of the store's, no
notification, nothing on a placeholder row.

**Which sessions are working** is `activity.py`, GTK-free: `ActivityTracker`
is marked by (in order of trust) the CLI's own OSC 9;4 progress termprop
(`ProgressWatch`, coaxed out of the CLI by the env spoof in
`service.session.agent_environment` — `ConEmuANSI=ON`, `TERM_PROGRAM=kitty`
— and read off the stream filter's `Progress` events on the service),
first-column screen motion (`SpinnerWatch`), the pty's output after the
filter, coalesced to the screen's 50 ms settle and filtered by `EchoGate`
(drops what the app itself caused), a `/proc` poll for live descendants
below the agent (`proctree.has_live_descendant`, minus the persisted
plumbing baseline so MCP servers don't read as work; the agent is found
by the program its argv runs, `proctree.argv_is_agent`, never by "claude"
anywhere in the command line, which every Bash tool call's
`bash -c source ~/.claude/shell-snapshots/…` carries), and for sessions
attached to a background agent the `claude agents --json` busy status
(`bgstatus.BackgroundBusyWatch`, since a `/bg` agent's env is scrubbed and
speaks no progress). All of it runs on the service
(`service/tracking.py` `ServiceActivity`, `tests/test_tracking.py`).
Ungated sources are held on fresh spawns until the gate arms
(`ServiceActivity.startup_held`): on a "\r" in a client's input frame (an
Enter typed into the VTE, `ServiceActivity.on_input`; the pole starts
pre-emptively on a bare Return alone — Alt+Enter and a pasted newline arm
the gate but start no pole, as the window's Enter key was the one starter)
*or* on a "\r" the
session writes itself (`Session.write_text` pokes its own gate and tells its
host `input_sent`, which the service's `SessionRecord` hands to
`ServiceActivity.input_sent` for the baseline's last pristine snapshot; the
app's writes take the service's pty, never the VTE, so a new-chat send, a
composer send or `start_session` would otherwise never arm it — the
regression that once left every such tab without a pole, fixed in PR 602). The busy→idle edge is
`ServiceActivity._on_finished`: a counted one flags unread, tells the
session's clients (who refresh PRs: `MainWindow.run_finished`), and is the
edge any "do this when the session is done" feature should ride — but it is
judged against the session's transcript first (`service/finish.py`
`FinishJudge`: `activity.FinishLedger` over `TranscriptModel.stamp`; the
CLI's idle repaints land redraw-inferred edges with the transcript
unchanged, and those are held, then dropped; a background task's interim
wake-up turn is counted by the ledger and not landed — see
`collins-notifications-and-tray`), so ride `_land_finish`'s verdict, never
the raw tracker edge. A progress
termprop clear (and a background agent's idle reading) does not land that
edge at once: the CLI (2.1.261) also clears the hint for a beat between tool
calls, so `finish(grace_s=PROGRESS_FINISH_GRACE_S)` arms the finish for 3 s
and the next busy hint `resume`s it; the pole stays up through the wait, and
the sweep leaves an armed session to its grace (a redraw mark on `IDLE_S`
inside it can't time it out early). The latest `mark` decides the deadline,
so while the hint reads busy (`ProgressWatch.busy`) the service's redraw marks
carry `PROGRESS_IDLE_S` too — on the default `IDLE_S` they cut the agent's
word down to 2 s of screen silence, and a main loop stalled that long landed
graceless finishes (unread flag, notification) mid-turn. Probing the CLI
(2.1.261) from a bare pty showed the hint held busy straight through tool
loops, hooks, the auto-mode classifier, thinking and 40 s tool runs, with
0/3 flapping only in the first seconds of a turn's stream; `COLLINS_LOG=DEBUG`
logs each hint reading and each finish the tracker lands or disarms.

**Background agents** run on the service (split-service spec §3.22): `service/bgagents.py`'s `BackgroundAgents`, built by
`ServiceCore.start_background()`, owns `bgstatus.BackgroundStatusPoller`
(which polls `background_agents()` on a file monitor over `~/.claude/jobs/`
— used only as a wake-up, never parsed — plus explicit events; the
`background_status_poll` setting, read on the service and re-read after
every settings write, is a 20 s timed fallback), the /bg handoff (a
session's `close {mode: background}` runs `handoff`: the pending detach
written, the agents listed so far noted, the fork watch's 30 × 1 s thread,
every row standing for the session `backgrounding` until the match, the
watch's give-up or the 45 s safety timer; `record_forward` on a fork; the
CLI nudged 700 ms after a confirmation), the replay of pending detaches
at service start, *Repair session link* (the `session.repair` job: the
inputs read on the main loop in `_req_job_start`, the match on the job's
thread, the forward recorded back on the main loop before the outcome),
each row's `can_background` (`bgblock.background_blocker` over the
service's live sessions; one handoff app-wide), and the busy feed into the
tracker (`ServiceActivity.background_busy`) while a session is attached
to a background agent. Its outputs are item fields: `background`,
`backgrounding`, `can_background`. The window is a reader: the mirror's
`background-changed` runs `MainWindow._on_backgrounded`, which re-syncs
the row's status (`_row_status`: a row with no tab is `background` when its
item says so). The window never sends a /bg (no button, dialog answer,
quit or archive choice does: each is a Detach), so it reads no gate:
`window.py` imports nothing of `bgstatus` or `bgblock`
(`tests/test_client_boundary.py`). No button or menu item
detaches (switching sessions and the close dialog's default do). The service
applies the gate itself too: a `close {mode: background}` its `blocker`
refuses (a sandboxed session, a fork, a handoff in flight — another
session's, or this session's own still pending) is refused with the reason
as msgid, nothing is marked, and the window's `_graceful_close` falls back
to the graceful exit. Known gap: `open_session` attaches to a live fork
when the row's `background` is `running`, which is chain-wide (any id of
the chain listed), where the window used to ask whether the forward's
*target* was listed; after an in-place detach of an older id of the
chain it can bind the tab to a stale fork. Rare; the exact fix is a
`listed` id field on the item, deferred.
Current CLIs detach in place (same id keeps running); older ones forked to a
new id, which `AppState.forward_session` tracks so the old row is replaced and
names/favorites/panels carry over. Anything mapping session→row must go
through the forward chain (`_rows_by_session`), never the raw id. The daemon
lists a finished job indefinitely and refuses a plain `--resume` for any
listed id, so resume checks use `include_finished=True`; a job left listed
also means `_is_detached()` stays true for an attached tab — pair "detached"
checks with "has no tab". Stopping stray duplicate `/bg` jobs can delete a
worktree other jobs share. The daemon is spawned by the first `/bg` on the
box, so under Collins it is a grandchild of the service's pty, but it is
**not the service's**: the unit ships `KillMode=process` (spec D52), so a
stop or restart of the service — *Restart service*, a package upgrade,
`systemctl --user restart` — signals the service alone and leaves the
daemon and every `/bg` agent running; since PR-3.6 the foreground
sessions run on too (the keeper holds their ptys; the next service
adopts them and their rows stay `running`), and without a keeper the
service ends them itself, gracefully and resumable. The restart dialog
(`quitrules.restart_body`) says which, and counts the `/bg` rows as
surviving either way.
A service *crash* also leaves them (the daemon holds no pty of the
service's); only the foreground ptys die of SIGHUP.

**Archive** is the user's "done with this" gesture and holds most of their
data (100+ sessions is normal). `win.archive-session` is a **toggle** (the
row button); `win.archive-session-now` / `MainWindow.archive_session` always
archives. Either rides the normal tab-close flow when a tab is open, so an
archive can be declined — never assume it landed. A fully-archived project
keeps its header only while sessions still exist on disk. Bulk deletes
confirm with the blast radius (counts, projects that vanish) and use the
system trash. With `archive_on_claude_ai` on, user-driven archives mirror to
claude.ai on a background thread (`remotearchive.py`), best-effort. A single
archive also settles the session's worktree (the `archive_worktree` setting:
ask | always | never). With "ask", `MainWindow._set_archived` asks *before*
anything is archived (`_ask_worktree_then_archive`: the dialog has Cancel,
and Cancel must leave the tab and row untouched); a Trash answer is parked
in `_worktree_deletions` and acted on by `_settle_archived_worktree` once
the archive has landed on a stopped session — the move always comes last.
"always" probes and trashes at that same landing. `sessions.
removable_worktree` finds the worktree the transcript still records on
disk, `sessions.trash_worktree` (the service's `worktree.trash` job)
moves it to the system trash (`worktree
unlock`, then `Gio.File.trash`; git's registration and the branch stay,
so the entry lists as prunable until gc forgets it), never while the
session is detached or another tab / background agent works in it, and
never for bulk archives. The transcript read is the service's
(the `worktree.check` job, `{session}` → a result of `removable`, the
worktree state or null, and `shares`, whether the session runs on as a
background agent or one works in there: the transcript read on the job's
thread, the sharing judged on the service's main loop; a verdict that
does not land within `core.LANDING_WAIT_S` answers `shares: True`, the
safe direction — a false "unshared" would trash a worktree an agent
works in), awaited as a job
event; the open tabs that may
work in it are the window's to count (`_worktree_in_use`). The archive's
Undo (`_undo_archive_now`) restores
the worktree with the session: `_trashed_worktrees` holds the records while
the undo is armed, `sessions.restore_worktree` reads the freedesktop trash
(home trash and the mount's `.Trash-<uid>`) back by `Path=` and re-registers
the worktree by hand if git pruned it meanwhile. GLib refuses to trash on a
"system internal" mount (tmpfs) unless it shares the home filesystem — an
error dialog then, the worktree stays; `scripts/check_archive_worktree.py`
stages under `~/.cache/collins-e2e` for that reason and drives all of it.

**Automatic delete** (`autodelete.py`, GTK-free): `AppState.set_archived`
stamps `archived_at` (first archive wins; a restore drops it; archives from
before the stamp are stamped at first read, never earlier). The
`auto_delete_archived_after` / `auto_delete_archived_unit` pair (0 = never,
the default; month = 30 d, year = 365 d) is read by `autodelete.maybe_sweep`,
which the service runs on its own timer
(`ServiceCore.start_housekeeping`: after the store's first scan, then
hourly; the e2e probe's door is `debug.sandbox` → `sweep_archived`); a
cache file (`archive-sweep.json`, the service machine's) holds it to one
sweep a day. The trash goes through `ServiceCore.trash_expired_archives` —
the manual bulk delete's path minus the dialog: running sessions (any live
agent pty on the service — `agent_pty_sessions(include_finished=True)`, so
a tab left at its shell or a spawn not yet resolved counts, as "a tab is
open" did — or a background agent) are skipped, an emptied project
is kept as a header, and each trashed session is forgotten on the service
(`forget_session`) with a `forgotten` event so every window drops its tab,
layout and Undo for it. A forgotten transcript's files and records
(panel history, PRs, images, draft, box) go through `store.forget` from
the window's `_forget_transcript` too. Sessions out of sight only because their
*project* is archived carry no stamp and are never swept.
`scripts/check_auto_delete.py` drives the row and the sweep.

**Trust.** `trust.py` walks `~/.claude.json`'s `hasTrustDialogAccepted`
entries up the ancestor chain (the CLI honours ancestors), and asks the
"Do you trust this folder?" dialog before a first launch. `claude -w` checks
the **exact** directory, so `trust.trust_launch_dir` writes it (and the repo
root) before a worktree launch.

**Chats** (`chats.py`) are ordinary sessions whose cwd is a throwaway dir under
`~/.local/share/collins/chats/`, shown as a pinned virtual project. On its
first scan the app **reaps chat dirs no discovered session points at** — which
is why every throwaway instance must set `COLLINS_CHATS_DIR`. A swept or
trashed chat folder is made again by the service before a spawn in it (an
agent's or a panel shell's) and by the `chats.trust` job given a
`cwd`; the client never creates one.

**Project icons** (`projecticons.py`): a `project-icon.svg` at a project's
root replaces the folder icon, gated by `usable_icon_bytes` (SVG only;
`data:image/png` hrefs allowed, nothing else). Generated icons pass the
stricter `usable_generated_icon_bytes`. Rasterized via `svgtexture.py`.
**The file is the service's** (PR-2.7): `GET /api/blob?kind=icon&root=`
(`service.blobs.read_icon`: `O_NOFOLLOW`, 256 KiB, the gate, tagged
mtime-size; 403 for a root the service doesn't know, 404 for none), and the
client's `remoteicons.icon_bytes(root, on_ready)` answers what it holds at
once (None before the first fetch), re-checks it past `REFRESH_S` (10 s; a
304 when nothing moved) and calls *on_ready* when the answer changed; the
gate runs again on landing. The group header (`_on_icon_bytes`), the
new-chat screen and the notifications (the sheet's refresh) re-draw on it;
`remoteicons.forget()` after an `icon.save` makes the forced rebuild fetch
the new one. `projecticons` keeps the gates and reads no file.

**Uploads go with their session** (PR-2.7, D37): `store.trash_many`
trashes `~/.local/share/collins/uploads/<id>/` with the transcript
(`_trash_uploads`, unlinked when the trash refuses the mount) and `delete`
unlinks it — the archive sweep runs through `trash_many` too; the pending
uploads (`_pending/`, made with no id) are no session's and go after a week
on the service's housekeeping tick (`ServiceCore.sweep_pending_uploads`, on
a thread). A session the service no longer knows — not an agent pty's, not
in the store's last scan: the CLI's own `cleanupPeriodDays` took the
transcript, or it went outside Collins — never reaches `trash_many` or
`delete`, so the same tick removes its `uploads/<id>/` once the directory
is a day old (`ServiceCore.sweep_orphan_uploads` → `uploads.sweep_orphans`:
the known ids gathered on the main loop, the removes on a thread, nothing
before the store's first scan, a planted link never followed; a scan that
listed no session at all is not trusted and the thread checks the projects
directory is readable before it scans the uploads — `providers.discover`
answers `[]` when `~/.claude/projects` is not there, and an unmount must
not read as every session gone; and the sessions and the uploads must be
of one world, `uploads.sweep_refusal`: with the projects directory
anything but the CLI's own — `COLLINS_PROJECTS_DIR`, every check, capture
and test — the sweep is refused, logged once, unless `COLLINS_UPLOADS_DIR`
names the uploads, since staged sessions would make every real upload an
orphan; `XDG_DATA_HOME` alone does not count, and `start-debug`, on the
real projects directory, sweeps as the user's instance does). An empty
upload is refused (400), and one past 64 MiB is 413 on
its headers with the body drained, never held (`set_accumulate(False)` in
the early handler).

**Adding and cloning projects.** The sidebar header's folder button is a
`Gtk.MenuButton`: *Open folder…* (`win.add-project`, `choosers.choose_folder`:
the desktop's chooser for a `local` client, the path picker otherwise)
and *Clone repository…* (`win.clone-project`, `clonedialog.CloneDialog`,
whose repository list and clone are the service's `clone.repos` and
`clone` jobs: gh and git run on its machine).
Both end in `MainWindow._with_folder_trust` → `_add_project` →
`store.add_project`, which records a virtual project (a no-op for a
project that already has sessions). The clone dialog's GTK-free half is
`clonerepo.py`: `parse_source` decides whether the box holds a filter word,
an `owner/repo` or a clone address (never anything starting with `-`,
never git's `<transport>::` remote-helper syntax); `fetch_repos` pages `gh
api user/repos?affiliation=owner,collaborator,organization_member`
(bounded to `MAX_PAGES`, through `prstatus.gh_json`); `destination` /
`destination_status` are the path the dialog prints and whether git will
take it (`destination_status` reads no disk: the dialog hands it
`remotefiles.StatProbes`, the service's `fs.stat` (asked with
`check_empty` for the destination alone, whose reply for a folder says
whether it is `empty`), and runs it on a worker `CHECK_DELAY_MS` after the
last change, each request bounded at `CHECK_TIMEOUT_S`, Clone off until it
lands (an Enter meanwhile is remembered for the repository it was pressed
on and clones on a clean answer; "Checking…" at once over a stale or red
note, else after `CHECK_SLOW_MS`; asked again after a failed clone and
when the window comes back over a refusal; skipped on a service without
`files`) and on with a note when the service could not answer,
`UNCHECKED`; a service that predates `empty` is asked `fs.dirs`, which
lists subfolders only, so there a folder holding only files reads as
empty and git's refusal is the backstop); `clone_argv` is `gh repo clone` for GitHub (gh's protocol
preference and credentials) and `git clone --` otherwise. The clone runs
with `GIT_TERMINAL_PROMPT=0`, `stdin=DEVNULL`, in its own session (no
controlling tty, so ssh can't prompt either). Cancel or closing the
dialog `killpg`s it, and git removes its half-made folder. The list is
cached module-wide for the app's lifetime. The dialog's starting folder
is the `clone_directory` setting (`"~"` by default; Preferences stores a
picked folder as `~/…` under home; `clonerepo.parent_directory` expands
it with the service's home). Whether the clone landed is the service's
`fs.stat` of the job's `done` path, and the note's "with gh / git" reads
`service.status`'s `gh`, asked as the dialog opens (PR-3.0 item 9: the
dialog opens no folder and runs no `which` of this device's).
`scripts/check_clone_repo.py` drives all of it with a `gh` shim.

## Footguns

- A fresh session, a fork included, is launched with an id Collins minted (`claude
  --session-id`) and binds the transcript of that name alone (or the one a
  `/clear` before its first prompt began, which names it), so two in one cwd
  don't race, nor after a service restart, which finds that id in the pty's row.
  With a CLI without the flag (a sandboxed fork there too) or a `--continue` the
  folder decides: two unresolved tabs in one cwd that were
  both sent something race for the same new transcript (one sent nothing claims
  none); serialize spawn→inject→resolve per project root (the `start_session`
  tool does, on the service: `startsession.SessionStarter._chains`).
- A `claude -w` refusal ("Error creating worktree:") is fatal and silent to
  everything downstream; the tab watches the screen and retypes without `-w`.
- The CLI picks a `-w` worktree's base itself (`worktree.baseRef`), and its
  "fresh" default is best-effort: it fetches only after a day without one,
  for five seconds at most, falls back to local HEAD with no `origin/HEAD`,
  and can't fetch inside a sandbox's read-only checkout. So every `-w`
  launch carries `--settings '{"worktree":{"baseRef":"fresh"}}'`
  (`worktreebase.BASE_REF_SETTINGS`, typed ahead of `-w` so the flag's
  optional name stays next to it), and `Session.shell_spawned`
  holds the typing until `worktreebase.freshen` has fetched the default
  branch on the host (`_start_freshen` → `_freshened`, at
  PRIORITY_DEFAULT; a failure paints a warning and launches anyway).
- The CLI recycles an unchanged existing worktree for a new `-w` session, so
  a leftover transcript can sit under its key before the new session writes.
- Sidebar groups start **collapsed** unless `expanded_groups` lists them;
  the list is **this device's, per service** (PR-3.3, D36): the service's
  block of `ui-state.json`, `AppState.is_group_expanded` /
  `set_group_expanded`, never `state.json`. `state.json` keeps its old
  `expanded_groups` frozen (a read-only shared key); a block without the key
  has never chosen and takes that value once (`seed_expanded_groups`, run by
  `RemoteState` when the service's id and the value have both arrived).
  A placeholder in a group persists its expansion so discovery doesn't snap it
  shut.
- `chats.py` once claimed trust was not inherited; it is. Ignore stale
  comments to the contrary.
- Screenshots of guide lines: append a `[Request interrupted by user` message
  as the last transcript line for a red line with no live agent; stage
  `session_prs` records for PR marks without `gh`.

Related: `collins-terminal-tab`, `collins-token-use-and-claude-api`,
`collins-pull-requests`, `collins-testing`.
