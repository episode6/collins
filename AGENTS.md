<!-- New in the ghackett fork of agent-session-manager (GPL-3.0). -->

# Collins — guide for agents working in this repo

Collins is a native GTK4/libadwaita desktop app (Linux only, pure Python via
PyGObject, no build step) that manages, orchestrates and complements Claude
Code sessions. It reads the CLI's own session transcripts under
`~/.claude/projects/`, lists them in a sidebar, and opens each one in an
embedded VTE terminal running `claude --resume <id>`. Around that terminal it
grows a workbench: a prompt composer, a terminal panel, a code editor, a git
page (a native diff view), native pull-request pages, notifications, a status icon,
and a small MCP server every launched session can call back into.

It is a GPL-3.0 fork of r4nd3l/agent-session-manager, positioned as an
opinionated **Agent-First IDE / Agent Orchestrator for Claude Code only** — do
not frame the provider abstraction as multi-agent-ready in docs or copy. The
audience is Linux developers: terse titles and one-line subtitles, no
hand-holding. The app is written by Claude Code; that fact is stated as a
matter-of-fact disclosure ("vibecoded"), never celebrated.

This file covers the architecture and the rules that hold everywhere. Each
feature has a skill under `.agents/` with the deep dive and its footguns; the
map at the end says which to load.

## Non-negotiable rules

1. **GPL modification notices.** Almost every file that existed before the fork
   (commit `a3a5a77`) carries a "Modified from the original
   agent-session-manager … Last modified: YYYY-MM-DD" header. Any edit to such
   a file must bump that date in the same commit. Files created in this fork
   need no notice. Renamed pre-fork files (`collins/app.py`, `window.py`,
   `terminal.py`, …) look fork-new to a path check but still carry headers —
   `head -4` each edited file and bump what you find. Load the
   `gpl-modified-file-notices` skill before committing.
2. **Never modify the agent's own data.** `~/.claude/` (transcripts,
   `.credentials.json`, `~/.claude.json`, `settings.json`) is read-only, with
   two exceptions behind confirmations (move a transcript to trash / delete it)
   and one deliberate write (folder trust, `trust.py`, which mirrors what the
   CLI itself would write). Everything Collins owns lives in its own XDG paths
   (see "Where state lives").
3. **Unit tests are GTK-free.** `tests/conftest.py` blocks `gi.repository.{Gtk,
   Adw, Gdk, Gsk, Graphene, Vte}`. Anything worth testing lives in a module
   with no GTK import; widgets import the pure module, never the reverse. A
   test that needs a widget is an e2e check (`scripts/check_*.py`), not a
   pytest.
4. **Fail soft on undocumented surfaces.** Collins rides CLI internals nobody
   promised to keep (transcript fields, `claude agents --json`, the input-box
   grammar, OSC 9;4, the OAuth usage and models endpoints). When one moves the
   feature must go blank or skip a step — never crash, never write anything
   wrong.
5. **Treat foreign content as untrusted.** Repo files (`project-icon.svg`),
   transcript text, PR bodies/titles/branch names, GitHub logins, MCP socket
   frames, `state.json` itself: bound sizes, escape before Pango markup, gate
   URLs to http(s), validate shapes, drop what doesn't fit. A project row
   appears the moment a session is started there — before Claude has ever run
   in that directory — so "the user already trusted this repo" is not an
   argument.
6. **Every headless `claude` run goes through `titles.headless_argv`** and runs
   from the scratch dir `~/.config/collins/title-scratch/<uuid>` with
   `stdin=DEVNULL`. Never hand-roll a `claude -p` argv, and never spend the
   user's quota from a path that isn't disclosed in Preferences → Token use.

## Architecture in one page

**Two processes.** Collins is a headless **service** (`collins-service`,
`collins/service/main.py`) and a GTK **client** (the window, `collins`),
joined by a Unix socket (`~/specs/collins/split-service-and-client.md` is
the design). The service is a plain Python program on a GLib loop and
imports no GTK (`tests/test_service_imports.py` pins every module of
`collins/service/` and `collins/api/`); it owns `~/.claude`, `state.json`,
every agent's pty, `gh` and `git`, the tokens and the sandboxes. The client
owns widgets, `ui-state.json` and what a person did at its screen. **The
service decides, the client shows**: busy, status, unread, which session a
pty belongs to, whether a prompt would land are service facts delivered as
events, and the client never infers one from its own VTE. A client that
goes away, however it goes, changes nothing on the service except "no
client is attached": quitting the window or crashing it ends no session.
Several windows, and several clients, can share one service.

**The service process.** `service/main.py` takes the `flock` on
`service.lock` first (a second service for the app id exits 0), captures the
login shell's environment once (two shells at once to one 5 s deadline,
`$SHELL -lc 'env -0'` and `$SHELL -lic 'env -0'`, a round counting only
when its output holds a `PATH` and the interactive round overlaying the
login round, so an rc that hands the shell on costs only its own round;
fail-soft, `--check`'s `shell:` line says which answered) and
**overlays** it on the service's own (the user's variables and `PATH` order
win; `COLLINS_*`, `XDG_*`, `PYTHONPATH`, `HOME`, `USER` and the systemd
variables are protected, and the service's own leading `PATH` entries stay
first), finds the logged-in session's ssh agent (`collins/sshagent.py`:
an rc's `SSH_AUTH_SOCK`, the systemd user manager's, the inherited one,
the runtime dir's well-known sockets; only a live socket of this uid,
one holding a key first, an rc's outright; looked for again on a
thread after every spawn and every 60 s, probing only when something
moved or every 10 min, `current()` never blocking on the main loop),
set on `os.environ` for the service's own git and `gh` runs (and on
`git.run`'s named environments, `gitfeed._environment`) and
on every unsandboxed spawn's environment, never a sandboxed one's: a
box gets it only through its plan, with `sandbox_share_ssh` on),
builds `ServiceCore`, finds or starts **the keeper** and adopts
the ptys it held across the last stop, then starts
the store, tracker, sandbox host (which re-holds every adopted box and
registers its live grants before it sweeps), background agents, session
tools and MCP
socket, listens, then `sd_notify`s ready. `SIGTERM` / `SIGINT` / a client's
`service.restart` run the stop sequence: clients disconnected first, then
with the keeper present `ServiceCore.suspend` (every model saved, the
masters closed, every session left running for the next service,
`resume_on_start` emptied), without one every
session ended as *Stop Sessions and Quit* does, the ids of those whose CLI ran
recorded as `resume_on_start` and in its own run's record; exit 0 either way (so a unit's `Restart=on-failure`
leaves it down). **What a crash or a reboot took is found at the next
start** (`crashresume.py`, GTK-free and pure;
`~/specs/collins/resume-after-crash.md` is the design): the last run left its
boot id, its keeper and whether its stop had begun (`service_runs`), an
agent's row says `cli` while the agent is what runs there, and `adopt_ptys` judges the rows
the keeper has no pty for by them: `reboot`, `crash`, `killed`, or no
interruption, as every ordinary restart is. The sessions they name are written
as a plan (`interruptions`) **before** those rows go, and `start_resume`, the last
step of a start, has a `Resumer` (`service/resumer.py`) work through it: once the
store has scanned, each session is resumed by the phone's request
(`ServiceCore.resume_request`, `ask`) with nothing typed, one at a time, 20 at
most, those that were at work first and then those that waited on background work
(`crashresume.transcript_facts`, over the bytes
the transcript had at the start that found it), under the setting
`resume_interrupted_sessions` (`off`, `reopen`, `continue`). **No session is started before its stamp is on the disk**
(`auto_resumed`): one resumed by itself less than three hours ago stays stopped.
**It asks for no session that has a live pty**, whatever runs in it: a client that
opened the session first keeps it. Nor for one that runs no more and that somebody
resumed since, by what its transcript gained: the last lines of a CLI that was still
dying (a `tool_result`, a `queue-operation`) are nobody's. **With `continue` those that
were at work, or had ended their turn with a background command or subagent still out,
less than a day ago are then told to go on** (`crashresume.message`,
`Resumer._deliver`), the one prompt Collins submits with nobody asking, off by
default: beside the launches, into a box free for two seconds, once
(`sent` is on the disk before the first key, and a later start sends nothing an
earlier one owed), and never behind a person: input, a turn, a close or a person
writing in a window's composer (`composing`, below) ends it, and
so does a transcript that gained a word of anybody's, the CLI's note on a lost task
not being one (`crashresume.added`). A session somebody else opened is told too, and its message
stamped as a launch is, so nothing is done to a session twice in three hours. A stop
leaves the plan
to the next start, a keeper that can't be read leaves it waiting with the rows, and
one over an hour old when it is taken up starts nothing. **The person is told once
the last entry is settled**: a notification of kind `interrupted`, no session, for
each thing that became of them, and once the last message is settled for who was
asked to go on and who was not, after which the plan goes (`resumer`'s msgids, `ServiceCore._interrupted_notify`),
naming no session a client opened since or that is archived or gone by then,
a word of the service's own as the web interface's is. The two on what the guard
held back run the `notify_command` whoever is attached (`sink(always=True)`), and
no other row does.
Those records, and a row that
comes, goes or changes its session or its `cli`, are the only durable saves
(`AppState.save(durable=True)`, an fsync; the lost rows go in one ordinary save,
`remove_ptys`, between two durable ones). **A durable save promises that the
record was on the disk at that moment, not that it stays**: the next ordinary save
replaces the file unsynced, and what a power loss leaves then is the filesystem's
to say. ext4 and btrfs keep one of the two whole; elsewhere the file can be lost,
and the next start finds no interruption. The service's unit is
`After=collins-keeper.service`, so that a shutdown stops the service first and
its rows outlive the sessions. `collins-service --check`, `--print-socket` and `--install-server-units` (`service/units.py`: the two user units for a pip or pipx install, no GTK) are the
headless box's helpers. `data/collins-service.service` is its systemd
user unit, never enabled by a package: `service.status`' `autostart` (`main.autostart`,
asked once at a start, on a thread) and `--check`'s `start at boot:` line say whether
it starts with the machine (`boot`), at a login (`login`) or with the first window
(`window`), and enabling it is the person's; every system channel ships the
service, the keeper, `collins-client` and both units as a `collins-service` package that
installs alone on a headless box, the window's `collins` package depending
on it (one wheel; `collins-packaging-and-ci`). **The keeper**
(`service/keeper.py`, stdlib only, `collins-keeper`, its unit
`data/collins-keeper.service`, `KillMode=process`) forks every pty child
on the service's request, stays their parent, holds a duplicate of every
master and hands masters over its socket (`keeper.sock` beside
`api.sock`) with `SCM_RIGHTS`; six messages (`spawn`, `list`, `resize`,
`signal`, `reap`, `adopt`), versioned apart from the API. It reads and
writes no pty. A kept child's exit is learnt from its master's EOF and the
keeper's `reap` (and a poll of its `list`, off the main loop); a keeper
that dies is started again (off the main loop) and handed every live
master (`adopt`), the kept ones' statuses unknown from then on and the
ptys forked meanwhile kept from then on. Every fd received is
close-on-exec; the keeper's `list` pages (`LIST_PAGE`); its clients are
non-blocking. The rulings of the review of PR 629 and its verification: a
keeper that exists but cannot be read or spoken to (an unreadable list,
another protocol, one that does not answer) adopts nothing and touches
no row, model, plan or box (`keeper_unread`, the sandbox sweeps skipped;
`service.status` carries `keeper_unread`, `keeper_held` and, for another
protocol, `keeper_mismatch`; a session a kept row names is refused a
second spawn, `HELD_BY_KEEPER_MSGID`), while no keeper process at all
drops the rows (dead ptys); a kept pty with no row is adopted as an
anonymous shell and never signalled; an adopted session with no id
judges a transcript by its first record's timestamp, unless its row
carries the id it was launched with, which it then binds by name, and
never binds an id another live pty holds
(`SessionHost.running_session_ids`). Stopping the keeper (`systemctl --user stop
collins-keeper.service`) is what ends every session for good;
`COLLINS_KEEPER=none` runs a service without one (the unit suite's live
services). `service/core.py` is `ServiceCore`, the request
router, with one module per concern it routes to: the pty half owns the
`PtyServer` (`service/ptyserver.py`: spawns each child on a pty it holds the
master of, runs output through the stream filter into the screen model,
answers an attach with a redraw from the model, lets the active client own
the size, queues writes, reaps the child, keeps the `ptys` row in
`state.json` and a saved model on disk); `service/termstream.py` (stdlib
only) is the filter, query responder and mode tracker that answers the
terminal's queries as VTE 0.84 would and strips them from what clients see;
`service/termscreen.py` (stdlib only) is the screen model of record that
every automated read is made of (`takes_prompt`, the spinner column,
`capture_contents`) and an attaching client is redrawn from, its fidelity to
VTE pinned by `tests/fixtures/streams/` and
`scripts/check_termscreen_parity.py`. The store and state half owns
`AppState` and `SessionStore` and serves `subscribe`, `state.get` /
`state.set` (the service decides which keys a client writes: a device
setting, an unknown setting or one of the wrong type is `refused`), every
`store.*` mutation and `trust.*`; `service/storefeed.py` turns each save and
refresh into events per subscriber. The rest, each a module of its own:
the PR hub and every `gh` call (`prfeed`), the notification history
(`notifications`: rows carry msgid and args, each client translating with
`i18n.translate`), the session tools (`tools`), the Sandboxed chip's requests
(`sandbox`), the diffs' marks (`diffs`), token use (`tokenuse`) and the
long-running operations as jobs (`jobs`: `job.start` and `job` events;
`jobclient.py` is the client's end).

**A session lives on the service.** The `Session` (`service/session.py`,
GTK-free, fake-port tested in `tests/test_session.py`) is the logic behind a
tab: the launch (command, sandbox plan, worktree checks, restart), reading
and writing the CLI's input box (`takes_prompt`, prompts, switches, the
composer's cut), the transcript tail and the resolver that binds a freshly
spawned session to the id Collins launched it with, the cwd poll, and the close flows'
keystrokes and polls. `ServiceCore.sessions` holds one per live agent pty,
built by `spawn` and hosted by `service/hosting.py`'s `SessionRecord` (its
host, its two ports `service/ports.py` over the pty and screen model, the
cut sinks, and the facts it pushes as `session` events: whole on `attach`,
changed fields after, and one series: a snapshot refreshes what a poll also
sends through the road that records it and reports what was recorded, never a
second read, or the poll could never correct the client it told otherwise).
`service/tracking.py`'s `ServiceActivity` is the
busy / finish tracker (fed by the filter's `Progress` events, every pty's
output, the input frames and a `/proc` poll; `service/finish.py` judges a
finish edge against the transcript); it sets `busy` and a counted finish's
`unread` on the store's items. `service/bgagents.py` is the background
agents (the `claude agents` poller, the /bg handoff and its fork watch, the
pending-detach replay, the link repair, the busy feed), and `bgblock.py`
(GTK-free) is the /bg gate both halves read. Their verdicts reach a client as `item`
fields (`busy`, `unread`, `background`, `backgrounding`, `can_background`,
`running`); `store.flags` carries only what a person did at a client's
screen (`status`, `unread` — off when the person looked, on when a
client's delivery table flagged a notification or a placeholder handed its
flag to the row; `busy`, `backgrounding` and `can_background` from a
client are refused). `running` is "a live agent pty whose
CLI runs" and follows the CLI's life (`ServiceCore.cli_changed`), so a shell
left behind after the agent exits is not a running row. The service
refuses to spawn a second CLI on a session already running (`refused`,
"This session is already running in the Collins service", `args.pty`; fork
spawns are exempt), and the client attaches instead.
**Putting a session away ends it, and the service is what makes that so**:
`store.archive`, `store.archive-project`, `store.trash` and `store.delete` all
go through `ServiceCore.end_sessions` (the way a client's stop goes: exit keys,
then a kill), a trash and a delete answering only once the file is nobody's.
What a gesture ends is `session_ptys`: the ptys of the row's `own_chain` and no
others; no sweep, restore, service start or automatic delete ends anything.
A window asks (`collins/archiverules.py` words it) and holds the row until the
pty is gone. **A panel shell belongs to its session, and a client's page is a
view of it** (`service/panelshells.py`, `ServiceCore.shells`): it is the
session's its history is filed under (`Pty.history`) and, until there is one,
the agent pty's it is a panel of (`Pty.owner`). It ends with its own child or a
client's close of it, with its session being **stopped** (a *client's* `close` of
the agent pty marks the `SessionRecord` `stopped`, and the shells go once that pty
has; the service's own `force_close` marks nothing, being also how it ends the
bare shell an agent left, and a `close.end` on a pty still open, the close
called off, takes the mark back) and with its session being put away (`end_sessions`, for one that does not
run too), and with nothing else: a detach, a client going, **an agent that left
by itself**, a restart in the same pty and a service restarted under its keeper
end none, and the next resume takes them over. The one exception is a shell no
session could ever find (no key or a draft's, and no live owner), closed
`SHELL_ORPHAN_HOLD_S` after its last client left; never one the keeper held with
no row, which may be an agent. The service settles the ordinals (no two live
shells of a session share one; `spawn`'s reply says it), files a shell spawned
with a `handle` and no key under its session's id when it has one (`key_for`) and `panel.list` names a
session's shells, both behind the cap `shells-kept`. **A fork is a new session whose command forks**: launched under an id
of its own (`claude --resume O --fork-session --session-id F`; `Session.fork_of`
names O, for the launch alone), it touches nothing of O's. Only a CLI without
`--session-id` leaves a fork wearing its origin's id (`fork=True`).
**A background agent of the CLI's (`/bg`) is no pty, and none of those requests
stops one**: only the `agent.stop` job does (`service/bgagents.py`), which a
window starts for one session after a person answered its dialog, whatever the
settings say (`agent.check` first; `MainWindow._stop_agents` is the only
caller). The service reads the list again right before it, never stops one that
shares its worktree or that it cannot tell about, starts nothing in that
worktree, and no `-w` launch in its repository, until the stop is over (two
minutes more at most when nobody can tell), nor stops one while a `-w` session
of that repository is in no worktree yet
(`ServiceCore.held_msgid`; every pty is forked through `_spawn_pty`, which asks,
and a launch typed into a shell that is up asks first: `Session._held_off`),
and refuses the trash of a
session whose agent runs. The CLI's own commands go through `providers.run_cli`.

**The wire.** `api/protocol.py` (stdlib-only) is the message table (types,
direction, fields and bounds), `validate` / `validate_response`, JSON
framing, the 16-byte binary header and the `PROTOCOL` / `MIN_PROTOCOL`
window (a client speaks the service's protocol or the one before it).
**The API is published and MIT-licensed**: `docs/api/index.md` is the
prose spec (transport, frames, handshake, errors, the client's life,
connecting over ssh), `docs/api/terminal.md` the terminal contract (the
queries a server answers in the child's place with VTE 0.84.0's measured
reply to each, the silent list and the pass-through rule, the attach
redraw, the screen model of record and `pty.capture`'s rules, the active
client, input frames written without an attach, the spawn environment,
and the tokenizer rules where they decide whether a tabled query is
recognised; the informative half is Collins' model, redraw order, which
end of a long capture it keeps and its one DECRQSS divergence; written
from the server-side spec, the `.agents/` skills and measurements of VTE,
the spec and the skills being sources of facts and never of sentences,
never from `collins/service/`, and read by
`scripts/check_termstream_answers.py`,
which holds every row of its tables to a real VTE and to `termstream`
through the GTK-free `scripts/termcontract.py` parser of its notation),
`docs/api/messages.md` the message reference that
`scripts/gen_api_reference.py` renders from the table and from what its free
fields name (`protocol.GIT_BUILDERS`, `STATE_KEYS`, `SERVICE_SETTINGS`,
`OPTIONAL_TYPES`: a new builder, shared key or service setting is listed
there too) (run it after any
table edit; `tests/test_api_reference.py` fails on a stale copy or an
unlisted name, and pins
the MIT files — the four pages (`index.md`, `messages.md`, `terminal.md`
and `sessions.md`, the session-facts contract with its appendix on Claude
Code's observable behaviour, written from the spec and from Claude Code
as observed before its author read any service module, its later
corrections made after the author had read six of them for the fixes
riding its PR, as its header's record of sources says), the generator, `protocol.py`,
`sshremote.py` and every file of `tests/fixtures/streams/` (the SPDX tag
on `scenarios.py`, the directory's `LICENSE` for the data files, which
cannot carry one; the user's relicensing decision of 2026-11-01, the
files being already distributed with the repository and its source
packages) — to their SPDX tags and everything else to none, holds
`sessions.md` to naming no Collins module but those two and to describing
every core `session` and `item` field, and holds every page to citing no
private design document; `debian/copyright` and `docs/api/LICENSE` have the
stanza, and the four move together). Keep `protocol.py` standard-library only and free of
Collins-private references in what the generator prints (a section
comment's text up to its first colon is a heading of the public spec;
spec-section and PR references are stripped). Every type names a `family`
and a `level` (`core` at 0, 1 or 2, or a cap's name at 3): what a server
must serve, as `OPTIONAL_TYPES` is what a client may leave out; the hello
lists every family cap, `debug` only with the debug API on, and
`implementation`. The spec says a program
that talks to the service only through the documented API is, in the
authors' view, an independent work; the service and the window stay GPL.
`api/server.py` (Gio and libsoup) is the service's `Soup.Server` on
`api.sock`: a `SocketClient` per `client_id`, grouping its two WebSockets
(the **primary** carries the subscription, every event and every output and
input frame; the **sync channel** answers `call`), the sink per pty with
its ack window, and `hello`, `local` and `service.restart` (a client that
lends a session something opens a third, the **reach channel**: *Client
reach* below). `api/client.py`
is the client's `SocketLink` (an `apilink.Link`): a daemon thread with its
own `GLib.MainContext` drives its sockets, `call` blocks the calling thread
on the sync channel (**never call from the I/O thread**), `send` and every
event ride the primary and land on the main loop through one ordered queue
at `PRIORITY_DEFAULT`; `subscribe` is the one call on the primary, the main
thread draining the queue until it returns so the mirrors are filled (and
`store.lookup` and `store.page-archived` answer with the `item` records, which
the mirror takes off the reply, so neither drains: a drain inside a landing
would run other landings inside it). A
`PtyClient` per tab or panel shell routes the output frames. The `local`
capability is proven, not inferred: the client computes `proof_path(app_id)`
itself (never the path a hello names), opens it `O_NOFOLLOW`, requires a
regular 0600 file of its own uid of exactly 32 bytes, and otherwise sends no
proof. Client modules reach the service through `apilink.current()`.

**The client.** `collins/app.py` (`App(Adw.Application)`) loads the CSS,
prepends the bundled icon path, owns Caffeine Mode, the status icon and the
notification center's app-level fan-out (the delivery, the withdraws, the
badge) and builds the connection. `collins/connection.py` is the GTK-free
`ConnectionManager`: find → start (`systemctl --user start
collins-service.service` for the default app id, else a detached spawn of
`collins-service`) → wait → connect → connected; on lost, backoff 1, 2, 5,
10, 30 s, the mirrors `reset()` and resubscribed, every tab re-attached and
its row's in-tab `status` said again (a restarted service starts every row
blank), the
window's "Reconnecting" banner meanwhile; a protocol mismatch is its own
state. **Remote** (§3.24, D2, D10): `collins/connections.py` (GTK-free) is
the reader and validator of `ui-state.json`'s `connections` list and
`last_connection` (`[user@]host[:port]`, bounded, a bad row dropped; an
optional discovery `command`, a bad one dropped alone;
`LOCAL` is the one local connection, never stored), and
`collins/sshremote.py` (stdlib only and MIT, so another client can vendor
it: no Collins import and no user-facing text, a failure is a code) the two
ssh runs — `ssh TARGET collins-service --print-socket`, or the connection's
`command` in its place, verbatim (one program and its arguments under the
wrapper's `exec`; `--app-id` goes on the default alone) (10 s; exit 255 is
"could not connect", its stderr's last line the detail) and the `-N -L`
child holding the forward of the Unix socket (unlinked first; only ever a
socket), with the target's grammar and the pid files, whose checks are POSIX
(signal 0; `/proc/<pid>/cmdline`, else `ps`; an unreadable answer is "not
ours", nothing signalled). `collins/sshforward.py`
(GTK-free, GPL) is Collins' side of them: the socket's place at
`<runtime dir>/collins/remote/<app id>/<id>.sock`, the words the dialog and
the banner show, and `RemoteTransport`, the
manager's find/start for a remote (`start_remote`, `switch`; at launch
`start_remote`'s reach runs on a worker under `App._connecting_pump`'s
"Connecting to <name>" dialog, the connect landing on the main thread; the forward's
exit is the manager's `lost`, a hello that fails over a live forward makes
the next find `none` so `--print-socket` restarts the remote service). The
connect dialog (`connectdialog.py`, the app menu's *Connect to…*), the
`--connect NAME` main option (a running instance's `app.connect` action)
and `App.switch_connection` (open_tabs recorded and frozen, every tab
detached with no dialog, the mirrors reset and reopened on connect) sit on
it; the banner reads "Reconnecting to <name>: <ssh's last line>". The
`local` proof fails over a forward by construction (D11). `collins/window.py` (`MainWindow`) composes the sidebar with the tab
view, installs every `win.*` action and owns the tab lifecycle: open,
resolve, close (graceful exit / `/bg` / hide), **detach**, archive, quit and
**restart service** flows. A tab opened on a running session attaches (`attach`
plus the `session` snapshot) instead of spawning. **A window shows one
session tab** (`MainWindow.SINGLE_SESSION_TAB`, False only in checks):
selecting a page schedules `_make_room`, which detaches or closes the
window's other tabs by `quitrules.switch_fate`; one that holds what a
switch would end (a dirty editor, unsent text, a command in the panel of a
tab it would close) stays, with a toast, and a new session nobody used ends
(`TerminalTab.untouched`). `open_tabs` in `ui-state.json` is written on
every tab change, with `last_active_session`, and the active one is
reopened at launch and after a reconnect that finds no tab. The quit
dialog's *Quit* detaches every tab;
`quit_with_running_sessions` defaults to `detach`. There can be several
windows; a tab can move between them.

**The tab.** `terminal.py`'s `TerminalTab` is a childless VTE
(`ptyclient.ClientTerminal`: output frames are `feed()`, the VTE's commits go
back as input, the redraw guard, the mouse coalescing) showing a pty of the
service, a footer (cwd, branch, model, effort, PR chips, Client access), a `PanelDock`
around the terminal (`paneldock.py` realizing a GTK-free `docktree.DockTree`
of `Gtk.Paned`s whose leaves are `PanelStrip`s of duck-typed `PanelPage`s:
shells, PR pages, the composer, the attachments gallery, the git page), an
`EditorPane` in its own end slot, and overlays (composer, attachments,
lightbox). Its session is the mirror `clientsession.ClientSession`
(`tab.session`, GTK-free): the last `session` event's facts, read with no
round trip, and the requests the tab makes (`prompt`, `write`, `switch`,
`send`, `cut`, `draft.restore`, `close`, ...); `apply(event)` turns the
fields that moved into the tab's GObject signals, and every old name on the
tab forwards to it. **What a person writes in the composer reaches the pty only when
it is sent**, so the tab says that somebody does (`composing`, once per pty and link:
the composer opened by hand, or its text changed by anything but the window's own
sets), and the service types nothing by itself into that session from then on
(`SessionRecord.composing`). Each panel shell is a `PanelTerminal`, a `ClientTerminal`
over a service pty of kind `shell` (a sandboxed one spawned by the service
on its box's plan), its text, foreground and cwd read on the service
(`pty.info`, `pty.capture`), its history written by the service from the
screen model and painted back into the new pty's stream on reopen. **A tab
that detaches, or goes with its window, detaches its shells
(`detach_panel_ptys`); any other close ends them (`release_panel_ptys`)**, and
where `keeps_shells()` is False (the service lists no `shells-kept`, nothing
to find them by, a CLI that has exited) both end them. The next tab on the
session asks `panel.list` (`find_live_shells`) before it rebuilds the dock: a
page saved under a live shell's ordinal attaches it, the rest get a page a
beat later; an open tab asks again when its link comes back, before its shells
attach. The ordinal is the service's: a page takes the one its `spawn` replies. The service reads the CLI's OSC 9;4 progress off the stream filter; the
client's VTE only draws.

**Data layer (GTK-free, unit-tested).** `sessions.py` discovers and parses
transcripts; `providers.py` wraps the `claude` CLI (commands, prompt-line
grammar, background agents); `state.py` is `AppState`, the one writer of
`~/.config/collins/state.json` with `DEFAULT_SETTINGS` as the settings
catalogue, and the owner of `uistate.UiState`, the one writer of
`ui-state.json` (`state.json` is what the service keeps, `ui-state.json`
what this device keeps; `SERVICE_SETTINGS` / `DEVICE_SETTINGS` say which
side a setting lives on, and every read and write goes through `AppState`'s
one API, which routes); `store.py` is `SessionStore`, the single source of
truth between disk and UI (threaded scans, `Gio.FileMonitor`s, grouping,
every state mutation). **Both are the service's**: `ServiceCore` owns the
`AppState` (`migrate=True, device=False`: it writes the split, never
`ui-state.json`) and the `SessionStore`. The UI holds the **mirrors**:
`remotestate.RemoteState` (an `AppState` subclass over a copy the subscribe
snapshot fills and `state.set` events keep; writes optimistic, reverted with
a toast on a refusal; `get_setting` reads this device's `UiState` first) and
`remotestore.RemoteStore` (the store's four signals, a `Gio.ListStore` of
`SessionItem`s and methods, filled by `item` / `rows` / `put-away` events,
every mutation a `store.*` request). `app.state`, `app.store`,
`window.state` and `window.store` are the mirrors; the sidebar and windows
observe `refreshed`, `busy-changed`, `unread-changed`, `archived` and
per-item `SessionItem` property notifications (`models.py`) on them.
`sandboxstatus.py` holds the sandbox probe's verdict as the service reports it
(the probe runs only on the service). `weakly.py` (no `gi` import) is how a
widget hands out a handler, a callback or itself without being kept alive by it
(the rule is under *Conventions*); `sourcegutter.adopt` is what a
`GtkSource.View` with a gutter needs besides, the library keeping one that was
drawn.

**Hubs, not wires.** The app repeatedly replaced lattices of hand-run signals
with one owner that everybody subscribes to: `SessionStore` (sessions, seen
by the UI through its mirror `RemoteStore`), `prstore.PrStore` (all
pull-request state: the service store's own, seen by the UI as
`store.pr_store`, the mirror `remoteprs.RemotePrStore` with the same three
signals and equality guard; a session's list is saved by its tab, or by
the service while no client has one), `notifycenter.NotificationCenter` (every
notification, the badge's number, the delivery table: the history and the
unread set are the service's, `service/notifications.py`, and
`app.notification_center` is the mirror `remotenotify.RemoteNotifications`,
which applies the delivery table with this client's focus), `traymodel`
(what the status icon shows), `keybindings` (every shortcut). New surfaces
read from the hub and subscribe to its signals; new writes go through the
hub. Do not reintroduce per-surface relays.

**What the session can call.** `mcp_shim.py` (stdlib-only, spawned by the CLI
via `--mcp-config`) relays MCP over a Unix socket to `mcpserver.py`
(Gio-only), which the service starts (`ServiceCore.start_mcp`);
`mcptools.py` (GTK-free) holds the tool table, schemas, framing, runtime
paths and the sandbox policy; the dispatcher and the handlers live in
`service/tools.py` (the tools a session's own data serves run there, a
UI-bound one is a `tool` event to a client attached to the session
(`_tab_client`), or for `open_in_browser` with none attached to another
subscribed one, and a deferred reply settled by its `tool-reply` or at a 14 s bound, and
each has its behaviour for a session with no tab on any client, which also
answers a forwarded call whose tab had gone by the time it arrived: `_Call.fallback`), and the
client halves of the UI-bound ones in `toolclient.py`. Session identity is the shim's kernel-verified pid walked up
`/proc` to a service `Session`. The server's MCP `instructions` are assembled
per session too (`mcptools.session_instructions`, asked of the service by the
shim during the handshake): a session offered `start_session` is told that a
new session means that tool, one offered `attach_pr` to register its pull
requests with it, one offered `client_access` what `collins-client` is (only
where the service hands its sessions one: `ServiceCore.reach_bin`), and
one offered nothing with a part is told nothing at all.

**A session's variables** (the `env` family; `docs/api/sessions.md`'s *Session
environment* section is the contract). `NAME=value` lines a person writes
(`sessionenv.py`, stdlib only: the grammar, the bounds, the protected names, the
tokens `{port}` and `{session}`, a variable whose token has nothing to say left
out), in three lists over one another: the settings `session_env` and, for a
session able to use a client's network, `reach_session_env`, then its own
(`session_envs`, written by `env.set` alone). `ServiceCore._session_env` builds
them **as a pty is spawned**, for an agent, a panel shell and a tool's shell, and
`_spawn_env` lays them over the rest but for `PATH`, whose `collins-client` and
browser entries stay in front. **The agent's pty never has `reach_session_env`**:
its shell is outside the namespace and outlives a restart in it, so
`_reach_launch_env` puts that list in each launch's config, and `reachrun.py`
gives it to the session alone, when it really joined (never to pasta, the holder
or a plain start; a list it can't read is a plain launch). A box
has them by inheriting the pty's environment: none is written in a plan. `{port}`
is `Session.env_port`, kept in the agent pty's row as its options' `env_port`.
A value may be a secret: never in a log line, a refusal or a terminal, and both
state files are written 0600 (`uistate.write_json_atomic`). The window's end is
`envdialog.py` (*Environment…*, a row's and a tab's menu) and two rows of
Preferences.

**The debug API.** With `COLLINS_DEBUG_API=1` in the service's environment the
`debug.*` requests are served (an attribute of a session read, written or
called by name, a pty's screen and process facts, a call on the sandbox host
or the live grants, the stubs of `scripts/e2e_stubs.py`); a service started
otherwise refuses them as `unknown`, and the flag is stripped from the shells
it spawns. The e2e checks reach past the protocol only through it
(`tab.probe` / `probe_set` / `probe_call`).

**Client reach** (the `reach` family; `~/specs/collins/client-reach.md`
is the design, `docs/api/sessions.md`'s *Client reach* section the
contract, `collins-client-reach` the skill). A client can lend a session
its machine (a command run there) or its network (TCP connections to
subnets it names, dialled from the client). Both go over **streams** the
service opens to the client on a third WebSocket, the **reach channel** (`channel: "reach"` on the sync
channel's rules; it carries `reach.open`, `reach.result`, `reach.credit`,
`reach.close` and the `TAG_REACH` (`0x05`) frames and nothing else, and
`api/server.py` drops them anywhere else). `service/reach.py`'s
`ReachRelay` (GTK-free, no Gio, every effect injected, on fakes in
`tests/test_reach_relay.py`) is the service's whole end: the offers per
client and agent pty (cleaned: `127.0.0.0/8` and friends never pass;
an offer the table refuses **withdraws**, `offer_unread`, never dropped),
the serving client per kind (of the clients with an offer for
the kind, attached or not, an open reach channel and, for `exec`, a hello that listed
`reach-exec`: the active client if it is one, else the most recent
offer; a live stream never moves), a stream's life with its window
each way, and the `reach` event, sent to the attached clients and to every
one with an offer. **An offer needs no attach and a detach ends nothing.** A
session made by another's `start_session` gets a first event that names its
`parent`'s pty (`child_started`) and is offered nothing by the service: the
client that lends the parent something decides. A stream's session end is a `LocalEnd`,
whose `close(reason, code)` writes on what it holds after a clean end
(`CLEAN_CLOSES`: `eof`, `exit`) and drops it after any other.
`ServiceCore.reach` is told of every
agent pty's attach, detach, client-gone and exit where the pty table's
own clean-ups run, of a role change by `PtyServer`'s `on_role`
(called at every `pty.active` assignment) and of a sink the pty server
dropped by itself by its `on_detach`; a stop and a suspend end
every stream. `reach-exec` in the hello's caps follows the `reach_exec`
setting, and `SocketClient.reach_exec` keeps what each client was told;
the setting written off ends every live `exec` stream at once
(`ReachRelay.exec_switched`, reason `offer`). An offer is read from the
primary alone: on the sync channel it grants nothing and withdraws like
an unread one, on the reach channel it is dropped. The core remembers
whose sink is whose by the pty table (`_reach_sinks`: a failed attach
forgets a sink only when `pty.attachments` does not hold it), and
nothing of reach can fail a spawn (`_reach_launched` is guarded).
**The window's end** is `reachclient.ReachClient` (GTK-free, one per app:
`app.reach_client`, built with the mirrors) over `SocketLink`'s reach
channel, and it is the trust boundary: a command starts only while the
person has allowed commands for that pty at this window
(`set_session(pty, session, exec_=True)`), read again at each
`reach.open`, in the one function that holds the `Popen` (`_spawn`);
an address is dialled (`_dial`, the one place that connects) only while the
network is on for that pty and the address, parsed and never resolved, is
inside the routes **last offered**, read at that moment (`_may_dial`) and once
more with the socket already in the table, so nothing leaves after
`set_session(net=False)` has returned. The routes are `reachroutes`'
(GTK-free): the device setting `reach_routes`, else the private networks this
device is on by Ethernet or Wi-Fi (`ip -json`, no VPN, bridge or gateway),
read on the reactor, once a second at most (`_current_routes`), cleaned by the
service's own rule: for each offer of the network and, while any session is
lent one, at once when the person edits the list (`routes_changed`) and every
`ROUTES_CHECK_S`, a session whose last offer named others being offered them
anew with the switches as they are then (`_follow_networks`; a look that could
not read them, None and not `[]`, changes nothing until the fourth in a row, and
an offer the person asked for then names what the session has, or none while
an edit of the list waits for its look). Its reactor
thread owns the pipes and the sockets, sends the offers and opens the channel
(`SocketLink.open_reach`, which blocks; tried again after 2 s, then every
10 s, while an offer needs it, and a channel that closes alone before it
was open for `REACH_STEADY_S` counts as such a failed try), and nothing of a stream touches the main
loop. A command is its process group and **always ends with its stream**:
a clean end is the leader exited and both outputs at their end (what it
left in the background is left, as with ssh), any other a `SIGHUP` to the
group at once, from the thread that asked, and a `SIGKILL` `REACH_KILL_S`
later on a timer of its own, the leader kept a zombie until then so the
group's number is nobody else's. A connection is cut with `shutdown` from the
thread that asked, for the same ends (`_hang_up`, by kind), and closed by the
reactor alone; the one end that is not at once is the service's `reach.close`
with `eof`, whose held bytes are written on first, `FLUSH_S` at most without
progress, and cut short by any of the others. The link going (`SocketLink.on_down`,
called by every `close` on the closing thread), a switch of connection and
the quit (`shutdown`, in `App.do_shutdown`, which waits for the kills) end
every command and empty every record, so nothing is switched on across a
disconnect by the client itself; nothing else ends a record but the pty's own end and the person (an archive
or a trash of the session included, below):
**what is lent outlives the tab**. `on_change` tells the app of every move
(on whatever thread), and a `parent` event makes the child's record a copy of
the parent's when that has something on (`child_started`; without the network for
a child launched plainly, as start_session's `client_network: false` has it), the one record
nobody ticked: its own from then on, so each session is stopped by itself, and
*Stop Client Access* says how many others still have something. The reach channel closing alone (`on_reach_closed`) ends the
streams and keeps the offers and the link. A window that dies without a
quit has **the guard** (`reachguard.py`, standard library only, run by its
path; one per app process from the first command on, and no command starts
without one): told each command's group as it starts and that it is over
before its leader is reaped (and before the service hears of a clean end),
it ends what is still listed when the window's end of its pipe closes. That
end is the window's alone, and a guard given up on is killed **before** its
pipe is closed, or it would end a living window's commands.
**The session's end** is a socket (`service/reachserver.py`'s
`ReachServer`, Gio; `ServiceCore.start_reach`, stopped right after the
relay's streams), `reach.sock` in a directory of its own that every box is
given whole and read-only, so that a kept box finds the next service's
socket (never the file alone, as `mcp.sock` is bound, and nothing else is
ever put in there), on which a program of a session asks for a command (`op:
"exec"`) and then carries its three streams and its exit status as records,
and on which a ready session's forwarder registers itself (`forwarder`: told
the routes at each change) and asks for its connections (`tcp`); those two are
served to the holder of the namespace of the pty it names and to no other
program, the session's own included (`ServiceCore._reach_holder`: by its place
under that launch's supervisor, `proctree.is_reach_holder`). Who asks is the
kernel's pid, held to the process that connected by a pidfd taken at accept (`peer_of`), looked up once by
`ServiceCore._reach_caller` (the agent's own tree, else a panel shell's
`Pty.owner`) and never read off the request; a program no live session
owns, or one gone by the end of the lookup, is refused before the relay
hears of it. Its
`ExecEnd` is the `LocalEnd` that writes on over a socket: after a clean
end the output held, then the exit record, bounded by a deadline the
reader has to stop for; after any other nothing more, and no exit record.
A socket that cannot be bound costs no session anything. The connections
that are silent or closing are bounded (`CONNECTIONS_MAX`: a newcomer over it
takes the place of the longest silent); streams and forwarders are not counted,
since the relay bounds them, and nobody is turned away. A kernel that
cannot pin a caller (before Linux 6.5, `reachserver.pins_callers`) serves nobody at all: no socket, no
`reach-exec` in the hello, whatever the setting says, and no session launched
able to route.
**The program that asks** is `collins-client` (`collins/reachexec.py`,
standard library only, nothing of `collins` imported): the command's three
streams and exit status relayed, 255 and a sentence for everything that
went wrong (a new refusal reason needs one: `_REFUSALS`, held to
`reach.REFUSALS` by a test). Once
the socket is up `start_reach` writes it as `reach-bin/collins-client`
(`mcptools.write_reach_bin`), and `_spawn_env` puts that directory first
on the `PATH` of **every** pty, a box's included, with
`COLLINS_REACH_SOCKET` (`mcptools.reach_environment`, which also takes an
outer instance's away): who may use it is the socket's to say, not the
environment's. The `client_access` tool reads the relay's word for the
caller's session.
**The surface** is the footer's Client access chip (`reachchip.ReachChip`,
its words in the GTK-free `reachstatus`), whose popover holds a Network box
and a Commands box; it shows for a client that is not local, on a hello that
lists `reach` (`TerminalTab._sync_reach_chip`), the Commands half with
`reach-exec` alone (the cap, never the
`reach_exec` setting: a kernel can lack it with the setting on). A box is
`ReachClient.state`'s word and nothing else's, read again after every
toggle; who serves is the last `reach` event's, under each box
(`reachstatus.serving`: the event has one `device` for both kinds). Whether the
Network box can be ticked, its caption and *Restart to enable*
(`reach.restart`) are `reachstatus.network_box`'s, off the event's `ready` and
its reason `starting`, then `service.status`'s `reach`, then this device's
networks; **a ticked box can always be unticked**. A session on its way
(`starting`, the service's word) is said to be so, with no restart offered, in
every tab on it; the chip's one wait of its own hides the button after a click
until the service says how that goes (`reachstatus.RESTART_WAIT_S` at most). The
tab says what it knows after an attach whose pty has
no record yet (`_reach_start`: a spawn, a running pty, a reconnect), which is
`exec_=False`, and the network if the person left it on; the one exception
is a spawn from the new-chat screen whose boxes the person had ticked
(`ReachChip.take_ahead`, held in the tab's memory and good once; with Network
the `spawn` carries `reach: true`). It says `forget` when
its close ends the pty or the pty exits (`_reach_forget`), never at a detach:
**only a box's own `toggled`, by the person, ever turns something on**, and
Commands is remembered nowhere. **Network is remembered on this device while
the session keeps running**, and `reachnet.NetMemory` (GTK-free, `app.reach_memory`) is the one
reader and writer of `reach_net`: it files a session that is lent the network
once its id is known, an inherited grant like a ticked one; forgets it in the
person's own call (the untick, *Stop Client Access*) before anything else, at
the pty's end (`over`), at an archive and at a trash; and after every
subscription drops what names a pty that is gone (unless the service could not
read its keeper, and so not say) and lends the rest again (`follow`). **An entry is good for the agent pty it names and for no other**,
with a tab (`stored(session, pty)`) as with none, so a session that ended and
was started again has Network off until it is ticked; a restart in the same pty
(`reach.restart`, *Restart to apply*) is no end and keeps it. An entry
counts only over the connection it was filed on (its `via`): over any other it
is not read and not removed, by reading or by a pty's end, since the block goes
by an id the service gives itself. It is
shut between two connections, whose pty numbers and table are not each other's. With
no tab the sidebar row says it: `App._sync_lent` puts `ReachClient.lent()` on
the rows (`RemoteStore.set_lent`, through the pty table, to
`SessionItem.lent`), whose mark and *Stop Client Access*
(`win.stop-client-access`) stand while something is on, and on the status
icon's menu line; the quit dialog says what a quit ends (both count
conversations, `RemoteStore.lent_sessions`, not ptys). **What is lent needs
a place that shows it**: an archive or a trash ends the session and the access
with it, and one that runs while archived (opened from the shown archive) is
taken back once it has no tab and no row here
(`App.withdraw_put_away`, at an archive, a refresh of the list, a tab's detach,
a move of what is lent and a move of the pty table;
`reachstatus.put_away_ptys` decides, off the mirrors alone). So is a pty that has been out of the
table, alive, for `REACH_LEFT_S` with no tab here (its CLI left a shell another
client holds: `reachstatus.left_ptys`).
Preferences' *Start
new sessions ready for client network* is insensitive with the service's own words under
it while `service.status`'s `reach` (`reachstatus.service_reach`) is not
"available". `scripts/check_reach_chip.py` holds all of it;
`scripts/check_reach_exec.py` runs commands through it, and a check can open
a stream through the debug API (`ServiceCore.debug_reach_*` through
`debug.sandbox`, target `core`); the conformance kit's `client reach` group
holds the published rules from outside, `collins-client` run in its fake
session. **The launch able to route** (`ready`) is a session's own
network namespace: the typed line starts with `python3 <…>/collins/reachrun.py
<config> -- ` (`Provider.reach_prefix`, outside the sandbox's wrapper; standard
library only, named by file as `sandboxrun.py` is), a supervisor that has
`pasta` make the namespace **beside** the session, never above it, and joins the
session to it with `nsenter` and `unshare`; in the namespace `reachfwd.py`, as
its uid 0, keeps an nftables rule that redirects TCP for the routes offered
**now** to itself and carries each connection to `reach.sock`, serving only what
the redirect sent it; a connection that is cut (the offer taken back, the
window gone) is reset, never ended, so that a transfer cut short does not read
as whole. Everything else goes out natively, and with nobody serving
nothing is redirected. **Any step that fails is a plain launch** (`reason`
`unavailable` where the service knew, `failed` when the forwarder is not there
10 s after the CLI is, and `starting` from the launch until it is there or that
is said, as from the loss of one under a running CLI and from the start of a
service that adopts one), a session not asked types byte for byte the line it
always did (a test holds it), and the supervisor signals nothing at
the end: what a session leaves behind stays. Which sessions: the `spawn`
request's `reach`, else a resume's record (`reach_sessions`; none is plain),
else, for a new one, `reach_new_sessions`; a `start_session` child of a session
asked to be is asked too, a `--continue` and a `claude attach` never are
(`ServiceCore._reach_wanted`, `Session._settle_reach`). `reach.restart` exits
the CLI and resumes it either way (`Session.restart_reach`, *Restart to
apply*'s road), refused for one attached to an agent of the CLI's daemon.
Whether the machine can is `reach.probe`, the same launch with nothing in it, run once at the start: `service.status`'s `reach` and
`collins-service --check`'s `reach:` line. `scripts/check_reach_launch.py` holds
it with real namespaces, and skips where the probe says no (CI's container), as
the kit's connection checks do. **A panel shell can be started in that
namespace** (the cap `reach-shell`; a `spawn` of kind `shell` with `reach`,
`~/specs/collins/client-network-terminals.md`): `reachrun.py --join`, spawned
directly, becomes the shell in the namespace of the launch, going by its holder's
pid **and start time** (`ServiceCore._reach_holders`, learnt as the forwarder
registers). **It is in there or it is not started**, refused by the service while
the session is not `ready` or nobody lends it a network, and by the launcher,
which says so and starts nothing, whatever moved since. `Pty.reach` is the
namespace it was started in, for good, and `reach` what clients are told:
`joined`, then `ended` once the holder has gone (an agent's restart or exit),
never taken back; the shell runs on with no network. Its `owner` follows the
session as every shell's does, and no `panel.key` moves it to another
(`PanelShells.stays`). `scripts/check_reach_shell.py` holds it, with real
namespaces too. **The window's Network terminal** is a `PanelTerminal` built with
`network=True`, opened from the chip's popover or a strip's tab menu while
`reachstatus.shell_offer` holds (not local, the three caps, `ready`, and this
window lending the network). The offer gates a **start** alone: one that runs is
shown by every window, and what a page is comes off the reply of each attach
(`_take_reach`), never off what it was built as. It has no plain fallback either:
refused or with nowhere to join, the page waits with its history and tries again
as that moves or it is shown; a shell a service started without `joined` is
closed unseen. `ended` is a banner with *Open New*. Ctrl+J never binds to one,
another tab's dock bounces it (`tabguard`), `run_in_terminal` never picks an ended
one by itself (`mcptools.shell_kind` names it), and a saved one whose shell is gone
is dropped on the service's own machine, once `panel.list` has answered, and left
out, its record standing, on a service without `reach-shell`. `scripts/check_reach_shell_panel.py` holds it.
**The Local terminal** (`localterminal.LocalTerminal`) is the person's own shell on
the window's machine, offered where the client is not local and asking for no box,
cap or link. It is the one VTE with a child of its own; the service never hears of
it, and its page kind is `local`, never `shell`, which is what keeps it from the
session's tools, Ctrl+J, the panel history and the saved layout. It ends with its
tab; what asks before a command is ended goes over `terminal_pages()` and
`TerminalTab.keeps_panel_commands`.

**The web interface** (the `web` family; `~/specs/collins/mobile-web.md` is
the design, `collins-web-interface` the skill) is HTTPS pages for a phone's
browser, served by the service itself: the only thing of Collins' that listens
on a network, off by default: the certificate's pages, pairing, the lists, and
starting and resuming sessions (a running one is prompted in the Claude app, which
its page links to). `service/web.py`'s `WebFront`
(`ServiceCore.web`, `start_web` / `stop_web`) runs on the main loop of the
process that owns every pty, so nothing in it blocks: `webcert.ensure`, which
runs openssl, is a worker's, one call at a time, and its landing serves only
what the settings still ask for. It listens on one private address,
or on all the machine has when the person wrote `*` or `0.0.0.0`
(`webauth.bind_allowed`; never by default, never plain HTTP; a `Host` is then held
to the address its connection came in on) and **accepts for
itself**: a `Gio.SocketService` hands a connection to TLS and the listener-less
`Soup.Server` only once its source is allowed (`webauth.source_allowed`) and it
is one of 32 at most. **The machine itself is every address it holds**
(`webauth.address_is_own`, asked at accept and again for each request) and no
range lets it in, nor the list's `*`, only an address listed by itself: a sandboxed agent shares
the host's network. A connection carries one response and ends after 30 s idle
or 60 s in all (600 for an attachment); the early handler decides source, `Host`, method, length and
rate from the headers, and holds every body to 512 KiB (kept only for an
accepted POST, the connection closed past it), since libsoup reads a refused
request's body all the same. The certificate is for its address and names
alone and can sign nothing; the authority that signed it is what a phone trusts
(Android takes no other), and **its key is kept nowhere**: made, used once and
dropped within `webcert.ensure`, through pipes, never a file or a log. **A browser is let in by pairing**:
every path but `/pair`, `/cert` and its two files, the style sheet, the manifest and the home-screen icons is a 303 to
`/pair` without a paired device's cookie (`webauth.DeviceBook` over
`devices.json`, hashes only; `WebFront._public` and `_paired` are the two route
tables). A code comes from `web.pair` alone, which `collins-service --web-pair`
prints with its QR code (`qrrender` over the vendored `qrcodegen`) and the
certificate's fingerprint; it is good once, spent by the POST and never by a
GET, and ten wrong ones pause pairing for ten minutes. `web.revoke` (a device's
id, or `all`; Preferences' Revoke, `collins-service --web-unpair`) refuses the
device in memory before it is written, so its next request is `/pair`'s whatever it
has open; one that could not be written is tried again every 60 s
(`web.status`' `devices_unsaved`), and a stop with it still unsaved removes
`devices.json`, so that no revoked phone comes back. `web.renew-cert` has the worker
make another certificate and swaps it under the listener: every phone has to trust
it, all stay paired, and one that fails leaves the old one served with `problem`
`openssl` or `cert` while it listens. The `web.*` requests are any client's of
`api.sock`, and only theirs: no session tool reaches them, no box is given the
socket. Each pairing and each
pause is a notification of kind `web`, a row with no session
(`notifycenter.KIND_WEB`, posted by the service alone), which also runs the
`notify_command` when no client is subscribed and, as `notifycenter.SERVICE_WORDS`
alone are (it and `interrupted`), is announced by a window that finds it unread in
its snapshot (once per process). **A POST must come from
a page of ours**: the early handler requires `Origin` to be exactly `https://`
and the `Host` it accepted, and `Sec-Fetch-Site`, when sent, to be
`same-origin`; every signed-in form carries the device's CSRF field besides. That
needs `Referrer-Policy: same-origin` (under `no-referrer` a browser says
`Origin: null` for our own forms), so nothing logs a Referer, a query or a body.
**The lists** are `/`, `/p/<project>` and `/s/<id>`
(`/favorites` and `/chats` for the sidebar's two groups of its own):
`service/weblists.py` takes the groups, their order and their rows from what the
`rows` event is made of and each session from `StoreFeed.item_fields`, so the
phone's list is the sidebar's (`scripts/check_web_sidebar.py`), without what is
archived. The one transcript read for a list is `remotelink.LinkCache`'s, for the running
sessions of the page asked for; a session's pull requests are the hub's (`PrStore.prs`,
one mark on a row, a link to each on its page), and no page asks GitHub. **A project wears its `project-icon.svg`** on the
list and over its page: `service/webprojecticons.py`'s `Shelf` holds each in memory,
read on a thread (`blobs.read_icon`, the sidebar's gate), so a page reads no file
and shows what is held by then; the picture is `/p/<project>/icon?v=<its hash>`, a
paired phone's, kept by the browser at that address and served under a policy of
its own (`web.ICON_HEADERS`: sandboxed, nothing loaded from anywhere).
**A session's attachments** are `/s/<id>/attachments` and, one by one,
`/s/<id>/attachments/<ref>` (`?download=1` to keep it): `service/webattachments.py`
lists the saved records under what the transcript names and serves each file, all of
it on a thread with the message paused (`WebFront._later`, 8 at once). A `ref` is a
hash looked up in that session's list, never a path; an agent's HTML runs its inline
scripts in a CSP sandbox that loads nothing and has no cookie.
**What a phone starts** is `service/weblaunch.py`'s `Launcher`: the New session
form's defaults (the functions the window's screen asks, `newchat.effective_*` and
`claudemodels`, never a rule of its own), the check of what comes back, a launch's
page, a resume, a project put in the list. A new session goes through
`SessionStarter.start_unparented`, in start_session's queues; **no prompt is lost**:
a refused form comes back with it, and one the starter took is typed or is a draft.
A session that asked for a sandbox and got none is ended with nothing typed into it
(`strict_sandbox`; the phone's alone), and Add project refuses what is, is in or is
above the CLI's or Collins' own directories (`weblaunch.own_trees`), as the form's
trust box does.
**Its New session drafts are the window's records** (`new_chat_drafts`), saved as they
are typed (`service/webdrafts.py`). Two sides write them, and **no accepted text is
dropped without a copy**: `decide` never refuses a save for a conflict, it puts the
text in a draft of its own; and a record marked `web: true` (from the phone, shown by
no window yet) is kept as a copy, with a notification, when a client's `state.set`
writes over it or removes it (`_req_state_set`). A window clears the mark by writing
back what it opened, so the ordinary road makes no copy.
`webpages.py` makes the pages (two scripts, with no text in them: `newsession.js`, which narrows the effort
list to the model and saves the draft, and `opened.js`, which POSTs `/s/<id>/opened` as a link to Claude is
followed, so that the session is read (`ServiceCore.session_opened`); everything else works without them; no inline style;
the browser's language through `i18n.translate`'s `lang`), `webstatus.py` the words of `web.status`' `problem` for
Preferences, `collins-service --check` and `--web-pair`. Preferences' half is
`websettings.WebRows` (the status, *Pair a phone*, the paired phones, the renewal;
`web.status` asked for only while the group is on screen, by `send`, never a call),
held by `scripts/check_prefs_web.py`.
`scripts/check_web_listener.py` holds it over real sockets, with
`scripts/web_client.py` for the phone: it sends what a browser sends, and a bare
`http.client` POST is a 403.

**Everything Claude-shaped runs on the CLI's own login.** Titles
(`titles.py`), project icons (`icongen.py`) and login repair
(`tokenrefresh.py`) are headless `claude -p` runs. The usage panel
(`usage.py`), the model catalog (`claudemodels.py`) and claude.ai archive
mirroring (`remotearchive.py`) read the OAuth token from
`~/.claude/.credentials.json` and call Anthropic's undocumented endpoints
directly. No separate API key exists anywhere. All of it runs on the
service, against its machine's login: the UI asks (`usage.get`,
`models.get` through `modelcatalog.py`, `models.defaults`, the `icon` and
`login.repair` jobs, `icon.save`).

**GitHub goes through `gh`.** Every PR read and action is a `gh` call
(`prstatus.py` transport) on the service's machine, asked through the
`pr.*` requests (`remoteprs.py`'s functions keep the old names); without
`gh` a PR is a number and an empty menu.

**Git goes over the API** (§3.23, D33). The git page, the sidebar's
menus, the footer's branch and the project row's pull and checkout keep
calling `gitinfo` and `gitops`; in the client those reach the service:
every runner maps its argv back to the **builder** that makes it
(`gitops.BUILDERS`: every `*_argv` plus the nine ad-hoc argv promoted to
builders) and sends `git.run {cwd, builder, args}` — the wire never
carries an argv, and the service runs only what its own builder makes —
`gitinfo`'s `.git` reads are a per-cwd mirror of `git.info`
(`remotegit.py`; the readers themselves are `gitfiles.py`, the service's),
a blob is `GET /api/blob?kind=git` (`blobcache.py` is the client's cache
for it, which PR-2.2 puts the diff's images on), the page's watch is
`git.watch` / `git-changed` on the service (`service/gitfeed.py`; a watch
per page handle) and a plan is `git.plan`, refused `stale` when a stable
key moved; `service/files.py` is the trash, the rule confining every
path to a root the service knows (`Confinement`: the roots' names on the
main loop, the resolving on the request's worker; anything for a `local`
client; `fs.read`, a file's `fs.watch`, `fs.stat` and the path picker's
two are unconfined for every client, the read so a remote window can
view a clicked file outside every root read-only) and, since PR-2.3, the editor's files: `fs.read` (text, encoding,
mtime, size, `binary` for a NUL anywhere), `fs.write` (compared against
`expect_mtime` right before the write, `stale` with nothing written when
it moved) and `fs.watch` / `file-changed` (a `Gio.FileMonitor` per client
and handle, debounced on the service), the client's end `remotefiles.py`
over which `editor.py` loads, saves and follows external changes; the
editor opens no project file itself. The
builders validate their own arguments (a ref, a path, a count:
`ValueError`, `invalid` on the wire), since the service runs what they
make of a client's args. On the GTK main thread a plain read of the
mirror never waits for the service (a stale entry is served and
refreshed by `send`); an explicit `gitinfo.refresh` waits
`remotegit.MAIN_THREAD_TIMEOUT_S` (0.5 s) at most, a status its own
budget (`MAIN_THREAD_STATUS_TIMEOUT_S`). The
client opens no project file and runs no program of the project's:
`tests/test_client_is_pathless.py` walks the GTK modules and the client
helpers for filesystem and subprocess sites and holds them to
`tests/pathless_allowlist.py`, the final list since PR-2.8 (closed by
PR-3.0, D59: two groups and one table), each group pinned by size so
that nothing is filed on it unseen: `DEVICE` (this device's own files
and programs: `ui-state.json`, the blob cache, the Markdown export's
destination, the desktop entry, the update check, `buildinfo`, the
service's process, a command a session was allowed to run here
(`reachclient`), the guard that ends those of a window that died
(`reachguard`), `ip` for the networks this device is on (`reachroutes`),
and the launchers that hand an app a web
address or a file this device has) and `LOCAL_EXTRAS` (below; D49). The walker
reads the launchers since PR-3.0 (`Gtk.FileLauncher.new`,
`Gtk.UriLauncher.new`, `Gio.AppInfo.launch_default_for_uri`,
`open_containing_folder`, `launch_uris*`, `launch` on an app's info).
The comment in the allowlist is the D50 record: the reads of the
service's facts the walker cannot see, and every form of a read it has
no word for (a helper's read, a hintless receiver, ...);
`tests/test_client_is_pathless.py` keeps a table of the spellings it
catches and of the ones it is known to miss. A match that is no read at
all (the walker's any-receiver words on an object that is no path: a
module's own `load_bytes(data)`, a service fact with an `is_dir()` of
its own) is answered in `NOT_A_SITE`, a pinned table of site, count and
reason; the failing test's message says which of the four answers a new
site takes. `UNRULED` and `RECORDED` are gone (D54, PR-3.0): the
client's `~` is the service's home (`fs.stat` and `cwd.settle` take
one), the diff tools' `file` is resolved on the service, the clone
dialog and the visible project's directory ask `fs.stat`, and the app
installs the git transport on every hello (a client never runs git
itself).

**The families.** `apilink.has(cap)` is the window's one reader of the last
hello's `caps` (the link's `families`), and it is asked **before** a family's
request or surface, as `is_local()` is for a local extra (server-side spec
D5): a surface whose family the service does not list is hidden, not
disabled, and none of that family's requests, blobs or uploads leaves the
client. With no link at all it answers yes (the service's own process, a test,
a check's bare widgets); the last hello stands while a link is down. A hello
with no `implementation` and no family cap is a pre-family Collins service, the
one thing that field's absence is read for (`apilink.predates_families`, D18): a
package upgrade leaves one running, every family stays hidden, and the window's
banner offers *Restart service* (`apilink.serves_restart`). Each
transport answers what a refusal would with no round trip (`remotegit`,
`remotefiles`, both installed on every hello; `remoteprs`, `jobclient`,
`modelcatalog`, `blobcache.fetch` by the blob's kind, `remoteuploads`), so a
caller keeps its one path. Every `has` read as a widget is built is in a named
`_sync_*` that its class's `apply_families` calls too (`MainWindow.apply_families`
down, no dock surgery; a test walks for it); everything else asks as it shows.
And a family-less hello never shrinks a record the window persists: a layout
pruned for a missing family is a view, whose record stands
(`TerminalTab._layout_record`) and comes back whole on a hello that lists the
family while the dock is still that view with no page in it. Without `composer` the composer sends through `prompt` into an empty
box, and the menus type `/model` and `/effort` the same way; without `internal`
the editor follows `agent_cwd` itself and a close has the window's budget.
`tests/test_client_families.py` walks the client modules and holds every
family request to its ask in its own function (`ASKED_ELSEWHERE` is the
reviewed list of those that are not); `scripts/check_server_families.py` holds a
running window on the `caps_drop` stub to no surface and no request, per family
and for `core` alone, and `scripts/stub_server.py` is a Level 0 server to look
at the window on.

**The local extras.** `apilink.is_local()` is the one reader of the
link's `local` proof (D11), and `App.local` is it. What hands a path of
the service's to something on this device hangs on it: every "Open In…"
and footer app, the file manager, Open in Ghostty, Reveal transcript,
the attachments panel's Show in Folder, a clicked folder's default app,
a clicked link of any scheme but http, https and mailto
(`linkpatterns.scheme_is_remote_safe`), native chat, `file:` URIs on
the clipboard, a dropped file mentioned by its own path, a native
chooser's starting folder. For a client that is
not on the service's machine they are **hidden, not disabled**, and the
function that reads the disk or starts the program asks
`apilink.is_local()` itself, **before** it does: the pathless test reads
the function and passes only when every such call runs after the ask
answered yes (an earlier `if not apilink.is_local(): return` in the
function's own body, the call inside `if apilink.is_local():`, or after
the ask in the same `and`; an ask after the read, in a lambda, bound to a
name first, or some other object's `is_local()` does not count). Open With in the lightbox and the attachments panel, and a file
row's default app there, are not: not local, they hand over this device's
cached copy (D51; `GET /api/blob?kind=file&as=file` serves a file that is
no picture only to a request that names a session the service knows
(`blobs.names_a_session`, one handle rule for the uploads, the delivered set and the show_image registry alike) and only when that session's agent named it, and the copy goes to
an app only when it is a picture or a plain document
(`blobcache.DOCUMENT_SUFFIXES`, D54 (4): anything else has no Open
With… row and opens nowhere). Nor is the Markdown export: the service renders the transcript
(`store.transcript-export`) and the window writes its own file. Nor is
where a session or a shell starts: the client sends the cwd it has and
the service's `spawn` falls back and says where the pty landed (`cwd` in
the reply, the pty's row and `pty.info`; D39). Nor is what a session
runs: the service assembles every agent command (new, resume, fork, a
`--continue` asked as `continue_recent`) from its own `claude` lookup on
its session environment's PATH (D54 (1)); the client offers an agent
unless `service.status`'s `cli` says the service has none (`remotecli`),
and reads where a resume starts off the `item`'s `resume_cwd` and the
service's home off `service.status`'s `home` (`apilink.service_home`).
Nor is picking a folder the service will use: the seven sites call
`choosers.choose_folder`, the desktop's `Gtk.FileDialog` for a `local`
client (its starting folder behind the ask, one `LOCAL_EXTRAS` site) and
`pathpicker.PathPicker` otherwise, which browses the service's whole
filesystem over the picker's own unconfined `fs.dirs` / `fs.newdir`
(D60; the editor's `fs.list` / `fs.mkdir` stay confined and the picker
never sends them; the model is the GTK-free `pathpickermodel`), or, on a
service with no `files`, one box for a typed path (`pathpicker.type_folder`,
ruling 26: no `fs.*`, and the service judges what it is handed). *Attach
file* stays this device's chooser and, not local, uploads the pick as a
drop does (D56). A check makes the service treat its GTK client as not
local with `debug.local` (`e2e_service.drop_local`, D60).

## Where state lives

| What | Where |
| --- | --- |
| The service's half: names, favorites, archived, project order, PR records, attachments, drafts, notifications (each row's text as `msgid` and `args`, plus its English `body` for an older build; a row written before msgids reads its body as its msgid), the service id, and the settings in `state.SERVICE_SETTINGS` | `~/.config/collins/state.json` (`AppState`, synchronous atomic writes) |
| The marks on each session's diff (`diff_notes`: session id → notes and highlights, `diffnotes.mark_record` each; kept for the git page's life, so only a crash leaves any) and the show_diffs asked for while their session had no tab on any client (`pending_diffs`: session id → the tool's arguments) | `state.json` (the service's alone: `service/diffs.py`, `service/tools.py`) |
| This device's half: the settings in `state.DEVICE_SETTINGS` (appearance, geometry, keybindings, sounds, tray, Caffeine, composer, editor and git-page looks), and per service: panel layouts, editor states, the last active session, the open tabs (`open_tabs`: session ids and `pty:<id>`, reopened at launch and after a reconnect), the sessions this device lends its network to (`reach_net`: session id → `{"net": true, "pty": <the agent pty it is on for, and good for alone>, "via": [<target>, <remote app id>, <discovery command>]}`, the connection it was filed over (three empty strings for this computer), never a word of commands; `reachnet.NetMemory` alone writes and reads it) | `~/.config/collins/ui-state.json` (`uistate.UiState`, written through `AppState`; `state.json.pre-split` is the one-time backup the first start after the split leaves) |
| Headless-run scratch cwd | `~/.config/collins/title-scratch/<uuid>` |
| Panel shell scrollback (the tab's saves, and the service's own write when a shell exits) | `~/.local/state/collins/panel_history/<session>[.<ordinal>].txt` |
| Chats virtual project | `~/.local/share/collins/chats/` |
| MCP config file, and the browser opener's two scripts (`browser-bin/xdg-open`, `browser-bin/collins-open-url`, rewritten at every service start; an unsandboxed shell's `PATH` and `BROWSER` name them while `redirect_browser_opens` is on: `collins/browser_shim.py`) | `~/.local/share/collins/<app id>/` |
| `collins-client` as every pty's `PATH` has it (0700, rewritten at every service start once the reach socket is up; bound read-only into a box) | `~/.local/share/collins/<app id>/reach-bin/` |
| MCP socket | `$XDG_RUNTIME_DIR/collins/<app id>/mcp.sock` |
| The client reach socket, alone in its directory (0700; every sandboxed box is given it read-only) | `$XDG_RUNTIME_DIR/collins/<app id>/sock/reach.sock` |
| The API socket and the local proof (`local-proof`: 32 random bytes, 0600, minted at each service start; the client reads it from its *own* filesystem at a path it computes itself, and sends no proof if it is not a regular 0600 file of its uid) | `$XDG_RUNTIME_DIR/collins/<app id>/api.sock` and `local-proof` (0700 directory; with no runtime dir, `~/.local/state/collins/<app id>/`) |
| Whether the person was told of the sessions an earlier version archived and left running (`archived_running_notified`: `ptys` and `agents`, each true once looked at) | `state.json` (the service's alone) |
| The last run of each app id's service: its boot id, when it started, when its stop began (0 while it runs), its keeper's pid and start time, and `ended`, the sessions whose CLI ran that its own stop ended because no keeper held them: the next start of this app id takes those as interrupted after a reboot (`crashresume.clean_service_run`) | `state.json` (`service_runs`, the service's alone, every write synced to the disk) |
| The sessions an interruption took, by app id, from the start that finds it on (`crashresume.new_plan`: its kind, when, and per session a state, its transcript's size at that moment and, once it is owed one, what became of its message) | `state.json` (`interruptions`, the service's alone, synced) |
| When each session was last resumed, or told to go on, by itself (session id → time, three hours of it, the loop guard's) | `state.json` (`auto_resumed`, the service's alone, synced) |
| The sessions the last stop ended whose CLI ran (none when a keeper kept them running), whichever app id's service that was; no start reads it (`service_runs` has each app id's own) and no client, a window reopening its own `open_tabs` | `state.json` (`resume_on_start`, the service's alone) |
| What a session's launch able to route needs (the tools found, the reach socket, the pty, and as `env` the variables of `reach_session_env`; the launcher reads it once) and what `pasta` said beside it (`.err`) | `$XDG_RUNTIME_DIR/collins/<app id>/reach/<uuid>.json` (0600 in a 0700 directory; no box may be given it; removed with the launch, the rest swept at a service start; with no runtime dir, `~/.local/state/collins/reach/<app id>/`) |
| Which sessions launch able to route to a client's network (client reach: session id → bool, read on resume, a forward carries it, removed with the session's other records) | `state.json` (`reach_sessions`, the service's alone: `AppState.reach_session` / `set_reach_session`) |
| Each session's own variables (session id → its `NAME=value` lines as typed; a forward carries them, removed with the session's other records), over the settings `session_env` and `reach_session_env` | `state.json` (`session_envs`, the service's alone, by `env.set`: `AppState.session_env` / `set_session_env`) |
| The web interface's certificate, its key, the authority's certificate that phones trust (no key of it is kept) and what they were made for (`cert.pem`, `cert.key` 0600, `ca.pem`, `cert.json`; `webcert.py`) | `~/.local/share/collins/<app id>/web/` (0700) |
| The phones paired with it (device id → name, times, source and a SHA-256 of its token, never the token; `webauth.DeviceFile`) | `devices.json` (0600) in the same directory, the service's alone |
| The keeper's socket, the pid file it writes beside it and the `flock` it holds for its life (a second keeper for the path exits 0 on it) | `<runtime dir>/collins/<app id>/keeper.sock`, `keeper.pid` and `keeper.lock` |
| The keeper's systemd user unit (never enabled by a package; started on demand by the service, which spawns `collins-keeper` itself where there is none) | `data/collins-keeper.service`, installed beside the service's by `collins --install-desktop` or `collins-service --install-server-units` (the packages: PR-3.7) |
| The tree copies `fs.paste` has in flight (destination directory and temporary name each), written around every top temporary directory and read at the next start to remove exactly those trees | `state.json` (`inflight_copies`, the service's alone) |
| The service's single-instance lock (an `flock`, taken as its first step and held for its life; a second service for the id exits 0 on it) | `<runtime dir>/collins/<app id>/service.lock` |
| The service's and the keeper's systemd user units (never enabled by a package; the service started on demand by the client, the keeper by the service) | `data/collins-service.service` and `data/collins-keeper.service`, installed to `/usr/lib/systemd/user/` by every channel's `collins-service` package and to `~/.local/share/systemd/user/` by `collins --install-desktop` or, with no GTK, `collins-service --install-server-units` |
| A sandboxed session's box: its `$HOME` (`home/`), the carrier its live grants mount in (`grants/`), its anchors | `~/.local/share/collins/sandbox/<box id>/` |
| Per-launch sandbox plan | `$XDG_RUNTIME_DIR/collins/<app id>/sandbox/<uuid>.json` (mode 0600, unlinked when the tab's shell exits; with no runtime dir, `~/.local/state/collins/sandbox/<app id>/` — never the temp dir, which every box shares) |
| Sandbox grants per session, keyed by box id; per-project defaults for new sessions; the session tools each sandboxed session is offered, by box id, over the defaults in the settings; the session → box map; the sandbox switches | `state.json` |
| The pty table, by app id (a row per live pty: kind, session, cwd, pid, size, box, plan, options; an agent's `minted`, the id its CLI was launched with, until its session is bound; a shell's history key and ordinal, and its `owner`: the agent pty it is a panel of, which is who a program in it acts for; its `unrecorded`, for one the keeper held with no row, which nothing ends; and, for one in its session's network, its `reach`: the agent pty it was opened beside, the holder of that launch's namespace by pid and start time, and `ended` once that is over; an agent's `attached`, there only while the session is attached to a background agent; an agent's `cli`, there only while the agent is what runs in it (never for an editor in the shell it left); and its `fork`, for one that wears its origin's id, which never has `cli`) and the next pty id per app id: `state.json` is shared by every app id and each has a keeper of its own, so a service reads, adopts, drops and prunes only its own app id's rows (PR-3.6's ruling on the review of PR 629) | `state.json` (`ptys: {<app id>: {<pty id>: row}}`, `pty_next_id: {<app id>: n}`; `AppState.set_pty(app_id, …)` / `remove_pty` / `set_pty_next_id`, written by the service's `PtyServer`: an agent's pty and a panel shell's) |
| A live pty's saved screen model (`termscreen.Screen.dump()` as JSON plus the mode tracker's `modes`, what a restarted service adopts the pty with and repaints from), by app id; removed with the pty's row, kept at a suspend, pruned at service start (a file right under `pty/`, the pre-3.6 layout, with them) | `~/.local/state/collins/pty/<app id>/<pty id>.model` |
| Model catalog, update-check stamp | `~/.cache/collins/` |
| Images the service fetched for `show_image` and PR bodies (`kind=remote`, a day; `service.blobs.RemoteBlobs`) | `~/.cache/collins/remote-images/<sha1 of the url><suffix>` (the service's machine) |
| Blobs fetched over the API (`GET /api/blob`), with the ETag kept beside each (`blobcache.py`; built in PR-2.1, the diff's images in PR-2.2, every picture and project icon in PR-2.7); the only image files the client decodes (`blobcache.read` refuses the rest) | `~/.cache/collins/blobs/<service id>/<sha1 of the url>` |
| Drops and pastes sent over `PUT /api/upload` (`uploads.py`, PR-2.7): removed with the session, or a day after the service stopped knowing it (the orphan sweep on the housekeeping tick); one made with no session id waits in `_pending/` for a week (D37) | `~/.local/share/collins/uploads/<session id>/` (the service's machine; `COLLINS_UPLOADS_DIR` overrides, and an instance whose projects directory is overridden sweeps no orphans unless it is set: `uploads.sweep_refusal`) |
| Everything of the CLI's | `~/.claude/` — read only |

Every one of these has an environment override used by tests, captures and
e2e checks: `COLLINS_APP_ID`, `COLLINS_PROJECTS_DIR`, `COLLINS_CLAUDE_CONFIG`,
`COLLINS_CHATS_DIR`, `COLLINS_CLAUDE_CREDENTIALS`, `COLLINS_USAGE_FIXTURE`,
`COLLINS_PR_STATUS_CACHE`, `COLLINS_SANDBOX_ROOT`, `COLLINS_BWRAP` (a fake
bubblewrap, like the fake `claude`), `COLLINS_BINDFS` and
`COLLINS_FUSERMOUNT` (the two tools a live grant is mounted with; a path
that doesn't exist says "not installed"), `COLLINS_PASTA` and `COLLINS_NFT`
(the same, for the launch able to route), `COLLINS_WEB_DIR` (the web interface's
certificate) and `COLLINS_OPENSSL` (a fake `openssl`; a path that doesn't
exist says "not installed"), `COLLINS_PTY_STATE_DIR` (where
the service saves pty models), `COLLINS_BOOT_ID` (what the service takes for
this boot of the machine: another one at the next start is a reboot, or a
crash), `COLLINS_UPLOADS_DIR` (the uploads; the one override that lets an instance on a staged `COLLINS_PROJECTS_DIR` run the orphan sweep; the headless wrapper sets a scratch one for its whole run when the caller set none, and the e2e runner gives every check a scratch one of its own inside whatever the environment names, since two checks count their pending uploads), `COLLINS_DEBUG_API=1` (the service serves the
`debug.*` probe and applies `scripts/e2e_stubs.py`; never set it outside a
check; beside it, and only then, `COLLINS_WEB_IDLE_S` and `COLLINS_WEB_TOTAL_S`
shorten the web interface's two timeouts, and `COLLINS_RESUME_SETTLE_S` and
`COLLINS_RESUME_STAGGER_S` the waits before and between the sessions resumed after
a crash), plus `XDG_CONFIG_HOME` / `XDG_STATE_HOME` /
`XDG_RUNTIME_DIR`.
Diagnostics: `COLLINS_LOG=INFO` (the service's too: a window-spawned service
goes to `/dev/null` unless it is set; under the unit it is the journal;
`./start-debug` sets it and writes the window's, service's and keeper's
timestamped lines to `~/.local/state/collins/debug.log`, the run before in
`debug.log.1`: at INFO the pty server logs who attaches, who owns each
pty's size, held resizes, catch-up redraws and a client whose ack window
stays full), `COLLINS_SHIM_LOG=<file>`, `COLLINS_GIT_DEBUG_LOG=<file>`.

## Conventions that hold everywhere

- **Main-loop discipline.** Blocking work (gh, git, HTTP, transcript scans)
  runs on daemon threads and lands with `GLib.idle_add`. Any landing that
  resets a gate or advances a pipeline must pass
  `priority=GLib.PRIORITY_DEFAULT`: under CI's Xvfb the frame clock never goes
  quiet and default-idle callbacks starve forever. Purely cosmetic settles may
  stay at idle priority but e2e checks must not assert on them.
- **Unbidden dock surgery waits a beat.** Opening/splitting a panel page from
  inside the idle cascade that announced the trigger has segfaulted GTK's
  Wayland backend; schedule such opens on a `timeout_add`, and open them with
  `focus=False` so the keyboard stays where it was.
- **Nothing a widget holds may hold the widget.** A handler, a func setter's
  callable (`set_draw_func`, `add_tick_callback`, a list box's filter, sort
  and header funcs, `bind_model`, `Gtk.CallbackAction`, a `bind_property`
  transform), a user argument, a stored callback or a stored reference that
  sits on a widget, or on a controller, action, buffer, adjustment, popover
  or helper the widget owns, must not strongly reach that widget or anything
  above it. Use `weakly.connect` / `connect_fn` for handlers,
  `weakly.callback` / `fn` for every callable handed down (`on_closed=`,
  `on_selection=`), and `weakly.ref` behind a property for a child that
  needs its owner. A handler of a signal that returns something other than
  nothing or a boolean passes `dead=`, a value of that type for when its owner
  has gone (`dead=Gdk.DragAction(0)` for a drop target's `motion`). A helper
  function that wires a plain widget reads the widget off the signal
  (`gesture.get_widget()`), or uses `connect_fn` with the widget as owner.
  Never a Python `weakref` to a widget: its wrapper goes while the widget
  lives. **No handler on a widget's own `destroy`**, of any kind: clean-up
  runs at the widget's explicit end (`page_closed`, the window's close-page
  handler), and a Python function the widget calls while the collector frees
  it crashes the process. **A popover parented by hand goes through
  `contextmenu`** (`popup_at`, `popup_from`), which puts it on the nearest
  box: a list box or a text view freed with one hangs the app. **What a person
  started and has to finish** (a comment being posted, an upload) is handed to
  its worker as `weakly.landing(land)`, which keeps its widget until the answer
  lands, on purpose, and never on the worker's thread; any other worker lands
  through `weakly.callback`. The tree is being converted module by module: `CONVERTED` in
  `tests/test_weak_handlers.py` names the modules held to this, in which
  **every** handler that names `self` is weak, the widget's own signals
  included; `PENDING` in `scripts/widgetleak.py` names what still
  leaks. New code follows it wherever it is.
- **Settings.** A new setting is one entry in `state.DEFAULT_SETTINGS` (with a
  comment saying what it does and where it is read), its name in
  `state.SERVICE_SETTINGS` or `state.DEVICE_SETTINGS` (which file it lives
  in; `tests/test_state_split.py` fails until it is on a side), for a service
  setting a line in `protocol.SERVICE_SETTINGS` (the published list;
  `tests/test_api_reference.py` fails until it is there), a row in `prefs.py`
  placed per `prefslayout.GROUPS` (added with the setting it writes,
  `group.add(row, "key")`, and the key in `prefslayout.GROUP_SETTINGS`: the
  dialog is two pages, This device and Service, and a row lands on its
  setting's), search words if its row's text doesn't
  carry them, and a mention in `docs/guide/features.md`. Read settings via
  `state.get_setting`; the file writes every default back, so a new key exists
  in every install after its first save.
- **Shortcuts** come from `keybindings.BINDINGS` (GTK-free catalogue) via
  `keymap.py`; never hard-code a chord in a controller. Ctrl+letter chords are
  nearly all taken by the CLI's readline; the free space is punctuation (now
  exhausted for single-modifier) and function keys.
- **Strings** go through `i18n._()`; translations are hand-written dicts in
  `po/generate.py` (no plural support — avoid `ngettext`). New strings may fall
  back to English until the release-cut translation refresh, which is expected.
- **Icons** are filled paths only (GTK's symbolic parser drops strokes and
  transforms), live in `data/icons/hicolor/scalable/actions/`, and ship inside
  the wheel via the `collins/icons` symlink into `data/`.
- **CSS** in `app.py` is a bytes literal — ASCII only, no em dashes in its
  comments. Theme-following colors live in `themes.py`'s dynamic provider.
- **Copy and confirmation.** Bulk destructive actions state their blast radius
  (counts, projects, side effects) and prefer the system trash over unlink.
  Archiving is the user's "done with this" gesture and holds most of their
  data — treat "all archived" as "most of everything".
- **Sizing rules of thumb.** `Adw.ComboRow` values get ~130px — short labels,
  explanation in the subtitle. `Adw.AlertDialog` sizes to its text, not its
  extra child. `Gtk.Picture` has no height-for-width. See the GTK skill.

## Working in the repo

```bash
python3 -m pytest tests/ -q                 # unit suite (GTK-free, ~seconds)
ruff check collins/ tests/ conformance/ scripts/run_conformance.py scripts/check_conformance_data.py  # CI pins ruff 0.16.4; rules E F W I UP B
bash .agents/capture-screenshots/scripts/with-headless-display.sh \
    python3 scripts/run_e2e.py [--only NAME] [--shard N/5] # e2e checks behind a headless compositor
python3 scripts/verify_versions.py          # every version copy agrees
python3 scripts/run_conformance.py          # the conformance kit (conformance/) against a scratch service of this checkout
python3 -m collins.service.main --app-id X  # a service by hand (--check, --print-socket, --web-pair, --web-devices, --web-unpair too)
./start-debug                               # a debug instance (COLLINS_APP_ID=com.episode6.Collins.Debug), logging to ~/.local/state/collins/debug.log
./scripts/install-service.sh                # pipx-install this checkout's service; stops every running service first
python3 scripts/wait_pr_checks.py <pr>      # wait for a PR's CI (0 passed, 1 failed, 3 conflicting or closed, 124 timeout, 4 gh failing)
```

**A change to a family's wire behaviour updates, in the same PR, the message
table (and so the reference), the affected MIT page (`docs/api/`) and the
conformance kit's checks or data (`conformance/`); the gates are
`tests/test_api_reference.py`, `tests/test_conformance_data.py`, the
`conformance` CI job (the kit against the service, `scripts/run_conformance.py`),
`tests/test_conformance_data.py` (the kit's data against the goldens and the page) and the two VTE checks (`check_termstream_answers.py`,
`check_conformance_data.py`).** The kit is MIT and clean-room: nothing under
`conformance/` reads or paraphrases `collins/service/`, `providers.py`,
`activity.py` or `sessions.py`; it tests what the pages say, and a check the
pages cannot support is a finding about the pages.

GTK apps are single-instance per application id: launching with an id that is
already running only activates the existing window. Never test against the
user's live instance; mint a fresh `COLLINS_APP_ID` and a per-run scratch tree
(the `capture-screenshots` skill has the exact recipe, and
`COLLINS_CHATS_DIR` there is not optional — omitting it reaps the user's chat
directories). Scripts run from outside the repo import the system-installed
`collins` — set `PYTHONPATH=<worktree>` or `sys.path.insert(0, repo_root)`.

The app is two processes, so a check or probe that builds an `App()` first
starts a service of its own: `e2e_service.start_service()` (in
`scripts/e2e_service.py`) right before `App()`, after the scratch tree, the
`COLLINS_*` / `XDG_*` overrides (`XDG_RUNTIME_DIR` included) and the `claude`
shim are in the environment, because the service spawns the shells that run
it; it runs out of the checkout with `COLLINS_DEBUG_API=1` and dies with the
check. A monkeypatch in the check's own process never reaches the service:
reach session logic through `tab.probe` / `probe_set` / `probe_call` and
stub service modules with `e2e_service.start_service(stubs=...)`. A write's
outcome lands a moment later on the main loop (`e2e_service.settle`).

CI (`.github/workflows/ci.yml`) runs lint, the unit suite, the e2e suite under
Xvfb as five time-balanced shards (`e2e-shard (N)`, fanned into the required
`e2e` check; weights live in `scripts/run_e2e.py`), wheel + `.deb` packaging
with `scripts/verify_wheel_data.py`, PPA source builds for noble and resolute,
an RPM build + `dnf install`, version verification, and a VitePress build of
the docs site (`docs`; a `<word>` outside a one-line code span breaks it). The
e2e jobs appear late in `gh pr checks` output — a run is green only when
`e2e` is listed and passed. **Wait for a PR's CI with
`python3 scripts/wait_pr_checks.py <pr>`, not `gh pr checks --watch`**: it
waits for `e2e` to be listed, ends at once on a conflicting PR, and counts
a check finished when it has a conclusion, whatever its status says.
When you change a signal signature or a method
the e2e scripts poke, grep `scripts/check_*.py`.

Docs: the README's feature list and `docs/guide/*.md` (VitePress; built by
`docs.yml`) describe every user-visible feature, and `docs/releases.md` has an
UNRELEASED section for the next version. A PR that adds or changes behaviour
updates them in the same PR. Screenshots for PRs: the `capture-screenshots`
skill, then the global `publish-screenshots` skill; include a full-window shot
beside any crop.

Releases follow `RELEASE_CHECKLIST.md` (release branch → harden → ship) with
the `release-branch-skill` and `ship-release-skill`. Four changelogs must
describe every release: `docs/releases.md`, `debian/changelog` (always
`UNRELEASED` in git), the AppStream metainfo `<release>`, and the Fedora
spec's `%changelog`.

## Feature map → skill to load

| Area | Modules | Skill |
| --- | --- | --- |
| Session discovery, the store and its mirror, sidebar, state.json and its mirror, titles, worktrees, background agents, busy detection, adding and cloning projects | `sessions` `providers` `store` `remotestore` `archiverules` `models` `state` `remotestate` `sidebar` `titles` `bgstatus` `bgblock` `service/bgagents` `activity` `trust` `chats` `projecticons` `remoteicons` `uploads` `clonerepo` `clonedialog` | `collins-sessions-and-sidebar` |
| The session tab: VTE, spawn/resume/attach, close flows, prompt-line reading, links (the click resolved on the service, the transcript's tail read there, the root's names), the "is this a git checkout" question, footer, transcript resolver | `terminal` `window` `shellinput` `linkpatterns` `transcriptlinks` `service/transcripttail` `checkouts` `transcript` `vtehtml` `vtekeys` `proctree` `taborder` | `collins-terminal-tab` |
| Service (the split): `collins-service`'s process (lock, login-shell capture, stop sequence, `--check`); the keeper (every pty child's parent, the masters handed over its socket, the adoption and the repaint at the next start); the pty stream filter, query responder and mode tracker; the screen model of record with its goldens, parity check and redraw; the pty server (spawn, the read loop and write queue, attach by redraw, the active client's size, sinks and their flow control, exit, the saved model, the `ptys` table); the request router; a session on the service (`Session`, its hosted record and pushed facts, the busy and finish tracker, background agents); the socket (server, client with its sync channel, the connection manager and its reconnect); the client's mirror of a session, the childless VTE and its ports; the API's message table, validation, framing, binary header, protocol version; the debug API | `service/main` `service/keeper` `service/core` `service/termstream` `service/termscreen` `service/ptyserver` `service/storefeed` `service/jobs` `service/diffs` `service/gitfeed` `service/files` `service/session` `service/hosting` `service/ports` `service/tracking` `service/finish` `service/bgagents` `api/protocol` `api/server` `api/client` `apilink` `versionmismatch` `connection` `clientsession` `ptyclient` `jobclient` `remotediffs` `remotegit` `blobcache` `remotestore` `remotestate` `sandboxstatus` `bgblock` | `collins-terminal-tab` (the stream, the screen model, the pty server, Session, the client side, detach and reopen), `collins-panel-dock` (panel shells on the pty server, the history the service writes), `collins-session-mcp-tools` (the protocol), `collins-sessions-and-sidebar` (the store and state over the API, the mirrors, running rows, background agents), `collins-sandboxed-sessions` (the sandbox host on the service), `collins-testing` (the per-check service, the debug API) |
| Resume after a crash: which sessions a reboot, a crash or a kill took, the plan, the loop guard, the resumer, what a transcript says its session was doing | `crashresume` `service/resumer` | `collins-terminal-tab` (*An interruption*, *The resumer*) |
| A session's variables: the lines and their bounds, the protected names, `{port}` and `{session}`, what each pty is given, *Environment…* | `sessionenv` `envdialog` `service/core` (`_session_env`) `state` | `collins-terminal-tab` (A session's environment) |
| Client reach: a session running commands on the machine of the window that shows it, or using its network: the relay (offers, the serving client, streams and their windows, the `reach` event), the socket a session's programs ask on and who is answered, `collins-client` and its environment, the window's end (what a session is lent, the commands it runs here, the connections it has dialled here and their ends), which networks this device lends, and to which sessions again after a reconnect, the guard for a window that dies, the launch in a namespace with its forwarder and the probe, the footer's Client access chip and the Network terminals it opens | `service/reach` `service/reachserver` `reachrun` `reachfwd` `reachexec` `reachclient` `reachroutes` `reachnet` `reachguard` `reachchip` `reachstatus` `localterminal` | `collins-client-reach` |
| The web interface: the HTTPS listener in the service for a phone's browser on a private network, its settings and life, the certificate it makes, who may connect and who counts as the machine itself, the bounds on bodies and connections, the pages, pairing (codes, devices, cookies, CSRF, `Origin`), `web.pair` and `--web-pair`, revoking, the renewal, the QR code, `web.status` and its words, its rows in Preferences, the projects and sessions a phone lists, what it starts, and the drafts it shares with the windows | `service/web` `service/weblists` `service/webprojecticons` `service/webattachments` `service/weblaunch` `service/webdrafts` `webauth` `webcert` `webpages` `webicons` `webprmarks` `webstatus` `websettings` `qrrender` `qrcodegen` | `collins-web-interface` |
| Sandboxed sessions: the bubblewrap mount plan, the host launcher, the sticky flag and per-project override, the new-chat checkbox, trust mirroring, the /bg and attach refusals, the probe and the Preferences group, the footer chip with its grants and restart, live grants (a directory allowed while a session runs, mounted into the running box), the sandboxed panel shell, the session tools a sandboxed session is offered and the policy for the ones that reach the host, a worktree launch narrowed to its worktree | `sandboxplan` `sandboxrun` `sandboxgrants` `sandboxchip` `sandboxstatus` `service/sandbox` | `collins-sandboxed-sessions` |
| Panel docking: strips, splits, DnD, layout persistence, sizes; how long a panel shell lives and what finds it again | `service/panelshells` `docktree` `dockzones` `paneldock` `panelstrip` `paneldnd` `tabguard` `panellayout` `panelhistory` `panedsizer` `panelsizing` `panelkeys` | `collins-panel-dock` |
| Composer, drafts, the new-chat screen, model/effort pickers, drops and pastes, the folder choosers and the path picker | `composer` `composerkeys` `newchat` `newchatview` `modelmenu` `dropimages` `remoteuploads` `choosers` `pathpicker` `pathpickermodel` `growbox` `textheight` | `collins-composer-and-new-chat` |
| Session MCP tools, the shim, the socket service, lightbox and attachments | `mcp_shim` `mcptools` `mcpserver` `service/tools` `service/startsession` `toolclient` `remoteimages` `service/blobs` `blobcache` `lightbox` `attachrecords` `attachpanel` `pictures` `animatedimage` | `collins-session-mcp-tools` |
| Pull requests: status, hub, detail page, body markdown, the Files view (the native diff, read-only), actions, menus, gh setup | `prstatus` `prstore` `prowed` `service/prfeed` `remoteprs` `prdetail` `prstack` `prstackrail` `prdiff` `practions` `prmenu` `prview` `mdblocks` `mdwidgets` `prattach` `prblobs` `prfileimages` `avatars` `bodyimages` `ghsetup` `ghwelcome` | `collins-pull-requests` |
| The git page: the native diff view, its GTK-free model and staging arithmetic, the commits and files sidebar, the loads vocabulary, git info and its mirror, the builders and runners over the API, the panels' model | `gitpage` `gitfresh` `gitsidebar` `diffview` `diffmodel` `diffnotes` `gitpatch` `gitloads` `gitinfo` `gitfiles` `remotegit` `gitmodel` `gitops` `service/gitfeed` `service/files` `blobcache` `commitcard` `gitoperation` `keyedslots` `imagediff` `sourcegutter` | `collins-git-page` |
| Editor panel: file tree, quick open, pop-out, narrow mode, the Markdown preview, the files over the API | `editor` `mdpreview` `editorfiles` `projectfiles` `remotefiles` `service/files` `filetree` `quickopen` `fuzzy` `fileclipboard` `editorwindow` `filetypes` | `collins-editor-panel` |
| Notifications, bell, cards, sounds, status icon, dock badge, update check, Caffeine | `notifycenter` `service/notifications` `remotenotify` `notifyoverlay` `notifypanel` `notifysound` `remotelink` `statusicon` `traymodel` `flash` `updatecheck` `caffeine` | `collins-notifications-and-tray` |
| Everything that spends tokens or calls Anthropic: titles, models, usage, login repair, welcome, icon generation, claude.ai archive | `titles` `claudemodels` `modelcatalog` `usage` `usagepanel` `tokenrefresh` `tokensettings` `service/tokenuse` `service/jobs` `jobclient` `welcome` `welcomegate` `clisetup` `remotecli` `icongen` `remotearchive` | `collins-token-use-and-claude-api` |
| Preferences dialog, keybindings, themes, translations | `prefs` `prefslayout` `prefssearch` `keybindings` `keymap` `keybindingsdialog` `themes` `i18n` `po/` | `collins-preferences-keybindings-i18n` |
| Testing: unit suite rules, e2e checks, shims, headless probes, the families walker and the `caps_drop` stub, the leak check and the weak-handlers walker, the conformance kit (MIT, `conformance/`: the client, its fake claude, its data, the CI job that runs it against the service) | `tests/` `scripts/check_*.py` `scripts/run_e2e.py` `scripts/stub_server.py` `conformance/` `scripts/run_conformance.py` `scripts/check_conformance_data.py` | `collins-testing` |
| Packaging and CI: wheel, deb, rpm, PPA, COPR, AUR, the CI image, versions | `pyproject.toml` `debian/` `packaging/` `.github/` `scripts/` | `collins-packaging-and-ci` |
| GTK / libadwaita / VTE / CSS traps that are not feature-specific; what keeps a widget alive; hand-built menus | `weakly` `sourcegutter` `contextmenu` | `collins-gtk-sharp-edges` |

Also in `.agents/`: `capture-screenshots` (headless captures of a throwaway
instance), `gpl-modified-file-notices` (mandatory before committing),
`balance-e2e-shards` (refresh the e2e timing table, change the shard count),
`release-branch-skill`, `ship-release-skill`.
