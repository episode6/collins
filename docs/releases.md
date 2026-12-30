<!--
Modified from the original agent-session-manager
(https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
fork. Last modified: 2026-12-29. Full change history: git log for this file.
-->

# Releases & Roadmap

A running overview of what's shipped and what's planned. For the full notes and
downloads of each version, see the
[GitHub releases](https://github.com/episode6/collins/releases).

## Roadmap

### Shipped milestones

- ✅ **Core** — sidebar of all sessions, embedded terminal tabs, resume/fork
- ✅ **Organization** — favorites, custom names, auto-generated titles, project groups (reorderable, hideable), search, quick switcher
- ✅ **Insight** — session details, transcript peek, MCP servers & usage, detached / busy / interrupted guide lines, Claude subscription usage panel
- ✅ **Workflow** — terminal panel per tab, session backgrounding (`/bg`) & re-attach, graceful `Ctrl+C` close, per-tab cwd + git-branch footer, Export as Markdown, tab emoji
- ✅ **Pull requests** — every session's PRs tracked through `gh` (checks, conflicts, unanswered comments) as sidebar marks, footer chips, and an in-app PR page; merge / auto-merge / ready-for-review / request-a-review actions, with red CI, conflicts, and unanswered comments sendable back to the agent as prompts
- ✅ **Editor** — a per-tab code editor beside the terminal: file tree, quick open, an agent-files list of what the session just wrote, pop-out to a second monitor
- ✅ **Composer** — a spell-checked, multi-line prompt box that opens the moment you start typing, floating or docked, with dropped or pasted image attachments; an unsent prompt is a **draft** kept with its session across tab close and quit — or a sidebar Draft row, for a session not started yet
- ✅ **Session tools** — an in-app MCP server every launched session can call: rename itself, open a file, a diff or an image on your screen, read and annotate the diff you are looking at, notify you when it needs you, attach a pull request to its own row, spawn a sibling session, and read or drive the terminal panel
- ✅ **Desktop presence** — a status icon with an unread badge, close-to-hide (sessions keep running without a window), notifications wearing each project's own icon, an in-app notification center (cards, a header bell, a history sheet, a choice of sounds), a daily update check, Caffeine Mode
- ✅ **Theming** — light/dark plus selectable terminal color palettes
- ✅ **Localization** — English, Hungarian, German, Spanish, French
- ✅ **Multi-window**
- ✅ **Client and server** — sessions run in `collins-service`, which outlives the window and its own restarts (a keeper holds every terminal); the window connects to it locally or to a server over ssh — see [Set up a Collins server](/guide/server-setup)
- ✅ **Distribution** — Ubuntu PPA (`ppa:episode6/stable`), Fedora COPR (`episode6/stable`, RHEL 10 included), `.deb` + `.rpm` downloads, PyPI (`pipx install collins`), one-step tag-driven releases

### Exploring next

- 🔭 **Flathub** distribution
- 🔭 **AUR** package
- 🔭 **A better native chat** — a first-class chat experience for an agent session, beyond the terminal

## Changelog

### v0.2.3 — UNRELEASED

- **Web interface.** The service can serve HTTPS pages to a
  phone on your private network: your projects and sessions as the sidebar
  lists them, each project wearing its own `project-icon.svg`, with a
  project's running sessions each a tap away from the Claude app (which marks it as read), and
  the sidebar's barber pole on whatever is at work, its green or red line on
  a run that is unread or was interrupted, its gray text on whatever
  isn't running, and its pull request mark, with a link to each pull request
  on the session's own page, and to its attachments, to look at (images, videos,
  text, HTML, PDFs) or download.
  A new session or chat starts from the phone, with the model, effort,
  sandbox and worktree choices of the window's own screen; an ended one is
  resumed, and a folder added as a project. What you write there is saved as
  you type, as a draft that every window has too, and a window's drafts are on
  the phone. Added to the phone's home screen, it has
  Collins' name and icon and opens in a window of its own.
  It has a certificate it makes for its own address, which a phone trusts once
  (the projects page links to how), and is off by default,
  only to the addresses you list (`*` for all, as for the address it listens
  on), set up in Preferences → *Service* → *Web
  interface*. The same group says whether it listens and what is in the way,
  shows a QR code that pairs a phone, lists the paired ones with a *Revoke*
  each, and renews the certificate; on a box with no window,
  `collins-service --web-pair`, `--web-devices` and `--web-unpair` do. Every
  pairing is a notification: with no window attached it runs the
  **Notification command** (kind `web`), and the next window announces it.
  `openssl` is a new recommended dependency of `collins-service`,
  and `--check` has a `web:` line. See [Web
  interface](/guide/features#web-interface).
- **The terminal panel's shells outlive its tab.** Switch to another
  session, detach or quit with a build, a server or a `top` running in a
  terminal panel, and it runs on in the service: the session's next tab shows
  the same shells in the same places, scrollback and all. A command running
  in a panel no longer holds its tab open at a switch, or makes a quit that
  leaves the sessions running ask. The shells end when you close them, and
  when you stop, archive, trash or delete the session. The panel's saved
  scrollback, which was not written when a tab closed, is again.
  See [Terminal panel](/guide/features#terminal-panel).
- **The terminal widens for Claude Code's side panel.** While the CLI shows
  a panel beside the conversation (a plan, the diff), the terminal grows past
  its *Max width* into the free space around it, so the conversation keeps
  the width it had, and shrinks back when the panel closes. With no space to
  spare nothing moves.
- **Archiving or trashing a session stops it.** That used to be so only
  while its tab was open: a session with no tab ran on, out of sight. Now
  every archive ends the session, with a tab or without, one at a time, in
  bulk or a whole project, and a trash or a delete ends it before it takes
  the file. The row stays, greyed out, until the session has stopped, and
  slides away then. A session that is working asks first; *When archiving
  or trashing a running session* is *Ask* or *Never Ask*, and *Detach Session* is gone
  from it (an install that had it now asks). Undo brings the row back, not
  the process. A trash is refused when something Collins can't stop may
  still be writing the file.
- **A background agent (`/bg`) is stopped too, after a question.** Archiving,
  trashing or deleting a session you sent to the background asks every time,
  *Never Ask* or not, and then has the CLI stop the agent. Collins does not
  fully support `/bg` agents: the CLI may delete the agent's worktree, so the
  question names it and says whether it has uncommitted changes. An agent that
  shares its worktree with another session is never stopped, one Collins
  can't stop can be left running with *Archive Only*, and nothing starts in the
  worktree while its agent is being stopped, nor a new session in a worktree
  of the same repository. When nobody can tell whether the agent stopped, that
  holds for up to two minutes more.
- **Save an attachment to your computer.** In a window connected to another
  machine, every row of the attachments panel has a save button that downloads
  the file to where you pick, whatever its type.
- **Closed panels give their memory back.** The window kept every git page, pull
  request, terminal and panel it had closed, every hunk a reload had replaced and
  the sidebar's old rows for as long as it ran: about 34 MB for each git page with
  a hundred hunks. They are freed as they go.
- **A fork is a session of its own.** Forking a session now gives the fork its
  ID from the start (with a Claude Code that has `--session-id`), so its tab,
  row, title, drafts and pull requests are its own from its first prompt on,
  opening its row finds the one that runs, *Restart to apply* works in it, and
  archiving or trashing it stops it and leaves the one you forked alone. A
  fork starts with the pull requests of the session it was forked from, and the
  tab you forked in opens no page for them.
- **Sessions archived while they ran are left running** when you update.
  Collins says so once, in a notification that lists them and offers to stop
  them; *Show archived sessions* finds them later too.
- **A calmer sidebar.** *Favorites* are sorted by creation, newest first, like
  every other group, so starred sessions no longer change places while they
  work. And writing a prompt on the new-chat screen no longer rebuilds the list
  at each pause: a *Draft* row takes its new name once you have stopped typing.
- **A running session looks the same with or without a tab.** The yellow
  guide line and yellow barber pole of a detached session are gone: every
  running row has a full-strength title and a grey guide line, the blue
  barber pole while its agent works, and the green pulse when a run
  finished that you have not looked at (a `/bg` agent with no tab does
  not pulse). The pole in the sidebar header runs for every working session too, tab
  or no tab. A session you switch away from keeps its green line until you go
  back to it.
- **Stop any running session from the sidebar.** The stop button is on
  every running session's row, not only on one with a tab open: a session
  you switched away from can be ended without opening it.
- **Detach is what closing a tab does by default.** Opening another session
  already leaves the one you were on running, so the *Detach* buttons (the
  header's, the sidebar rows') and menu items are gone, and *Detach
  Session* is the close dialog's default answer.
- **The composer comes back with its draft.** Return to a session with an
  unsent prompt and its composer opens again with the text in it. The saved
  copy now stays until the prompt is sent or goes back into the agent's
  input box.
- **Opening a session no longer takes the keyboard back.** On a slow machine
  the terminal took the keyboard a moment after its session opened, also
  from a search you had gone to meanwhile.
- **Preview Markdown in the editor.** With a `.md` file open, the eye
  button in the editor's footer shows it rendered, drawn like a pull
  request's description: headings, tables, task lists, highlighted code
  blocks, remote images. It shows unsaved edits and follows the file as
  the agent rewrites it.
- **A stacked pull request shows its stack.** A PR that is part of a
  GitHub stack (`gh stack`) gets a rail down the left edge of its page:
  one node per PR of the stack, top first, its own highlighted, each
  wearing its status mark, the base branch named at the bottom. Click a
  node to open that PR's page beside the session; right-click it for its
  title, status and links. Reading the stack needs only `gh`.

- **Merge and rebase a stack from its PR page.** With the `gh stack`
  extension installed where the service runs (`gh extension install
  github/gh-stack`), a node's popover offers **Merge up to N** (every
  open PR of the stack up to that one, into the base branch, all or
  nothing, with the repository's merge method) and **Rebase stack** (a
  prompt for the session). An open PR with another open one below it gets
  **Merge stack** as its page's button, the plain merge one right-click
  away, and that right-click's *Merge and archive session* becomes
  **Merge stack and archive session**: the stack merge, then the session
  archived once it has landed. From a PR that is not the top of its
  stack that row warns first, naming the pull requests above that stay
  open (asked even with *Confirm before merging* off), as does the plain
  *Merge and archive session* of a stacked PR, and a draft in a
  stack is not offered *Mark ready, merge & archive session*. The merge
  asks first, naming what it
  lands; over a stack longer than the rail shows, the question says how
  many more pull requests sit below the ones it names. A refusal comes
  back in GitHub's own words with nothing merged (and nothing archived),
  and the page re-reads the stack either way. It needs no checkout of
  the repository. Without the extension the page offers what it did
  before.

- **A finished run's notification command waits for the session to
  settle.** With no window attached, the **Notification command** no longer
  runs at every pause of a session that is still at work: a finished run
  runs it once the session has stood idle for the new **Finished-run
  delay** (`notify_finish_delay`, Preferences → *Service*, 10 s) with
  nothing still running in the background. A `notify_user` message still
  runs it at once.

- **A link in the notification command's push.** The **Notification
  command** gets `COLLINS_NOTIFY_URL`: the session's page on claude.ai, for
  a session that has been under Remote Control (empty for any other), so a
  push can open the session it is about.

- **Client reach, on the wire.** The service API has a new family,
  `reach`, by which a client can lend a session its own network (the
  session's TCP connections to subnets the client names are dialled from
  the client) or its machine (a command run there), over streams on a
  WebSocket of their own; [Client reach](/api/sessions#client-reach) is the
  contract. The service relays such streams and its Preferences have the
  two switches that govern them (*Start new sessions ready for client network*,
  off, and *Commands on clients*, on).

- **A terminal in a session's client network, on the wire.** A `spawn` of a
  shell can ask for `reach`: the shell is then in the network namespace of its
  session's agent, where the networks a client lends are reached, and is not
  started at all when it can't be. Its `reach` says `joined`, then `ended` once
  that agent restarts or leaves. A service that knows the field lists
  `reach-shell`:
  [A terminal in the session's network](/api/sessions#a-terminal-in-the-session-s-network).

- **Let a session use your computer's network.** In a window connected to a
  service on another machine, the *Client access* chip in the session's footer
  has a **Network** box: while it is ticked, the session's TCP connections to
  the networks your computer is on go through your computer, so any program in
  the session reaches the devices there by address. It can be ticked on the
  new-chat screen, takes effect at once, and stays on while the session keeps
  running (on that device, over the connection it was ticked on), through a lost
  connection and a quit of the window too, until you untick it or stop it from
  the sidebar row. A session that ended and is resumed starts with it off. The networks are the ones your computer is on by Ethernet or
  Wi-Fi, or the list under Preferences → *Client access*; an edit there, or a
  move to another network, reaches the sessions within seconds. A session that
  was not launched able to use it has *Restart to enable* under the box, one that
  is on its way there says so, and one on a service that can't do it has the
  reason.
  [Client access](/guide/features#client-access) says what it carries and what
  else it lends.

- **A terminal on your computer's network.** *Open Network Terminal* in the
  *Client access* popover, or *New network terminal* in a panel tab's menu, opens
  a shell in the session's own network, so `curl`, `ssh` or `adb` typed there
  reach the devices your computer does. It lasts as long as the agent's current
  run: after a restart its tab says so and offers a new one. It never runs as an
  ordinary shell instead. See [A terminal on your
  network](/guide/features#a-terminal-on-your-network).

- **A terminal of your computer, beside a remote session.** *Open Local
  Terminal* in the *Client access* popover, or *New local terminal* in a panel
  tab's menu, opens your own shell on the computer you sit at. It lends the
  session nothing and needs neither box ticked. It closes with its tab. See [A
  terminal of your computer](/guide/features#a-terminal-of-your-computer).

- **Sessions that can use a client's network.** With *Start new sessions ready
  for client network* on, a session is launched in a network namespace of its
  own, where connections to the subnets a client lends go to that client and
  everything else goes out as before; `reach.restart` in the service API
  restarts a running session that way, or back. The service's machine needs
  `pasta` (the `passt` package), `nft` (`nftables`), both new recommended
  dependencies of `collins-service`, and, as commands do, Linux 6.5;
  `collins-service --check` and Preferences say what is missing, and a session
  that can't be launched so is launched as usual. `sudo` and other setuid
  programs do not work in one.

- **The buttons in the Sandboxed chip's popover** keep their color under the
  pointer. *Restart to apply* lost it, and in the light style its white text with
  it.

- **A session's view survives its restart.** After the CLI was restarted in
  its terminal (*Restart to apply*) or quit there, the service stopped
  counting what the window had drawn, and the terminal froze after another
  megabyte of output, until the session was opened again.

- **Let a session run commands on your computer.** In a window connected to a
  service on another machine, the *Client access* chip has a second box,
  **Commands**: while it is ticked the session can run
  commands on the computer you sit at, as you, through `collins-client`
  (`collins-client adb devices`, `rsync -e 'collins-client --ssh' …`).
  It is off for every new session and after every reconnect, and unticking it
  ends what is running, as does a quit and a window that crashes or is killed.
  The popover lists what ran. Ticked on the new-chat screen, it is on from the
  first prompt. The access is the session's and not its tab's: it goes on
  while you look at another session, for commands that are running too. The
  session's sidebar row then has a mark, with *Stop Client Access* in its menu,
  and the status icon's menu says how many sessions have access. Archiving or
  trashing a session ends its access. A session
  passes what it has on to the ones it starts with `start_session`; each is
  stopped by itself, and *Stop Client Access* says how many others still have
  access. Asked for one without client network, it starts an ordinary session
  (`client_network: false`).
  [Client access](/guide/features#client-access) has the details. *Start
  new sessions ready for client network* is unavailable, with the reason under
  it, on a service that cannot launch such a session.

- **Variables for your sessions.** *Session environment* in Preferences sets
  environment variables for every session and its terminals, *Client network
  environment* for the sessions able to use a client's network, and
  *Environment…* in a session's right-click menu for that one. `{port}` in a
  value is a free port of the session's own, so each session can have, say, its
  own adb server: see [Session environment](/guide/features#session-environment).
  In the service API it is the `env` family. The app's two state files are now
  readable by you alone.

- **A session can ask what your machine lends it.** A new session tool,
  `client_access`, tells the agent whether commands may run on your machine and
  which of its networks are lent to it; `collins-client COMMAND`, on the `PATH` of
  every session and its terminals, is how one is run. The tool has its
  switch under Preferences → *Built-in MCP tools*, and a sandboxed session
  is offered it by default.

- **A detached session's pull requests stay current.** A window that lost its
  connection and got it back kept showing the old checks and state of a
  session with no tab until the pull request moved again; it now catches
  up as it reconnects. And when a detached session finishes a run, its pull
  requests are asked about at once, as an open session's are.

- **A detached session's tools work with a window open.** With a window
  open on something else, a session running without a tab was told it
  "wasn't launched from a Collins tab" by every tool that puts something on
  your screen. `notify_user` now delivers its message, `show_image` keeps the picture with the
  session's attachments, `show_diff` opens the diff when you next open the
  session, and `open_in_browser` opens its page at the window.

- **A session no window shows can run several commands.** An agent whose session
  is open nowhere gets another terminal from `run_in_terminal` when the ones it
  has are busy, up to 8 for the session, instead of being refused after the
  first. It is told that nobody is watching, and a call made just as you switch
  away is run rather than refused. A session too new to have an ID uses its
  terminal again instead of opening one at every call, and a fork made with an
  older Claude Code no longer reaches the terminals of the session it came from.
- **You find what the agent ran while you were away.** Open a session again and
  the terminal its agent last ran something in is in front, in a hidden panel
  too, the command over or not; your keyboard stays with the agent. Until then the
  session's sidebar row shows a small terminal while a command runs in its
  panel, whoever started it. A window that lost its connection to the service
  does the same once it is back, and shows the terminals opened meanwhile.
- **Two commands sent together get a terminal each.** `run_in_terminal` used to
  type the second into the first's terminal, behind it.
- **An agent hears when no terminal can be opened.** `run_in_terminal` said that
  the command was running when the shell had failed to start, and the command was
  lost. It answers with the reason now, and tries the same tab again next time.
- **A detached session reaches you.** With a window open on something
  else, a session running without a tab now gets the card, the sound and
  the desktop notification a session with a tab gets, for its messages,
  its terminal bells (which went nowhere before) and, with *Announce
  finished runs* on, its finished runs. Clicking one, or its row in the
  history, opens the session: attached when it runs, resumed when it has
  ended. Every window connected to the service announces a session it has
  no tab for, also while another machine's window shows it (its bells
  excepted: those are left to the window showing it).

- **A detached session keeps the machine awake, and is in the status
  icon's menu.** Caffeine Mode's *Until idle* looked at open tabs only, so
  the machine could go to sleep in the middle of a detached session's run.
  A session at work counts now with or without a tab, and the status icon
  lists and counts the running ones too, one with no name yet as *New
  session*; picking one that has no tab opens it. An archived session is
  left out of both, even while it runs. Over a remote connection *Until
  idle* counts every session of that service the same way, and with the
  connection down none.

- **A window shows one session at a time.** Opening a session puts away the
  one you were looking at: it keeps running in the service, as a running
  row in the sidebar, and a click brings it back as it stands. A tab stays
  open, with a toast that says why, when switching would cost you
  something: unsaved changes in its editor, or text you have not sent (a
  pull request comment or reply, a note on a diff, a prompt in a session
  with no ID yet or a fork). A new session nobody used
  ends when you switch away. A launch, or a reconnect,
  reopens the session that was in front, and a sibling a session starts
  with `start_session` is a running row, not a tab.
  [What a switch keeps and does not](/guide/features#one-session-a-window).

- **Reopen the last session is on by default.** A launch reopens the
  session that was in front even if it had ended, as after *Stop Sessions
  and Quit*; off, only one that was still running comes back. An install
  that has already saved its settings keeps the value it has: the switch is
  under Preferences → Session behavior.

- **A refused worktree no longer ends a session no window shows.** When
  Claude Code can't create the worktree a new session asked for, Collins
  starts the session without one. With no tab on it, as for a sibling
  started with `start_session`, the session was ended before that retry.

- **A `claude` that quits as it starts no longer takes its terminal along.**
  When Claude Code ended in the moment between a window asking for a session
  and attaching to it (an option it refuses, no login), the service could end
  the session's terminal first. It now keeps that terminal for the window that
  asked for it. One that no window comes for is ended 2 seconds later; that of
  a session started by another session or from a phone still ends at once.

- **A session's exit status is no longer lost.** When its process was still
  exiting as the service asked about it, it could be reported as ended with no
  status.

- **A slow shell startup no longer ends a session no window shows.** With
  zsh, a program run by your `.zshrc` could make Collins think Claude Code
  had come and gone, and a session started with `start_session` was ended
  before Claude Code was up. Collins now waits for Claude Code itself, also
  through a startup file that takes longer than half a minute and across a
  restart of the service. A shell in which it never came up, which could
  stay behind unseen for good, is closed after that wait.

- **A session that is slow to start still gets its prompt.** `start_session`
  has to answer within 12 seconds, and a session that was not up by then sat
  idle: its prompt was never typed. Now the session that asked is told that the
  new one is still starting, and the prompt is typed once it is up. If it never
  comes up, or you have sent it a prompt of your own by then, or it is not
  ready within 10 minutes, or the service stops first, the prompt is kept as a
  **Draft** row in the project. A prompt sent from the new-chat screen
  waits for a slow shell startup too, where it used to go back to the composer
  after six seconds. Control characters in a prompt an agent wrote, or in a
  saved draft, are no longer typed as keys.

- **A session's pull requests reach its row without a tab.** A PR that a
  session opened, or attached with `attach_pr`, while it had no tab showed
  on its sidebar row only once you opened the session. The row has it right
  away now, and with *Open new pull requests automatically* on, the PR's
  page opens the first time you open the session.

- **A pull request that joins during a refresh is kept.** The refresh of
  every session's pull requests (at launch, and the sidebar's refresh
  button) wrote the lists it had started from over the current ones. A PR a
  session picked up meanwhile left the sidebar row, or was taken for new a
  second time and opened its page again. The same could happen to a PR saved
  in the instant a refresh or an open tab wrote its list; the service now
  merges such a write. That part needs a `collins-service` of this version, so
  after an upgrade it starts with the service's next restart.

- **Pull request pages stay together.** With one open in a session's panels,
  the next opens as a tab beside it, by itself or by a click, instead of
  taking a column of its own on a wide screen.
- **A pull request page comes back at once.** Switching to another session
  and back loaded the PR page from nothing each time. Collins now keeps what
  each page last read and shows it straight away, reading it again in the
  background only when it is more than a minute old or the PR has moved.

- **A closed panel or editor stays closed.** With a session's last panel page
  closed, or its editor's files closed and the editor hidden, the old
  arrangement could stay saved and be back each time you opened the session.
  And a session left before its files had loaded keeps your place in them.

- **An unsent prompt outlives its tab.** Text in the composer of a session
  with no ID yet, or of a fork, becomes a **Draft** row when the tab closes,
  you quit or its agent never starts, and a new session's first prompt is back in
  the composer when the service restarts before it was typed. Both used to
  be lost.

- **A docked composer comes back with its draft in it.** The text used to
  be held back, under an empty box, until the composer was closed and
  opened again.

- **Detaching a tab right after opening it no longer ends the session.** A
  *Detach* in the moment before the window had heard what the session was
  doing took it for a shell whose agent had quit, and closed it.

- **A link opened from a forked session's terminal opens at that
  session's window.** It could open at the window of the session it was
  forked from, or the other way round, or not be redirected at all.

- **Switch services from the sidebar's title.** The sidebar header names
  the service the window shows (*This computer*, or a connection's name)
  instead of *Sessions*, and clicking it drops down every known
  connection to switch to, with *Connect to…* below them.

- **A new session nobody used no longer takes another's transcript.** With
  two new sessions in one folder and a prompt sent to one, the unused one
  could be bound to the other's conversation, whose own session then stayed
  a *New session* with no name or pull requests; a `claude` started outside Collins in that
  folder could be taken the same way. A session is now bound only once
  something has been sent to it, from Collins or through Claude Code's
  Remote Control.

- **A new session can no longer take another session's conversation when two
  start in one folder.** Each is started with an ID of its own and takes only
  the conversation of that name, or the one a `/clear` before the first prompt
  began in its place. The launch line in the shell's history now carries that
  one-off ID, so it cannot be run a second time once its session has a
  conversation. A new session in which another conversation is picked with
  `/resume` before anything is sent gets no row of its own, as before. One caught
  by a restart of the service before its first reply keeps its own conversation
  too. (A Claude Code too old for `--session-id` works as before.)

- **A new session first prompted from a phone is not ended as unused.**
  Switching to another session in the moment before one prompted through
  Claude Code's Remote Control had its id could end it.

- **A spinner while a launch connects to a remote.** Opening Collins on a
  saved ssh connection used to show nothing until the box answered; a
  dialog now names the connection being reached, with a spinner and a
  **Quit** button, until the window opens.

- **Nothing that opens by itself in the panel takes the keyboard.** When a
  session ran a command (`run_in_terminal`) with no terminal open yet, the
  new terminal took the keyboard from wherever you were typing: the agent,
  the composer or the sidebar's search. The next keys went to a shell, and
  Enter ran them. A hidden terminal brought back beside a docked page, and
  one shown while a page was maximized, did the same. Tab and Shift+Tab start
  from where you were typing too, then and when a page is maximized or goes
  back to its tab row.

  A pull request's page or the attachments panel opening in a new column left
  the keyboard on the new divider for a moment, and the keys typed then went
  nowhere; they go where you are typing. Input methods (Chinese, Japanese,
  Korean) keep composing at the agent after any of these.

  A tab that comes up over the one you are typing in (the agent opens a second
  terminal, a diff, a pull request page) is shown without the keyboard: your
  keys go nowhere until you click, or press Tab for the row's tabs or
  Shift+Tab for what is before them. A terminal that exits gives the keyboard
  to the tab beside it only if you were typing in that terminal. And text in a
  search field is no longer selected by a page that opens.

  What you do to the panel yourself keeps your place too. The keyboard stays
  where you are typing when you send the panel to its other side, and at the
  same spot in a tab you move, split, rotate or maximize; Tab starts from
  there. When the last tab of a row closes or its terminal exits, it goes back
  to the agent.

- **A session attached to a background agent still shows it at work after a
  service restart.** The restarted service took it for a plain session and
  stopped asking the CLI whether the agent was busy.

- **A window that dies no longer leaves its terminals running for good.** The
  service knows which session a panel's shell belongs to, whoever opened it:
  one that a killed window left running ends when its session is stopped,
  archived or trashed, and a shell that no session could find again is closed
  after a day. In the service API that is `shells-kept`, with `panel.list` for
  a session's running shells and the `ordinal` in a spawn's reply:
  [Panel shells](/api/sessions#panel-shells) is the contract.
- **A shell left open keeps its work through a service restart.** A tab
  whose agent had exited, with only its shell left, could lose that shell
  and any job running in it when the service restarted and the window took
  more than half a minute to reconnect. The shell now waits a day for a
  window to come back.

- **Sessions kept across a service restart read their transcript again.**
  A session the restarted service took over from the keeper never started
  following its transcript, so its footer showed no model or effort, its
  PR chips and the editor's agent files stopped updating, and finishes
  were judged without it, for the rest of the run.

- **A sandboxed session starts however many programs are running.** With
  about a thousand pipes open under your user (many sessions, builds, a
  desktop), a sandboxed session or shell could hang on its command line before
  Claude Code started, and stay so. It starts now.
- **A session you opened and never used stays gone after a crash.** A new
  session or a fork that nobody had typed into was kept on the list of open
  tabs when Claude Code took a moment to start, so a window that crashed or was
  killed brought it back at the next launch. It is off the list now.
- **A session written while the list was being read shows up.** A session
  whose transcript was written during a scan could stay out of the sidebar
  until something else changed in a project's folder. It is now listed by
  itself, and a refresh asked during a scan is no longer dropped.
- **A sidebar menu stays open when the list changes under it.** A
  right-click menu opened just after archiving a session closed by itself
  as the archive landed. It now closes early only when the session or
  project it is about leaves the list.

- **Sessions come back after a crash or a reboot.** When the machine goes
  down, or the processes that hold the sessions are killed, the next start of
  the service resumes the sessions that were running, one after the other, with
  nothing typed into them. One that goes down again within three hours of that
  stays stopped. A notification says what became of them, and goes to the
  *Notification command* when no window is there. *Resume interrupted sessions* in
  Preferences → *Token use* turns it off, or, with *Continue*, also sends the
  ones that were at work, or waiting on background work, a message to pick up
  where they left off, once and never behind anything you typed or are writing in the
  session's composer; that spends
  tokens with nobody watching, so it is not the default. The service starts with the first window
  unless its unit is enabled: that row says so, and `collins-service --check` has a
  `start at boot:` and a `resume:` line. See
  [The service](/guide/service#after-a-crash-or-a-reboot).
- **A reboot stops the service before its sessions.** The service's systemd
  unit is now ordered after the keeper's, so when the machine shuts down the
  service has recorded which sessions were running before they end. The
  packages bring the new unit; after a pip or pipx upgrade, write it again with
  `collins --install-desktop`, or `collins-service --install-server-units` on a
  headless machine.

- **The version banner tells builds apart.** A debug window and a debug
  service each name the commit they run, and a service installed with
  `scripts/install-service.sh` names the commit it was installed from, so
  the orange banner also appears when the two share a version but run
  different code.

- **A banner for mismatched versions.** When the window and the Collins
  service run different versions (after a package upgrade, until each
  restarts), an orange banner across the top of the window says which is
  older, with **Restart service** when it is the service.

### v0.2.2 — 2026-12-06

- **Restoring an archived session shows it.** With *Show archived
  sessions* on, the row's **Restore session** button now hides as soon as
  it is clicked, and comes back as **Archive** the next time the pointer
  is over the row; before, the row stayed exactly as it was and the
  restore looked like it had done nothing.
- **Retry a remote connection at launch.** When the connection Collins
  opens with cannot be reached, the dialog that offers this computer
  instead now has a **Retry** button too: it tries the same connection
  again and, if it answers, opens Collins on it as usual.
- **Fewer false "Finished a run" notifications.** When a background agent
  stops with background work of its own still running, the CLI wakes the
  session to say so and the agent answers that it is still waiting. That
  turn counted as a finished run, so the row went green and, with no
  window attached, the *Notification command* ran, while nothing had
  finished. It no longer counts.
- **No busy pointer after the status icon's Quit.** On GNOME, quitting
  from the status icon's menu left the mouse pointer spinning for fifteen
  seconds after the window had gone: the tray host starts a launch
  sequence for every menu click, and Quit never finished it. It now does,
  on the window that is closing. With every window hidden, Collins
  flashes on screen for a moment before it quits, which is what it
  takes to finish the sequence.

### v0.2.1 — 2026-12-03

- **The status icon's Quit doesn't ask.** Quitting from the status icon's
  menu now detaches every session with no running-sessions dialog (they
  keep running in the service, so there is nothing to end). It still
  asks about unsaved editor changes, and about a command running in a
  terminal panel, which the quit would end. Quit from the app menu, Ctrl+Q
  and closing the window still follow *When quitting with running
  sessions*.
- **A remote window opens clicked files in the editor.** A Ctrl+click on
  a text file outside the session's project did nothing in a window
  connected to another machine's service (the default app is your
  computer's, the file the box's). It now opens in the built-in editor:
  the editor of the tab whose project holds it, else read-only in the
  clicking tab's, marked with a lock and never saved. A binary file gets
  the editor's notice. To serve it, the API's `fs.read` and a file's
  `fs.watch` are no longer confined to the service's roots; `fs.write`
  still is.
- **`start_session` works with no window open.** A session asking for a
  sibling while only the service runs (every window quit, or a headless
  server) used to be told no Collins window was open to start it in. The
  tool is the service's now, whoever is attached: it applies the
  directory, sandbox, worktree, model, effort and permission rules, queues
  back-to-back calls in one project, types the prompt into the new
  session's box and replies with the session it became. A window that is
  open is only asked for a background tab on it (so it is on screen and
  Caffeine Mode counts it); with none it runs with nobody attached and is
  a running row in the next window's sidebar. A folder Collins was never
  trusted in is still refused. An older window against a newer service
  opens no tab for a sibling; it is in the sidebar.
- **Sessions know they run in Collins.** Ask one for a new session and it
  starts a Collins session with `start_session`, where it used to reach
  for a subagent or a `claude` of its own. The hint rides in the Collins
  MCP server's instructions, only for a session that is offered that tool
  (so not while its switch is off, and not inside a sandbox that doesn't
  offer it), and it leaves subagents alone: ask for one and you get one.
  The same instructions have a session register every pull request that
  becomes part of its work with `attach_pr`, so one a subagent opened, or
  one you handed it to review, shows on its footer and sidebar row too.
  Sessions you already have are told at their next resume.
- **A PR page's Files view is the git page's diff.** The patch is drawn
  by the same native view — a card per file, a highlighted view per hunk,
  split or stacked per Preferences → Git, word emphasis — read-only: no
  staging buttons, and a right-click offers *Copy* and *Add note*. Select
  lines and add notes on them (`c`, `E`, `}` / `{`), walk the diff with
  the git page's keys; the review threads still hang under each file.
  Notes last while the page is open and survive refreshes that leave
  their hunk alone.
- **A session waiting on a shell keeps its barber pole.** When the agent
  ends its turn with a command still running below it (a background
  build, a test run queued on a lock), the row stays busy until the
  command exits. The service used to take the agent's own Bash tool shell
  for the agent, because its command line mentions `~/.claude`, and saw
  nothing running below it.
- **Web pages a session's programs open go to your browser.** The
  agent's shell and every panel shell now start with Collins' opener as
  `$BROWSER` and in front of `xdg-open`, so `gh pr view --web`, a
  script's `webbrowser.open` or the CLI's own link opens through
  `open_in_browser`, in the browser of the window you are at. Over a
  remote connection that is your machine rather than the service's.
  Addresses of the session's machine (`localhost`, `0.0.0.0`), OAuth
  pages whose `redirect_uri` is one, and anything that isn't an
  `http(s)` page still go to the machine's own opener, as does
  everything the tool refuses. Sandboxed shells are left as they were.
  Switch it off under Preferences → *Built-in MCP tools*; it applies to
  shells opened after the change.
- **A session's first Collins tool call after a service restart works.**
  A session kept its connection to the service it started with, and the
  first call after a restart (`start_session`, `show_diff`, ...) failed
  with "Collins is not running" while the new service was up; only the
  call after it got through. The session now notices the old service hung
  up and reaches the new one before sending.

### v0.2.0 — 2026-11-30

- **Collins is a client and a server.** The sessions now run in
  `collins-service`, a headless process with no GTK, and the window is a
  client of it over a Unix socket. Quitting or crashing the window ends
  nothing; restarting or upgrading the service ends nothing either, since
  a small keeper holds every terminal. The service can live on another
  machine: install `collins-service` on a box that stays on, add it under
  **Connect to…**, and the window works with the box's sessions, files and
  checkouts over ssh. New guide: [Set up a Collins server](/guide/server-setup).
  The details are in the entries below.

- **`collins-service --install-server-units` for a pipx install on a
  headless box.** It writes the service's and the keeper's systemd user
  units under `~/.local/share/systemd/user/`, pointed at the install's own
  commands, with no GTK needed and nothing enabled, so `systemctl --user`
  and `journalctl --user -u collins-service` work there too. Until now only
  `collins --install-desktop` wrote them, and that is the window's.
  `--uninstall-server-units` disables and removes them, and
  `collins-service --check` has a `units:` line saying which unit the user
  manager would load, or that none is installed, is masked, has a bare or
  vanished `ExecStart`, or shadows a package's. Installing warns when a
  service started outside systemd is already running (a unit start would
  exit at once) and when the copies mask a package's units.
  `scripts/install-service.sh` writes its units with it.
- **A remote window's service starts through its unit.** `collins-service
  --print-socket`, what a remote window runs over ssh to find the service,
  starts the default app id's service with `systemctl --user start` when
  its unit is installed, as a local window does, so a box's service is
  systemd's and in its journal; it spawns one detached where there is no
  unit or the unit's start fails. Until now it always spawned one, and a
  *Restart service* left the unit down.
- **Sessions can open a web page for you.** A new session tool,
  `open_in_browser`, opens an `http(s)` URL in your default browser, on
  the machine the window runs on — the PR the agent just opened, its dev
  server, a CI run. Over a remote connection the reply tells the agent the
  browser is on another machine (and that a `localhost` URL went to
  yours). It has its own switch in Preferences → *Built-in MCP tools*, and
  is off for sandboxed sessions until you switch it on.
- **Sessions see your ssh agent.** A service started by an ssh login
  with no agent forwarded (the window's remote connection does that), or
  by a unit before the desktop exported its variables, gave its terminals
  no `SSH_AUTH_SOCK`, so `git fetch` over ssh failed with "Permission
  denied (publickey)". The service now finds the agent of your logged-in
  session (the systemd user manager's, gcr's, an rc's), hands it to every
  agent session, panel shell and its own git and `gh` runs, looks again at
  every spawn, and never hands on a socket that is dead or not yours.
  Sandboxed sessions go without it unless *Share SSH agent* is on, which
  now shares this same agent. `collins-service --check` has
  an `ssh agent:` line.

- **New worktrees start from the remote's default branch, as it is now.**
  Before a session starts in a new git worktree, Collins fetches
  `origin`'s default branch on the service's machine, and the launch pins
  the CLI's `worktree.baseRef` to `"fresh"`, so the worktree never
  branches from a day-old `origin/main`, from local `HEAD` because a
  setting said `"head"`, or from a ref a sandbox couldn't fetch. A fetch
  that fails says so in the terminal and the session starts anyway.

- **A garbled or frozen session terminal leaves a trace.** At
  `COLLINS_LOG=INFO` the service now logs which client owns each
  terminal's size, a resize it held for another client, a redraw sent in
  place of a backlog, and a client that stopped acknowledging output; the
  window logs a size it held back and a redraw it was sent unasked. Log
  lines are timestamped, and `./start-debug` logs at `INFO` to
  `~/.local/state/collins/debug.log` by default.

- **Detach replaces Background Session.** The header's and the sidebar row's
  background buttons are Detach buttons now, and the close dialog's
  *Background Session* is *Detach Session*: the tab closes and the session
  keeps running in the Collins service, to attach to again by opening it.
  Collins no longer sends the CLI's `/bg`, so the quit-time handoff queue is
  gone and *Background Session* is no longer a choice for quitting (a saved
  one reads as *Leave Running*) or for archiving (where it reads as the new
  *Detach Session*). Background agents started by hand are still listed,
  wear their yellow line, and attach when opened.

- **The service's API is published, under MIT.** The protocol
  `collins-service` speaks over its socket has a spec of its own at
  [docs/api](/api/): the transport, connecting over ssh, the frames, the
  handshake and the rules, what a client can leave out and a minimal client
  to start from, and a [message reference](/api/messages)
  generated from the message table in `collins/api/protocol.py` (a unit
  test fails when the two disagree). The spec, the reference, its
  generator, the protocol module and `collins/sshremote.py`, which connects
  to a service over ssh, are MIT-licensed, so another development
  environment can vendor the modules or read the spec and be a client; the
  service and the window stay GPL, and a program that talks to the service
  only through the documented API is, in our view, an independent work.
- **The API says what a server must serve.** Every message type in the
  reference now has a family and a conformance level, and the new
  [Conformance](/api/messages#conformance) section and
  [Implementing a server](/api/#implementing-a-server) spell out what a
  program serving this API in place of `collins-service` has to answer. The
  same independent-work reading now covers such a server, written from the
  spec. The hello's `caps` lists every family, with nine new names, and its
  new `implementation` field names the product.
- **The window shows what its service serves.** It reads those names on every
  connect, hides what a service doesn't list, and sends that family nothing: a
  server with no pull requests has no PR chips, one with no panel shells has no
  terminal panel, and one with nothing beyond the wire shows a connected, empty
  sidebar. What a service can't show stays saved: a panel layout or an editor
  state it could not restore is there again on a service that can.
  [Implementing a server](/api/#implementing-a-server) lists what goes
  with each family, and *Preferences → Service* says which server it is. **A
  service still running from before this version lists none of the names**, and
  a package upgrade restarts nothing, so the first window after upgrading hides
  nearly everything: its banner says why and has a *Restart service* button,
  and `systemctl --user restart collins-service.service` does the same. Open
  tabs get their panels back when it restarts, except that a session saved with
  a git page or a docked composer alongside its shells gets its shells back only
  after the tab is closed and reopened.
- **A conformance kit for the API.** `conformance/` in the repository (MIT,
  standard-library Python, shipped in the source distribution) is a client
  that holds a server of the service API to the published pages: run
  `python3 -m conformance <socket>` against `collins-service` or a server
  written from the spec, and it checks the wire, every query of the terminal
  contract and every published screen scenario against VTE's reading, the
  session facts against a fake Claude Code it points the server at (busy's
  two roads, one finished per turn, the bind, the box), the store and each
  claimed family, a command run on a client over a stream of client reach
  included, then prints pass, fail or skip per check and exits 1 on a fail.
  Collins runs it against its own service in CI (the `conformance` job), so
  what the pages say stays what the service does. Its README says what each
  level proves and does not.
- **A server that doesn't answer no longer stops the window.** A refused first
  subscribe opens the window under its Reconnecting banner instead of ending
  the launch, a refused one on a reconnect keeps the banner up and tries again
  instead of sitting on an empty sidebar, and the tab's two-second tick no longer
  waits on the service, so a slow answer can't freeze the window.
- **Fixed: text could not be selected while the agent worked.** The highlight
  of a drag (`Shift`+drag in the CLI's fullscreen mode) vanished at the
  agent's next bit of output. Output now waits until the mouse button is
  released.
- **Fixed: the clone dialog checked the wrong machine's folders.** With the
  service on another machine, *Clone repository…* said "Something is already
  there" for a folder that existed only on the window's machine, and missed
  one that existed only on the service's. The destination check now asks the
  service, a beat after you stop typing, and Clone waits for its answer
  (an Enter pressed meanwhile clones once it is in). For the check, `fs.stat`
  can now say whether a folder is empty (`check_empty` in the request,
  `empty` in the reply).
- **Fixed: a tab could stay convinced its agent wasn't running.** A window that
  attached in the instant the CLI was starting could be told the agent wasn't
  there and never hear otherwise, so the tab refused the composer and drops until
  it was reopened. What a client is told on attaching and what it hears afterwards
  are now one series, and a wrong reading is corrected within two seconds.
- **Fixed: a finished turn was announced twice, and an idle repaint once
  more.** The `finished` field of a running session's `session` event was
  sent twice per turn and again on every repaint of an idle session, where
  the row's unread flag and the notification were right; a client acting on
  the event could not tell a turn from a redraw. It is now sent once per
  confirmed turn, as the session-facts page requires.
- **Fixed: a session's busy flag could blink off and on within a
  second.** Between a turn's end and the next sign of work (a child the
  turn left running, output arriving every two seconds) the flag fell for
  as little as 22 ms and rose again, and each blink was a finished turn:
  a flagged row and a notification for a turn still going. A fall now
  stands for a second before it is reported, and a sign of work inside
  that second cancels it silently; a turn's end reaches the row about a
  second later than before, and a rise is never held.
- **Fixed: a session whose CLI was killed mid-turn stayed busy for a
  minute.** The CLI's last progress report kept the row busy for the
  report's full window after the process was gone, and the kill's turn was
  never announced. The CLI leaving the terminal now ends the turn the way
  its own clear does: the row is idle within a few seconds, and a turn
  whose records were written is announced.
- **Fixed: a shell drawing the CLI's prompt mark could read as an agent
  waiting for a prompt.** The box reading checked only that the terminal
  had a child, so a shell left behind by an exited agent, or any program
  whose prompt looked like the CLI's, could make a session report an
  empty input box, and a prompt sent then would have landed in the shell.
  The reading now takes the service's own word on whether the agent runs,
  and is re-read the moment that word changes.
- **Fixed: a window that attached just as the agent came up could keep
  reading its input box as unusable.** The attach's snapshot read the box
  before it recorded that the agent was there, so the box stayed reported
  as not taking a prompt until the agent's next output; and before the
  agent was recorded, the CLI's own hint in the empty box was reported as
  typed text. The snapshot records the agent first, and a box with no
  agent recorded reports no typed text.
- **Fixed: a finished turn could be announced a millisecond before the
  row's busy flag fell.** A session is tracked under two keys, and the
  tracker reported them in turn; a client reading the `finished` event
  could still see the session busy. Every fall is now reported before any
  finish, as the session-facts page promises.
- **Fixed: a bare `close {mode: "exit"}` was refused.** The service
  required the client to send the exit keystrokes, where every page
  allows a close with the mode alone. A bare `exit` now types the agent's
  own exit keys and a bare `background` its handoff command; `text` is
  still typed instead when a client sends it.
- **The `/bg` handoff types its command and its Return a beat apart**, as
  a prompt is typed, so the handoff submits whatever length the CLI reads
  as a paste; the Ctrl+C pair of a graceful exit still goes in one write.
- **A refused background handoff says why.** A `close {mode:
  "background"}` the service cannot track was refused with the gate's bare
  code; it now carries a sentence, with the code beside it for a client
  that reads it.
- **The terminal contract is published.** [The terminal
  contract](/api/terminal) is the third page of the API spec: what a server
  does to a pty's stream (the terminal queries it answers in the child's
  place, with VTE 0.84.0's reply to each measured and tabled, the ones it
  strips, the pass-through rule), the redraw an attaching client is painted
  with, the screen model its session facts are read from, the active client
  whose size a pty takes, and the environment an agent starts in. The spec
  now says what the service always did: an input frame is written whether or
  not its sender has attached. The stream fixtures under
  `tests/fixtures/streams/` are MIT too, so the measurements travel with the
  page; the answers check reads the page's tables and holds each row to a
  real VTE and to the service, so the page cannot drift from either. The
  message reference's line on `paint` says what the message does, where it
  cited a rule of a private design document.
- **The session facts have a contract.** A new MIT page,
  [Session facts](/api/sessions), says what each field of the `session`
  event and of a list row means, what every server must guarantee of it
  (`busy` within 3 s of a prompt and off within 10 s of a turn's end or of
  the CLI leaving, never a fall under a second, one `finished` per
  confirmed turn, a session bound to its transcript within 10 s, an
  attach's snapshot and the events one series, …)
  and, informatively, what a reading of it contends with, with the numbers
  the Collins service measured. Its appendix,
  *Claude Code as observed*, collects the facts about the CLI itself that
  such a reading rides on, from the transcript's records to the input box's
  glyphs and the paste folds, each dated with the CLI version it was last
  confirmed on and none of them promised by Anthropic: a server fails soft
  when one moves. Written from the spec, not from the service's code, and
  MIT like the rest of `docs/api/`.
- **A connection can name its own discovery command.** **Connect to…** has
  an *Advanced* row, *Discovery command*: what runs on the box in place of
  `collins-service --print-socket`, for a server that documents another
  (empty keeps the default): one program and its arguments, run as written.
  `collins/sshremote.py` no longer needs `/proc`:
  its checks on a recorded forward are POSIX (`ps` where there is no
  `/proc`), so a Mac client ends a forward a crash left behind.
- **The service can be on another machine.** **Connect to…** in the app
  menu keeps a list of ssh connections (a name and `user@host[:port]`);
  **Test** runs `ssh -o BatchMode=yes TARGET collins-service
  --print-socket` and shows the socket's path or ssh's own last line (with
  what batch mode needs: a key in the agent, the host in `known_hosts`);
  **Connect** forwards that box's socket over `ssh -L` and switches the
  window to it: every tab detaches with no question (its session keeps
  running where it is), the sidebar refills with the box's sessions, and
  the tabs last open there come back. A forward that dies — the network,
  the box, a sleeping laptop — shows *Reconnecting to \<name\>* with ssh's
  last line and reconnects at 1, 2, 5, 10, then every 30 s, restarting the
  remote service when it is the one that stopped. `collins --connect NAME`
  opens the window on a saved connection (`local` for this computer) or
  switches a running one; the connection used last is the next launch's.
  No port, no token: ssh's keys and host verification are all of it, and a
  window reaching a service over ssh never gets the local extras, whatever
  the far side says. `collins-service` is run through the box's login
  shell, so a `pipx` install in `~/.local/bin` is found; a forward a
  crashed window left behind is ended by the next window; and a box whose
  Collins speaks another protocol gets a dialog naming the side to
  upgrade, never a *Restart service*. See
  [A service on another machine](/guide/remote).
- **A folder on the box is picked on the box.** When the service is on
  another machine, every chooser that picks a folder it will use (a new
  session's, *Add project*, *Continue*, a new chat, the clone
  destination, a sandbox's *Allow a directory…*) opens Collins' own path
  picker over the box's filesystem: a path entry where `~` is the box's
  home and Tab completes, the box's home and the sidebar's projects as
  shortcuts, *Show hidden*, *New folder*. The composer's *Attach file*
  stays your desktop's chooser and sends the picked file to the box, as a
  dropped file is, and the copy is what the agent is told about. On the
  service's machine both are as they were. See [Picking a folder on the
  box](/guide/remote#picking-a-folder-on-the-box).
- **A command for notifications nobody is there to see.** With no
  window attached, a `notify_user` call or a finished run now runs the
  program set as **Notification command** in Preferences → *Service*
  (`notify_command`, empty by default) on the service's machine, with
  `COLLINS_NOTIFY_KIND`, `_TITLE`, `_BODY`, `_SESSION` and `_PROJECT` in
  its environment, an empty stdin and a 10 s limit. It is split into
  words and never run through a shell; a program that is missing or
  fails is logged and skipped. *Send test* runs it once, attached or
  not. See [A service on another
  machine](/guide/remote#notifications-while-you-are-away).
- **Two windows on one session.** When two computers show the same
  session (each connected to the same service), the terminal's size
  belongs to the one that last typed, clicked or focused into it. The
  other keeps the terminal at that size instead of redrawing it to fit,
  under a *Sized for \<device\>* banner whose **Use this size** (or a key,
  or a click) takes the size over; hovering or scrolling takes nothing,
  and when the window with the size lets go, the other takes it at once.
  A picture or file dropped before its session has started is shown back
  only to the computer that dropped it.
  See [Two windows on one session](/guide/remote#two-windows-on-one-session).
- **A service restart keeps every session running.** A small companion
  program, `collins-keeper`, now forks every agent and terminal-panel
  shell on the service's behalf and holds their terminals, so stopping or
  restarting the service (*Restart service*, an upgrade, `systemctl --user
  restart collins-service`) ends nothing: the next service takes the
  terminals over, loads the screen it had saved for each, makes every
  program repaint, holds each sandbox again with its live grants mounted
  again, and every open tab shows its session where it was, mid-turn
  included, its row still an open row in the sidebar and in the footer's
  count. The *Restart service* dialog says so instead of counting the
  sessions that would end, and *Restart Now* is no longer destructive. A
  crash of the service ends nothing either. To stop every session for
  good, stop the keeper (`systemctl --user stop collins-keeper.service`).
  The keeper has its own user unit beside the service's (`KillMode=process`
  too), installed by `collins --install-desktop`; the service starts it on
  demand and spawns one itself where there is no systemd, and only one
  runs per app id. The pty table in `state.json` and the saved screens
  are kept per app id, so a debug instance beside the real one never
  takes over or drops the other's sessions. A service that
  died in the middle of copying a folder in the editor's file tree now
  removes exactly the unfinished copy at its next start (the copies in
  flight are recorded in `state.json`).
- **`scripts/install-service.sh` installs the service from a checkout.**
  Whatever is checked out goes in with pipx, for your user, with both
  systemd user units, after every running `collins-service` of yours is
  stopped (see [Install the service](/guide/remote#install-the-service)).
- **A `collins-service` package in every channel.** The PPA, the COPR, the
  `.deb` and `.rpm` downloads and the AUR recipe now build two packages
  from the one wheel: `collins-service` (the `collins-service` and
  `collins-keeper` commands, both systemd user units in
  `/usr/lib/systemd/user/`, never enabled by the package, and the Python
  package; it depends on PyGObject, GLib and libsoup 3 alone, and
  recommends `bubblewrap`, `bindfs` and `fuse3`) and `collins` (the
  window's launcher, desktop entry, icons and the GTK stack), which depends
  on it. `apt install collins` and `dnf install collins` bring both; on a
  headless box install `collins-service` alone (see
  [Install the service](/guide/remote#install-the-service)). The `.deb`
  and `.rpm` downloads are pairs now: install both files together. The
  keeper's unit, which until now only `collins --install-desktop` wrote,
  ships in every package. `collins-service --check` says how to turn
  lingering on when it is off (`loginctl enable-linger <you>`), and why it
  cannot tell when it reads `unknown`.
- **`start_session` says where the session really started.** Since the
  split its reply read the agent's directory from a value refreshed every
  2 s, so a session that had got its worktree could be reported as "this
  isn't a git checkout", and an agent believed it was sharing your checkout.
  The reply now reads what happened: the worktree it is in, or why it shares
  the tree, with a CLI that refused to cut one no longer blamed on the
  directory. And a wanted worktree no longer starts without one when the
  service can't say whether the directory is a checkout: nothing starts, and
  the reply says so.
- **Restart service is in the app menu**, where the guide said it was:
  the action existed since the service split, but no menu item offered
  it, so a restart could only be reached from the protocol-mismatch
  dialog or a custom keybinding.
- **The service finds `claude` where its terminals do, and starts every
  session itself.** A service started over a non-interactive ssh command
  said it had no `claude` CLI while every session it launched found one:
  it looked on its own `PATH`, not the login shell's it starts terminals
  with. Every lookup of the service (the welcome's, the commands it types,
  titles, icons, the login repair, the sandbox) now uses that `PATH`. The
  service also assembles every command a session starts with, *Continue
  last session* included, from its own CLI: the window no longer types its
  own `claude` path into the service's terminal, and offers a new session
  unless the service says it has no CLI.
- **The service's capture of your login shell survives an rc that hands
  the shell on.** The service fills in its environment from your login
  shell at start; that was one interactive shell, and an `~/.bashrc` that
  ends in `exec zsh` (or `exec fish`, or starts tmux) emptied the whole
  capture, `~/.profile`'s `PATH` included, so the service looked for
  `claude` on its own `PATH`. It now runs a login shell and an
  interactive login shell at once, to the same 5 s limit, and a round that
  prints no `PATH` costs only itself. A `PATH` set only in an rc that
  hands the shell on is still not seen (put it in `~/.profile` or
  `~/.zprofile`). `collins-service --check` has a `shell:` line saying
  which was read. See [The service](/guide/service#collins-service-check).
- **A service stopped the moment it starts still stops cleanly.** A
  `SIGTERM` in the instant after the service began listening killed it
  outright, skipping the stop sequence and leaving its socket and proof
  behind. It now handles the signal before the socket exists.
- **The last of the window's reads of the service's machine move to the
  service** (the split's Phase 3, first chunk). Where a session resumes
  (its transcript's last folder) is worked out by the service and sent with
  the row; paths are shortened to `~` with the service's home folder; a
  `~/…` path an agent names (a Ctrl+click, `open_in_editor`,
  `start_session`, the diff tools' `file`) is expanded by the service; the
  clone dialog asks the service whether the clone landed and whether it
  has `gh`; *New session* asks the service whether the visible session's
  folder is still there; and git always goes through the service. A
  window that is not on the service's machine also leaves out native chat
  and any clicked link that is not `http`, `https` or `mailto` (an
  `ssh:` or an editor's link would open on the wrong computer), and hands
  an app its cached copy of a file only when it is a picture or a plain
  document (pdf, txt, md, csv, json, log): anything else has no **Open
  With…** row. Nothing changes while the window and its service share a
  machine.
- **No freeze switching to a tab with a PR page open.** The service ran
  every `gh` request (a PR page's read, the status sweep, every PR
  action) on its main loop. While `gh` ran, every session's output
  stalled and the window waited too: switching to such a tab asks the
  service to re-check the tab's PRs while the page's own read is in
  flight. Those requests now run on threads of their own.
- **The sidebar no longer goes blank after the `claude` CLI updates
  itself.** A scan that ran while the CLI's self-update was swapping its
  binary found no `claude` on `PATH`, listed no session and dropped every
  folder watch, so the sidebar stayed empty (not even the Chats header)
  until a manual refresh. Sessions are now listed and watched from their
  transcripts whether or not the CLI can be found that instant, and the
  sidebar draws its headers even when it has no session to show.
- **The service finds the `claude` CLI.** Whether there is one, where it
  is and what a typed path is worth are asked of the service, which runs
  the CLI with your login shell's `PATH`: the **Before you start**
  dialog's CLI group, its pre-fill and verdict, and the CLI row in
  Preferences. A path you give is put on the service's `PATH` at once
  (and taken off when you clear it), not at its next start. Fixes the
  dialog opening on the "where is claude" ask at every launch of a window
  started without `~/.local/bin` on its `PATH`. Browse is a local extra.
- **The window opens no file of the service's; the local extras know when
  they apply.** The last chunk of the split's Phase 2. *Export as
  Markdown…* asks the service for the rendered transcript and writes the
  file where you choose, instead of reading the transcript itself. A
  session or a panel terminal started in a folder that is gone lands
  where the service says (its home; for a session whose worktree is gone,
  the repository first, as before) instead of the window checking the
  folder itself, and an idle panel terminal is moved into the session's
  folder only once the service has said the folder is there. The things
  that hand a path to an app on your desktop are now *local extras*,
  tied to the window running on the service's machine: **Open In…**
  everywhere, the footer's app launchers, file manager button and the
  panel toggle's right-click, **Open in Ghostty**, **Reveal transcript**,
  the attachments panel's **Show in Folder**, and a Ctrl+click on a
  folder or on a file outside the project. A window that is not on the
  service's machine leaves them out rather than greying them out; there,
  the attachments panel's **Open With…** and a click on a file row hand
  the app the window's own cached copy of the file, as the lightbox's
  **Open With…** does. Nothing changes today,
  when the window and its service always share a machine; a remote window
  (Phase 3) is what will see the difference. One fix on the way: the
  names behind a bare `README.md` link are now the alphabetically first
  5,000 of a folder with more than that, the same every time, instead of
  whichever 5,000 the folder listed first.
- **Terminal links and the worktree checks go over the service's socket.**
  Ctrl+click on a path asks the service whether it is there (and whether it
  is inside the project, which picks the editor over the default app) and
  opens the file when the answer lands; the names that make a bare
  `README.md` underline come from the service, which watches the project
  root and tells the window when they change; and finishing a link the CLI
  wrapped across rows reads the transcript's tail on the service, so the
  window opens neither. The new-chat screen's *New git worktree* box, the
  project menu's worktree entries and a sibling session's worktree launch
  ask the service whether the folder is a git checkout instead of looking at
  `.git` themselves, so those appear a moment after the screen or menu; a
  Send that beats the answer waits for it (the screen greyed meanwhile),
  so a project whose new sessions use a worktree by default still gets one,
  and if the service cannot say within ten seconds nothing is started: the
  screen comes back with its text and a note, rather than a session in the
  main checkout when a worktree was asked for (a screen opened while the
  service was away asks again when it is back, so its box still appears).
  A link the transcript holds
  with a broken character in it (tool output cut mid-emoji) is left out of
  the tail's answer instead of costing the session every other link.
  One visible difference: a Ctrl+click on text that looks like a path but is
  nothing is now swallowed instead of reaching the terminal (the answer
  arrives after the click is over). Otherwise nothing looks different (the
  sixth chunk of the split's Phase 2).
- **The editor tree's rename, copy, cut and paste go over the service's
  socket.** A rename, a paste (a copy, or a move for a cut) and a new
  folder are the service's doing now: the window names the entry, the
  destination and the project it stays inside, and the service checks the
  rules it used to check itself (a rename keeps its folder and never
  lands on a taken name; a paste never overwrites, landing as "name
  (copy)"; nothing leaves the project) before touching a file — and the
  placement itself is exclusive, so "never overwrites" holds against the
  agent writing in the same folder at the same moment, and against two
  pastes landing one name at once (the second gets the next "(copy N)").
  Each operation works from the folder it opened, not from its path, so
  a folder or a file swapped for a link in mid-operation carries nothing
  out of the project and nothing into it; a copy that fails partway
  leaves no partial file or folder behind (a folder is built under a
  hidden temporary name, `.collins-…`, and appears whole, or not at
  all; a folder holding an entry nobody can copy, a socket or a pipe,
  lands without it and the message names it; a read-only folder inside
  it does not stop the clean-up; a
  service stopped in the middle of a copy leaves that hidden folder,
  which is safe to delete and which later copies leave out, and so does
  another program moving a folder
  of its own into the copy while it is being built, in which case what
  is left holds that folder), and a failed move
  removes only what it put there itself.
  An open file still follows its rename or move with its unsaved edits,
  even when the move took long enough for the editor to be told the old
  path was gone first (and anything typed meanwhile stays unsaved until
  you save it). A move keeps the file as it is — its owner, its
  permissions, a file you cannot read — where it could be moved before.
  A paste of a big folder takes as long as it takes
  with the window live, and a clipboard of any size goes through in
  slices. Copying a file puts a `collins://` reference to it on the
  clipboard for a paste within Collins, with the ordinary file URIs
  beside it when the service is this machine, so files still round-trip
  with the file manager. Otherwise nothing looks different (the fifth
  chunk of the split's Phase 2).
- **Drops, pastes and pictures go over the service's socket.** An image
  dropped or pasted into the composer or onto the terminal is sent to the
  service and saved under `~/.local/share/collins/uploads/<session>/`,
  which goes when the session is trashed or deleted, or a day after its
  transcript went by other means (one dropped before the session has an id
  waits in `uploads/_pending/` for a week); a dropped
  file is mentioned by its own path as before, and sent over as a copy only
  when the window runs on another machine. The lightbox, the attachments
  panel, the composer's previews, the editor's image tabs, PR body images
  and the sidebar's project icons now fetch their pictures from the service
  into the window's blob cache instead of reading files, and `show_image`
  of a URL is downloaded by the service. Nothing looks different; the
  window no longer opens a project's image or icon itself (the seventh
  chunk of the split's Phase 2). The old `~/.cache/collins/dropped-images/`
  is no longer written and is left in place. A PR image over 10 MiB now
  reads "too large" in its stand-in instead of "no such file".
- **The editor's tree, quick open and roots go over the service's socket.**
  The file tree lists a folder by asking the service (the folder's entries
  and the names git ignores in one answer, off the window's main loop,
  where the ignore check used to run), quick open's index is a walk on the
  service, and both stay fresh through folder watches the service runs.
  Whether a file is inside the project (an open, the Agent files list, a
  clicked path, `open_in_editor`, the git page's *Open in editor*) and
  whether a new working directory is one to follow are the service's
  answers too. A folder that changes on disk now refreshes in the tree
  while it is open (an expanded subfolder used to stay as first listed),
  and the folders expanded inside it stay expanded. A file whose name is
  not UTF-8 on disk is left out of the tree and of quick open, instead
  of blanking its whole folder. Otherwise nothing looks different (the
  fourth chunk of the split's Phase 2).
- **The editor's files go over the service's socket.** Opening a file in
  the editor panel asks the service for its text, saving hands the text
  back, and the file monitor that reloads a buffer the agent rewrote runs
  on the service and pushes the change to the window. A save expects the
  file as the editor last read or wrote it: one that changed underneath is
  refused before a byte is written and the editor asks before overwriting
  (the same "changed on disk" question as before, now answered by the
  service's check rather than a stat in the window). Files that are not
  UTF-8 are read as latin-1 and written back the same way; a file with
  CRLF (or CR) line endings is written back with every line ending as it
  had them; a file over 5 MiB, or one with a NUL anywhere in it, is
  refused as before; a 5 MiB file crosses the socket in chunks.
  Nothing looks different; the window no longer opens a project file for
  the editor (the third chunk of the split's Phase 2).
- **Git goes over the service's socket.** The git page, the footer's
  branch, the sidebar's *Git pull* / *Checkout* and *Open on GitHub* and
  the diff's images now run every `git` on the service: the window sends
  the name of the command it wants and its arguments (never a command
  line), reads a repository's branch, trunk and freshness from one
  `git.info` answer per directory, lets the service watch the working
  tree for the page's reloads, and hands a stage / discard / revert plan
  to the service, which re-reads the file and refuses to apply a plan the
  file has moved under. A discarded untracked file goes to the trash on
  the service's machine. A change too large to send in one piece (a
  whole-file revert of a patch near the page's 1 MB cap) is refused with
  a toast rather than left spinning. One thing the page no longer does:
  a symlink in the tree that points outside it is neither shown as an
  untracked file nor moved to the trash from the page (every path the
  service opens on the window's behalf must resolve inside the
  repository; git and a shell still handle the link). Nothing else looks different, and a slow or stopped
  service holds the window for half a second at most (the branch label
  and the menus read the window's last answer while a refresh is on its
  way); the
  window no longer opens a project file for any of this or runs git
  itself, which is what a window on another machine needs (the first
  chunk of the split's Phase 2).
- **The diff's and the PR page's images come over the socket.** A changed
  picture on the git page and in a PR's Files view is fetched from the
  service by URL into `~/.cache/collins/blobs/<service id>/`, asked again
  with the tag it came with (an unchanged file costs no transfer, and a
  PR's picture no second `gh` call), and pruned after a day. The service
  no longer writes a PR's pictures to its own disk, and the old
  `git-blobs` and `pr-blobs` cache directories are no longer written.
- **The git page hears about commits from the service.** A commit, a
  checkout, a stage or a fetch made in a shell or by the agent reaches an
  open git page as the service's `git-changed` (its watch now reads the
  index, HEAD and the branches every 2 s, for every load, a commit's
  included), instead of the window asking the service on every footer
  tick. A page in a hidden strip catches up when it is shown.
- **Collins is two programs: a service and a window.** `collins-service`
  runs your sessions (every agent's terminal, the terminal panel's shells,
  the sandboxes, the shared state, the session tools' MCP socket, every
  `gh` and `git` call, everything that spends tokens) and the window is a
  client of it over a Unix socket. Quitting the window, or losing it to a
  crash, ends nothing: the agents keep working, and the next window picks
  them up, mid-turn included. The window starts the service when none is
  running (through its systemd user unit, shipped with the packages and
  written by `collins --install-desktop`, never enabled by a package, else
  by spawning it) and shows a "Reconnecting" banner if the link drops (a
  reconnect leaves the desktop notifications you have not read standing).
  Stopping or restarting the service ends no session: the keeper (above)
  holds every terminal, and the CLI's background daemon and its `/bg`
  agents run on too, since the unit signals the service alone
  (`KillMode=process`). `collins-service --check` says what a headless box
  needs (`loginctl enable-linger`, the CLI on `PATH`). Nothing else looks
  different, by design. See the guide's new *The service* page. libsoup 3
  is a new dependency (`gir1.2-soup-3.0`, `libsoup3`). A package upgrade
  never restarts a running service: use *Restart service* to run the new
  code.
- **Detach, Quit, Restart service and reopening.** *Detach* (the tab menu
  and a session row's menu) closes a tab and leaves its session running;
  its row becomes a running row (yellow, poled while the agent works), and
  opening it attaches to the running session instead of resuming it twice.
  Quitting detaches every tab by default (the quit preference's new *Leave
  Running*, which an install on *Ask* moves to once) and the next launch
  reopens the tabs, attached where they still run, resumed where not; the
  quit dialog offers *Quit*, *Stop Sessions and Quit* and *Keep Running
  (Hide Window)*. The status icon belongs to the window and goes with it.
  The quit dialog counts agents, not a tab busy only in its terminal
  panel, and says when a panel's command ends with the quit. A session
  asked to stop stops even when its window goes first: the service runs
  the graceful exit and ends a session that ignores it, whether or not a
  window is watching. A New Thread whose first prompt was never sent ends
  with the window instead of lingering in the service as a "New session"
  row; a tab whose agent is still starting when you quit is kept and comes
  back. A shell no window shows and no agent runs in (a launch whose
  `claude` never started, a detached session whose agent quit) is closed
  by the service instead of kept for good — after a 30 s hold from its
  spawn for a launch whose agent was never seen running, so a detach
  right after Send does not close a healthy launch. *Restart service* in the main
  menu restarts the service now or once no session is busy, and every open
  tab carries on where it was on the new one; the dialog says how many
  sessions run and that they keep running through it; a service
  speaking another protocol than the window is offered the same restart.
- **What moved behind the socket.** The session's own logic (launching
  the agent, the sandbox plan, reading and typing into the CLI's input
  box, the composer's cut and paste-back, model and effort switches,
  finding a new session's transcript, the busy pole and the finished-run
  verdict, the graceful close) is the service's, as are every agent's and
  every panel shell's terminal (the service keeps a screen model of
  record, so a window attaching to a running session is redrawn from it,
  scrollback and colours included, and a shell's scrollback is saved from
  it), the session store and every setting, every `gh` call (statuses, the
  PR page, merges, reviews, comments, image previews), the notification
  history and its unread count, the session tools, the Sandboxed chip's
  grants and switches, the notes and highlights on a session's diff, the
  usage panel, the model list, project icons, the login repair, cloning a
  repository, moving a worktree to the trash and back, and a new chat's
  folder. Background agents too: the agent list behind the yellow lines,
  pairing a `/bg` with the agent it becomes, finishing a pairing a restart
  interrupted, *Repair session link*, whether a background agent is working
  now, following a transcript the CLI moved when its session entered a
  worktree, reading which worktree an archive would trash, and the daily
  automatic delete of old archived sessions (which skips any session a
  live tab shows, its agent running or not). The `/bg` agents themselves
  are the CLI's daemon's, not the service's: a stop or restart of the
  service leaves them running. The window keeps its dialogs
  and shows what the service says. A
  setting change the service refuses is put back with a "Not saved" notice.
  Notifications are stored as their source text and shown in the language
  Collins runs in, so a bell or a finished run rung under one language
  reads in another after a switch (an older row shows the text it was saved
  with, translated where that is Collins' own English). If a tab
  misbehaves, report the session and the step.
- **App state is now two files.** `~/.config/collins/state.json` keeps what
  describes your sessions and projects and what Collins does for them
  (names, favorites, archives, drafts, pull request records, the sandbox,
  and the settings for titles, launches, archiving, the git page's reading
  of the repository, the session tools). What describes *this computer* —
  window geometry, the sidebar's width, fonts, themes, keybindings, sounds,
  the status icon, Caffeine, the composer's, editor's and git page's
  appearance, each session's dock layout and editor state, and the tabs
  that were open — now lives beside it in `ui-state.json`. The first launch
  moves the keys over and leaves a copy of the old file as
  `state.json.pre-split` (never overwritten: a later migration writes a
  dated sibling). Preferences shows the two kinds on two pages (below). To go back to an earlier
  version, restore `state.json.pre-split` over `state.json` (the older build
  ignores `ui-state.json`); anything changed after the upgrade in the moved
  keys is then as it was before it. An older version started on the new
  `state.json` without that restore runs on default appearance settings and
  empty panel layouts; coming back to this version brings yours back from
  `ui-state.json`, keeping whatever the older version changed meanwhile.
  Note that `./start-debug` shares the real config directory, so a debug
  launch of this version migrates the real file.
- **Closing a worktree session answers the CLI's exit dialog again.**
  Claude Code 2.1.285 numbers the dialog's items (`❯ 1. Keep worktree`),
  which the graceful close no longer recognised, so closing a worktree tab
  waited on a dialog it would have answered before. Both the numbered and
  the older layout are recognised now.
- **The release .deb ships the whole package.** `scripts/build_deb.sh`
  copied only the top-level modules, so the .deb attached to a GitHub
  release lacked `collins/service/` and `collins/api/` and could not start.
  It now copies every subpackage, installs the service's command and user
  unit, and depends on `gir1.2-soup-3.0` (and the markdown libraries); CI
  installs the built .deb into a scratch root and imports the app from it.
- **Preferences is two pages.** *This device* holds what describes this
  computer (appearance, sounds, the tray, the composer, the editor, the git
  page's looks, the pull request page's looks) and *Service* what the Collins
  service does for your sessions (which `claude`, launches, titles,
  archiving, the sandbox, the tools, what the git page reads), headed with
  the service's host name. A group with both kinds appears on each page under
  the same title. The search covers both: the tabs count their matches and
  the page without any gives way to the one with. A window on a service on
  another machine now shows which of its settings are that machine's.
- **Which sidebar groups are expanded is this device's.** The fold state
  used to be kept by the service, so a laptop and a desktop window sharing
  one service folded each other's sidebars. It is now kept in this
  device's own file, per service; the first time a device meets a service
  it takes the service's old value, once, so nothing refolds.
- **Fixed: a long draft opened in a three-line box.** A draft restored onto
  the new-chat screen or into the composer, or a reply draft on a pull
  request page, sat at the box's minimum height for a second or two on a busy
  window before growing to fit its text. The box now takes the draft's height
  on the frame it appears.

### v0.1.4 — 2026-09-27

- **Clone a repository as a project.** The sidebar's Add project button
  is now a menu: *Open folder…* is the old folder picker, and *Clone
  repository…* opens a dialog whose box filters every repository `gh`
  lists for you (your own, collaborations, and your organizations') or
  takes any clone address. The dialog shows the full destination path
  before you clone. It starts under a new setting, Preferences → General →
  *Clone repositories into*, which defaults to your home folder. The clone
  joins the sidebar as a project, as a picked folder does.

- **The PR page names its repository.** The page's header reads
  `owner/repo#123` instead of a bare `#123`: the title has the first
  line to itself and `owner/repo#123` sits on the line below it. The
  page's tab keeps the bare `#123` for a PR in the session's own
  repository and names the repository only for a PR from another one,
  so two PRs from different repositories are told apart at a glance.
- **Add to chat works on the new-chat screen.** The editor's *Add to
  chat* — on a file row and on a right-clicked selection — answered "the
  agent isn't running in this tab" on the new-chat screen, where no agent
  has started yet. The mention now lands in the screen's own composer, the
  way its attach button's pick does, relative to the project the session
  will start in.
- **The Caffeine button's right-click menu shows again.** Under GNOME on
  Wayland a right-click on the cup brought up the compositor's window menu
  (Take Screenshot, Minimize, Maximize, Close) instead of the durations:
  the button's gesture never claimed the press, so it bubbled on to the
  header bar, which asks the compositor for that menu on any secondary
  click. The press is now claimed at the button.
- **Sandboxed sessions.** A *Sandboxed* checkbox beside *New git
  worktree* on the new-chat screen runs the session inside a bubblewrap
  filesystem sandbox: the project read-write, `~/.claude` and the
  toolchain caches shared, the system read-only, `~/.ssh`,
  `~/.config/gh`, the keyring and every other checkout absent. The box is
  remembered per session, so a resume rebuilds it; a per-project default
  (*New sessions are sandboxed* in the project menu) and a Preferences
  group (*Sandbox new sessions*, *Skip permission prompts inside*, *Share
  GitHub CLI login*, *Share SSH agent*, *Let sandboxed sessions write
  settings and hooks*, and a status row saying whether bubblewrap is
  usable here) round it out. Sandboxed sessions are never backgrounded or
  re-attached, since the CLI's daemon would run them outside the box. A
  port of EricKuck's aibox mount plan (MIT).
- **What a sandboxed session can't plant.** Some of what a box shares
  is run outside it later, so the part that can be held read-only is:
  `~/.claude/settings.json` and `settings.local.json`, `~/.claude/plugins`,
  `skills`, `commands`, `agents` and `CLAUDE.md`, the repository's
  `.git/hooks`, and `~/.local/bin`. Hooks and tools still run inside;
  installing one from inside fails. One switch, *Let sandboxed sessions
  write settings and hooks*, hands it all back, and the Sandboxed chip
  names anything that stayed writable because it is a symlink. Permission
  prompts stay on inside unless *Skip permission prompts inside* is
  switched on: the box keeps an unattended agent away from your
  credentials and your other checkouts, it does not contain a hostile
  one — the workspace, the repository's `.git/config` and the toolchain
  directories stay writable, and the guide lists what that leaves open.
- **A sandboxed worktree session writes its worktree, not the
  repository.** With *Sandboxed* and *New git worktree* both ticked, the
  box is narrowed to the worktree: the session writes its own worktree
  and the repository's git directory, and the main checkout, its
  `.claude` and the other sessions' worktrees are read-only inside —
  nothing can be planted in a script, a build file or a project setting
  you run from the checkout later. Collins names the worktree
  (`calm-heron-3f9a`) and makes its directory before the launch, since a
  box holds only what is there when it is built, and the CLI cuts the
  worktree in it; the chip shows the worktree as the workspace and the
  checkout as *Read-only*, *Restart to apply* binds the same worktree
  again, and what the CLI's own removal of a worktree can't finish from
  inside a box — the emptied directory, a branch with no commit of its
  own — Collins tidies when the tab closes. A session working in a
  worktree can't spawn a `start_session` sibling unless it is allowed
  the repository.
- **A sandbox home per session.** `$HOME` inside a box is a directory of
  the session's own under `~/.local/share/collins/sandbox/`, kept across
  its resumes and restarts and removed when its transcript is trashed or
  deleted; a fork and a `start_session` sibling each get one of their
  own. Nothing a session writes to its home reaches another session's,
  and a symlink planted there can no longer stop the next launch —
  Collins clears what stands in a mount's way first.
- **Allowed directories are a session's.** A directory allowed in one
  session's chip reaches that session and no other — not a session
  running beside it in its project, and not the next one started there.
  What a *new* session starts allowed is the project's **defaults**: pin
  a directory in a session's chip and new sessions of the project start
  with it. Defaults are copied into a session's list when it starts and
  are never a link: pinning or unpinning one changes no session that
  exists, and a session can drop a directory it started with. A session
  in one of the project's worktrees shares the repository's defaults; a
  fork starts with a copy of its origin's list, and a sibling spawned by
  `start_session` with what its parent was launched with. A session's
  list goes when its transcript does.
- **Allowed directories reach a running session.** *Allow a
  directory…* in the Sandboxed chip no longer waits for a restart: the
  directory is mounted into the running session, and its
  row says *live*; removing it takes it out again at once, open files
  included. A live grant is a `bindfs` mount Collins makes on the host in
  a directory of the box that the box itself can't write, so nothing the
  agent does decides where it lands; under your home the directory
  answers at its real path through a link. It is a FUSE passthrough —
  fine for a source tree, slow for a build — until the next restart makes
  it a plain bind. Where the machine can't do it (no `bindfs`, no
  `fusermount3`, no FUSE, mounts that don't propagate, a directory that
  can't be placed) the grant is recorded, tagged *after restart*, and
  *Restart to apply* applies it, as before; Preferences → Sandbox says
  which it is, and why.
- **The Sandboxed chip.** A shield chip leads the footer of a sandboxed
  tab: what the box was launched with (the workspace, whether the GitHub
  CLI login and the SSH agent went in, whether settings and hooks are
  read-only), the directories allowed to this session —
  each with a remove button and a pin, and *Allow a directory…* through
  the folder chooser, refused with the reason when it would reach a
  secret, Collins' own state, your home or `/` — the project's defaults
  for new sessions, and *Restart to apply* when the
  box the session runs in doesn't hold what the settings grant: the
  session exits cleanly and resumes in the same tab with the new plan. A *Sandboxed shell* (the chip, or *New sandboxed shell* in a
  panel tab's menu) opens a terminal inside the same box, titled as one;
  Ctrl+J still opens your own shell.
- **Sandboxing is packaged.** The `.deb`, the RPM and the AUR recipe
  recommend `bubblewrap`, so an install brings it along where the
  distribution allows; the docs name it beside libspelling and GStreamer
  as the third optional dependency. They recommend `bindfs` and `fuse3`
  too, which is what an allowed directory is mounted into a running
  session with (on Arch, `bindfs` is in the AUR).
- **A sandboxed session is offered six session tools, and you decide
  the rest.** Every session tool runs in Collins, outside the box, so a
  sandboxed session is offered only the ones that put something in front
  of you — `set_session_title`, `open_in_editor`, `show_diff`,
  `show_image`, `notify_user`, `attach_pr`. The terminal tools,
  `start_session` and the tools that read or mark the git page are off
  inside a box until you switch them on: for every sandboxed session
  under *Tools a sandboxed session may call* in Preferences → Sandbox, or
  for one session under *Session tools* in its Sandboxed chip. Which list
  a call is held to is Collins' own record of the tab the caller runs
  under, never anything the call says, and a tool that is off is refused
  before anything runs. A session's switches are its own and go with it;
  a fork starts with its origin's, and a sibling on the defaults less
  what its parent was denied.
- **What a sandboxed session may ask Collins to do.** From inside a box,
  and once they are switched on,
  `run_in_terminal` and `read_terminal` reach only sandboxed shells —
  opening one when none is idle — never your own; `start_session`
  spawns the sibling inside a box that reaches what its parent's does
  (the parent's plan re-issued for the sibling's directory, which must
  lie inside the workspace or an allowed directory, else it is refused),
  so an unsandboxed sibling from
  a sandboxed parent is never possible, and `bypassPermissions` is
  granted to a sibling only when it is sandboxed. Both tools' earlier
  blanket refusal from a sandboxed session is gone.
- **Notes on lines outside the diff.** The git page's *Add note* only
  reached the lines a hunk showed; an expanded gap's context had no
  menu at all. A right-click on the drawn context now offers *Copy*,
  *Open in editor* and *Add note*, and a note placed there sits under the
  gap's row — folded or drawn — anchored to its line number, since there
  is no hunk to follow; it keeps that number across reloads and moves into
  a hunk if a later load's hunk comes to hold the line. The agent reads
  it back through `diff_context` like any other note.
- **Hide whitespace changes.** The git page's header menu grows a check
  that draws a changed line differing from its partner only in
  whitespace — an indent, a trailing space, tabs for spaces — as
  context: no tint, no sign, no word emphasis, the way GitHub's *Hide
  whitespace* reads a diff. The lines stay in the diff, so selecting and
  staging them stages exactly what git sees. It is a preference (Preferences
  → Git), so every open page follows.
- **Open In… reaches the default app, and the editor.** The git page's
  files-list menu listed only your footer apps under *Open In…*, and
  vanished when none took a file. It now always ends in a *Default app*
  row — whatever the desktop opens that file type with, through
  `xdg-open`, with that app's icon when the desktop names one. The
  editor's file tree and its Agent files rows grow the same submenu on a
  right-click.
- **Right-click menus stop scrolling.** The git page's files menu — three
  or four items — opened with a scrollbar and a row cut off, and every
  other right-click menu with a separator in it (the diff view's, the
  sidebar's, the editor's, the attachments panel's) was a few pixels short
  the same way: GTK adds a sectioned menu's separators a moment after the
  popover has already measured itself. Every hand-built context menu now
  pops up one main-loop turn later, at its full height — and the Caffeine
  button's right-click menu, kept flat to dodge the same bug, puts *Keep
  screen on* under a separator of its own.
- **Expanded gaps fold back up.** Once a gap of the diff was drawn there
  was no way back to the condensed file. The file header — and its pinned
  copy at the top of the scroll — now carries a fold button (the unfold
  glyph turned inward) while any of the file's gaps is expanded; a click
  takes every drawn stretch back and puts the file's header in view. The
  drawn context also lines up with the hunks now: every view of a file
  reserves the file's widest line number, the context gets the hunks'
  blank sign column, and it sits in from the hunk rail's width — before,
  each hunk sized its gutter to its own numbers and the code jogged at
  every seam.
- **The diff's gaps expand with one button, GitHub-style.** The git
  page's *⋯ n unchanged lines* rows used to carry *▲ 20* / *▼ 20* /
  *all* buttons on the right, and the stretch after a file's last hunk
  had no row at all: its size is only known once the file is read, and
  the row waited for that read before showing, which nothing could start.
  Every gap now has one ⇕ button on the left, where the line numbers
  are, and a click draws the whole gap — above the first hunk, between
  hunks, and below the last one, that row shown as a bare *⋯* from the
  start, measured when it scrolls into sight and left out when the hunk
  already reaches the end of the file. Any file can be brought into view
  piece by piece, top to bottom.
- **The git page's panels reach a narrow page.** Below about 680 px the
  page used to hide the commits and files panels and grey the header's
  panel button, leaving no way to pick another commit or file without
  widening it. It now shows the diff and the panels one at a time, like
  the editor's narrow mode: the button, now first in the header's row and
  a back arrow on a narrow page, swaps the panels in for the diff
  (*Back to the diff* swaps them out), and a row picked, `Ctrl+1` / `2`
  / `3`, a `/` filter escaped or an agent's `show_diff` drop back to the
  diff.
- **Resolve every conflict at once.** While a rebase, merge, cherry-pick,
  revert or `git am` is stopped on conflicts, the git page's action row
  offers a **Resolve all conflicts** menu with the conflict rows' own two
  items — *Resolve with ours (HEAD)* / *Resolve with theirs (the pick)*,
  turned around in a rebase — that asks once for every unmerged file
  (what the sides mean, which files the pick removes) and resolves them
  one after the other.
- **The git page's files list has a context menu on the working tree.**
  Right-click an unstaged row for *Stage file* and *Discard file…*, a
  staged row for *Unstage file* — whichever side the page has loaded —
  and a row under **CONFLICTS** for *Stage file*, **Resolve with ours**
  and **Resolve with theirs**. The resolutions ask first, and the question
  spells out what ours and theirs are for the operation that stopped
  (`HEAD` against the merge, pick or revert; turned around in a rebase,
  where theirs is your own commit) and says when the side you picked has
  no version of the file, so the resolution removes it. Every row, on any
  load, also offers *Open in editor* and an **Open In…** submenu of the
  *Footer apps* that take a file.

### v0.1.3 — 2026-09-08

- **A hunk that only moved keeps its widget, its selection and its notes.**
  The git page matched hunks across a reload by their line numbers as
  well as their lines, so staging or discarding a range out of an early
  hunk, or an edit above that added or removed lines, made every later
  hunk look new — rebuilt, its line selection, its note cards and its
  highlights gone though nothing in it had changed. A hunk is now matched
  by its lines alone (context lines included; two hunks with the same
  lines in one file are told apart by their order): a hunk whose numbers
  shifted keeps its widget, re-words its header and gutters, and its
  notes and highlights follow it, their line numbers moved with the
  lines they sit on. If one of two identical hunks changes, the marks on
  both are dropped rather than one landing on the wrong twin.
- **A finished run is counted off the transcript.** The CLI repaints part
  of its idle screen every so often after a turn, and each repaint read as
  output landed as another finish: the row flagged again, the pull requests
  re-asked, and with *Announce finished runs* on, another notification and
  chime minutes after the real one. A finish now counts only when the
  session's transcript has moved since the last one that counted — the CLI
  records every turn's end there before it clears its progress report — and
  an edge that finds it unchanged is held a few seconds for the record to be
  parsed, then dropped. A standing flag that a repaint's two-second busy
  blip hid and showed again no longer announces itself either.
- **Continue or abort a half-finished operation from the git page.** With
  the working tree loaded and a rebase, merge, cherry-pick, revert or
  `git am` stopped, a bar over the diff names it, counts the unmerged
  files and offers *Continue* (`git <op> --continue`, no editor: the
  step's message stands) and *Abort…* (a confirm, then `--abort`). It
  follows the repository — an operation started in the terminal shows
  within a tick, a resolution re-words the hint — and a refused continue
  toasts git's own words.
- **Conflicts have a section of their own, and a diff.** A stopped
  rebase, merge, cherry-pick or revert's unmerged files were missing from
  the files list until a staged file was clicked, and a click on one then
  showed nothing: git writes them as a combined diff the page left out.
  They are now listed under **Conflicts**, above *Unstaged*, the moment
  the operation stops, and on the unstaged load each shows as the
  working tree against our side — the conflict markers painted in
  orange, the header badged *conflict*. The hunk buttons stay away (a
  partial patch cannot apply to an unmerged path) and the file header
  offers *Stage file* alone, which marks the file resolved once the
  markers are gone.
- **Screenshots in a PR body's table show as pictures.** A table cell
  that is nothing but images — the before/after pair most PR descriptions
  carry, one `<img>` per column — rendered as an alt-text link, since the
  grid took labels alone. Such a cell is now the picture, and a table
  holding one fits the panel's width instead of scrolling sideways: the
  pictures shrink to share it, never wider than their `width=` asks, so
  the pair sits side by side however narrow the panel. A table wider than
  three columns, or a cell of more than three images, keeps the links.
- **Revert a commit from the commits list.** A commit row's right-click
  menu gains *Revert…*, which asks whether to commit the revert (`git
  revert --no-edit`) or to revert into the working tree alone (`git
  revert --no-commit`, the reverse change left staged with nothing
  committed, git's half-finished-revert state cleared so Commit still
  works), or to cancel. A revert stopped by conflicts toasts the
  `--continue` / `--abort` way out. The item is offered whatever the
  page is showing, a loaded commit included.
- **The working tree row tops the commits list.** It sat under the current
  branch's header as one of its rows; it now stands above every header in
  a row of its own, outside any fold. With the default branch checked out
  the list no longer names it twice — a `main` header over an empty
  `main..HEAD` above the default group's own `main` header — the default
  group stands alone under the working tree row.
- **The files list reads like the diff view.** A file row's `+n` and
  `−n` counts wear the diff view's green and red, matching the file
  headers over the hunks. The files filter box gains a margin, so the
  divider between the commits and files lists stays visible and grabbable
  instead of hiding against the entry's edge.
- **The PR page's headings sit nearer GitHub's size.** `##` drops from
  140% to 128% of the reading size and `###` from 120% to 112%, so a
  description's sections read as sections rather than banners. A commit's
  message card on the git page follows, sharing the renderer.
- **Files in the diff view stand apart.** A file boundary and a hunk
  boundary in the git page's scroll looked alike at a glance. Each file
  card now wears a border and the cards sit 16 px apart, twice what they
  were, so the eye finds the next file without reading the header.
- **`start_session` takes an effort level.** The session tool's new
  `effort` argument sets the sibling's `--effort` (`low` … `max`); left
  out, the sibling answers at the effort its caller is answering at right
  now, `/effort` switches included, the way it already inherits the model.
- **The usage panel says what went wrong.** A fetch the usage endpoint
  refused showed a bare "Usage unavailable" and sat there until the next
  poll. The panel now shows the endpoint's answer — `HTTP 429: Rate
  limited. Please try again later.` — and tries again a minute later
  instead of waiting out a whole interval. Polls come every 10 minutes
  rather than 5, and any fetch, the refresh button's included, restarts
  that clock.
- **The selected session's bell flashes its terminal.** A terminal bell
  from the session you are looking at was the desktop's beep plus a
  400ms tint of the header bar and a sidebar row that is already the
  accent colour — a ping with no visible source. The ringing session's
  terminal now flashes too, for every bell, selected or not; the
  selected session's bell still posts no notification.
- **A commit's message shows over its diff.** Loading a commit in the
  git page put its subject in the breadcrumb and nothing else. The page
  now puts a card over the diff — subject, author, age, the short sha
  linked to GitHub — with the body rendered as markdown, waiting whole
  behind *Show more*: folded, the card is the subject and the byline
  alone, and once the body is out *Show less* sits above its scroller
  rather than scrolling away with it.
- **A files-list click shows one file's diff.** Clicking a file in the
  git page's files list scrolled the whole stream to its section; it now
  shows that file's diff alone, and `]` / `.` walk on into the next file.
  Clicking the section heading (**FILES**, or the live **UNSTAGED** /
  **STAGED**) shows the whole list of diffs again.
- **PR bodies render as GitHub-flavored markdown.** The PR page's
  description, comments, reviews and review threads are parsed by
  markdown-it-py (its `gfm-like` preset — a new dependency, from the
  distro like everything else: `python3-markdown-it` and
  `python3-linkify-it` on Ubuntu, `python3-markdown-it-py` and
  `python3-linkify-it-py` on Fedora, `python-markdown-it-py` and
  `python-linkify-it-py` on Arch) into blocks Collins draws itself, where
  one label used to carry a whole body. The folded description still
  opens with its first paragraph — or the first items of a list, the
  first rows of a table — and without the parser installed the page falls
  back to the previous renderer.
  - **Text.** Headings in three sizes; nested lists laid out
    structurally, ☐ / ☑ task lists, ordered lists counting from their
    first number; block quotes behind a bar; horizontal rules;
    reference-style links; bare `https://` and `www.` URLs linked the way
    GitHub links them; `<kbd>`, `<sub>`, `<sup>` and `<br>` honoured,
    every other HTML tag shown escaped.
  - **Tables** as grids: the header row bold, each column aligned as its
    delimiter row asks, cells selectable, a wide table scrolling sideways
    within its own band rather than widening the page; past 50 rows or 8
    columns, that much and a dim link to the rest on GitHub.
  - **Code** in a read-only source view highlighted for the fence's
    language (`python`, `bash`, `json`, `diff`… and any name GtkSourceView
    knows), in the editor's style scheme like the Files view's diffs, a
    long line scrolling sideways within the block. A right-click copies
    the whole block; one past 20 000 characters shows that much and a
    link to the rest.
  - **References.** `#123`, `owner/repo#123`, `@user` and commit hashes
    link into the PR's own repository as on GitHub, and a relative link
    (`[guide](docs/guide.md)`) opens the file at the PR's head commit —
    never inside a code span or a link the author wrote.
  - **`<details>`** as an expander wearing its summary, collapsed unless
    the tag says `open`, its contents built the first time it opens; an
    unclosed one stays text rather than swallowing the body. **Alerts**
    (`> [!NOTE]` and kin) are quotes under GitHub's own icon and title
    for the kind, bar and title in its color.
  - **Images** in place as before; a linked image (`[![alt](img)](url)`)
    is the picture, not a link.
- **Archiving a session reads its notifications.** A session's message
  and bell rows stayed unread in the history after the session was
  archived, so the bell and the badge kept counting a session with
  nowhere left to click. Archiving now marks the session's rows read and
  takes down its card, alongside the sidebar flag and desktop
  notification it already cleared.
- **Desktop notifications make a sound.** A `notify_user` message, a bell
  or an update announced while no Collins window is focused was silent:
  the sound only ever played beside an in-app card, on the theory that the
  desktop sounds its own notifications — and GNOME doesn't, for a
  notification sent the way Collins sends them. The notification sound now
  plays beside the desktop notification too, and the desktop's own
  event-sounds switch still mutes it.
- **A git page beside the session, drawn by Collins itself.** `F6`, the
  footer's git button (beside the terminal and editor toggles, greyed
  outside a repository), or a click on the footer's ⎇ branch label, opens
  a diff next to the agent's terminal showing the working tree, the
  index, a commit or the branch against its parent; `Ctrl+1` / `Ctrl+2` /
  `Ctrl+3` jump to the unstaged, staged and whole-branch diffs. It needs
  `git` alone. The diff is
  a card per file (renames, new, deleted, untracked, binary, too-large
  and mode changes named), a syntax-highlighted view per hunk in the
  editor's style scheme and font, split (row-aligned, wrap included) or
  stacked, word-level emphasis, foldable gaps with *▲ 20* / *▼ 20* /
  *all*, before/after pictures for images, a pinned file header, a find
  bar (`Ctrl+F`, *n of m* across hunks), a files filter (`/`) that
  narrows the list and the diff together, and navigation keys — `]` `[`
  `.` `,` `j` `k` `}` `{` `z` `0` `1` `2` `l` `w` `r` `e` `q` `?` — bound
  page-locally in the new *Git page* group of Keyboard Bindings (which
  `?` opens on that group), never reaching the agent's terminal. Edits
  reload through file monitors within half a second — an edit that only
  rewrites an already-changed line included — an untouched hunk keeping
  its widget and the keyboard, the scroll its place; the page also
  reloads by itself when the index or `HEAD` moves, and each session
  remembers whether it was open and what it showed. The branch label's
  copy moved to a right-click.
- **The git page's commits and files panels.** A sidebar to the left of
  the diff: the **commits list** (the current branch with its *working
  tree* row and `↑` unpushed marks, then **every branch of the stack
  under it** — git's word on what stacks on what: each local branch on
  the current one's history since the trunk, nearest first, the nearest
  being the parent the *vs* diff is measured against — then the default
  branch's latest page with *load more…*; a click loads that commit or
  branch, a stack branch's header that branch against the one below it,
  and the `▸` mark follows what the page has loaded; a caret on each
  branch header folds its commits away; branches on one commit share a
  header, slash-separated, and ellipsized rows carry a tooltip; a branch created,
  deleted or moved re-reads the stack on the next tick), the **files
  list** (the diff's files with their counts on the live side of the
  working tree, the other side off `git status`, one flat list for any
  other load, every row with the editor's file-type icon; the row the
  view is on highlighted, a click reveals the file or loads the other
  side first), and an **action row** — *Stage
  all*, *Unstage all*, *Commit…*, *Commit with body…* and *Fix up…* are
  native dialogs and `git` calls, their outcomes toasts in the page, the
  diff reloaded on the spot. The header's panel button folds the sidebar
  (remembered with the page), and it folds by itself below about 680 px.
  A three-dot range between two branches is a load of the page's own
  (refreshed, remembered, restored).
- **The git page stages, unstages, discards and reverts in the diff.**
  Every file header carries *Stage file* · *Discard file* (on the index
  *Unstage file*; on a commit, the branch or a range *Revert file*),
  every hunk header *Stage hunk* · *Discard hunk* — and a **line
  selection** (drag in the text or on the line numbers, `Shift`+arrows;
  whole lines, one hunk at a time, `Esc` clears) turns the hunk's
  buttons into *Stage lines* / *Discard lines* / *Revert lines*,
  SourceTree's placement with Sublime Merge's words. `x` / `X` / `D`
  press the same from the keyboard (the *Git page* group of Keyboard
  Bindings), a right-click on a hunk offers them with *Copy*, *Open in
  editor* and *Expand context*, and the pinned file header carries the
  file's. Every action re-reads the file's patch from git first and
  refuses — with a word, not half done — a binary, a file too large, a
  rename or a new / deleted file by hunk, and a file that changed since
  the view loaded (which reloads); a discard confirms first (an
  untracked file's moves it to the trash, never an unlink; a deleted
  file's restores it), a revert does not — its result is unstaged, in
  the diff, a discard away — and retries three-way when the context has
  moved, saying so. The outcome is a toast, the view reloads by key, and
  a selection survives with its hunk. A right-click on a row of the
  files list on a commit, the branch or a range offers *Revert file*,
  the same reverse apply.
- **Notes on the diff.** `c` (or the hunk menu's *Add note*) opens a
  card under the focused hunk, anchored to the cursor line: a text box
  where `Ctrl+Enter` saves (the first line the summary, the rest the
  rationale) and `Esc` cancels, the diff's other letters typing into it
  meanwhile. Cards say who wrote them — *You*, or *Agent* with the
  author — and the line they sit on, a glyph marks that line in the
  gutter, `}` / `{` walk the annotated hunks, `E` re-opens your first
  note on the hunk, *Edit* / *Delete* sit on the card, and `a` (or the
  header menu's *Agent notes* check) folds the agent's cards away. Notes
  live in the page for the tab's life (nothing is written to disk) and
  survive a reload on any hunk the edit left alone (one whose line
  numbers shifted counts as changed).
- **`show_diff`, a session tool for the git page.** The agent can put a
  change on your screen: `show_diff(what, file?, line?, side?, hunk?)` —
  *what* being `"unstaged"`, `"staged"`, `"branch"` or a commit ref —
  opens the session's git page on that diff (revealed, never focused) and reveals the file in it
  — at a line on either side, or at a hunk by number; a line no hunk
  carries lands on the nearest hunk, and the reply says so, naming the
  file's hunk count and the hunk the view landed on. Its switch sits
  with the other tools' under Preferences → *Built-in MCP tools*.
- **The agent reads and annotates the git page.** Four more session
  tools, each with its own switch: `diff_context` reads back what the
  page shows — the diff loaded, the file and hunk you are on and the
  lines you have selected, every file's hunks with their line ranges,
  and on request the patches (capped at 200 kB) and the notes — so
  "this hunk" means the same thing to you and the agent;
  `annotate_diff` lands note cards under hunks (an *Agent* card with the
  author, anchored to a line or a hunk; a batch with one bad address
  lands nothing and the reply names it); `highlight_diff` marks
  character ranges of lines in six tones; `clear_diff_marks` takes the
  agent's marks off the page, everywhere or from one file, your own
  notes kept unless it asks. Nothing is written to disk, and none of
  them takes your keyboard.
- **Preferences → Git.** A group for the git page: the diff's layout
  (automatic / split / stacked), line numbers, wrapping and changed-word
  emphasis, whether working-tree reviews show untracked files, how many
  commits each group of the commits panel shows per *load more…*, and a
  default parent branch — the branch a session's diffs are measured
  against when git shows no branch under `HEAD` and no attached pull
  request names one. Every one of them reaches a page already open; the
  diff's colours and font follow the editor's.
- **The status icon's glass empties when there's nothing to do.** The drink
  now stands for something waiting: the glass holds the coral pour while
  anything is unread, pours the barber pole while any session works, and
  stands empty when nothing is running and nothing is waiting — so a glance
  at the top bar says "all clear" without a badge to read. Open sessions
  that are simply idle don't fill it; the tooltip and the menu still count
  them.
- **Releases now include an `.rpm` download.** Each GitHub release attaches
  a binary noarch RPM next to the `.deb` — built from the same spec the
  COPR publishes, for installing directly on an RPM-based distro without
  enabling the `episode6/stable` COPR (which remains the maintained,
  self-updating channel on Fedora and RHEL 10).
- **Collins has a proper app page in GNOME Software.** The AppStream
  metadata Collins ships now carries a screenshot with a caption and the
  app icon's own light and dark accent colors, so software centers render
  a real page for the installed app instead of a bare name and summary —
  and every package build validates it. The summary, and the launcher's
  description and keywords, are translated into every language Collins
  speaks.
- **The new-chat effort picker reads the model's own default.** The CLI
  keeps an effort level per model (`/effort` saves it under
  `modelSettings` in `settings.json`, leaving any older top-level
  `effortLevel` standing), and the new-chat screen's effort picker was
  reading only the top-level key — so a default of *medium* set on the
  current model still showed as *High*. It now opens on the level the CLI
  would run the launch's model at, and picking a different model swaps
  the effort along with it: an effort chosen for the last model is let
  go, and the picker reads the new model's default.
- **A model or effort switch shows up as soon as it takes.** Picking a
  model or an effort level from the footer or the composer's pickers —
  floating over the terminal or docked below it — posted the right
  `/model` or `/effort`, but the button and the mark in its menu kept
  the old value until the session's next reply, which could be a long
  wait for a switch made between prompts. Collins now reads the CLI's
  own confirmation of the switch off the transcript, so the footer chip
  and both pickers move within a poll of the command running. A model
  chosen in the CLI's own `/model` picker still waits for the next
  reply, since the CLI prints its name rather than its id.
- **Archived sessions can delete themselves.** Preferences → *Session
  behavior* → *Delete archived sessions after*: a number and a unit (days,
  weeks, months, years; 0, the default, keeps them forever). Once a day,
  every session archived at least that long ago has its transcript moved to
  the system trash, the way *Delete archived sessions…* does by hand. The
  clock runs from the archive (restoring resets it; sessions archived
  before the setting existed start theirs at the upgrade), a running
  session waits for tomorrow, and a project emptied out stays in the
  sidebar as a header.
- **Archiving a session in a git worktree offers to trash the
  worktree.** The archive starts with a dialog asking *Keep Worktree*
  or *Trash Worktree* — or *Cancel*, which archives nothing. Either
  answer archives the session; the move waits until it has stopped
  (right away for a session with no tab, after the tab's exit for one
  that had a tab). The worktree goes to the system trash whole,
  uncommitted changes and all, and the archive's Undo brings it back
  with the session — git's registration and the branch stay put
  meanwhile, so the restored directory is a working worktree again the
  moment it is back (and is registered afresh if git pruned it in
  between). Preferences → *When archiving a session in a git worktree*
  makes the answer *Always Trash* or *Never Trash* instead, with no
  dialog. Nothing is asked about a worktree the session left, one the
  CLI already reaped, one still in use by another tab or a background
  agent, or for bulk archives.
- **Fewer "finished" notifications for runs still going.** Recent CLI
  versions clear the terminal progress hint for a beat between tool
  calls — the model's stream has ended, the next tool isn't marked in
  progress yet, a hook runs in the gap — and Collins took every clear as
  the run ending: an unread flag, a PR refresh and a finished
  notification landed mid-turn. A clear now waits three seconds before
  it counts, and a busy hint inside that window takes it back. The
  sidebar's pole stays up through the wait, and a real finish announces
  itself three seconds later than before.
- **A run the CLI calls busy is not finished by two quiet seconds.** The
  progress hint's long idle window was being cut down by every terminal
  repaint to the two-second window inferred poles use, so a tab that
  went two seconds without a repaint — Collins's own main loop stalled
  that long, say — was flagged unread and announced as finished, with
  no grace, while the CLI still reported itself working; with the flag
  then standing, every such beat announced again. While the hint reads
  busy, repaints keep the run on the hint's window: the CLI's own clear
  ends it (through the three-second grace), and silence alone only
  after a full minute, the case of a CLI killed too abruptly to clear.
  An armed clear also can't be undercut by a repaint inside its grace.
  `COLLINS_LOG=DEBUG` now logs every progress hint reading and every
  finish the tracker lands or disarms, with the reason.
- **A first prompt attaches only the pull requests it links.** Reading
  a new session's first prompt for PRs used the same grammar session
  titling does, so "open PR 0 of the port" and "PR 1 (base: main),
  PR 2 (base: PR 1's branch)" put the repository's real pull requests
  0, 1 and 2 — somebody else's, years old — on sessions that were about
  to *open* those PRs. Now only a full `/pull/` URL in the prompt
  attaches; "PR 12" and `owner/repo#12` are left to the `attach_pr`
  tool and the transcript. Titling still reads all three forms. The
  Preferences switch is now **Attach pull requests linked in prompts**.
- **Claude's own session names are followed by default.** The *Follow
  Claude's own session names* preference now starts on, so the sidebar
  adopts the titles the CLI writes into each transcript (`/rename`
  included) as they land. Installs that have already saved their
  preferences keep whatever the switch was set to.
- **Caffeine Mode arms itself at launch.** *Turn on at launch* now
  defaults to on with the *Until idle* timer, so a fresh install keeps the
  computer awake exactly while a session is working and dozes after. *Keep
  screen on* defaults to off: the computer stays up, the screen may blank.
  Both are preferences; installs that have saved theirs keep them.
- **A new pull request opens its page by itself.** *Open new pull
  requests automatically* now defaults to on: the moment a session picks
  up a PR, its page opens beside the session, once per PR. As before, a
  page closed again stays closed, and the preference turns it off.
- **The *Composer in new sessions* preference is gone.** The new-chat
  screen writes every first prompt in its own composer, which is what the
  setting was for; a saved value is dropped on load.
- **A PR page's tab wears the PR's mark.** The tab used to carry a plain
  grey pull-request glyph; it now shows the same mark the footer chip and
  the page header do — the state's color, with the status badge on its
  corner — and follows the status as it moves and the theme as it flips.
- **Fixes** — a pull request description or comment with italics closing
  inside bold (`**strong *soft***`) rendered as nothing on the PR page;
  it now renders, and any body the markdown pass can't nest shows as plain
  text instead of a blank.

### v0.1.2 — 2026-08-30

- **The editor shows one column when it's narrow.** An editor column
  dragged to 500 px or narrower shows the file tree and the open file one
  at a time instead of squeezing both: picking a file shows it, a back
  button beside the tabs returns to the tree, and closing the last tab
  returns there on its own. Widen the column and both come back side by
  side, the tree at the width you left it. The threshold is *Single column
  when narrow* in Preferences → *Editor* (0 keeps the two columns at any
  width).
- **More notification sounds to choose from.** The *Sound* picker in
  Preferences → *Notifications* names the desktop theme's other sounds —
  *Bell*, *Complete*, *Message*, *Information*, resolved from the desktop's
  own theme the way *Default* is — and five short chimes Collins now
  ships, so the choice is the same on every desktop: *Zen*, *Soft* and
  *Glass* from UI SFX, *Confirmation* and *Pluck* from Kenney's Interface
  Sounds, all public domain (CC0). *Default*, *None* and *Custom…* are as
  before.
- **The notification card can be pinned light or dark.** A *Card theme*
  row in Preferences → *Notifications* — *Follow app*, *Light*, *Dark* —
  pins the in-app card's colors whatever theme the app wears, so a dark
  card over a light window can read the way a desktop notification does.
  Only the in-app card changes; desktop notifications stay the desktop's.
- **Collins tells you when a newer Collins is out.** Once a day the app
  asks GitHub for the latest release — through your `gh` login when it
  has one, anonymously over the public API otherwise — and when that
  release is newer than the one running, says so once: a card and the
  sound in Collins, a desktop notification away from it, and a row in the
  notification history either way, titled with the version. Clicking any
  of them opens the release page in your browser. The same release is
  never announced twice, and the launch that installed it retires the
  row. *Check for updates* in Preferences → *General* (on by default)
  turns the check off.
- **The new-chat pickers pre-select the CLI's default.** The model and
  effort menus on the new-chat screen no longer head their lists with a
  *Default (…)* row: the model the CLI's settings resolve to (`model` in
  `~/.claude/settings.json`, `ANTHROPIC_MODEL`; an `opus` alias marks the
  newest Opus in the catalog) and the `effortLevel` they name are marked
  on the lists themselves, and the buttons read their names. Nothing is
  passed on launch until something is picked, as before; with no default
  set, the button reads a bare *Default* and no row is marked.
- **The Advanced new-session dialog is gone.** Its *New … session
  (advanced)…* entry left the New Session menu along with the dialog it
  opened: the model and effort it offered are picked on the new-chat
  screen now, and a permission mode or an extra directory (`--add-dir`)
  is a `claude` flag to type in the tab's terminal. *Continue last …
  session…* stays.
- **An effort picker beside the model picker.** The composer's Send row
  and the new-chat screen's both carry a second menu for the CLI's effort
  level (*Low* to *Max*, the `--effort` / `/effort` dial); the footer's
  model chip has the level beside it, and a click on either opens the same
  menu. On a running session the chip and the button read the level the
  transcript last answered at, and a pick posts `/effort` the way the model
  menu posts `/model`; on the new-chat screen the pick is the launch's
  `--effort`, opening on the `effortLevel` that `/effort` saves to the
  CLI's settings (`CLAUDE_CODE_EFFORT_LEVEL` outranking it), and it is
  kept with the draft like the model pick. The levels on offer
  are the ones the model in question takes, as the Models API reports
  them, so a level the CLI would refuse (*Extra high* on Opus 4.6, any on
  Haiku 4.5) is greyed out rather than sent. The screen's worktree
  checkbox reads *New git worktree* now, to make room.
- **Session titles are generated at low effort.** The headless `claude -p`
  that names a new session passes `--effort low`: a five-word summary
  gains nothing from thinking, and the pin keeps an `/effort xhigh` saved
  in your settings from being spent on every title.
- **In-app notifications: a card, a bell, and a history.** A session that
  speaks up from a tab you aren't looking at — a `notify_user` message or
  a terminal bell — now shows a **card** at the window's top right and
  plays the notification sound while Collins is focused; the desktop
  notification of old now covers the times no Collins window is active,
  and the tab on screen still gets nothing but its flash. Cards stack
  three deep, wait while the pointer is over them, and click through to
  their session; the × takes down just the card. A **bell** in the header
  bar wears the same unread count as the tray icon and the dock badge,
  and clicking it — or `Ctrl+Shift+B` — opens the **notification
  history**: a sheet sliding in from the right edge, every notification
  newest first under *Unread* and *Earlier*, each row wearing its
  project's icon, its kind's mark and its age, with a bell rung again
  coalescing onto its row. A click goes to the session and marks the row
  read (clearing the matching desktop notification with it), right-click
  offers *Mark read* and *Remove*, and *Mark all read* / *Clear* sit in
  the sheet's header; the history survives restarts, capped at 200 rows
  and two weeks. Finished runs land there as rows too — the sidebar's
  green pulses, counted — and **Announce finished runs** (off by default)
  sends them out as cards, the sound, and desktop notifications like the
  rest. Preferences gains a **Notifications** group for all of it: the
  in-app switch, the *Sound* picker, *Bells from other sessions*, and the
  announce switch. The `notify_user` tool's reply now tells the agent
  which of the three the user got — a card, a desktop notification, or
  nothing because they were already looking. The sound plays through
  GStreamer (`gir1.2-gstreamer-1.0`, a Recommends on every package);
  without it, the desktop's beep stands in.
- **The status icon shows when agents are working.** While any session is
  busy, the drink in the panel icon's glass turns into the sidebar's blue
  barber pole — the busy row's guide line, standing still — and the coral
  pour comes back the moment the last run stops. One change of picture per
  transition, not an animation: the tray protocol has none, and each frame
  would cost the desktop a D-Bus round trip.
- **The new-chat screen starts empty sessions again.** With nothing in
  its box, the screen's Send button reads *Empty Session*; pressing it — or
  Enter (`Ctrl+Enter`, if that is your send key) — launches the agent with
  no prompt, waiting at its own input box the way a session opened before
  the screen arrived. An empty Send used to do nothing.
- **The composer always picks up at the end.** Every way into the composer
  now appends and leaves the cursor at the end of the box: the prompt cut
  out of the CLI's input box on open lands after a restored draft instead
  of above it, and a keystroke typed at the terminal continues the box
  wherever a docked composer's cursor was left. Before, the cut went in at
  the top with the cursor between it and the draft.
- **Paste an image into the composer.** An image on the clipboard — a
  screenshot tool's copy, a browser's *Copy image* — pasted into the
  composer (floating, docked, or on the new-chat screen) lands the way a
  dropped one does: saved as a PNG under `~/.cache/collins/dropped-images/`
  (a `paste-…` file beside the `drop-…` ones, pruned after a week), its
  mention typed at the cursor, a thumbnail in the strip. GTK's text box
  pastes text and nothing else, so an image used to paste nothing at all.
  Files copied in a file manager paste as their mentions too; plain text
  pastes as it always did.
- **Collins is on Fedora.** `sudo dnf copr enable episode6/stable && sudo dnf
  install collins` — the `episode6/stable` COPR builds every release for
  every current Fedora (new ones join as Fedora branches them) and for RHEL
  10 and its rebuilds, and upgrades with the rest of the system, the way the
  PPA does on Ubuntu. The RPM (`packaging/fedora/collins.spec`) carries the
  same GTK 4.10 / libadwaita 1.5 floors as the `.deb`, with libspelling as a
  weak dependency; every PR builds and installs it in a Fedora container,
  and a tag uploads the SRPM and waits for every chroot to go green. A
  Fedora install that came from PyPI or a checkout sees *Add the Fedora
  COPR…* in the sidebar's ☰ menu until the repository is configured — the
  Ubuntu PPA item's twin, with the same run-it-here dialog (not on the
  image-based variants, Silverblue and friends, where the command it
  offers wouldn't install anything).
- **Checkout the default branch from the project row** — next to *Git
  pull* in a project's right-click menu, *Checkout main* (or whatever the
  remote calls its trunk) switches the project folder back to it. Live
  only while some other branch is checked out; git's own refusal (local
  changes, the branch in another worktree) lands in an error dialog.
- **The headless runs carry none of your skills, MCP servers, or tools.**
  Session titling, icon generation, and the login repair each run a
  `claude -p`, and each used to load what an interactive session does — the
  built-in tool set, your skills, every MCP server in `~/.claude.json` —
  into a prompt that wants five words back. They now pass
  `--strict-mcp-config --tools ""`: on CLI 2.1.251 a one-line prompt on
  Haiku went from about 23k input tokens to 8k. The *Token use* description
  (in Preferences and the welcome dialog) and the guide say so. `--bare`
  would trim the global `CLAUDE.md` too, but drops the OAuth login the
  repair exists to renew, so it stays off.
- **A welcome dialog that says what spends tokens.** The first launch of a
  fresh install — and, once, of every install that predates this release —
  opens on a **Before you start** dialog: the *Token use* rows and the
  *Built-in MCP tools* switches, the same ones Preferences shows, so what
  runs Claude on your behalf is disclosed before the first of those runs
  happens, with the switch for each right there. Toggles write at once;
  Continue (or Escape) records the dialog as seen, and the expired-login
  repair now waits until it has been — the launch check and the usage
  panel's own ask alike. Its first group is the CLI: a row
  naming the `claude` in use, or — on a launch that can't find one — the
  path ask that used to be a dialog of its own, prefilled, with its live
  verdict, Browse and Quit, and no way past it until the path validates.
- **A Token use group in Preferences, with a login-renew switch.** The
  settings that run Claude on your behalf now sit together, directly
  under General: the *Session title model* and *Icon generation model*
  pickers (moved from Session behavior and General), a new **Auto-renew
  the Claude login** switch (on by default) for the throwaway `claude -p`
  that repairs an expired login at launch or after a refused usage poll —
  off, the usage panel says the login expired and leaves running
  `claude` to you — and the *Model list* row, whose subtitle now says it
  is free. The group's description says what the rows have in common:
  each runs a headless `claude -p` from a scratch directory, against your
  subscription's limits, without a prompt from you. *Built-in MCP tools*
  moves up from the bottom of the page to follow it, and its description
  now discloses that every enabled tool's definition rides in each
  session's context, that `read_terminal` sends the panel's text into the
  conversation, and that a session `start_session` starts is titled like
  any other. Search finds every moved row where it was ("oauth",
  "auto-generate", "quota"…).
- **The model pickers gain a None option.** *Session title model* and *Icon
  generation model* both list **None** first, ahead of the automatic default
  and the catalog. For titles it replaces the *Auto-generate session titles*
  switch (an install that had it off comes up with None): under None new
  sessions keep the free local title — the first words of their prompt —
  and nothing goes to a model, while right-click → *Regenerate name* stays
  available and runs on the automatic default; the menu item now names the
  model it will run, *Regenerate name (Haiku 4.5)*. For icons None is the
  new default: the Generate Icon dialog no longer runs the moment it opens
  but waits for a model to be picked from its drop-down (*Choose a model…*)
  and **Generate** clicked; with a model set it generates on open, as
  before.
- **A big draft survives the composer's round trip.** Closing the floating
  composer typed its draft back into the agent's input box as one chunk,
  and past a few lines the CLI folded that into a `[Pasted text #1 +12
  lines]` stand-in — which the next open then cut into the composer in
  place of the draft, gone for good once the stand-in was erased. The
  draft now goes back as a series of pastes each small enough to show in
  full, so the box holds every line of it; should the CLI fold one anyway,
  Collins notes which stand-in holds which piece and puts the piece itself
  back in the composer. A stand-in Collins didn't make — a paste of your
  own, an image — is one it can't read, so the composer refuses to open
  over it rather than cut it.
- **A folded PR description shows the start of its first paragraph.** The
  collapsed description keeps whole lines until its character budget runs
  out, and the line that would overrun the budget used to be dropped
  entirely — so a description in the usual `## Why` shape, a heading and
  then one long paragraph, folded to nothing but the heading and an
  ellipsis. That line is now cut to the room left instead, at a word
  boundary and never through a link, code span or URL, so the preview reads
  as the opening of the description it stands for.
- **The tab bar is hidden by default.** The sidebar is where sessions are
  switched, and the window title names the active one, so the row of tabs
  under the header was chrome most windows never needed; the header's
  toggle shows it again, and a window that had it showing keeps it. The
  docs' screenshots are recaptured against the app as it is now — the
  new-chat screen, project icons, PR marks — and the new-chat screen gets
  a picture of its own.
- **A PR page refresh only touches what changed.** Every refresh — the
  Refresh button, the page coming back into view, a check finishing, a
  run ending — used to rebuild the whole page from the new reply, which
  reset the scroll, closed the description's and the checks list's *Show
  more*, collapsed every diff you had expanded and dropped the keyboard
  wherever GTK saw fit, usually while you were reading. The page now
  patches itself instead: cards, check rows, file sections and list rows
  are keyed, and one the reply describes as it did last time is left
  exactly as you had it; a check going green swaps that one row, a new
  comment lands at the end of the timeline, a reply on a file lands under
  that file's diff without rebuilding the diff, and the scroll stays
  anchored on whatever was in view. An edited description or a checks
  list grown past the fold does get rebuilt, open if you had it open.
- **An expired Claude login repairs itself.** The usage panel and the
  model pickers ride the OAuth token the `claude` CLI stores, and only the
  CLI can refresh it — so when the token is found dead, at launch or when
  a usage poll under a running app comes back refused (the app outlived
  its token, or the token was revoked server-side), Collins now runs one
  throwaway headless `claude -p` prompt in the background, then re-fetches
  the usage bars and, when a models query had already failed, the model
  catalog. Attempts are single-flight and cooled down — an hour, doubling
  with every consecutive failure up to a day — so a login no run can fix
  never turns into a subprocess-per-poll. Before, the panel
  sat on *Claude login expired — run claude to refresh* until you ran the
  CLI yourself.
- **New sessions open onto a new-chat screen.** The project's icon and
  name over the composer, with a *New git worktree* checkbox
  (seeded from the project's setting) at the left of the composer's Send
  row and a model picker at its right; the agent starts
  when the first prompt is sent, with that prompt as its first turn and
  the picked model as its `--model`. The picker opens on *Default*, named
  after the CLI's own default as its settings files resolve it (the
  `model` that `/model` saves to `~/.claude/settings.json`, a project's
  `.claude/settings.json`, `ANTHROPIC_MODEL`), and a pick is for that
  session only — the default is left alone. `Ctrl+J`'s terminal
  opens beside the screen as it would beside the console. A screen with
  text on it, or a terminal open beside it, is kept as a **draft**: closing
  the tab or quitting leaves a Draft row under the project in the sidebar,
  and clicking it brings the screen back — text, checkbox, model pick and
  terminal panel included; the row's trash button discards it, closing the open screen
  with it. When terminals were open beside a worktree launch, Collins
  offers to `cd` them into the worktree once it exists.
- **A click on a project header starts a session there.** From the title
  on, a click opens the new-chat screen for that project, the same as its
  + button; everything before the title — the strip holding the icon, full
  row height, the caret under the pointer — is what folds and unfolds the
  group now, and ←/→ on a focused header do the same from the keyboard.
  Favorites, with nowhere to start a session, still folds on a click
  anywhere.
- **Mark ready & merge, one right-click away.** A right-click on a draft
  PR's *Ready* button offers the stops past it: *Mark ready & merge* when
  the checks are green, *Mark ready & merge when checks pass* while they
  are pending or red, and — beside the immediate merge, when there is a
  session to put away — *Mark ready, merge & archive session*. A
  conflicting draft is offered no shortcut at all, exactly as an open
  conflicting PR is offered no merge.
- **The PR page's tabs link back to GitHub.** A right-click on
  *Conversation* or *Files* opens that view of the pull request on
  github.com in your browser — the escape hatch for whatever the native
  page doesn't render.
- **The PR page's Checks list folds instead of scrolling.** Past four
  checks the rest wait behind a "Show more" button, the same step the
  description takes, with the failing and pending rows kept on top. The
  little in-place scroller is gone.
- **No more busy pointer after bringing Collins back from the tray.** On
  GNOME, double-clicking the status icon (or picking Show Collins, a
  session, or New Window from its menu) left the shell's busy cursor up for
  fifteen seconds: the host hands over an activation token that doubles as a
  startup-notification sequence, and Collins was dropping it instead of
  raising the window with it. The window now comes up on that token.
- **The PR page no longer selects its description by itself.** A click on
  "Show more", in the description or on a thread's Reply, followed by any
  background re-read of the page, left the whole description highlighted —
  GTK re-placing the keyboard focus onto the first label of the rebuilt
  page, which selects itself on focus. A rebuild now parks the focus on the
  page's scroller first, and gives it back to the comment box or the reply
  editor being typed in, whose cursor a background refresh used to throw out.
  The other way in — switching to another tab and back after a click in the
  description — is closed too: GTK's select-a-label-on-focus is off across
  the app, so text is only ever selected by dragging over it.
- **A PR page opened behind another tab gets its full width.** A panel
  page that opens itself in a background tab — an agent attaching its
  pull request while you read another session — used to come up squeezed
  to its minimum width when that tab was next selected, however much room
  the terminal had to spare. The column now takes its proper size the
  moment the tab is first shown.
- **Project headers are centred.** The icon, title, count and + button of
  a sidebar group header sat a few pixels below the middle of the row —
  plainest under the pointer, where the row's highlight framed a + that
  rode low in it. The space that separates one group from the last row
  of the one above now sits outside the row instead of padding the top of
  it, so the row's contents are centred in its highlight.

### v0.1.1 — 2026-08-22

Collins is now installable from an apt repository:

```bash
sudo add-apt-repository ppa:episode6/stable
sudo apt install collins
```

The PPA covers **Ubuntu 24.04 (noble)** and **26.04 (resolute)**, and the
Ubuntu derivatives that share them — Linux Mint, Pop!_OS, elementary OS,
Zorin. Ubuntu 22.04 (jammy) is out of scope: it ships libadwaita 1.1 and GTK
4.6, and Collins uses APIs from libadwaita 1.5 and GTK 4.10.

**On Debian, keep using the `.deb`** from the releases page. A Launchpad PPA
can only ever serve Ubuntu, so the `.deb` is not a lesser fallback — it is the
channel for Debian and the rest of its family, and it stays. It adds no
apt source, so it does not update itself; watch the releases page. Debian 13
(trixie) and newer have everything Collins needs.

- **Every keyboard shortcut is rebindable.** The sidebar menu's new
  *Keyboard Bindings* dialog lists each of them, grouped; click a row and
  press the new chord and it is live in every window and tab at once.
  Backspace unbinds, a chord another action holds can be moved over, and
  each changed row — or all of them — resets to its default. The terminal's
  copy/paste/find/zoom keys and Shift+Enter are included, as are a few
  actions that ship without a key (search sessions, swap the panel's sides,
  focus the editor). Stored under `settings.keybindings` in `state.json`.
- **`Ctrl+Shift+F` no longer opens the sidebar search.** `Ctrl+K` (the
  quick switcher) is the keyboard way to reach a session; the sidebar's
  search button still works, and the chord is held back for a future
  session-content search. The `win.focus-search` action remains for custom
  keybindings.
- **Installs alongside agent-session-manager.** Collins' action icons are
  app-private artwork on generic names, and they were being written into the
  shared `hicolor` icon theme, where they collided with the copies upstream's
  package owns. They now live in `/usr/share/collins/icons`, which also stops
  them outranking the system's own icons for every other application.
- **The `.deb` declares what it actually needs.** It was missing
  `gir1.2-gtksource-5` and `gir1.2-spelling-1` entirely, so it could install on
  a machine without them and then exit on launch asking you to install them by
  hand. Both packages now also require libadwaita 1.5 and GTK 4.10, turning a
  crash on a too-old distribution into an apt refusal that says why.
- **Collins is on PyPI** as plain `collins` (`pipx install
  --system-site-packages collins`). The wheel carries the app's icons,
  `.desktop` launcher, and metainfo, and `collins --install-desktop` puts the
  launcher in the app grid.
- **The sidebar menu offers the PPA.** On Ubuntu (and its derivatives), a
  Collins that didn't come from `ppa:episode6/stable` — the GitHub `.deb`,
  PyPI, a checkout — shows *Add the Ubuntu PPA…* in the ☰ menu until the
  repository is configured. It shows the commands and runs them in a
  terminal of the current session, where `sudo` can ask for a password.
- **Close hides the window; sessions keep running.** The close dialog's
  third answer, *Keep Running (Hide Window)*, leaves every session exactly
  as it is with no window on screen; the status icon's *Show Collins
  (Hidden)*, a notification, or relaunching brings it back, and the *When
  quitting with running sessions* preference can make hiding the default.
  A first-time notice says where Collins went.
- **Session tools grow up** — `start_session` takes a `model`, and a spawned
  sibling inherits the caller's current **model and permission mode** by
  default (bypass mode never inherits — it caps to acceptEdits).
- **Generate Icon picks its model per run** — a drop-down in the dialog, so
  a more capable model can be tried for one project without changing the
  Preferences default.
- **Git pull from the project row** — a project's right-click menu pulls its
  checked-out branch, named on the item; git's summary lands as a toast.
- **`Ctrl+K` is the quick switcher** and `Ctrl+Shift+K` clears the terminal
  panel — the two swapped, so the jump-anywhere key is the easier chord.
- **The composer opens on typing by default** (still an opt-out), and
  **libspelling is optional** — without it the composer is a plain text box,
  everything else intact.
- **A composer draft is never lost.** Closing the composer types the draft
  back into the agent's input box, but when the agent has left the terminal
  there is nowhere safe to put it — that draft is now kept for the session
  and comes back the next time you open its composer, as long as the box is
  empty. Drafts are saved to disk with the rest of the session's state, so
  closing the tab or quitting Collins keeps them too — including the one
  still in an open composer when the window goes away.
- **A PR page opens wider when the room is free** — twice as wide as it
  can be squeezed (640px) whenever the terminal is already past its maximum
  width and the spare gutter covers it, or as much of that gutter as covers
  the page at all; never a pixel out of the terminal, and decided before the
  page's first fetch lands, so it doesn't resize under its own data.
- **Running checks are followed, not waited for.** While a PR you're
  looking at has checks in progress — or none yet, for the first minute
  after it was opened fresh off a push — Collins asks GitHub every ten
  seconds whether its head commit's check-runs changed — a conditional
  request that comes back as an empty, rate-limit-free `304` until one does
  — and fetches the full status the moment they do, instead of at the next
  minute mark.
  Marks, chips and the PR page itself all update on the spot (the page
  re-reads when it's on screen). Merged and closed PRs are now refetched
  every ten minutes rather than every one.
- **Preferences regrouped** — eighteen groups become ten, the CLI path
  alone under no heading at the top. **General** follows with language,
  Dark / Light Mode, status icon, tab drag handles, the sidebar's switches
  and the icon model; **Session
  behavior** gathers everything about how sessions start, get named, are
  archived and quit (with the title model beside the auto-title switch, and
  the polling and busy-tracking fallbacks at its tail); the **composer's**
  switches leave Terminal for a **Composer** group of their own; the three
  pull-request switches that lived under Session list join **Pull
  requests**; and **Session tools** is now **Built-in MCP tools**. Row
  names and settings are unchanged (two renames: the app's **Color scheme**
  is **Dark / Light Mode**, and **Show folder path** is **Show folder paths
  in sidebar**), so search finds everything where it was.
- **Ctrl+click finishes a wrapped link off the transcript.** A URL or file
  path the CLI broke across rows is stitched back together from the screen
  when the geometry is unambiguous; when it isn't — the CLI wrapped narrower
  than the terminal, or a link fills a row exactly — the click now asks the
  session's transcript, which has the link unwrapped, and opens it when the
  rows around the click spell that link out. Finished turns only; a link
  still streaming in keeps the screen-only behaviour.
- **The Files view shows a changed image as an image.** A PR page's file
  list used to say `Binary files differ` for a picture and print path data
  for an SVG; now `.png`, `.svg`, `.gif`, `.jpg`, `.webp` and friends render
  on a transparency checkerboard — before beside after for a modified file,
  a click opening the lightbox at full size — with an SVG's real patch kept
  under its preview. *Show embedded images* off restores the plain patch
  and downloads nothing.
- **The model list is cached for a day, and across restarts** — saved to
  `~/.cache/collins/models.json`, so the first picker of a run opens on real
  models instead of the CLI's aliases and a network wait. A failed query
  never evicts the last good list, and a *Model list* row in Preferences
  dates it and refreshes it on demand. A one-model answer is served but
  expires at once, so a cut-short page never sits in the pickers all day.
  The pickers also **group the catalog by family** — any newer,
  unrecognized tier first, then Fable, Opus, Sonnet, Haiku — so like sits
  with like.
- **The composer's spell-check menu aims at the word you clicked.**
  libspelling builds its corrections from the insertion cursor and GTK4's
  right-click never moved it, so the menu offered fixes for wherever the
  caret was parked — usually the end of what you just typed. The click now
  moves the cursor first, the way gspell did.
- **A notification comes down when what it says stops being true.** The
  first-hide notice is withdrawn when Collins is brought back by any route,
  and a `notify_user` banner goes away with its session's unread flag —
  so Ubuntu Dock's notification counter stops badging the launcher with a
  `1` nobody can find.
- **Fixes** — archiving a session clears its notification and unread count;
  the status icon's menu no longer draws a stray "Quit" on a separator; a
  click in the empty gutter beside a width-limited terminal clears the
  session's unread flag and focuses the terminal, as a click into the
  terminal does.

### v0.1.0 — Collins (2026-08-17)

The first release under the **Collins** name, and the fork's version reset —
Collins forked from
[agent-session-manager](https://github.com/r4nd3l/agent-session-manager)
([original project website](https://r4nd3l.github.io/agent-session-manager/))
and restarted its version numbering at 0.1.0.

- **Rebrand to Collins** — app name, command (`collins`), Python package, app
  id (`com.episode6.Collins`), docs, and an original **Tom Collins glass**
  app icon. Existing settings, names, and favorites migrate automatically from
  the old `~/.config/agent-session-manager/` (or older
  `~/.config/claude-session-manager/`) location on first run.
- **Claude Code only** — the upstream Cursor provider was removed; this fork
  focuses on Claude Code.
- **Session tools** — an in-app MCP server offered to every session Collins
  starts, so the agent can drive the window it runs in: `notify_user`,
  `set_session_title`, `open_in_editor`, `show_image` (local or URL, with a
  caption), `attach_pr`, `start_session` (spawn a sibling session in the
  background), and `read_terminal` / `run_in_terminal` for the terminal
  panel. Each tool has its own switch in Preferences.
- **Pull requests** — every PR a session opens is tracked through `gh`:
  checks, conflicts, and unanswered comments roll up into one mark on the
  sidebar row and chips on the footer, and a native **PR page** beside the
  session shows the description, checks, timeline, threads and diff. Merge,
  auto-merge, ready-for-review, ask-Claude-for-a-review, comment, approve,
  and reply/resolve from the app; red CI, conflicts, and unanswered comments
  can be sent back to the agent as prompts. `attach_pr` and PRs named in a
  first prompt attach to the session too.
- **Editor panel** — a GtkSourceView editor beside the terminal (`F8`): file
  tree, quick open, an agent-files list of what the session just wrote,
  clickable file references in the terminal that open at the line, "Add to
  chat" for a selection, and pop-out to its own window on small screens.
- **Prompt composer** — a spell-checked, multi-line prompt box over the
  terminal that opens the moment you type at an empty prompt (`Ctrl+.`),
  floating or docked, with drag-and-drop files and image previews.
- **Attachments panel** — a per-session gallery of every image and file the
  session has shown or handed over (`Ctrl+'`), with a lightbox whose arrows
  walk the gallery; it docks itself beside the terminal when there's room.
- **Terminal panel** — a second plain-shell terminal per session (`Ctrl+J`),
  grown into a **dock of splittable strips**: tabs of its own, split and move
  by drag or right-click, rotate (`Ctrl+;`), take the whole session tab as an
  overlay, with layout and scrollback persisted per session.
- **Status icon** — Collins in the top bar with an unread-count badge, and
  notifications wearing each project's own icon.
- **Model switcher** — the footer names the model a session is answering
  with; click it (or the composer's model button) to switch, from a live
  list of the models your login can use.
- **Claude usage panel** — subscription limits with reset countdowns under the
  session list, polled every 5 minutes (paused while minimized/locked).
- **Session backgrounding & re-attach** — close dialogs and header buttons can
  background a session (`/bg`) instead of exiting it; opening a
  still-running session attaches to the live process instead of resuming a
  copy. Closing asks the agent to exit cleanly (`Ctrl+C` `Ctrl+C`).
- **Auto-generated session titles** — pre-existing sessions titled locally,
  new ones summarized by a headless `claude -p` run; a session can also take
  its name from its pull request, or follow Claude's own session names.
- **Sidebar upgrades** — compact single-line rows with a guide line for every
  status (working, unread, detached, interrupted, waiting on you), per-project
  icons from `project-icon.svg` (or one Claude designs for you), drag-to-reorder
  projects, per-project `+` buttons, a virtual Chats project, archive with
  undo, Open In… submenus, a "New Thread" placeholder for just-started
  sessions, and creation-time sorting.
- **Starting sessions** — new sessions in a git worktree (`claude -w`,
  opt-in), folder trust asked once up front, a setting for where the `claude`
  CLI lives, and advanced launch options (model, permission mode, extra
  directories, continue).
- **Caffeine Mode** — keep the machine awake while sessions work ("Until
  idle"), for a set time, or until turned off; screen may still go dark.
- **Per-session footer** — the agent's live working directory (click to copy),
  the current git branch, and configurable app-launcher buttons.
- **Quality of life** — reopen the last active session on launch (opt-in),
  remembered window size, a searchable Preferences window, `Ctrl+W` to close
  a tab, terminal font zoom and smooth scrolling, drop images and files into
  the chat as `@`-mentions, move a session to its own window, and retuned
  defaults (easy copy & paste on, idle notifications off).

---

## Upstream history

Everything below is the changelog of the upstream project,
[agent-session-manager](https://github.com/r4nd3l/agent-session-manager) by
Máté Molnár, as it stood at the fork point. Version numbers are upstream's
(unrelated to Collins's own 0.1.0). Note that Cursor support (added upstream
in v0.10.0) and the native chat / session replay features (added in v1.0.0)
are not currently part of Collins.

### v1.0.0 — Native chat, replay & richer sessions

- **Native streaming chat** (Claude): token-by-token output with **interactive
  permission cards** — Allow / Always allow / Deny every Edit, Write, and Bash.
- **Cursor chat** in read-only (`ask`) and trusted (auto-run) modes.
- **Resume into chat**: reopen any session from the sidebar as a live chat tab.
- **Session replay**: step through any transcript as native chat bubbles.
- **Interactive prompt cards** over the terminal answer the agent's questions
  with a click.
- **Advanced new-session options**: pick a model, permission mode, extra
  directories, or continue the last session in a folder.
- **Open session from file**, **permanent delete** (alongside trash), a
  **folder-path** toggle in the sidebar, and a quick **tab emoji** shortcut
  (`Ctrl+Shift+E`).
- A new **generic agent icon and banner**, replacing the Claude-specific logo.

### v0.10.0 — Multi-agent (Cursor)

- **Provider framework**: session handling is now generalized behind per-agent
  providers, so the app manages more than one AI coding agent.
- **Cursor support**: Cursor sessions are discovered and resumed (`cursor-agent`)
  right alongside Claude Code. One sidebar lists both, each row badged with its
  agent icon.
- **Per-agent New Session**: the New Session menu offers one entry per installed
  agent. Resume, graceful close, and fork all route through each session's own
  agent (Cursor force-closes; fork stays Claude-only).

### v0.9.0 — Rebrand to Agent Session Manager

- Renamed from **Claude Session Manager** to **Agent Session Manager** — the
  project, repository, app icon, and docs — to reflect upcoming support for
  more AI coding agents beyond Claude Code.
- Existing settings, names, and favorites migrate automatically from the old
  `~/.config/claude-session-manager/` location on first run.
- Installed command became `agent-session-manager`; PyPI package
  `agent-session-manager-gtk`; AUR/PPA package `agent-session-manager`.

### v0.8.0 — Distribution & localization

- **Localization**: full UI translations for Hungarian, German, Spanish, and French, with a language picker
- **Terminal color themes**: Dracula, Solarized, Gruvbox, Nord, Catppuccin, Tokyo Night, Monokai, One Dark…
- **Multi-window** support
- **Interrupted badge** for sessions you stopped mid-task
- **AUR** and **Ubuntu PPA** packages; one-step tag-driven release pipeline

### v0.7.0 — Insight, export & PyPI

- Waiting badge for sessions where Claude asked a question
- Export a session transcript as Markdown
- Published to PyPI; app ID moved to `io.github.r4nd3l.ClaudeSessionManager`

### v0.6.0 — Navigation & config

- Quick switcher (`Ctrl+Shift+K`)
- New Session remembers your last folder; resizable, persisted sidebar
- Drag to reorder tabs; read-only MCP servers browser

### v0.5.0 — Session insight

- Transcript peek in the details dialog
- Desktop notifications when a background session goes idle
- MCP servers and per-session usage; online documentation

### v0.4.0 — Tab usability

- Per-tab emoji, clearer active-tab styling, close-all-tabs button
- Shift+Enter inserts a newline in Claude's prompt

### v0.3.0 — Search & graceful close

- In-terminal find bar; closing a tab asks Claude to exit cleanly (`/exit`)
- Copy session ID; groups collapsed by default; card-style rows

### v0.2.0 — Tabs & workflow

- Renameable tabs, per-tab status dots, toggleable sidebar
- Installable `.deb`

### v0.1.0 — Initial release

- Sidebar of Claude Code sessions, embedded terminal tabs, custom names, favorites
