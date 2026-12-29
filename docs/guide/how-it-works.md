<!--
Modified from the original agent-session-manager
(https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
fork. Last modified: 2026-12-29. Full change history: git log for this file.
-->
# How It Works

## Reading sessions

Claude Code stores its sessions as JSONL transcripts under
`~/.claude/projects/<encoded-path>/<uuid>.jsonl`. Collins scans
that directory, reads a small prefix of each transcript to extract the project
directory and a message preview, and watches the folder with a
`Gio.FileMonitor` so the list stays live. Metadata-only stub transcripts (for
example from worktree agent runs) are filtered out so they don't create
phantom projects.

It **only reads** these files. The only actions that write to a transcript are
"Move to trash" (sends the file to your system trash, recoverable) and "Delete
permanently" — both behind a confirmation.

## Resuming, attaching & backgrounding

Opening a session spawns your `$SHELL` in the directory the transcript **last
recorded as its working directory** (so worktree-hopping sessions resume where
they left off) and types `claude --resume <id>` into it. If the session is
still running detached as a background agent — say you ran `/bg` in it
yourself; Collins itself never sends it, detaching into its own service
instead — Collins finds
the live process via `claude agents --json` and types `claude attach <job-id>`
instead, reconnecting rather than resuming a copy.

On current Claude Code versions, backgrounding (`/bg`) detaches the session
in place — the same session id keeps running as a background agent, so the
sidebar row simply stays put. Older CLI versions instead forked the
conversation to a new session id; when that happens, Collins tracks the
forwarding so the old sidebar row is replaced by the live one and names,
favorites, emoji, and panel state carry over.

## Two processes

Collins is a window and a service. `collins-service` is a plain Python program
on a GLib main loop that imports no GTK: it owns the agents' ptys, the screen
model of each, the session store and `state.json`, the `gh` and `git` calls,
the session tools' MCP socket, the sandboxes and everything that spends
tokens. The window connects to it over a Unix socket (two WebSockets per
window: one for events and terminal bytes, one for blocking calls; JSON
frames for requests and events, binary frames for terminal bytes)
and keeps mirrors of the service's store and settings; every write is a
request and every change comes back as an event. A window that goes away,
however it goes, changes nothing on the service except "no client is attached".

Each session's logic (launching the agent, reading and typing into the CLI's
input box, finding a new session's transcript, the graceful close) is a
`Session` on the service, and busy / finished-run detection and the `/bg`
bookkeeping are the service's too, so they keep working with no window open.
The window shows what the service says and asks for what you do. A window
terminal is a childless VTE painted from the service's output stream for its
pty, so a fresh window attaching mid-turn is redrawn from the screen model.
Details, startup and what quitting means are on [The service](/guide/service).

The window runs no git of its own. Every `git` the git page, the footer's
branch label, the sidebar's menus or a project row's *Git pull* needs runs on
the service: the window names the command it wants (one of a fixed set of
builders) and its arguments, never a command line, and the service runs what
its own builder makes of them. A repository's branch, trunk, GitHub page and
freshness come from one `git.info` answer per directory that the window keeps
and the service's `git-changed` events refresh; the page's file watch lives
on the service, which also looks at the index, HEAD and the branches every
2 s and tells the window when one moved (a commit made in a shell shows up
without the window polling); a stage, discard or revert is a plan the service re-checks
against the file as it is now before applying it; and the bytes of a file at
a commit, in the index or in the working tree (the diff's images) are a plain
HTTP `GET` on the same socket, cached under `~/.cache/collins/blobs/` and
asked again with the tag they came with, so an unchanged picture is not sent
twice; a PR's changed pictures come the same way, the service fetching them
through `gh`. The cache is pruned of anything not fetched for a day. The
window opens no project file for any of this, nor for the editor, the
attachments or anything else: that is what lets the window run on another
machine than the service (see [Set up a Collins server](/guide/server-setup)
and [A service on another machine](/guide/remote)).

## Worktrees

With **Start new sessions in a git worktree** on (or the *New git worktree*
checkbox in the new-chat screen's Send row), each new session gets a fresh
worktree of its project, so it can't see — or trample — your uncommitted
changes; a project header's right-click menu starts one session with the
setting inverted. A session that hops into a worktree resumes there, because
the resume cwd is the one its transcript last recorded, and the footer,
terminal panel and editor follow it.

## Session titles

Pre-existing sessions are titled **locally** on launch (first words of the
initial prompt) — no model call, so your backlog is never sent anywhere. Only
sessions created while the app runs get a headless `claude -p` summarization
(the model is the *Session title model* preference, defaulting to the newest
Haiku; its **None** option keeps the local title for new sessions too),
pinned to the lowest effort level so a saved `/effort xhigh` is never spent
on a five-word summary,
executed in a scratch directory, with none of your skills, MCP servers, or
the CLI's tools loaded (see [What spends tokens](#what-spends-tokens)), so
the title runs don't appear as sessions themselves and cost little more
than the prompt.

Two more sources fill the same generated-name slot, both display-only:
**Follow Claude's own session names** (on by default) shows the titles the CLI
writes into the transcript (`/rename` included), and **Rename sessions after
their pull requests** (off by default) names a session after the PR it opened. A manual rename wins over
all of them.

## Model list

Every model picker — the session footer, the composer, Preferences, Generate
Icon — offers what your login can actually use, which Collins asks the Models
API for once and then leans on hard. The list is **cached for a day**, and
saved to `~/.cache/collins/models.json` so a restart doesn't ask again: the
catalog changes a few times a year, and the pickers should not cost a network
round trip every time one opens.

The list is grouped by tier family so like sits with like: any unrecognized
(so, newer) family first, then Mythos, Fable, Opus, Sonnet, Haiku, each family
ordered by version number with the newest at the top. In the footer and
composer model menus a divider separates one family from the next.

One answer is trusted less than that: a query that comes back with a single
model is not a catalog you can pick from — a page cut short, or a login that
momentarily sees one model — so Collins shows it (it still beats the aliases)
but gives it no lifetime at all. The next picker you open, and the next launch
of the app, ask again instead of sitting on it for the day.

A failed query never clears that cache. Offline, logged out, or with the API
refusing, the pickers keep offering the last list Collins got, however old,
and only fall back to the CLI's aliases (`opus`, `sonnet`, `haiku`) if no
query has ever succeeded on this machine. A run of failures also backs off
for five minutes rather than making every picker wait out the network timeout
again.

The cost of caching that hard is a model released this morning not appearing
until tomorrow, so **Preferences → Token use → Model list** dates the list
("12 models, updated 3h ago") and its **Refresh** button asks Anthropic
outright, ignoring both the day and the backoff.

That row never goes quiet about a failure, whoever caused it. Whenever the
list on screen is one Collins fell back to — a Refresh that couldn't reach
Anthropic, or simply opening the page after a background query failed — it
says so and keeps naming how old the list it's showing is ("Couldn't reach
Anthropic — still showing the list fetched 2d ago"). Opening Preferences onto
a lapsed day with the network down reads exactly the same as pressing Refresh
with the network down, because it is exactly as broken.

Every query is logged too: run Collins with `COLLINS_LOG=INFO` to see what
came back, and anything that failed — an unreachable API, a missing token —
is logged at `WARNING`, which the default level already prints.

## Claude usage

The sidebar's usage panel reads the OAuth token the `claude` CLI already
stores in `~/.claude/.credentials.json` (read-only — Collins never writes
it) and queries Anthropic's usage endpoint every 5 minutes, pausing
while the panel is off screen (sidebar hidden, panel collapsed), the
window is minimized, or the screen is locked.

Refreshing that token is the CLI's job, done at the start of any `claude`
run — so when Collins finds the CLI installed but the token dead, it runs
one throwaway headless `claude -p` prompt in the background (in the same
scratch directory the title runs use, so it never appears as a session),
then re-asks the usage endpoint and, if a query had already failed, the
model catalog. That happens at launch, when the stored token is already
past its expiry, and mid-run, when a usage poll comes back refused — an app
left running outlives its token, and a token can also be revoked
server-side while the file still looks fine. Repair attempts are
single-flight and cooled down, and every consecutive failure doubles the
cooldown — an hour, then two, four, up to a day — so a login no run can
fix costs a few background subprocesses a day, not one per poll; a success
sets the cooldown back to an hour. No credentials
file at all means not logged in, which no background run can fix; the
panel just says so. The run spends tokens without a prompt from you, so it
has a switch — **Auto-renew the Claude login**, in Preferences → Token use,
on by default — and with it off the panel says the login expired and leaves
running `claude` to you. Nor does any repair run before the first-launch
welcome dialog that discloses the switch has been answered: not the launch
check, and not one the usage panel asks for from under the open dialog
(its first fetch is refused the same way); until Continue, the panel says
the login expired, exactly as it does with the switch off.

## What spends tokens

Collins runs Claude on your behalf — against your subscription's usage
limits — in five places, each with its setting in **Preferences → Token
use** (directly under General) or the **Built-in MCP tools** group right
below it. Every run Collins makes on your behalf, but for the message to interrupted
sessions, is a headless `claude -p`
from a scratch directory, so
none of them ever appears as a session, and each passes
`--strict-mcp-config --tools ""`, so none carries your MCP servers, the
CLI's built-in tools, or your skills (they ride in the Skill tool) — what
an interactive session loads, and what a prompt that wants five words back
has no use for. On CLI 2.1.251 that took a one-line prompt on Haiku from
about 23k input tokens to 8k. Your global `~/.claude/CLAUDE.md` still
loads: the one flag that drops it, `--bare`, also drops the OAuth login the
repair run exists to renew. A project's `CLAUDE.md` and
`.claude/settings.json` are read from the working directory and its
parents, which the scratch directory under `~/.config/collins` keeps out
of reach. A fresh install is shown these
settings once, in the **Before you start** dialog on its first launch,
before the first of the runs happens — and the login repair waits until
that dialog has been answered.

- **Session titling** — a `claude -p` on the *Session title model* for
  every unnamed transcript that appears under `~/.claude/projects` while
  the app runs: sessions Collins launched, sessions an agent spawned through
  `start_session`, background jobs, and a `claude -p` you ran from a
  terminal in some project. *None* turns the model runs off; the free local
  title (the first words of the prompt) always runs.
- **Project icon generation** — a `claude -p` on the *Icon generation
  model*, only on **Generate Icon** in a project header's menu and then per
  click of Regenerate. Under *None*, the default, the dialog waits for a
  model pick and a click.
- **Login repair** — one throwaway `claude -p` (a one-word prompt on Haiku)
  when the CLI's login is found expired at launch or a usage poll is
  refused mid-run, backing off from an hour to a day on repeated failure;
  *Auto-renew the Claude login* turns it off.
- **Interrupted sessions** — with *Resume interrupted sessions* at *Continue*, and
  only then (*Reopen* is the default), a session that a crash or a reboot cut off in
  the middle of a turn, or while it waited on background work, is sent one message to
  go on: a turn of the session itself, with all it loads, and nobody watching. At most once
  in three hours for a session ([whom it asks](/guide/service#telling-them-to-go-on)).
- **Built-in MCP tools** — no run of their own, but every enabled tool's
  definition rides in each session's context, `read_terminal` sends the
  panel's text into the conversation, and a session `start_session` starts
  is titled like any other. The server's `instructions` also tell each
  session, in a few lines, that it runs inside Collins, that a request
  for a new session means `start_session` (subagents are untouched: ask
  for one and you get one), that a pull request it opens or is handed
  is to be registered with `attach_pr`, and that addresses on your
  machine's networks, or commands on it (`collins-client`), are there once you
  have allowed them (`client_access` says which), each only while that tool is on.
  The CLI records that text in the conversation the first time it sees
  it, so a conversation already told keeps it after a switch goes off. One switch
  per tool. Every launched session is
  handed the Collins MCP server through `--mcp-config`; it offers
  fifteen tools — `set_session_title`, `open_in_editor`, `show_diff`,
  `diff_context`, `annotate_diff`, `highlight_diff`, `clear_diff_marks`,
  `show_image`, `notify_user`, `attach_pr`, `start_session`,
  `read_terminal`, `run_in_terminal`, `open_in_browser`,
  `client_access` — and a session
  sees exactly the ones you left on (`diff_context` sends the diff's text into the conversation
  when the agent asks for the patches). A sandboxed session sees fewer:
  seven by default, the ones Preferences → Sandbox and its own Sandboxed
  chip leave on.

The **Model list** row beside the pickers is the odd one out: a Models API
query that spends no tokens, which its subtitle says.

## Archiving on claude.ai

A session that was remote-controlled from claude.ai, or teleported into from
there, has a counterpart on the web's session list, and the transcript
records which: a `bridge-session` line naming the remote id. When you archive
or restore such a session, Collins mirrors the toggle with the CLI's own
session API — `POST /v1/code/sessions/<id>/archive` (or `/unarchive`) on the
same stored OAuth token — from a background thread, after the local archive
has already landed. Every failure (no counterpart, no token, no network, an
HTTP error) is logged and swallowed; nothing blocks or reverts the local
toggle. *Archive on claude.ai too* in Preferences turns it off.

## App state

Custom names, generated titles, emoji, favorites, archived sessions, project
order, unsent composer drafts, pull request records, the sandbox's records,
the variables your sessions start with
and the preferences that say what Collins does for your sessions (which
`claude` it runs, titles, launches, archiving, the session tools) are stored
separately in `~/.config/collins/state.json`. What describes this computer
— window geometry, the sidebar's width, fonts, themes, keybindings, sounds,
the status icon, Caffeine, the composer's, editor's and git page's
appearance, and each session's dock layout and editor state — is in
`ui-state.json` beside it. The first launch of a version with two files
moves the keys over and keeps a copy of the old file as
`state.json.pre-split`, which an older version can be pointed back at by
renaming it over `state.json`. The headless runs' scratch directory is
`~/.config/collins/title-scratch/` beside them.
The service keeps its socket, its lock and its local proof in
`$XDG_RUNTIME_DIR/collins/<app id>/` (`api.sock`, `service.lock`,
`local-proof`), and which tabs this window had open and which sidebar
groups it had expanded in `ui-state.json` (`open_tabs`,
`expanded_groups`). The terminal panel's per-session scrollback lives in
`~/.local/state/collins/panel_history/` (one file per panel tab), and the
sidebar's Chats project in `~/.local/share/collins/chats/`. Each sandboxed
session has a box of its own — its `$HOME` inside the sandbox — under
`~/.local/share/collins/sandbox/`, removed with the session's transcript.
Caches —
the model list (`models.json`) and the update-check stamp
(`update-check.json`) — sit in `~/.cache/collins/`; the MCP server's config
and socket are under `~/.local/share/collins/<app id>/` and
`$XDG_RUNTIME_DIR/collins/<app id>/`. The [web interface](./features#web-interface)'s
certificate is in `web/` under the first of them, and a new one is another for
every phone to trust.
This keeps the app's data fully decoupled from the agents' own — you can
delete both at any time without affecting a single session.

## Terminals

Each session tab embeds a [VTE](https://gitlab.gnome.org/GNOME/vte) terminal — the same
widget behind GNOME Terminal and Ptyxis. The app spawns your `$SHELL` and types
the agent's resume command (e.g. `claude --resume <id>`) into it, so your
aliases and environment apply and you drop back to a prompt when the agent
exits. The VTE is a view: the shell runs on a pty of the service, so the
terminal outlives the window that shows it. The secondary panel terminal is
another such view of a plain shell on the service — the same widget, minus
the agent. The git page has no terminal in it: its
diff is drawn by Collins from one `git diff` / `git show` read per load
(`gitops.read_diff`, parsed by `diffmodel`), one GtkSourceView per hunk in
the editor's style scheme, and its staging arithmetic (`gitpatch`) writes
partial patches back through `git apply`. (The new-chat screen, the pull
request page and a session replay are tabs with no terminal in them
either.)

## Notifications

Where a notification goes is a function of what raised it and where you
are. A `notify_user` message or a terminal bell reaching a window that
isn't active becomes a **desktop** notification; the same event while a
Collins window is active becomes an in-app **card** instead — never both —
and the notification sound plays beside either (the desktop doesn't sound
ours: GNOME only plays a sound for a notification that names one, and the
`Gio.Notification` Collins sends can't). A message to the tab you're already looking at
lands in the history as an already-read row and nothing more; a bell from
the selected tab keeps the compositor's beep. A finished run is a history
row only, unless *Announce finished runs* is on. A run counts as finished
only when the session's transcript has moved since the last finish that
counted — the CLI appends a turn-end record (`turn_duration`) to the JSONL
at the end of every turn, tens of milliseconds before it clears its
progress report — so the repaints the CLI draws on an idle screen every so
often, which look like output, flag nothing and announce nothing. An edge
that finds the transcript unchanged is held for a few seconds while the
file is re-read, in case the record is still being parsed, then dropped.
A turn the CLI opened on an idle session with a background task's interim
notification (a background agent stopped with work of its own still
running, and says its result may be interim) is not a finish either, though
it writes a turn end.
Message, bell and update rows survive a restart; the finished-run rows
don't. The sound itself
plays through GStreamer when its typelibs are installed, and falls back to
the desktop's beep otherwise.

## Checking for updates

Once a day Collins asks GitHub for `episode6/collins`'s latest release —
through your own `gh` when it's installed and signed in, anonymously over
the public API otherwise (with the ETag sent back, so the usual "nothing
changed" answer is a free 304). A newer version becomes one notification: a
card while you're in Collins, a desktop notification while you're not, a
history row either way, and a click opens the release page. The same
release is announced once, ever. The stamp lives in
`~/.cache/collins/update-check.json`, not in `state.json` — losing it costs
one query. **Check for updates** in Preferences → General turns it off.

## The status icon

GTK 4 has no `GtkStatusIcon` and libayatana is GTK 3-only, so Collins puts
a StatusNotifierItem on D-Bus by hand — the item on
`org.kde.StatusNotifierItem`, its menu on `com.canonical.dbusmenu`. The
artwork is handed over as pixmaps rather than an icon name, because the
host resolves names in its own process. The glass is three drawings —
the sidebar's barber pole poured in while any session is working, the drink
while anything is unread, and an empty glass with nothing working and
nothing waiting (`traymodel.artwork_for`) — swapped with one `NewIcon` on
each change, never per frame: the protocol has no animation and every frame
would be a D-Bus round trip. The unread badge is composited into the pixmap
and also broadcast to the dock as a launcher badge. Where no watcher is on
the bus (GNOME without an AppIndicator extension), nothing appears;
Preferences says so.

## The stack

Collins is built with **GTK4**, **libadwaita**, **VTE**, **libsoup 3** (the
socket between the window and its service) and **PyGObject** — pure Python, no
build step. VTE is the deciding factor: it's the
only production-grade embeddable terminal on Linux, which is why the app is
Linux-native. The data layer (session discovery, parsing, state, titles,
usage, git info) is GTK-free and unit-tested.

## Undocumented APIs and CLI internals

Collins has no SDK to lean on: it reads what the `claude` CLI reads and calls
what the CLI calls. Some of that is public — the `claude` command line,
`--resume`, `-p`, `/mcp` and `--mcp-config` — and everything built on those
(terminals, the editor, panels, the MCP session tools) is on solid ground, as
are the pull request features, which go through `gh`. The rest is the CLI's
private surface, in two kinds. Anthropic can change either without notice;
when something moves, the feature built on it stops working until Collins
catches up, and the app is written so that's a blank panel or a skipped step,
never a crash.

### Undocumented APIs

Three features call Anthropic directly, on the OAuth token the CLI stores in
`~/.claude/.credentials.json` (read, never written — an expired token is
refreshed by the CLI itself, via a throwaway headless run at launch or when
a poll comes back refused; see [Claude usage](#claude-usage) for the backoff
and the switch that turns it off) and the
same beta header the CLI sends:

| Feature | Endpoint | When it breaks |
| --- | --- | --- |
| Usage panel | `/api/oauth/usage` — what feeds the CLI's `/usage` screen | The panel reports an error and stays empty |
| Model pickers (footer, composer, Preferences, Generate Icon) | the Models API, which answers to the CLI's token only with its beta header | Keeps serving the last list it got (see [Model list](#model-list)); with none ever fetched, falls back to the CLI's built-in aliases (`opus`, `sonnet`, `haiku`) |
| Archive on claude.ai | `POST /v1/code/sessions/<id>/archive` and `/unarchive` | The local archive still happens; the remote one silently doesn't |

### CLI internals

The larger dependency is on files and commands the CLI keeps for itself —
formats nobody promised would stay put:

| Feature | Leans on | When it breaks |
| --- | --- | --- |
| Session list, titles, status, the footer's model, PR detection, the attachments scan, a spawned sibling's inherited model and permission mode | The JSONL transcript format under `~/.claude/projects/` and its fields (`cwd`, `permissionMode`, `message.model`, `bridge-session`, …) | Rows go blank or misreport; nothing is written, so nothing is lost |
| Re-attaching to backgrounded sessions | `claude agents --json` and `claude attach` | Opening a detached session resumes a copy instead of reconnecting |
| Folder trust asked up front | The trust entries the CLI keeps in `~/.claude.json` | The CLI asks its own question at launch, as it would without Collins |
| Busy / idle detection, finished-run notifications | The CLI's OSC 9;4 progress reports, the on-screen shape of its prompt, and the `turn_duration` record it appends to the transcript at the end of a turn | The sidebar's working indicator and the composer's "empty prompt" gate misjudge; a finish is still counted whenever the transcript file grows, so at worst the idle repaints announce again |
| Model switching, prompts sent from PR chips | The CLI's `/model` command and the layout of its input box | A switch or a sent prompt lands as typed text instead of taking effect |

## Architecture

The package is some 100 modules by now; these are the load-bearing ones:

```
collins/
├── app.py            # Adw.Application entry point + CSS
├── window.py         # main window: tabs, actions, dialogs wiring
├── sidebar.py        # the session list widget
├── store.py          # single source of truth: threaded scans, file monitors
├── models.py         # SessionItem GObject with bindable properties
├── sessions.py       # transcript discovery & parsing (pure Python)
├── providers.py      # agent CLI abstraction (currently Claude Code)
├── state.py          # app-side persistence
├── terminal.py       # VTE terminal tab + its panels' wiring
├── reachchip.py      # the footer's Client access chip: what this device lends a session
├── reachclient.py    # what a session is lent: the commands run here, the connections dialled here
├── reachroutes.py    # which networks this device lends: the person's list, or the ones it is on
├── reachnet.py       # which sessions it lends them to again after a reconnect
├── sessionenv.py     # the variables a session starts with: the lines, the tokens, the bounds
├── envdialog.py      # Environment…: the box for one session's
├── composer.py       # the prompt composer text box
├── newchat.py        # the new-chat screen's state: drafts, picks, launch
├── newchatview.py    # the new-chat screen itself
├── editor.py         # the editor panel (GtkSourceView)
├── docktree.py       # the panel docking tree: strips, splits, moves
├── connection.py     # how the window finds, starts and reconnects to its service
├── clientsession.py  # the window's mirror of one session on the service
├── api/              # the socket's protocol, server (service) and client (window)
├── service/          # collins-service: the core, pty server, sessions, tracker, background agents
├── crashresume.py    # which sessions a crash or a reboot took, for the service to resume
├── mcpserver.py      # the MCP socket sessions call, run by the service
├── mcptools.py       # the tools it offers (notify, spawn, show_image, …)
├── reachexec.py      # collins-client: a session's program asks for a command on the client
├── prstore.py        # single source of truth for pull request state (gh)
├── prview.py         # the in-app pull request page
├── prstack.py        # the GitHub stack a pull request is in (GraphQL), carried in the page's detail
├── prstackrail.py    # the stack rail down a stacked pull request's page
├── gitpage.py        # the git page: the diff view under its header, the sidebar, loads and freshness
├── diffview.py       # the diff view: a view per hunk, split or stacked, gaps, find, selection, buttons, notes
├── commitcard.py     # the card a loaded commit's message shows over its diff
├── gitoperation.py   # the bar over a half-finished rebase / merge / cherry-pick / revert
├── gitloads.py       # what the git page can load: modes, commits, ranges, their names, the layout slot
├── diffmodel.py      # a parsed diff stream: files, hunks, gaps, split rows, word emphasis
├── gitpatch.py       # the staging arithmetic: partial patches and their plans
├── diffnotes.py      # notes and highlights on a diff, kept by hunk key across reloads
├── practions.py      # what a PR offers (merge, review, …) and the gh calls
├── statusicon.py     # the status icon: a StatusNotifierItem over D-Bus
├── traymodel.py      # what the icon shows (badge, menu) — toolkit-free
├── notifycenter.py   # the notification history, the badge's number, the delivery table — toolkit-free
├── notifypanel.py    # the header bell and the history sheet it opens
├── notifyoverlay.py  # the in-app notification card
├── notifysound.py    # the notification sound (GStreamer, with the beep as fallback)
├── caffeine.py       # Caffeine Mode: inhibit sleep while agents work
├── titles.py         # auto-generated session titles (local + claude)
├── usage.py          # Claude subscription usage fetch/parse
├── updatecheck.py    # the once-a-day look at GitHub's latest release
├── tokensettings.py  # the Token use rows: what runs Claude for you
├── welcome.py        # the first-launch dialog: those rows, and where claude is
├── gitinfo.py        # git branch, trunk and freshness for the footer and the git page
├── transcript.py     # tail transcripts for touched files, PR links and turn ends
├── dialogs.py        # rename / emoji / confirm / details / MCP dialogs
├── prefs.py          # preferences dialog
└── …                 # panels, docking, theming, i18n, and the rest
```

The source lives on
[GitHub](https://github.com/episode6/collins) under GPL-3.0 —
contributions welcome. Collins is a fork of
[agent-session-manager](https://github.com/r4nd3l/agent-session-manager)
by Máté Molnár ([original project website](https://r4nd3l.github.io/agent-session-manager/)).
