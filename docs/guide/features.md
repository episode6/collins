<!--
Modified from the original agent-session-manager
(https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
fork. Last modified: 2026-12-29. Full change history: git log for this file.
-->

# Features

::: warning Three features use undocumented Anthropic APIs
The **usage panel**, the **model pickers**, and **archiving on claude.ai**
call endpoints the `claude` CLI uses for itself and doesn't document, on the
CLI's own login. They can change or break with any CLI release; each is built
to fail quietly when that happens. Details, and the CLI internals the rest of
the app reads, are in
[How It Works](/guide/how-it-works#undocumented-apis-and-cli-internals).
:::

## Sidebar

- **Every session** under `~/.claude/projects/`, **grouped by project**.
  **Click a project header** to start a new session there; the strip left
  of its title — icon included, shown as a caret under the pointer — folds
  and unfolds the group, as do ←/→ on a focused header (plus a
  collapse-all/expand-all toggle). Which projects are expanded is
  remembered across restarts, per device (a second computer on the same
  service folds its own sidebar), and **dragging a project header** reorders
  the projects — the order is yours and persists.
- A **Favorites** section pinned on top — star any session to move it there.
- **Compact single-line rows**: name, relative time, status — with an
  optional second line for the project folder path. Within a group,
  *Favorites* too, sessions sort by creation time, newest first, so rows
  don't jump around.
  Pointing at a row swaps its timestamp for its actions: **archive** on
  every row, plus **stop** and **detach** on sessions with a tab open.
- **Aggregated pull request status on every session**: a mark ahead of the
  title reads a session's PRs into one glyph — their state, plus whatever
  needs attention most (failed checks, conflicts, unanswered comments,
  all green). Clicking jumps to the session's tab and its newest PR's page;
  right-clicking lists every PR with its actions.
- **Custom project icons**: a project that ships a `project-icon.svg` in its
  root directory wears it in the sidebar in place of the generic folder
  icon — commit one and everyone who opens the project in Collins gets it.
  **Generate Icon**, in a project header's right-click menu, has Claude
  design one from what's in the folder — previewed at full size and at the
  16px the sidebar actually uses, regenerable with an adjustment ("make it
  blue") until it's right; *Save* writes the file to the project root. The
  dialog starts on the *Icon generation model* preference, which is
  **None** by default: it opens waiting for you to pick a model from its
  drop-down and click **Generate**. With a model set, it generates the
  moment it opens.
- **Repository upkeep from the project header**: the right-click menu's
  **Git pull** pulls the project folder's checkout, and **Checkout main**
  (or whatever the remote calls its trunk) switches it back to the default
  branch — offered only while some other branch is checked out, with git's
  own refusal (local changes, a branch held by a worktree) shown in an
  error dialog.
- **Live updates** — new sessions appear the moment they're created, via a
  filesystem watch, and existing rows update in place without jumping
  around. A just-started session shows a **"New Thread"** placeholder row
  until the agent writes its transcript. The header's refresh button
  re-reads the list and every pull request on demand, and wears the same
  barber pole as the rows while any session works.
- **Search the list** from the header's magnifier: type, and only the
  matching sessions — and the projects holding them — stay on screen. It
  ships unbound; give it a chord in *Keyboard Bindings* if you want one.
  `Ctrl+K`'s switcher is the one-jump version of the same thing.
- **Add a project** with the sidebar header's folder button. *Open
  folder…* picks a directory already on disk; answer the trust prompt
  once, and it gets a header of its own with no sessions in it yet. A
  project emptied by archiving can be kept the same way; *Remove project
  from sidebar* in the header's menu is what finally drops one.
- **Clone a repository as a project**: the same button's *Clone
  repository…* opens a dialog whose one box does two things. Typed words
  filter every repository `gh` lists for your account (your own, the ones
  you collaborate on, and everything your organizations show you; newest
  push first, fuzzy on the name, then the description), and the best match
  is picked, so Enter clones it. A pasted address (`https://…`, `ssh://…`,
  `git@host:path`) or an `owner/repo` that isn't in the list is cloned as
  typed. *Clone into* starts at Preferences → General → *Clone repositories
  into* (your home folder by default) and can be changed for this one
  clone. Under it the dialog prints the **full destination path** (the
  folder git names after the repository) and whether git will accept it
  there, checked on the machine the service runs on. It refuses a folder
  that already has something in it, and says so when a missing parent will
  be created. GitHub repositories clone through
  `gh repo clone`, so your protocol preference and gh's login apply;
  anything else runs `git clone`. Neither can stop to prompt for a
  password: a missing login fails with git's own message in the dialog.
  Cancel stops a clone mid-way. A finished clone passes the same trust
  prompt as *Open folder…* and lands in the sidebar as a project. Without
  `gh` the list is empty, and addresses still work.
- A **Claude usage panel** under the session list: your subscription
  limits — the 5-hour session window, weekly limits, extra-usage credits —
  as progress bars with reset countdowns, read from the `claude` CLI's own
  login and refreshed every 10 minutes. A fetch that fails says why in the
  endpoint's own words (`HTTP 429: Rate limited. Please try again later.`)
  and tries again a minute later, and any fetch restarts the clock. Its
  heading folds the bars away, its refresh button asks again on the spot,
  and Preferences (*Show Claude usage*) removes it.

![The sidebar: each project wearing its own icon, sessions carrying pull request marks](/img/sidebar.png)

### Auto-generated titles

Unnamed sessions get a **title generated for them**: sessions that already
existed when the app launched are titled **locally** (the first words of the
initial prompt — the model never sees your backlog), while sessions created
while the app runs have their first prompt summarized to **five words or
fewer** by a headless `claude -p` run — the same CLI and login the whole app
is based on, no extra credentials needed. A prompt that only points at a
pull request ("review PR 183") gets that PR's title fetched with `gh` and
handed to the model as quoted, untrusted context, so the title reads as
words instead of a number.

Titles are persisted so each is generated only once; right-click →
**Regenerate name** re-runs the model for one session, and the menu item
names the model it will run (*Regenerate name (Haiku 4.5)*). The **Session
title model** preference has a **None** option that turns the model runs
off (it replaced the *Auto-generate session titles* switch): under None
sessions keep the free local title, and *Regenerate name* still works, on
the automatic default. A manual rename always wins. Claude names sessions
for itself too — the **Follow Claude's own session names** preference (on
by default) makes the sidebar adopt those names as they land in the
transcript.

### Quick switcher

Press `Ctrl+K` anywhere to fuzzy-jump to a session — arrow keys move,
Enter opens, Esc closes.

![Quick switcher](/img/quick-switcher.png)

## Sessions & terminals

- Sessions run in the **Collins service** (`collins-service`, see
  [The service](/guide/service)), not in the window. The terminal you see
  has no child of its own: the agent's shell runs on a pty the service
  holds, the service answers the CLI's terminal queries and keeps a screen
  model of record, and the terminal is painted from its stream. A fresh
  window attaching to a running session is redrawn from that model,
  scrollback and colours included. The terminal panel's shells (Ctrl+J,
  and the sandboxed shell) run on the service too: their scrollback is
  saved from the service's screen model and painted back ahead of the new
  shell's prompt, and `read_terminal` / `run_in_terminal` read and type
  through it. Nothing looks different by design, except what *quit* and
  *close* mean: see *Detach*, *Quit* and *Restart service* below.
- **The sidebar's title names the service the window shows** (*This
  computer*, or a connection's name) and is a quick switcher: click it for
  every known connection, and **Connect to…** at its foot to add or edit
  them.
- **Connect to…** (the app menu) picks which service the window shows:
  *This computer*, or a box reached over ssh. **Add ssh connection** takes
  a name and `user@host[:port]`, **Test** runs, in short, `ssh -o BatchMode=yes TARGET
  collins-service --print-socket` (through the box's login shell: the full
  command is in the guide) and shows the socket's path or ssh's
  last line, *Advanced* takes a discovery command for a server that
  documents one in place of that command, **Connect** forwards the box's socket over `ssh -L` and
  switches: every tab detaches with no question, the sidebar refills with
  the box's sessions, and the session you last had open there comes back. A
  forward that dies shows *Reconnecting to \<name\>* with ssh's last line
  and reconnects. `collins --connect NAME` does the same from a terminal
  (`local` names this computer); the connection used last is the next
  launch's. See [A service on another machine](/guide/remote).
- **The path picker.** A window on another machine than its service
  picks every folder the service will use — a new session's, *Add
  project*, *Continue*, a new chat, the clone destination, a sandbox's
  *Allow a directory…* — in Collins' own picker over the box's
  filesystem: a path entry (`~` is the box's home; typing filters after
  a 300 ms pause, Tab completes), the box's home and the sidebar's
  projects as shortcuts, *Up*, *Show hidden* (off at every open) and *New
  folder*, a link to a folder marked and followed like any folder. On the
  service's machine the desktop's chooser opens as before. See [Picking a
  folder on the box](/guide/remote#picking-a-folder-on-the-box).
- **Two windows on one session.** A terminal has one size, and it belongs
  to the window that last typed, clicked or focused into it. The other
  window keeps the terminal pinned at that size, at the pane's top left,
  under a *Sized for \<device\>* banner; **Use this size** (or a key, or a
  click) takes it over. See [Two windows on one
  session](/guide/remote#two-windows-on-one-session).
- **Local extras.** Every path Collins shows is a path on the service's
  machine. A window running on that same machine proves it when it
  connects, and keeps the things that hand such a path to something on
  your desktop: **Open In…** (your *Footer apps*, the file manager, a
  terminal, the default app) wherever it appears, the footer's app
  launchers, its file manager button and the panel toggle's right-click,
  **Open in Ghostty**, **Reveal transcript**, the attachments panel's
  **Show in Folder**, a Ctrl+click on a folder or on a file outside the
  project (the default app; a remote window opens such a file read-only
  in the built-in editor instead), and real `file:` references on the
  clipboard so a copied file round-trips with your file manager. (**Open With…** in
  the lightbox and the attachments panel, and a click on a file in that
  panel, are there either way: on the service's machine the app is handed
  the file itself, elsewhere the window's own cached copy of it. Only
  what the session was sent or showed is fetched that way, and a copy
  goes to an app only when it is a picture or a plain document: `.pdf`,
  `.txt`, `.md`, `.csv`, `.json`, `.log` and the picture types the
  lightbox shows. Anything else has no **Open With…** row there, and
  clicking its file row says why; its save button downloads it all the
  same.) Native chat and a Ctrl+click on a
  link that is not `http`, `https` or `mailto` (`ssh:`, an editor's
  `vscode:` link, a desktop's own handlers) are local extras too. A
  window that is **not** on the
  service's machine has none of them: the items are left out, not greyed
  out, because the app they would start is on one computer and the file
  on another. Everything else is the same there: the editor, the git
  page, pictures, web links, **Export as Markdown…** (the service reads
  the transcript, the window writes the file where you say), and the file
  tree's Copy, Cut and Paste, which work within Collins while other apps
  get the paths as text. (Today the window and its service are always on
  one machine, so nothing is missing; this is what a remote window will
  see.)
- Clicking a session opens it in an embedded **VTE terminal** running your
  `$SHELL` with the agent's resume command (`claude --resume <id>`) — in
  the directory the session **last worked in** (worktree-aware), not just
  where it started. A session still **running detached** is **re-attached**
  (`claude attach`) instead of resumed as a copy. Open sessions stay open
  as you switch between them; the sidebar marks the ones with unread
  output, and with a small terminal the ones that no window shows and that
  have [a command running](#terminal-panel) in their terminal panel.
- A slim **session footer** shows the **model** the session last answered
  with and the **effort level** it answered at, the agent's live working
  directory (click to copy), and the current **git branch** (⎇ — click to
  open the [git page](#git-page), right-click to copy), plus the
  terminal-panel, git-page and editor buttons.
- **Footer apps**: name any installed application in Preferences →
  *Footer apps* and every session's footer grows a button that opens the
  session's live directory in it — your editor, a file manager, a git GUI.
  They're stored as desktop-file IDs, so names and icons follow the app.
  The ones that take a file also line up under the **Open In…** menu of
  the git page's files list and of the editor's file tree, to open one
  file in them — above a *Default app* row that hands the file to whatever
  your desktop opens that type with (`xdg-open`).
- <a id="one-session-a-window"></a>**A window shows one session.** Open
  another from the sidebar, a notification or the status icon and the one
  you were looking at is put away: it keeps running in the service as a
  running row, a turn mid-stream included, and a click brings it back as
  it stands. *Open selected* over several rows starts them all and shows the
  last. Starting a new session or a fork puts the shown one away too,
  and leaving a new-chat screen closes it, its draft kept when it holds
  anything. A new session nobody used, an *Empty Session* with nothing
  typed into it, ends when you switch away rather than staying behind as
  a *New session* row. What you typed in the composer is in it again when you return,
  docked or floating. The terminal panel's shells run on with the session,
  a command in one included: a build, a server or a `top` is still there,
  and still running, when you come back.
- **A tab stays open when switching would cost you something**, and a
  toast says why, once: its **editor has unsaved changes**; it **has text
  you have not sent**: a comment or a reply on a pull request's page, a note
  on a diff, or a prompt in the composer of a session with no ID yet; or its
  agent has exited and a **command is running in its terminal panel**, which
  would end with the tab. Nothing is asked. The tab goes the next time you switch
  away after that is done. A new session whose first prompt has not reached
  the agent yet stays as well, until it has, and then goes by itself.
- **A prompt that was never sent is not lost with its tab.** When a tab
  closes on text in the composer of a session with no ID yet,
  because you closed or detached it, quit Collins, or its agent never
  started, the text becomes a **Draft** row in the sidebar, and a toast says
  so. When the service restarts before a new session's first prompt was
  typed, the prompt is back in that tab's composer.
- **What a switch does not keep**: a title given to a session with no ID
  yet, and the mention of an image that is still uploading.
- A **tab bar** under the header, for the tabs that stayed, is there for
  anyone who wants it — the header's pages button toggles it, off by
  default, since the sidebar and the window title are how Collins expects
  you to move between sessions.
- **The model is one click from switching.** The footer's model name is a
  menu: every model your login can use, fetched from the Models API with
  the CLI's own token, the current one marked. Pick another and the
  session gets the CLI's `/model` command, and the footer and both pickers
  follow within a moment — Collins reads the CLI's own confirmation of the
  switch off the transcript, so there is no waiting for the next reply. (A
  model chosen in the CLI's own `/model` picker still shows up on the next
  reply, since the CLI prints its name rather than its id.) The same menu
  sits in the composer's chrome, so you can change model halfway through
  writing a prompt without losing the draft. (Copying the full model id
  lives in the menu too.)
- **So is the effort level.** The level beside the model name is a menu of
  the CLI's effort levels (*Low*, *Medium*, *High*, *Extra high*, *Max*),
  the current one marked; a pick sends `/effort`, and the footer follows
  as soon as the CLI confirms it. Levels the current model can't take — the
  Models API says which — are greyed out. The same menu sits beside the
  composer's model button.
- **Pull request chips** trail the branch: one per PR the session has
  opened, each with its CI or merge mark, and each opening that PR's **page
  beside the session** on click — a native view of the description, checks,
  timeline, and diff, whose *Conversation* and *Files* tabs each open their
  github.com counterpart on a right-click. The description and the checks
  list each fold behind **Show more** — the description showing the start
  of its first paragraph, the checks keeping failing and pending rows on
  top — and the page carries its own action button: **Ready** on a draft,
  **Merge** or **Auto-Merge** on an open PR (**Disable Auto-Merge** once
  GitHub has it armed). Right-clicking a draft's
  *Ready* offers the stops past it: *Mark ready & merge* (or *…when checks
  pass*), *Ready & Auto-Merge*, and *Mark ready, merge & archive session*
  (not on a draft whose page shows a stack). The caret beside them lists every
  PR with its title,
  `F7` opens the newest one's page (its tab wears the PR's own mark, so a
  red build shows on the tab too), and *Open new pull requests
  automatically* (Preferences, on by default) opens the page by itself —
  once per PR — the moment a session picks one up. A PR a session picks up
  while it has no tab goes on its sidebar row all the same, and its page
  opens the first time you open the session. On a screen where the terminal has already
  hit its *maximum width* (Preferences), the page opens in a column of its
  own, twice as wide as it can be squeezed when the spare room covers that —
  paid out of the gutter the terminal wasn't using, never out of the
  terminal itself. Once a session has a pull request page open, the next one
  opens as a tab beside it, wherever that page is and however wide the
  screen.
- **Bodies render as GitHub-flavored markdown.** The description, comments,
  reviews and review threads on the PR page are parsed with markdown-it-py
  (the `gfm-like` preset) and drawn as blocks: headings in three sizes;
  nested lists laid out structurally, task lists with ☐ / ☑ glyphs,
  ordered lists counting from their first number; block quotes behind a
  bar; horizontal rules; reference-style links; bare `https://` and
  `www.` URLs linked; `<kbd>`, `<sub>`, `<sup>` and `<br>` honoured, every
  other HTML tag shown escaped, as text; images in place (a linked image
  is the picture). **Tables** are grids — the header row bold, columns
  aligned as the delimiter row asks, cells selectable — that scroll
  sideways within their own band rather than widening the page; past 50
  rows or 8 columns, that much shows and a link leads to the rest on
  GitHub. A cell that is nothing but images (a before/after pair, one
  screenshot per column) shows the pictures, scaled to share the panel's
  width; a table wider than three columns, or a cell of more than three
  pictures, keeps them as alt-text links. **Code** is a read-only source view highlighted for the fence's
  language (`python`, `bash`, `json`, `diff`, `rust`… and any other name
  GtkSourceView knows), wearing the editor's style scheme like the Files
  view's diffs, a long line scrolling sideways within the block; a
  right-click copies the whole block, and one past 20 000 characters shows
  that much and a link to the rest. **GitHub references** link the way
  they do on GitHub: `#123` and `owner/repo#123` to the issue or PR,
  `@user` to the profile, a commit's hex to the commit — into the PR's own
  repository, on its own host — and a relative link like
  `[guide](docs/guide.md)` opens the file at the PR's head commit; a
  reference inside a code span, or inside a link the author wrote, is
  left alone. A **`<details>`** block is an expander wearing its
  `<summary>` (wrapped, cut past 300 characters), collapsed unless the tag
  says `open`, its contents built the first time it is opened; one with
  no closing tag shows as text rather than swallowing the rest of the
  body. **Alerts** (`> [!NOTE]`, `[!TIP]`, `[!IMPORTANT]`, `[!WARNING]`,
  `[!CAUTION]`) are quotes under GitHub's own icon and title for the kind,
  bar and title in the kind's color. A long description folds to its
  first paragraph — or the first items of a list, the first rows of a
  table — behind *Show more*. Without the parser installed the page falls
  back to its plainer built-in renderer.
- **A PR page comes back at once.** What a page last read is kept while
  Collins runs, so switching back to a session shows its PR page as it was
  instead of loading it again. It is read again in the background once it
  is a minute old, or sooner when the PR moved: its checks or state
  changed, you acted on it, or the session finished a run.
- **The Files view is the git page's diff.** A PR page's *Files* view draws
  the PR's patch with the same native view as the [git page](#git-page) — a
  card per file, a syntax-highlighted view per hunk, split or stacked as
  Preferences → Git says, word-level emphasis, line numbers, wrap and
  *Hide whitespace changes* followed — read-only: no stage, revert or
  discard buttons, and a right-click offers *Copy* and *Add note* alone.
  **Select lines** (drag in the text or on the line numbers) and **add a
  note** on them — `c` or *Add note* opens a card under the hunk
  (`Ctrl+Enter` saves, `Esc` cancels), `E` edits it, `}` / `{` walk the
  annotated hunks, and `]` `[` `.` `,` `j` `k` move through the diff as
  on the git page. Notes stay with the page while it is open and survive
  refreshes that leave their hunk alone; one on a hunk a new push changed
  goes with it. Each file's review threads hang under its diff, and a
  file over 2 000 changed lines starts folded. The unchanged lines
  between hunks aren't expandable here — the patch is all the page has.
- **A changed image is shown, not diffed.** In the PR page's *Files* view, a
  file whose name says image — `.png`, `.svg`, `.gif`, `.jpg`, `.webp`… —
  renders as the picture itself, on a transparency checkerboard: **before
  beside after** for one the PR changed, a single picture for one it adds or
  deletes, and a click opens either full size. An SVG keeps its patch under
  the preview (a small one is drawn scaled up, since vector artwork loses
  nothing by it); a binary image, whose diff only ever said the two files
  differ, shows the picture alone. The blobs come through `gh` on the
  service, so private repositories and Enterprise hosts work, and are kept
  in `~/.cache/collins/blobs/` for a day — and *Show embedded images*
  (Preferences) turns the whole thing off.
- **A stacked PR shows its stack.** When a pull request is part of a
  GitHub stack (`gh stack`), its page grows a **rail** down the left edge,
  beside both views: one node per PR of the stack, the top of the stack at
  the top, the page's own PR highlighted, and the branch the stack merges
  into named at the bottom. Each node wears the same mark the chips do and
  follows their statuses; hover one for its title and checks. **Click** a
  node to open that PR's page beside the session; **right-click** it (or
  click the page's own node, or press the menu key or `Shift+F10`) for a popover with its title and status,
  *Open* and *Open on GitHub*. A stack longer than 50 shows the 50 around
  this PR, with a dim **+N** at each end that has more on GitHub. Reading
  the stack needs only `gh`, no extension; a PR in no stack shows the page
  as before.
- **Merge or rebase a stack from its page.** With the
  [`gh stack` extension](https://github.com/github/gh-stack) installed
  where the service runs (`gh extension install github/gh-stack`), a
  node's popover gains **Merge up to N**: every open PR of the stack from
  the bottom up to that one, merged into the base branch in one
  all-or-nothing operation, with the repository's merge method. It also
  gains **Rebase stack**, which sends the session a prompt to rebase the
  stack with `gh stack rebase` and push it (greyed, saying why, while the
  session can't take a prompt). On an open PR with another open one below
  it, the page's own button reads **Merge stack** instead of *Merge*: a
  plain merge there would land the PR in the branch below it, not in the
  base. The plain merge and auto-merge stay one right-click away, each
  saying which branch it lands in, and *Merge and archive session* there
  becomes **Merge stack and archive session**: the stack merge, then the
  session archived once it has landed (a refused merge archives
  nothing). Pressed on a PR that is not the top of its stack, it warns
  first: the question names the pull requests above that stay open while
  the session is archived, and is asked even with *Confirm before
  merging* off. The plain *Merge and archive session* of a stacked PR
  (the bottom one, or any without the extension) warns the same way. A
  draft is not offered *Mark ready, merge & archive
  session* once its page shows a stack. A stack
  merge asks first, naming the pull requests it lands (until *Confirm
  before merging* is off), and is offered only where it could run: not
  past a draft or a closed PR the rail shows. A stack with members the
  rail doesn't show below its bottom node (the lower **+N**) merges the
  same way; the question then names the PRs it can, and says how many
  more sit below them, whichever of those are still open landing too.
  GitHub applies branch protection
  when the merge runs, so a refusal (a conflict lower in the stack, a
  required check, a draft among the PRs the rail doesn't show) comes
  back in a dialog in GitHub's own words and
  nothing is merged; the page re-reads the stack either way. The merge
  needs no checkout of the repository. Without the extension the popover
  says so and the page's button is the one every other PR gets.
- **Right-click a chip** for what to *do* with it: mark a draft **ready for
  review**, **merge** it — or arm **auto-merge** while its checks are still
  running (merging asks first, until you turn *Confirm before merging*
  off) — **ask Claude for a review**, or open it on GitHub. Four items are
  **sent to the session as a prompt** instead: *address the CI errors* when
  its CI is red, *resolve conflicts* when the branch no longer merges,
  *address unresolved comments* when someone else has had the last word, and
  *open a pull request* when a merged PR leaves uncommitted work in the
  tree. Those need the session sitting at an empty prompt; where one can't
  be sent it's greyed out, saying why.
- All of it runs on the [**GitHub CLI**](https://cli.github.com/) (`gh`) —
  every question asked with it, every action carried out by it. Without it
  the chips still appear (the numbers come off the transcript) but stay
  blank, and a launch that finds `gh` missing or signed out says so —
  pointing at the install, or at the one login command that fixes it — until
  you set it up or tick *Don't show this again*.

![A pull request page open beside its session](/img/pr-page.png)

![A stacked pull request's page, its stack rail down the left edge](/img/pr-stack-rail.png)

- **Rename** a session, **copy its ID**, or **fork** it (`--fork-session`)
  from the right-click menu. A fork starts with the conversation so far and
  is a session of its own from its first prompt on: its own ID and row, and
  archiving, trashing or restarting it does nothing to the one you forked, nor
  the other way round. Until that prompt it has no ID yet, as any new session,
  and shows as a *New session* row when you switch away. A fork's pull
  requests start as those of the session you forked. Their pages don't open by
  themselves in the tab you forked in; a fork you open again before its first
  prompt, or in another window, may open them once. (With a Claude Code that has no
  `--session-id`, Collins doesn't learn an unsandboxed fork's ID while it runs.)
  **Shift+Enter** inserts a newline in the
  agent's prompt, and **in-terminal search** (`Ctrl+Shift+G`) covers the
  scrollback.
- **Easy copy & paste** (on by default): plain `Ctrl+C` **copies whenever
  text is selected** — otherwise it interrupts the agent as usual — plain
  `Ctrl+V` pastes, and right-click opens a Copy / Paste / Select All menu.
  No `Ctrl+Shift` finger-twisting just because it's a terminal; the classic
  `Ctrl+Shift+C` / `Ctrl+Shift+V` always work.
- **Room for Claude Code's side panel**: while the CLI shows a panel beside
  the conversation (a plan, the diff), the terminal grows past its *Max
  width* (Preferences) into the free space around it, so the conversation
  keeps its width, and shrinks back when the panel closes.
- Closing a session asks the agent to **exit cleanly** (Claude Code's
  `Ctrl+C` `Ctrl+C`, which works from whatever the agent happens to be
  showing) in the background first — or, the dialog's default,
  **detaches the session** instead, leaving it running in the Collins
  service to re-attach to later. [Archiving](#bulk-actions-housekeeping) a
  session always stops it. While a session is focused, the header's stop button
  exits it directly, skipping the dialog. The same button is on the sidebar
  row of **every running session**, one with no tab included, so a session
  can be stopped without opening it. Collins never sends the CLI's `/bg`: a background agent you
  started yourself still shows as a running row, and opening it attaches;
  it is the one running row with no stop button.
- **Closing the window doesn't have to end anything.** The close-window
  dialog's third answer, **Keep Running (Hide Window)**, hides the window
  and leaves every session exactly as it is — panels, scrollback and all.
  The status icon's *Show Collins*, a session's notification, or simply
  launching Collins again brings it back. The **When quitting with running
  sessions** preference set to *Hide Window* hides without asking, and the
  menu's explicit Quit always really quits (the sessions keep running in
  the service).
- **Detach** (the close dialog's default)
  stops looking without ending anything, and it is what
  [opening another session](#one-session-a-window) does to the one you
  leave: the tab closes,
  the session keeps running in the Collins service, and its row becomes a
  **running row** — drawn as one with a tab is: a full-strength title and a
  grey guide line, a climbing blue barber pole while the agent works. Opening a running row **attaches** a tab to the session's
  terminal as it stands (scrollback, a turn mid-stream and all) instead of
  resuming it a second time. A brand-new session that has not named itself
  yet shows as a running **New session** row under its project. Unsaved
  editor buffers still get their *Save Changes?* first; the
  [terminal panel's shells](#terminal-panel) run on with the session.
  A tab whose agent has exited simply
  closes: a shell alone is no running session, and its row is not a
  running row. The dialog's *Exit Session* asks the agent to exit.
- **Quitting leaves the sessions running.** *Quit* closes the window and
  every tab detaches: the agents keep working in the service, and the next
  launch brings back the session you had in front of you — attached where
  the service still runs it, resumed where it does not — with the others
  as running rows in the sidebar. With **When quitting with running
  sessions** on *Ask*, the dialog says how many sessions keep running and
  offers **Quit**, **Stop Sessions and Quit** (each agent asked to exit
  first, as quitting did before the service) and **Keep Running (Hide
  Window)**; the first time, it also says the status icon goes with the
  window while the sessions keep running, and without a status icon it
  says how a hidden window comes back. When sessions have
  [access to this computer](#client-access) it says that quitting ends it. The count is of agents. A command
  running in a terminal panel keeps running with its session, and *Stop
  Sessions and Quit* ends it, which the dialog says when there is one. One
  in the panel of a session whose agent has exited ends with the quit, and
  the dialog says that. Closing one of several windows
  says that window closes; its sessions run on. A tab already closing finishes its close; a tab whose agent
  has exited, and a New Thread whose first prompt was never sent, end
  with the window (nothing of theirs is left to keep running). The New
  Thread is not brought back; the exited session, if it was in front, is
  resumed at the next launch while **Reopen the last session** is on. A
  session whose agent is still starting is detached like any other. The preference's choices are
  *Leave Running* (the default; an install that had *Ask* moves to it
  once), *Ask*, *Stop Sessions* and *Hide Window* (a *Background Session*
  saved by an older version reads as *Leave Running*).
- **Restart service** (the main menu) restarts the Collins service after
  saying what the restart means: how many sessions run, how many of them
  are working, and that they **keep running through it** — a small
  companion program, the keeper, holds every session's terminal, so a
  stop, a restart or a package upgrade of the service ends nothing: the
  next service takes the terminals over, repaints each screen, and every
  open tab shows its session again. The `/bg` background agents keep
  running too: the CLI's background daemon is not the service's to stop.
  (Where no keeper could be started, the dialog says that the foreground
  sessions end, gracefully and resumable, and each open tab resumes its
  own once the service is back.) **Restart When Idle** waits on the
  service until no session is busy; meanwhile "Restarting when idle"
  stands where the reconnect banner goes, with **Cancel**. A window that
  finds an older service speaking a protocol it does not offers the same
  restart, or Quit; a newer service asks for Collins to be upgraded.
- **After a crash or a reboot** the sessions that were running come back.
  When the machine went down, or the processes that held the sessions were
  killed, the next start of the service resumes each session whose agent was
  running (`claude --resume`), one after the other: those that were at work
  first, then those that waited on background work, then the ones used last.
  Nothing is typed into them, so a session that was cut off in the middle of a
  turn waits at its prompt, unless you chose *Continue*: those are then sent one
  message to pick up where they left off, which spends tokens with nobody
  watching, and none if you have typed into the session by then, or begun to
  write in its composer (a prompt you are still writing on a phone, in the
  Claude app, is not seen). So are the ones that had ended their turn with a background command
  or subagent still running, which would otherwise wait for it for good. The
  ones you had archived stay put away, and one that was sandboxed comes back in
  its sandbox or not at all. A session resumed this way that goes down again
  within three hours is left stopped, in case it is what takes the machine down. Permission
  modes, the terminal panel's shells and [access to your
  computer](#client-access) do not come back. **Resume interrupted sessions**
  (Preferences → *Token use*) is *Reopen*, the default, *Continue* or *Off*. Either way a
  [notification](#knowing-what-s-happening) says which sessions it was and what became of
  them. The service starts with the first window, and the sessions come back then,
  unless you enable its unit; the row says so, and
  [The service](/guide/service#after-a-crash-or-a-reboot) has the commands, whom
  *Continue* asks and when it does not, and what
  a locked keyring means for `gh` after a reboot.
- **An orange banner** across the top of the window says when the service
  and the window run different Collins versions, which a package upgrade
  leaves until each restarts. When the service is the older one it offers
  **Restart service**; when the window is, quit and reopen Collins. On a
  remote connection the two are two machines' installs, so the banner only
  names both versions, with **Dismiss**. Builds from source say which commit
  they run as well: a debug window (`./start-debug`) and a debug service each
  read their checkout's commit, and a service installed with
  `scripts/install-service.sh` carries the commit it was installed from. When
  the window and the service share a version but run different commits (or
  one had uncommitted changes and the other didn't), the banner names both
  builds, and says to restart the service or reopen the window. Two trees
  with uncommitted changes on the same commit look the same to it, whatever
  the changes.
- The window title names the focused session, and the sidebar is
  **resizable**, its width remembered. The next launch reopens the session
  that was in front when Collins quit, and the window comes back at its
  last size. With **Reopen the last session** off (Preferences → Session
  behavior; on by default), it does so only if that session was still
  running, and otherwise starts with none: after *Stop Sessions and Quit*,
  say, or with a new-chat draft in front.

## Prompt composer

A real text box for writing prompts — multi-line, spell-checked, floating
over the agent's terminal — for every prompt that outgrows the CLI's
one-line input. And unlike that input box, which dies with the process, it
keeps what you haven't sent: a half-written prompt is a **draft** that
belongs to its session, and it is there when you come back to it.

- **Start typing and it's there** (on by default): type at an agent's empty
  prompt and the composer opens with what you typed already in it. The CLI's
  own `/`, `!`, `#` and `@` keep their keys, and so do dialogs and menus.
  `Ctrl+.` opens it deliberately; pressed again it closes the composer and
  puts the draft back in the agent's own input box, so nothing you wrote is
  ever stranded. A semi-transparent **composer button** on the corner of
  each agent terminal opens it by mouse.
- **Drafts wait for you.** Whatever is in the composer when you leave stays
  with the session: close the tab, quit Collins, come back a day later, and
  the composer opens again with the draft in it the next time you open that
  session, as soon as the agent shows its input box. It takes the keyboard
  only if you haven't moved it elsewhere meanwhile. Text already
  typed-but-unsent in the CLI's own box goes in after the draft, and the
  cursor sits at the end, so you carry on from where the box now ends
  rather than from where it began. The same holds when the agent has left
  the terminal under an open composer — a bare shell, where pasting a draft
  would run it as commands — so closing the composer keeps the draft instead
  of typing it back. Drafts are saved to disk with the rest of the session's
  state (`~/.config/collins/state.json`), never to the agent's transcript,
  and a draft that has been sent or taken back into the agent's input box is
  spent — it won't turn up a second time. A **new session's** first prompt
  works the same way from the other end: it is written in this composer on
  the [new-chat screen](#starting-sessions), and until you send it the
  screen is a **Draft** row in the sidebar, ready to reopen.
- **Send on Enter** — or flip *Enter sends composer text* off to make Enter
  a newline and `Ctrl+Enter` the send. `Shift+Enter` is always a newline.
  The box is drawn in the terminal's own font on purpose: the text is about
  to *be* terminal text.
- **Right-click a misspelling for corrections.** The menu offers
  alternatives for the word you clicked, not for wherever the cursor
  happens to be — turn *Right-click aims spell-check* off to leave the
  cursor untouched by a right-click. Spell-check needs libspelling
  installed (see [Getting started](/guide/getting-started)); without it the
  composer is a plain text box.
- **Drop or paste images and files straight in.** Files land in the
  prompt as mentions; images get a strip of preview thumbnails above the
  text (click one to inspect it full-size) and go to the agent with the
  prompt. Pasting works the same way: an image on the clipboard (a
  screenshot tool's copy, a browser's *Copy image*) is saved as a PNG on
  the service's machine, under `~/.local/share/collins/uploads/<session>/`
  — where dropped images go too, removed with the session, or a day after
  the session's transcript went by other means (the CLI's own cleanup, a
  delete outside Collins) (and, for a prompt typed before the session has
  an id, under `uploads/_pending/`, swept after a week) — and that copy is
  what the prompt mentions; files
  copied or dropped from a file manager are mentioned in place, or sent
  over as copies (64 MiB each at most) when Collins runs on another machine
  than its service. The attach button's chooser is this computer's either
  way: on the service's machine the picked file is mentioned in place,
  from another machine it is sent over the same way and the copy is
  mentioned.
- **Floating or docked.** The composer floats translucent over the
  terminal; its dock button turns it into a panel below the terminal
  instead, where it stays for that session's later visits.
- **Model and effort buttons**: the composer names the model the session
  is answering with and the effort level it answers at, and clicking either
  opens the same switch menu as the footer's — pick a different model or
  level mid-draft and carry on writing.
- **It's also where a session begins.** A new session's first prompt is
  written in this same composer, on the [new-chat screen](#starting-sessions)
  that stands in for the console until Send — worktree checkbox, model
  picker and effort picker on its Send row.

![The composer floating over an agent terminal](/img/composer.png)

## Terminal panel

Every session has a second, plain-shell terminal area — no agent
auto-launched — below or beside the agent terminal, with **tabs of its own**:

- Toggle it with `Ctrl+J` or the buttons in the session footer; `Ctrl+Shift+K`
  clears it (screen and saved history). Shells open in the agent's **current
  working directory** (worktree-aware), or in the home folder of the
  service's machine when that directory is gone.
- With the service on another machine, a tab can be a **Network terminal**: a
  shell that reaches the devices on your computer's network ([a terminal on your
  network](#a-terminal-on-your-network)), or a **Local terminal**: a shell of
  your computer itself ([a terminal of your
  computer](#a-terminal-of-your-computer)).
- The tab row's **+** opens another shell tab; each tab's **✕** closes it,
  asking first if a command is still running. Typing `exit` closes a tab
  too, and closing the last one hides the panel.
- A tab that opens **by itself** (the agent opens a terminal, a diff, a pull
  request page) never takes your keyboard. If it comes up over the tab you
  are typing in, your keys go nowhere, even once it has closed again, until
  you click, or press `Tab` for the row's tabs or `Shift+Tab` for what is
  before them.
- The **rotate button** (or `Ctrl+;`) sends the tab you're looking at to
  the panel's other side — below the terminal to beside it, and back.
  **Right-click a panel tab to split** (Left / Right / Up / Down) or **move
  it** to another strip, so you can keep shells below the terminal *and*
  beside it at once. Shells keep running through every move.
- The **overlay button** gives the tab you're looking at the *whole* tab: it
  floats over the agent terminal, the other strips and the editor — a shell
  to read a long build log, a PR page to read a diff — with a restore
  button (or `Esc`) that drops it back where it came from. While it's up it
  owns the keyboard, so nothing you type lands in the agent's terminal by
  mistake.
- **A shell belongs to its session, not to the tab.** Switch to another
  session, detach, quit Collins or lose its window, and the panel's shells keep
  running in the service; the session's next tab shows them where they were,
  mid-command if they were. A shell another window opened for the session, or
  the agent's terminal tool did, is a tab there too. The one the agent last ran
  something in while no window showed the session is in front when you open it,
  or when the window's lost connection to the service is back, in a panel you
  had hidden too, whether or not the command is over; your keyboard stays with
  the agent, and it happens once. Shells end when you close them, when you stop
  the session (*Exit Session*, the row's stop button, *Stop Sessions and Quit*)
  and when you archive, trash or delete it. If the agent exits by itself with
  its tab open, they end with the tab; with no tab, they run on, and are there
  when you resume the session. Closing a session's tab for good asks first when
  a command is running in its panel; stopping it from a row that has no tab
  does not.
- **A small terminal on a session's row** says that a command is running in the
  session's panel while no window, on any of your devices, shows the session: a
  server or a build that went on when you switched away, or that the agent
  started since. It goes when the command ends or the session is opened. There
  is no notification for it.
- Scrollback **persists across restarts, per panel tab** — reopen a session
  and the panel picks up where it left off. Each session remembers its
  panel's open state, position, and size; the strip that **pages** dock
  into (a PR view, the git page, the attachments gallery, a docked
  composer) remembers a size of its own, kept apart from the shells'.
- **Right-click the footer's terminal button** to open the agent's live
  directory in your desktop's own terminal instead, for the times a window
  of its own beats a panel.

![The terminal panel below an agent session](/img/terminal-panel.png)

## Attachments panel

Pictures flow through a session constantly — screenshots the agent takes,
images it shows you, files you drag in — and the moment they scroll off the
terminal they're gone. The **attachments panel** keeps them: a per-session
gallery of everything the session has shared, on `Ctrl+'` or the slim
handle at the terminal's right edge.

- **Every picture, from every source**: images the agent shows with
  `show_image`, the ones it mentions by path or URL in its replies, and the
  files it hands over with the CLI's own `SendUserFile` tool — those can be any kind of
  file, shown as a typed icon with the filename. Captions ride along where
  there was one; a picture found in prose carries a snippet of the text
  around it instead.
- **Reads like a chat**: oldest at the top, newest at the bottom. The handle
  wears a badge when something new has arrived that you haven't looked at.
- **Click a picture** to open it full-size in the lightbox, where the arrow
  keys walk the gallery; a file opens in your desktop's default app.
  **Right-click** a row for *Open With…*, *Show in Folder*, *Copy Path*,
  and *Remove From List*. A file that's no longer on disk stays listed, and
  says so.
- **Save to your computer.** In a window connected to
  [another machine](./remote), every row has a save button: pick a place and
  the file is downloaded there, whatever its type (up to 50 MB).
- **Floating or docked.** The panel slides in over the terminal; its dock
  button makes it a panel tab beside the terminal instead, where it can be
  split and moved like any other. It **docks itself** the first time a
  session shows a picture, when the window is wide enough to spare the
  column (*Show the attachments panel automatically*, in Preferences).
- The list **persists per session** — reopen a session weeks later and its
  gallery is exactly as you left it. Forked sessions inherit the original's.

![The attachments panel docked beside a session: three cat photos with their captions, two files between them](/img/attachments-panel.png)

## Editor panel

A syntax-highlighted code editor lives beside the agent terminal — the
"read and fix what the agent just did" surface, not a general-purpose IDE:

- Toggle it with `F8` or the footer icon — one editor per session, full-height
  in a right-hand column, with a **project file tree** rooted where the
  session is working and **quick open** (`Ctrl+Shift+O`) to fuzzy-find any
  file in the project.
- An **Agent files** list pinned above the tree: the files this session's
  agent has most recently written or edited, newest first — one click from
  the change it just made.
- **It follows the session.** When the agent steps into a worktree, the
  tree, quick open and the open tabs all move with it — clean buffers
  silently, anything with unsaved changes only after asking, per file.
- Real editing: line numbers, bracket matching, undo/redo, find in file
  (`Ctrl+F`), save (`Ctrl+S`), and **180 languages'** worth of syntax
  highlighting via GtkSourceView — the engine behind GNOME Text Editor. The
  tree's right-click menu covers rename, copy, cut and paste, carried out
  by the service (a rename stays in its folder and never lands on a taken
  name; a paste never overwrites, landing as "name (copy)" instead — and
  that holds against the agent writing in the same folder at the same
  moment, not only against your own clicks; a cut moves, and an open file
  follows its rename or move with its unsaved edits; a big folder copy
  takes as long as it takes, with the rest of the window live, and
  appears whole or not at all: it is built under a hidden
  `.collins-…` name beside where it will land and renamed when it is
  complete. A folder holding something that cannot be copied (a socket,
  a pipe, a file you cannot read) still lands, without that entry, and
  the message says which. A failed copy removes that folder itself; if
  the service is stopped while a copy is still running, the hidden
  folder stays, and it is an unfinished copy that is safe to delete,
  which later copies of that folder leave out; it also stays, around
  that folder, when another program moved a folder of its own into the
  copy while it was being built). Copies
  travel through the system clipboard as Collins' own
  `collins://` references to the service's files — and, when the service is
  this machine, as ordinary file URIs too, so files round-trip with your
  file manager — and, on a
  file (an Agent files row too), the same **Open In…** submenu as the git
  page's files list: your *Footer apps* that take a file, then *Default
  app* (`xdg-open`).
- **Markdown preview**: with a `.md` file open, the eye button in the
  editor's footer swaps the source for the rendered page and back. It draws
  what is in the editor, unsaved edits included, and follows the file as the
  agent rewrites it. Front matter shows as a code block, and remote images
  follow *Preferences → Pull requests → Show embedded images*
  (on, the service fetches whatever address the file names, as it does for a
  pull request's description). Relative links and images stay text. Find and a clicked `path:line` go to the source.
- **Add to chat** — on a tree or Agent files row, or on a right-clicked
  selection in the editor — types the agent's `@` mention for the file
  (with the selected line range) into the prompt without sending it, so you
  say what to do with it. It lands in the composer when one is open, and on
  the new-chat screen in that screen's composer, relative to the project the
  session will start in.
- **External changes are the normal case** — the agent is rewriting these
  files while you look at them. A clean buffer reloads silently, cursor and
  scroll preserved; a buffer with your own edits gets a banner instead, so
  nothing is overwritten without asking. A save over a file that changed
  underneath you since the editor last read or wrote it is refused by the
  service before a byte is written and asks first (*Overwrite*).
- **The files are the service's.** The editor reads, writes and watches
  every file through `collins-service` (the same socket the agent's
  terminal comes over), never from the window itself — which is what an
  editor on another machine needs. Files up to 5 MiB open; one that is
  not UTF-8 is read as latin-1 and written back the same way, and a file
  with CRLF line endings keeps them on every line. The tree's
  folders and quick open's index are the service's listings too, kept
  fresh by folder watches it runs: a folder open in the tree shows files
  appearing and going while you look, and the folders expanded inside it
  stay expanded. A folder lists up to 5,000 entries, quick open indexes up
  to 20,000 files. A file whose name is not UTF-8 on disk is left out of
  both (nothing could ask the service for it by name).
- Each session remembers which files were open, the cursor in each, and the
  panel's width — and the whole editor can **pop out** into a window of its
  own on a second monitor, then dock back with one click.
- **One column when narrow.** Drag the editor column to 500 px or narrower (the
  *Single column when narrow* preference) and it shows the file tree and the
  open file one at a time: pick a file to see it, with a back button beside
  the tabs to return to the tree; widen it again and both come back side by
  side, the tree at the width you left it.

![The editor panel beside an agent session](/img/editor-panel.png)

## Git page

What the agent has changed, beside the terminal it is changing it in. The
page is a diff drawn by Collins itself — one page per session, under a
one-row header — with Collins' own **commits** and **files** panels in a
sidebar to its left. It needs `git` alone, and nothing in it is a terminal.

![The git page beside a session: the commits and files sidebar, an untracked file and an unstaged hunk with their Stage and Discard buttons](/img/git-page.png)

- **The diff.** Every file of the load is a card — its path (`old → new`
  for a rename), `+` / `−` counts, and what kind of change it is (new —
  untracked files included; the files list's `?` says which — deleted,
  binary, too large, renamed, a mode change) — and every hunk under it
  its own syntax-highlighted view, in the **editor's style scheme and
  font**, with old and new line numbers and a `+` / `−` sign column.
  **Split** puts old and new side by side, row-aligned even under wrap;
  **stacked** is one column; *automatic* splits when the page is wide
  enough. Changed words within a changed line are emphasised. Images
  show before and after, side by side; a binary or a file too large to
  draw is a placeholder with its counts. Unchanged stretches fold into
  *⋯ n unchanged lines* rows with one ⇕ button on the left, where the
  line numbers are — above the first hunk, between hunks, and below the
  last one, where the row starts as a bare *⋯* (the file's length is
  read when the row scrolls into sight, or on the click) and is absent
  once the hunk reaches the end of the file. A click draws the whole
  gap, so a file can be brought into view piece by piece, top to bottom
  (`z` and the hunk menu's *Expand context* draw the gap above the
  focused hunk); the header of the file you are scrolled into stays
  pinned at the top. While any of a file's gaps is drawn, its header
  (and the pinned copy) shows a fold button — the same two carets
  pointing at each other — that takes every expanded stretch back and
  scrolls the file's header into view. Expanded context lines and the
  hunks' own share one gutter width per file, so the code lines up
  across them. A right-click on the drawn context offers *Copy*, *Open
  in editor* and *Add note*, so a note can sit on a line no hunk
  carries (below).
- **A commit's message sits over its diff.** Loading a commit puts a
  card above the files: the subject, the author, the age (the full
  stamp in a tooltip) and the short sha — a link to the commit on GitHub
  when the repository has a page there — and the body as **markdown**,
  the way the PR page renders a description: lists, code fences in the
  editor's scheme, tables, `#123` / `@user` / sha references linked into
  the repository. The body waits whole behind *Show more* — folded, the
  card is the subject and the byline alone — and once out it scrolls on
  its own past a few hundred pixels so the diff keeps the page, with
  *Show less* staying put above it. The working tree, a branch and a range have no
  card.
- **The commits list is the switch.** A *working tree* row on top, then
  one group per branch of the stack: the **current branch** — its own
  commits since it forked from the branch it stacks on, unpushed ones
  marked `↑` — then **each branch under it**, nearest first, with the
  commits it added over the one below (a branch straight off the trunk
  has no such groups), and the **default branch**'s latest *Commits per
  page* (twenty by default) with a *load more…* row. With the default
  branch checked out its group stands alone under the working tree row,
  rather than a second header of the same name over an empty list. A click loads it into the same
  page: the *working tree* row the unstaged changes, a commit that one
  commit, a branch header everything the branch did since it forked (a
  stack branch's header, that branch against the one below it) — except
  the default branch's, which stays put: a whole trunk is more than a
  diff should be handed. Branches sitting on one commit share a header,
  their names separated by slashes (the group and its load are the
  first's); a header or a commit cut short by the panel's width shows
  its full words in a tooltip. The loaded row wears `▸` (a loaded branch
  header is tinted instead), and its group's header is bold; the mark
  follows what the page has loaded, not the last click. The caret at the
  left of a branch header folds its commits away (and unfolds them)
  without loading anything; folds hold for the page's life. A
  right-click offers *Copy sha*, *Revert…* and *Reload*, whatever the page
  is showing — a revert lands in the working tree, not in the loaded
  diff. **Revert…** asks how: *Commit revert* runs `git revert` and makes the commit (git's own
  "Revert …" message, no editor); *Revert in working tree* runs it with
  `--no-commit`, leaving the reverse change staged and nothing committed,
  to edit and commit yourself — the half-finished-revert state git leaves
  behind is cleared (`git revert --quit`), so the Commit button takes it
  like any other staged change. Either refuses first while a rebase,
  merge, cherry-pick or revert is half-finished, and a revert that stops
  on conflicts toasts the way out (`git revert --continue` / `--abort`).
- **The files list splits on the working tree.** With *working tree*
  loaded it shows **UNSTAGED · n** and **STAGED · n** sections; the page
  holds one of the two at a time, so that side is live — the diff's own
  files with their `+` / `−` counts, green and red as the diff's file
  headers wear them (`bin` for a binary) — and the other
  is navigation off `git status`: clicking a file there (or the section's
  heading) loads that side and reveals the file. **Right-click a row**
  for what its side allows: an unstaged row offers *Stage file* and
  *Discard file…* (the header button's question — an untracked file
  goes to the trash, a deleted one is restored from the index), a staged
  row *Unstage file*, and both run at once whichever side the page has
  loaded. A row under **CONFLICTS** offers *Stage file* (mark it resolved
  by hand) and **Resolve with ours** / **Resolve with theirs**: each asks
  first, and the question says what the two words mean for the operation
  that stopped — in a merge, cherry-pick or revert *ours* is `HEAD`, the
  branch you are on, and *theirs* is what is being brought in (the branch
  merged, the commit picked, the state the revert restores); in a
  **rebase** git turns them around, *ours* is the upstream the branch is
  being replayed onto and *theirs* is your own commit. The menu labels
  carry the short form (*Resolve with theirs (the revert)*). A yes checks
  that side out and stages the file as resolved (`git checkout --ours` /
  `--theirs`, then `git add`); when the side you pick has no version of
  the file (a modify/delete clash, `UD` / `DU`) the question says so and
  the resolution is `git rm`. While the section is up, the action row at
  the bottom grows a **Resolve all conflicts** menu with the same two
  items (*Resolve with ours (upstream)* / *Resolve with theirs (your
  commit)* in a rebase): one question for every unmerged file, naming
  the sides the same way and listing the files the pick removes, then
  each is resolved in turn, stopping at the first git refuses. Every row also offers *Open in editor* and
  an **Open In…** submenu — your *Footer apps* that take a file, then
  *Default app*, whatever the desktop opens that file type with
  (`xdg-open`) — when the file exists on disk. Any other load (a
  commit, a branch, a range) is one flat **FILES · n** list, and a
  right-click on one of its rows offers *Revert file* — the diff's own
  file button: that commit's changes to the file applied in reverse to
  the working tree, unstaged, nothing committed — beside the same
  *Open in editor* and *Open In…*. The status
  letter colours each row (added green, deleted red, renamed blue,
  untracked dim), and each row carries the file-type icon the editor's
  tree shows for the name. The list **follows the view** — the file at
  the top of the viewport, or the hunk the keyboard moved into, is
  highlighted — and a click shows **that file's diff alone** and focuses
  its first hunk; `]` `[` and `.` `,` still walk on into the next file,
  which then shows alone in turn. Click the section's heading (**FILES**,
  or the live side's **UNSTAGED** / **STAGED**) to see the whole list of
  diffs again; loading anything else does too. A **filter**
  box above the list (`/`) narrows both the list and the diff to the
  paths that contain what you type (a word that leaves out the file
  shown alone shows the matching files instead); `Esc` clears it.
- **The action row.** *Stage all* and *Unstage all* confirm with the
  count, then run `git add -A` / `git reset`; the **Commit** menu has
  *Commit…*, *Commit with body…* (a summary, and a body — Enter commits,
  Shift+Enter breaks a line) and *Fix up…* (pick an unpushed commit, and
  the confirm names the `git rebase -i --autosquash` that folds it in —
  named, never run). Commits refuse before asking anything while a
  rebase, merge, cherry-pick or revert is half-finished, or nothing is
  staged. Every outcome is a toast in the page (*Committed a1b2c3d "…" —
  undo with `git reset --soft HEAD~1`*, or git's first error line), and
  the diff reloads on the spot.
- **A half-finished operation has a bar.** With the working tree loaded
  and a rebase, merge, cherry-pick, revert or `git am` stopped — on
  conflicts, or on an interactive rebase's `edit` — a bar over the diff
  names it (*Rebase in progress*), counts the unmerged files, and offers
  the two ways on: **Continue** runs `git rebase --continue` (or the
  operation's own) with no editor, so the step's message stands as git
  prepared it, and **Abort…** asks first, then runs `--abort` and puts
  the tree back. The bar follows the repository, not the page: an
  operation started from the terminal shows within a tick, a resolved
  conflict re-words the hint, and a `--quit` from a shell takes it down.
  A refused continue (files still unmerged) toasts git's own words.
- **Conflicts get their own section.** While an operation is stopped,
  its unmerged files sit under **Conflicts** in the files list, above
  *Unstaged*, from the moment it stops. On the unstaged load each shows
  as the working tree against our side (`git diff --ours`): the
  `<<<<<<<` / `=======` / `>>>>>>>` rows painted orange, the header
  badged *conflict*. There are no hunk buttons on one — a partial patch
  cannot apply to an unmerged path — and the file header offers *Stage
  file* alone, which marks the file resolved; a discard is a `git
  checkout --ours` / `--theirs` from a shell.
- **Staging, in the diff itself.** The buttons sit on the headers
  (SourceTree's placement, Sublime Merge's words), always there and
  lifted while the pointer is over the file or hunk:

  | Load | File header | Hunk header, nothing selected | Hunk header, lines selected |
  | --- | --- | --- | --- |
  | unstaged | *Stage file* · *Discard file* | *Stage hunk* · *Discard hunk* | *Stage lines* · *Discard lines* |
  | staged | *Unstage file* | *Unstage hunk* | *Unstage lines* |
  | a commit, the branch, a range | *Revert file* | *Revert hunk* | *Revert lines* |

  **Select lines** by dragging in the text, dragging or clicking (and
  shift-clicking) on the line numbers, or with `Shift`+arrows: the
  selection snaps to whole lines, lives in one hunk at a time (selecting
  in another clears it), and `Esc` clears it; padding cells and expanded
  context never count. `x` stages, unstages or reverts the selection or,
  with none, the focused hunk; `X` the file; `D` discards (reverts, on a
  commit or branch). A right-click on a hunk offers
  the same, plus *Copy*, *Open in editor*, *Add note* and *Expand
  context*; the pinned file header carries the file's buttons too.
- Every action **re-reads the file's patch from git** at that moment and
  refuses, with a word rather than half done, what the arithmetic can't
  describe: a binary, a file too large, a rename or a new / deleted file
  by hunk (use the file button — a binary stages and unstages whole, and
  is never reverted from a patch), a symlink or submodule, and a file
  that changed since the view loaded it — which reloads. Stage and
  unstage ask nothing; a discard confirms (an untracked file's discard
  moves it to the **trash**, never an unlink; a deleted file's *Discard
  file* restores it from the index); a revert asks nothing either — it
  applies the commit's patch in reverse to the working tree, where the
  result sits unstaged for the diff to show and a discard to take back —
  and when the context has moved retries three-way and says so (the
  result is staged, and may carry conflict markers). Each runs behind
  the page's busy — the pressed button spins
  — toasts its outcome (or git's first error line), and reloads the view
  by key, so a selection survives with its hunk.
- **Notes on the diff.** `c` (or the right-click menu's *Add note*) opens
  a card under the focused hunk, anchored to the cursor line — a text
  box where `Ctrl+Enter` saves and `Esc` cancels; the first line is the
  note's summary, the rest its rationale. The card names its source
  (*You*, or *Agent* with the author when a session lands one through
  the annotate tool) and the line it sits on, the marker column shows a
  glyph beside that line, and `}` / `{` walk the annotated hunks. `E`
  re-opens the hunk's first note of yours, *Edit* and *Delete* sit on
  the card (the agent's cards delete too, and `a` — or the header menu's
  *Agent notes* check — folds them all away, their markers staying).
  With lines selected, `c` anchors the note on the selection's last
  line. While an editor is open the diff's letter keys type into it,
  nothing else. Notes live in the page for the tab's life — nothing is
  written to disk — and follow a reload: a note on a hunk the edit left
  alone keeps its card, and one on a hunk whose lines only moved —
  because lines were staged, discarded or added above it — follows it,
  its card naming the line's new number. A note on a hunk whose own
  lines changed is dropped, as are the notes on two identical hunks in
  one file when either changes; one on a file the current load doesn't
  show waits for a load that does. A note added from an expanded gap's
  menu — a line outside every hunk — has no hunk to follow: it is
  anchored to its line number, its card sits under the gap's row
  (drawn or folded back up), and it stays at that number across
  reloads, moving into a hunk if one comes to hold the line. Highlights (attention marks on a range of a line, in six
  tones) share the same store and rules; the agent lands them with
  `highlight_diff`, its notes with `annotate_diff`, and clears both with
  `clear_diff_marks` (your own notes stay unless it asks for them too).

  ![The branch's diff against main, with an agent's note card under a hunk and a highlight on a line](/img/git-page-notes.png)

- **Find** (`Ctrl+F`, or the header's magnifier): one query over every
  hunk, every occurrence highlighted, *n of m* counted, `Enter` /
  `Shift+Enter` stepping across hunks and files.
- **Keys**, page-local (they never reach the agent's terminal, and the
  *Git page* group of Keyboard Bindings rebinds them): `]` / `[` and `.`
  / `,` move between hunks and files, `j` / `k` move the cursor line
  within the focused hunk and on into the next one past its edge, the
  page scrolling along, `}` / `{` between annotated hunks, `0` / `1` /
  `2` pick the layout, `l` and `w` flip line numbers and wrap (writing
  the setting, so every page follows), `r` reloads, `e` opens the file
  in the editor at the cursor's line, `?` opens Keyboard Bindings on the
  Git page group, `q` closes the page. The header's menu has the same
  layout, line-number and wrap switches, plus **Hide whitespace
  changes**: on, a changed line that differs from its partner only in
  whitespace (an indent, a trailing space, tabs for spaces) is drawn as
  context — no tint, no sign, no word emphasis — the way GitHub's
  *Hide whitespace* reads a diff. The lines are still in the diff, so
  selecting and staging them stages exactly what git sees; it is a
  preference, so every page follows. `Ctrl+1` / `Ctrl+2` / `Ctrl+3`
  load the **unstaged** changes, the **staged** changes and the whole
  **branch against its parent** (`main...HEAD`) from anywhere in the page
  — the three most common rows, as chords.
- **The sidebar folds.** The header's panel button hides and shows it,
  remembered with the page — a fresh page opens wide enough for both, and
  the divider can be dragged down to the diff alone.
- **One column when narrow.** Below about 680 px the page shows the diff
  and the panels one at a time, like the editor's narrow mode: the diff
  by default, so it keeps its columns, and the header's panel button,
  first in its row and wearing a back arrow there, swaps the commits and
  files panels in for it (*Back to the diff* takes them out again). Picking a row, `Ctrl+1` / `2` / `3`, a `/` filter
  escaped or an agent's `show_diff` all drop back to the diff. Widen the
  page and the two sit side by side again, the panels as the button's
  remembered word left them.
- **The parent branch is git's word.** The page reads the stack off the
  repository: every local branch whose tip lies on the current branch's
  history since the default branch, nearest first. The nearest one is
  the parent — what the *vs* diff and the current group's commits are
  measured against — and the rest are the groups under it, so a stack of
  branches shows as a stack of groups. Only when git shows no branch
  under `HEAD` does anything else name the parent: the base branch of the
  session's newest pull request once its PR page has been opened, then
  the **Default parent branch** from Preferences → Git when the
  repository has a branch by that name (`develop`, or `origin/develop`
  for one only the remote has), and otherwise the repository's default
  branch; either way the local branch when there is one, else the
  remote's. There is nothing to set: create or delete a branch and the
  page follows on its next tick.
- **Preferences → Git** sets the diff's **Layout** (automatic, split or
  stacked), **Line numbers**, **Wrap long lines**, **Highlight changed
  words** and **Hide whitespace changes**, whether working-tree reviews
  **show untracked files**, and the commits panel's **Commits per
  page**. All of them reach a page already
  open, and the diff follows the editor's style scheme and font from
  Preferences → Editor.
- **The header says what you're looking at**: the branch, then a
  breadcrumb — *working tree · unstaged*, *working tree · staged*,
  *feature vs main*, *a1b2c3d Wire the mode switch* — that the page's tab
  title follows (*Git · staged*, *Git · a1b2c3d*). It reports what the
  page has loaded, not what was last clicked: a load made in the commits
  list or by the agent shows up in it at once. A commit, and a three-dot
  range between two branches (a stack branch's header: *develop vs
  main*), are loads of the page's own — kept fresh, remembered, restored.
  A refresh button reloads the same diff and the lists; the tab's X
  closes the page.
- **It keeps itself fresh.** The loaded files' directories are watched:
  an edit re-reads the diff a third of a second later — any edit, one
  that only rewrites an already-changed line included — an untouched
  hunk keeps its widget, its selection, its notes and the keyboard, even
  when a change above it moved its line numbers, and the scroll stays
  put. Every two seconds the page also compares the index, `HEAD`
  and the parent branch against what it last loaded, and reloads when
  any of them moved — an agent staging, committing or rebasing shows up
  without a keypress, and a session that finishes a turn is checked on
  the spot; a branch created, deleted or moved (a commit on another
  branch of the stack, in another worktree) re-reads the stack and the
  commits list, and a push refreshes the `↑` marks. A session that steps
  into a worktree takes the page with it.
- **Three ways in**: `F6` (pressed while the cursor is in the page, it
  closes; from anywhere else it opens or fronts it), the footer's **git
  button** beside the terminal and editor toggles (the same toggle, the
  same glyph the page's tab wears), or a click on the footer's **⎇
  branch** label. A fresh page opens on the unstaged changes while
  anything in the tree is dirty, and on the staged ones when only the
  index is. Outside a git repository there is nothing to open: the button
  is greyed, and `F6` says so in the terminal; a directory that stops
  being a repository gets a card saying so.
- **The agent's doors.** `show_diff` — the session tool — opens the page
  on a diff and reveals a file and a line (on either side) or a hunk in
  it without taking your keyboard; a line that no hunk carries (an
  unchanged stretch) still reveals the file, on the hunk nearest that
  line, and the reply tells the agent so. A file your files filter (or
  a files-list click showing one file alone) was hiding is shown: the
  filter clears first. Once the page is open,
  `diff_context` reads it back (the load, the file and hunk you are on
  and the lines you have selected, every file's hunks, the patches and
  the notes on request), `annotate_diff` lands note cards under hunks,
  `highlight_diff` marks ranges of lines, and `clear_diff_marks` takes
  its marks away — see [Tools a session can
  call](#tools-a-session-can-call).
- Each session remembers whether its git page was open, where it sat,
  what it showed — one of the three working-tree loads, a commit or a
  range — and whether the sidebar was folded, restored on the next
  launch, the diff read the moment the page is first shown.

## Knowing what's happening

- **Notifications the session raises itself** — the agent calls Collins'
  `notify_user` tool when it wants you back (see [Tools a session can
  call](#tools-a-session-can-call)), and where the notification lands
  depends on where you are. In Collins but in another session, a **card
  slides in** at the top-right of the window, under the header bar: the
  project's icon, the session's name, two lines of the message, and the
  **notification sound** (the desktop's own message sound by default —
  Preferences → *Notifications* offers the desktop's other sounds too,
  its *Bell*, *Complete*, *Message* and *Information*; five short chimes
  Collins ships, all public domain; any file of yours; or none). The card
  follows the app's light or dark unless *Card theme* pins it — a dark
  card over a light window reads the way a desktop notification does.
  Click anywhere on it to go there; the × dismisses the card and leaves the row
  waiting in the history. Away from Collins, it is a **desktop
  notification** titled with the session, so clicking it jumps straight to
  that tab — with the same sound, since the desktop plays none of its own
  for it. Looking at that very session already, nothing pops up at all —
  the message goes straight into the history, and the tool tells the agent
  so. The card and the desktop notification both flag the session's sidebar
  row until you visit it, and both wear the project's own `project-icon.svg`
  where the project ships one. Nothing is
  guessed from a quiet terminal: a notification means the agent asked for
  you — unless you turn on *Announce finished runs*, which notifies on
  every finish too. A finish is announced only when the session's own
  transcript records a turn ending; the CLI's idle repaints, which it
  draws every so often after a turn, are not finishes and announce nothing.
  Nor is the turn a session takes when a background agent it started stops
  with background work of its own still running: the CLI wakes the idle
  session to say the result may be interim, the agent answers, and no run
  has finished. (A notification that arrives while the session is already
  working changes nothing: that run still counts.)
- **A session needs no tab to be heard.** One that runs detached, with a
  window open on something else, announces itself the same way: its
  `notify_user` messages, its bells and, with *Announce finished runs* on,
  its finishes are the same cards and desktop notifications. Clicking one,
  or its row in the history, opens the session as its sidebar row would: a
  running session is shown where it is, one that has ended is resumed. An
  archived session's click opens nothing. Its bells are in the history even with
  *Bells from other sessions* off, which then only keeps them quiet; one that
  keeps ringing is counted, and rings, at most once every 5 seconds. A row
  that arrived while no window was attached is in the history, unread, and
  is not announced again when one opens, but for a phone
  [paired](#pair-a-phone) meanwhile and for what became of sessions that a
  [crash or a reboot](/guide/service#after-a-crash-or-a-reboot) took: the next
  window says so.
- **A command for when nobody is looking.** When no window is attached to the
  service, a `notify_user` call, a finished run, a phone being
  [paired](#pair-a-phone) or a word on the sessions a crash took has no card or
  desktop notification to go to. Set **Notification command** (`notify_command`) in Preferences → *Service*
  to have the service run a program instead, on the service's machine:
  a script around your push service's CLI, a `curl` to ntfy, anything. It
  is a command line split like a shell would split it, but never run by
  one: no `$VAR`, no pipes, no `~`. The notification is in its environment instead, as
  `COLLINS_NOTIFY_KIND` (`message`, `finished`, `web` for the web interface,
  `interrupted` for what a crash or a reboot did, or `test` for *Send test*),
  `COLLINS_NOTIFY_TITLE` (the session's name), `COLLINS_NOTIFY_BODY`,
  `COLLINS_NOTIFY_SESSION`, `COLLINS_NOTIFY_PROJECT` and
  `COLLINS_NOTIFY_URL` (the session's page on claude.ai, which a phone can
  open; empty unless the session has been under Remote Control, and the page is
  only live while it still is), so a two-line
  script does the rest (`exec curl -d "$COLLINS_NOTIFY_TITLE:
  $COLLINS_NOTIFY_BODY" ntfy.sh/mytopic`). Quote them: the body and the
  title are the agent's own words (for `web`, the body holds the name the phone
  gave itself, and the session, project and URL are empty, as they are for
  `interrupted`), never to be `eval`ed. It runs with the environment
  the service starts your terminals with (your login shell's `PATH`
  included). It gets an
  empty stdin and 10 s before it is killed; a program that is missing or
  fails is logged and skipped, and the notification is in the history
  either way. Sessions left stopped, or not asked to go on, because they went down again
  soon after they were resumed go to it with a window attached too. *Send test* runs it once with a test notification, whether or
  not a window is attached, and shows its exit status or why it did not
  run. Empty (the default) runs nothing. A `notify_user` call runs it at
  once. A finished run waits until the session has stood idle for the
  **Finished-run delay** (`notify_finish_delay`, 10 s, 0 to 600) with nothing
  still running in the background: a session that goes back to work by
  itself sends one notification, when it finally stops. A background shell
  counts for as long as it runs, so a dev server left up under the agent
  holds that session's finishes back until it stops. Attaching a window
  drops the ones still waiting; it shows the unread rows itself.
- **Bells from other sessions** ring the same way: a terminal bell (`\a`,
  from the agent or from a `make` in a session's panel shell) in a session
  you aren't looking at is a card in Collins, a desktop notification
  saying *Rang the bell* when Collins isn't focused, the sound beside either, and one
  coalesced row in the history however many times it rings. The selected
  session's bell stays the desktop's beep — a bell you were there for is
  not history — and *Bells from other sessions* in Preferences turns the
  rest back into beeps (a session with no tab has no beep: its bell stays a
  row in the history, without a sound). Every bell, the selected session's included, is
  also a visual bell: the ringing session's terminal, its sidebar row, its
  tab and the header bar all flash for a beat.
- **A newer Collins** is announced the same way. Once a day the app asks
  GitHub for the latest release — through your `gh` login when it has one,
  anonymously over the public API otherwise (no token, no account) — and
  when that release is newer than the one running, says so once: a card
  in Collins, a desktop notification away from it, the sound beside either,
  and a row in the history either way, titled with the version. Clicking any of them
  opens the release page in your browser. The same release is never
  announced twice, a launch that has caught up retires the row, and
  *Check for updates* in Preferences → *General* turns the whole check off.

![A notification card over a session](/img/notification-card.png)
- **The bell in the header** wears the unread count — the same number the
  status icon and the dock badge show — and opens the **notification
  history**: a sheet that slides in over the session from the right edge
  (`Ctrl+Shift+B`, or the bell). Every finished run nobody has looked at is
  a row there, wearing the sidebar's green pulse, and it leaves when you
  visit the tab, exactly as the pulse does; *Unread* rows sit above
  *Earlier*. Clicking a row goes to its session and marks it read — the
  sheet stays open, so you can work through a morning's worth — and
  right-click offers *Mark read* and *Remove*. *Mark all read* and *Clear*
  do what they say, except that a finished run's row is the green flag's to
  remove, not yours. Opening the sheet reads nothing on your behalf.
  Archiving a session reads its rows, takes down its card and its desktop
  notification, and drops it from the count — done with the session is
  done with what it asked.

![The notification history sheet, open over a session](/img/notifications.png)
- **Session details** (right-click → *Details…*): message and tool-call
  counts, models used, token totals, timestamps, transcript size — plus a
  **recent activity** peek of the last messages, so you can identify a
  session without resuming it, and the MCP servers it used.

![Session details dialog](/img/session-details.png)

- **Replay…** (right-click) opens a past session's transcript as chat
  bubbles in a tab of its own — step through it turn by turn, or let it
  play — so an old session can be read end to end without resuming it.

- **MCP servers browser** (menu → *MCP servers*): a read-only view of every
  MCP server configured in `~/.claude.json`, global and per-project.

![MCP servers browser](/img/mcp-servers.png)

- **Keyboard Bindings** (menu → *Keyboard Bindings*): every shortcut Collins
  has, rebindable — click a row, press the new chord. See
  [Keyboard Shortcuts](/guide/keyboard-shortcuts#customizing).

### Status icon

Collins puts a **status icon** in the top bar, so the sessions can be
watched — and reached — without the window:

- Its menu **jumps to any running session** by name, whether or not a tab
  shows it (one with no tab is opened, on the live session). One that has
  no name yet, such as a new thread whose prompt was never sent, is listed
  as *New session*; an archived session is left out even while it runs.
  The menu also brings a hidden window back (*Show Collins*),
  opens a new window, or quits, and while a session has
  [access to this computer](#client-access) a line says how many do. Quit from here
  really quits, hidden windows and all, without the running-sessions
  question: every session detaches and keeps running in the service,
  whatever *When quitting with running sessions* says. It still asks about
  unsaved editor changes, and still shows the quit dialog when a command
  runs in the terminal panel of a session whose agent has exited, which
  quitting would end.
- The icon **wears an unread badge**: it counts unread notifications — the
  same number as the bell in the header bar. Every session that finished a
  run nobody has looked at yet is one (the sidebar's green pulse, counted),
  and so is every message or bell in the history nobody has gone to — so a
  session that called for you from another tab counts twice until you visit
  it, once for the message and once for the flag it put on the row. A
  flagged session that goes back to work drops out of the count while the
  run lasts (it isn't waiting on you) and comes back the moment the turn
  ends. Sessions that are merely *working* never light the badge, but the
  tooltip carries both counts for the curious. The dock badge, where the
  desktop has one, shows the same number and lives with the status icon:
  off when the icon is off. The bell is the one place the number is always
  on.
- The glass says at a glance what the badge says in numbers. While any
  session is **working**, the drink turns into the sidebar's blue **barber
  pole** — the same stripes as a busy row's guide line, standing still. With
  nothing working, the glass holds the **coral drink** while anything is
  unread, and stands **empty** when nothing is working and nothing is
  waiting — idle sessions don't fill it. It's a change of picture,
  not an animation: the tray protocol has none, and re-sending frames would
  cost the desktop a round trip per frame.
- With no session running and no session tab open, archived ones aside, the
  icon goes passive, and the desktop may hide it entirely.
- It's a StatusNotifierItem — the modern tray protocol — so on GNOME it
  needs an AppIndicator extension (Ubuntu ships one enabled). Preferences →
  *Show status icon* is the switch, and it says so when nothing on the
  desktop can show one.

## Tools a session can call

Every session Collins starts is offered a small MCP server of Collins' own —
`collins` in the session's `/mcp` list — so the agent can drive the window it
is running in. A session that runs with no tab (detached, or with no window
open at all) keeps its tools: a `notify_user` message goes to the
notification history and flags the session's row (and an open window
announces it, as it would any session's), a `show_image` picture is
kept with the session's attachments, a `show_diff` opens when you next open
the session, the terminal tools use a shell of the service's own, and
`open_in_editor` tells the agent there is no window showing the session.
`open_in_browser` needs a window, though not one showing the session.

- **`notify_user(message)`** — a notification titled with the session:
  a card inside the window while you're in Collins looking at another
  session, a desktop notification while you're away, and straight into the
  notification history when you're looking at that session already —
  the reply tells the agent which of the three happened ("The user was
  notified in Collins.", "…on their desktop.", or "The user is looking at
  this session; the message is in their notification history."). Clicking
  either goes to the session's tab, and the sidebar row stays flagged so a
  notification you missed is still waiting when you get back.
- **`set_session_title(title)`** — the session names itself, in the tab and
  the sidebar, and renames itself again when the work pivots.
- **`open_in_editor(path, line?)`** — put a file on your screen in the
  session's own editor pane, instead of hoping you click a path in the
  terminal.
- **`show_diff(what, file?, line?, side?, hunk?)`** — open the session's
  git page on a diff — `unstaged`, `staged`, `branch`, or any commit ref
  — and reveal a file in it, at a line (on the new side unless `side` is
  `old`) or at a hunk (1-based): "show me what you did" lands as the
  change on your screen rather than a pasted diff. The page is revealed,
  never focused; the reply tells the agent what loaded and what was
  revealed — the file's hunk count and the hunk it landed on; a line no
  hunk carries lands on the nearest hunk, and the reply says so.
- **`diff_context(files?, patch?, notes?)`** — read the git page back:
  which diff is loaded, the file and hunk you are looking at and the
  lines you have selected (with their text), every file in the diff with
  its hunks and their line ranges (a side a hunk has no lines on, like a
  new file's old side, reads `null`), and on request each file's patch
  (capped at 200 kB in all) and the notes and highlights on the page — so
  "this hunk" and "the lines I selected" mean the same thing to you both.
  It answers only while the page is open (the refusal names
  `show_diff`), and always as one JSON object: a reply too large to send
  is trimmed — the patches first, then the hunk lists, the notes, the
  file list, the selection's text — and says so under `truncated`.
- **`annotate_diff(notes, focus?)`** — put note cards on the diff: each
  note names a file, a line (or a hunk) and a summary, with an optional
  rationale and author, and appears under the hunk as an *Agent* card —
  review findings beside the code they are about. A batch lands whole or
  not at all: a file the diff doesn't hold, or a line outside its hunks,
  refuses the lot and the reply names the offender. `a` folds the agent's
  cards away.
- **`highlight_diff(marks, focus?)`** — attention marks on character
  ranges of the diff's lines, in six tones (`match`, `current`, `info`,
  `warning`, `error`, `dim`): the identifier a finding is about, the
  token that changed. Validated like the notes; the reply counts them.
- **`clear_diff_marks(file?, notes?, highlights?, user?)`** — take the
  agent's notes and highlights off the page, everywhere or from one file;
  your own notes stay unless `user` is true. Neither flag clears both,
  one alone names the kind (`notes: false` is "the highlights only"), and
  both false is refused.
- **`show_image(path)`** — show a screenshot, plot, or render in the in-app
  lightbox. An `http(s)` URL works too: Collins' service downloads it (25 MB
  at most) and the window shows its copy. The picture always comes to the
  window from the service, the way the attachments panel's and the
  composer's previews do; a window on another machine can show a file
  outside the project only when the session's agent named it (a
  `show_image` path, or an image in its replies).
- **`attach_pr(url)`** — put a pull request on the session's footer and
  sidebar row, live status and all — for a PR Collins can't spot on its
  own, like one opened by a subagent, or one the session is reviewing
  rather than authoring. Collins tells every session offered the tool to
  call it whenever a pull request becomes part of its work, so the PR a
  session opens, is handed or has a subagent open turns up on its row
  without your asking, whether or not the session has a tab.
- **`start_session(prompt, model?, effort?, permission_mode?, …)`** — spawn a **sibling session**: a new agent
  handed a prompt to begin on, working in parallel while the caller keeps
  going. The service starts it, and it turns up as a new running row in
  the sidebar. It never takes the place of the session you are looking at
  or the keyboard (a window that shows no session opens it), rings and
  flashes if it needs you, and unless told otherwise — `model`, `effort` (`low` …
  `max`) and `permission_mode` each override — runs on the **model, effort
  level and permission mode its caller is using right now** (one exception: a
  bypass-permissions caller's siblings come up in acceptEdits, so an
  unattended session can't mint more of itself). `worktree` starts it in a
  fresh git worktree or not, over the project's usual setting, and the reply
  says where the session really started: in its worktree, or in the tree it
  shares and why (no git checkout there, or the CLI couldn't cut one).
  `client_network: false` starts it without [client network](#client-access)
  whatever its caller has, and `true` starts it ready for one, or says in the
  reply that this service can't.
  A session not up within 12 seconds (a slow shell startup, a fetch) is
  answered for as still starting, and its prompt is typed once it is up. A
  prompt that can't be typed becomes a **Draft** row in the project: the agent
  never came up, you sent the session a prompt of your own first or left its
  agent, 10 minutes went by, or the service was stopped or restarted
  meanwhile.
  Spawned sessions get
  these same tools, so they can spawn siblings of their own. Ask a session
  for "a new session" and this is the tool it uses: Collins tells every
  session offered it that this is what the phrase means, unless you say
  otherwise. Asking for a subagent still gets you a subagent. It needs no
  window: with only the service running (the window quit, a headless
  server), the sibling starts all the same, with no tab, and is a running
  row in the sidebar of the next window that connects.
- **`read_terminal(terminal?, lines?)`** — read the terminal panel's tabs,
  text and scrollback, exactly as you see it — so "the error over there" is
  something the agent can just look at instead of asking you to paste it.
- **`run_in_terminal(command, terminal?)`** — type a command into an idle
  panel shell and run it, visibly, where you can watch it, interact with
  it, and keep the shell afterwards — a dev server, a REPL, a long build.
  Both say which are [Network terminals](#a-terminal-on-your-network); one
  whose network has ended is used only when the agent names it by its number.
  With no window on the session the command runs all the same, in a terminal of
  the session that is in front when you open it, and the reply tells the agent
  that nobody is watching. The session's row shows a small terminal while such a
  command runs. A command that finds the others busy gets another
  terminal, up to 8 for the session.
- **`open_in_browser(url)`** — open an `http(s)` page in your default
  browser, on the machine the window runs on (which, for a window
  connected over ssh, is not the session's: the reply tells the agent so,
  and warns it when the URL was a `localhost` one). For the page you'd
  want next — the PR it just opened, its dev server, a CI run.

  It is also the browser of every program the session runs. The agent's
  shell and its panel shells start with Collins' opener as `$BROWSER`
  and in front of `xdg-open` on `PATH`, so `gh pr view --web`, Python's
  `webbrowser`, a script's `xdg-open https://…` and the CLI's own links
  all land in the browser at your window — your laptop's, over a remote
  connection. An address of the session's machine (`localhost`,
  `0.0.0.0`, a loopback IP), a page that carries one as a query value
  (an OAuth page's `redirect_uri=http://localhost:…`, whose callback
  listens on the session's machine), anything that isn't an `http(s)`
  page, and anything the tool refuses (switched off, no window open, a
  sandbox that doesn't offer it) go to the machine's own `xdg-open` with
  your `$BROWSER` put back. A login that names its callback some other
  way still opens at your window, and over a remote connection its
  callback then can't reach the session's machine: finish that login
  from a shell on the service's machine, or switch the redirect off. Sandboxed shells don't get
  the opener. *Open shells' web pages here*, under the same group in
  Preferences, turns it off for shells opened after the change. A shell
  rc that rewrites `PATH` from scratch or sets its own `$BROWSER` wins
  over it.
- **`client_access()`** — read what the window lends the session of the
  machine it runs on, when that isn't the service's: whether commands may
  run there, and the machine's name. It changes nothing: what a session may
  use is yours to switch on, never the agent's.

Each tool asks for permission the first time a session calls it, like any
other MCP tool, and **each has its own switch** in Preferences → *Built-in
MCP tools* (all on by default): a tool switched off isn't offered to the
sessions Collins starts from then on, and a session already running when you
flipped the switch is refused if it calls it anyway.

## Starting sessions

- **New session** (tab icon in the header, or `Ctrl+Shift+T`) opens a
  new-chat screen in the **visible session's project** — no dialog
  needed; with no session visible, it asks for a folder. The button's
  menu also holds **Continue last Claude Code session…**, which resumes
  the most recent session in a folder (`claude --continue`), a one-off
  launch of the visible project with its worktree setting inverted, and
  **New chat (scratch folder)**.
- **Chats** is a pinned virtual project for work that has no repository:
  *New chat* on its header — or *New chat (scratch folder)* in the New
  Session menu — starts a session in a throwaway directory under
  `~/.local/share/collins/chats/`, pre-trusted, so a one-off question
  doesn't need a project to live in.
- **The first prompt is written on a new-chat screen**, not in the agent's
  console: the project's icon and name over the [composer](#prompt-composer),
  with a *New git worktree* checkbox at the left of its Send
  row (in a git project; ticked or not as the project's setting says —
  see below) and a
  **model picker** and an **effort picker** at its right, where a running
  session's model and effort menus sit. The model
  picker lists the same catalog the session's model menu does, and opens
  pre-selected on the CLI's own default — the model its settings resolve
  it to (`~/.claude/settings.json`'s `model`, the key `/model` writes,
  with a project's `.claude/settings.json` or `ANTHROPIC_MODEL` taking
  precedence the way the CLI has it), marked in the list and named on the
  button; an alias like `opus` marks the newest Opus. When nothing sets
  one, the button reads a bare *Default* and no row is marked. A pick is
  for this session alone: it is passed as `--model` on launch and the
  default is left as it was; with nothing picked nothing is passed, so
  the session runs on whatever the CLI resolves at that moment. The effort
  picker works the same way for `--effort`: it opens on the level the CLI
  keeps for the model the launch will run on — the `modelSettings` entry
  `/effort` saves, else a top-level `effortLevel`, or
  `CLAUDE_CODE_EFFORT_LEVEL` over both — and the levels on offer — *Low*
  to *Max* — are the ones that model takes, as the Models API reports
  them; a level the model can't take is greyed out. The effort follows
  the model: picking a different model lets any effort pick go, and the
  picker reads the new model's own default. Nothing runs
  until you press Send; then the agent starts with your prompt as its
  first turn, and the tab is an ordinary session tab from there. With
  nothing written, the button reads **Empty Session** instead — press it
  (or Enter) and the agent starts with no prompt, waiting at its own input
  box, the way a session used to open. `Ctrl+J`
  opens a terminal beside the screen just as it would beside the console.
- **Unsent screens are drafts.** As soon as there is text on the screen, or
  a terminal open beside it, it is kept: closing the tab or quitting Collins
  leaves a **Draft** row under the project in the sidebar (named after the
  prompt's first line, with a pencil mark, and renamed a moment after you stop
  typing when that line changes; a screen kept only for its
  terminal is called *Draft* and keeps the agent's mark), and clicking that
  row brings the screen back with the text, the checkbox, the model and
  effort picks, and the terminal panel as you left them. Send spends the draft; the row's
  trash button discards it. While the screen is still open, that same button
  closes the tab too — it is a close cross until something is written, and
  turns into the trash can with the pencil, since the click then throws the
  draft away along with the tab.
- With *Start new sessions in a git worktree* on, each new session works in
  a fresh worktree of its project, so it won't see uncommitted local
  changes. The worktree always branches from the remote's default branch
  as it is now: Collins fetches `origin`'s default branch on the
  service's machine before it types the launch (a failed fetch says so
  and the launch goes ahead on the ref the repository has), and the
  launch carries `worktree.baseRef` `"fresh"`, so a `"head"` in your own
  or the project's Claude settings doesn't apply to it. A launch that
  can't cut one (a repository with nothing committed yet, say) says so and starts in the project directory instead. If
  terminals were open beside the new-chat screen when a worktree launch was
  sent, Collins offers to `cd` them into the worktree once it exists — a
  terminal running a command is left alone. The choice is per project as
  well as global: *New sessions use a worktree* in a project header's
  right-click menu pins it for that project over the preference. Either
  way, one launch can go the other way without changing anything — *New
  session here (in a worktree)* / *(no worktree)* in the same menu, and
  the matching entry the New Session dropdown grows for the visible
  project.
- **Sandboxed sessions.** A *Sandboxed* checkbox beside *New git
  worktree* runs the session inside a [bubblewrap](https://github.com/containers/bubblewrap)
  filesystem sandbox: the project (its enclosing repository's `.git` and
  `.claude` included) is read-write, `~/.claude`
  and the toolchain caches (`~/.cargo`, `~/.npm`, `~/.gradle`, `~/.m2`,
  `~/.cache/uv`, …) are shared, `~/.local/bin` and the system are read-only,
  and everything else on disk — `~/.ssh`, `~/.config/gh`, the keyring, the
  other checkouts — is absent. **With *New git worktree* ticked too, the
  box is narrowed to the worktree**: the session writes its own worktree
  and the repository's git directory, which git needs, and nothing else
  of the repository — the main checkout, its `.claude` and the other
  sessions' worktrees are there to be read (the CLI copies from the
  checkout as it cuts the worktree, and git sees every worktree it has
  registered) and can't be written. Collins names such a worktree itself
  (two words and four hex digits, `calm-heron-3f9a`, on the branch
  `worktree-calm-heron-3f9a`) and makes its directory before the launch,
  because a box holds only what is there when it is built; the CLI cuts
  the worktree in it as it would any other. When the CLI removes the
  worktree — an untouched one as it exits, or on your answer to its
  question — what it can't finish from inside, the emptied directory and
  a branch that holds no commit of its own, Collins tidies once the tab
  closes. `$HOME` inside is a directory of the
  session's own, `~/.local/share/collins/sandbox/<box id>/home`: seeded
  once from `~/.claude.json` and diverging from then on (the CLI's
  onboarding, MCP approvals and per-project state inside stay inside;
  folder trust is mirrored in before every launch), kept across the
  session's resumes and restarts, shared with no other session — a fork
  and a `start_session` sibling each get their own — and removed when the
  session's transcript is trashed or deleted (unlinked, not trashed: it is
  derived data, and a transcript restored from the trash resumes in a
  fresh home). Before every launch Collins clears what stands in a
  mount's way in that home, a symlink above all: one planted there would
  otherwise stop the next launch. Permission prompts stay on inside unless
  **Skip permission prompts inside** is switched on (`--permission-mode
  bypassPermissions`; off by default): with no prompt the box is the only
  barrier, and what it does not bound is listed below. The
  boundary is the filesystem and the unix sockets that live on it, not the
  network: the CLI needs the API, and `~/.claude` is shared and writable
  (transcripts, the OAuth token, todos). **The box keeps an unattended
  agent away from your credentials and your other checkouts. It does not
  contain a hostile one**: some of what a session can write is run outside
  the box later, by you or by your next session. The part of that which
  can be pinned is bound read-only over itself: `~/.claude/settings.json`
  and `settings.local.json`, `~/.claude/plugins`, `skills`, `commands`,
  `agents` and `CLAUDE.md`, the repository's `.git/hooks` (for a linked
  worktree, its common git directory's), `~/.local/bin` — which is on your
  `PATH` — and a `claude` launcher that is a real file in a writable tree.
  Hooks and tools still run inside; installing one from inside fails
  (`pre-commit install`, `uv tool install`, `pipx install`), `/model` and
  `/effort` hold for the session only, as the CLI itself says, and a
  symlinked `settings.json` (a dotfiles setup) refuses the box until the
  switch below is on. One switch, **Let sandboxed sessions write settings
  and hooks**, hands all of it back. What stays writable from inside and
  runs on the host, switch or no switch: the workspace itself (its
  scripts and build files, its own `.claude/settings.json`, a hooks
  directory it carries such as `.husky`) — for a session started in a new
  worktree that is the worktree, and what it changed reaches the main
  checkout when you merge its branch; the repository's `.git/config`, where `core.hooksPath`,
  `core.sshCommand`, `core.fsmonitor` and the aliases live — it is left
  writable because branch tracking (`git push -u`) is written there, so
  the pin on `.git/hooks` narrows that way out without closing it; the
  hooks of a nested repository, a submodule or an allowed directory; the
  toolchain directories a build needs writable (`~/.cargo/bin`,
  `~/.gradle/init.d`, the artifacts cached in `~/.m2` and `~/.npm`,
  `~/.local/share/pnpm`, a version manager's shims); and in `~/.claude`,
  any of the pinned names that doesn't exist yet (a missing `CLAUDE.md`
  or `commands` can be created) or is a symlink (the link can be
  replaced; the Sandboxed chip names each one it couldn't pin). Read what
  a sandboxed session changed before you run it. **A sandboxed session is
  offered seven of the fifteen session tools**: `set_session_title`,
  `open_in_editor`, `show_diff`, `show_image`, `notify_user` and
  `attach_pr`, the ones that put something in front of you, and
  `client_access`, which only says what you switched on for it. Every session
  tool runs in Collins, on the host, outside the box — so the ones that
  read the host back to the agent (`read_terminal`, `diff_context`), write
  to it (`run_in_terminal`, `annotate_diff`, `highlight_diff`,
  `clear_diff_marks`), start another agent (`start_session`) or open a
  page in your browser (`open_in_browser`) are off
  inside a box until you switch them on: for every sandboxed session under
  *Tools a sandboxed session may call* in Preferences → Sandbox, or for one
  session in its Sandboxed chip. Collins decides which list a call is held
  to from its own record of the tab the caller runs under — the kernel
  names the calling process, and nothing a session sends says whether it
  is sandboxed or what it is offered — and refuses a tool that is off
  before anything runs. A tool switched off for every session under
  *Built-in MCP tools* is off inside a box too. Switched on, the three
  that reach the host apply a policy: `run_in_terminal` and
  `read_terminal` see only
  *sandboxed shells* (below), opening one when none is idle and never your
  own Ctrl+J shell, and `start_session` spawns the sibling inside a box
  that reaches exactly what its parent's does — the same plan re-issued
  for the sibling's directory, around a home of the sibling's own; the
  directory must lie inside the workspace or an allowed directory the
  parent was launched with
  (a sibling in `~/.ssh` is refused with the reason, and so is one inside
  a directory the parent holds only live — restart the parent first; a
  session working in a worktree can't spawn one either, since a sibling
  starts in the repository, which that box doesn't write — allow the
  session the repository first if it is to spawn siblings; and a sibling
  of a session in the main checkout runs in its parent's box, whole
  repository and all, worktree or not); the
  sibling is a session of its own from there, with a list of its own
  that starts as what its parent was launched with; an unsandboxed
  sibling from a sandboxed parent is never possible, and
  `bypassPermissions` is granted to a sibling only when it is sandboxed.
  A **Sandboxed** chip (a shield) leads the footer of a sandboxed tab and
  is absent everywhere else: it shows what the box was *launched* with —
  the workspace (the worktree of a session started in one, with the
  checkout under it as *Read-only*), whether the GitHub CLI login and the SSH agent went in,
  whether settings and hooks are read-only, and any of them that stayed
  writable because it is a symlink — and two lists. The
  **allowed directories** are this session's, *for this session only*:
  each with a remove button, plus *Allow a directory…* through the folder
  chooser. A
  directory is refused with the reason when it is, holds or lies inside a
  secret (`~/.ssh`, `~/.gnupg`, `~/.config/gh`, …), Collins' own state,
  your home or `/`, or the sandbox homes (no box is granted another's).
  **A sandboxed session's box is that session's alone — its home, and the
  directories it is allowed.** A directory allowed in one session's chip
  reaches that session and no other: not a session running beside it
  in that project, and not the next one started there. The second
  list, **New sessions of this project**, is the project's defaults: what
  a new session of it starts allowed. A directory gets there by the pin
  on its row in the first list, and leaves by the pin or by the remove
  button in the second. Defaults are a template, copied into a session's
  list once, when the session is started: pinning or unpinning one
  changes no session that already exists, this one included, and a
  session can drop a directory it started with without touching the
  defaults. A session in one of the project's worktrees shares the
  repository's defaults. A fork starts with a copy of what its origin was
  allowed, and a sibling spawned by `start_session` with what its parent
  was launched with; neither takes the defaults. Both lists land in
  `state.json`, and a session's goes when the session's transcript does.
  **A directory allowed while the session runs reaches it without a
  restart**: its row says *live*. A live grant is a FUSE
  passthrough (`bindfs`, mounted by Collins on the host into a directory
  of the box that the box itself can't write) — fine for reading and
  editing a source tree, slow for a build that hammers it. Under your
  home it answers at its real path through a link, while its physical
  path inside is under `/run/collins/grants` (`pwd -P` says so, and `..`
  out of it leads there, not to the real parent); under `/mnt`, `/media`,
  `/srv` and the like it is at its real path outright. Removing a live
  grant takes it out of the running session at once, open files
  included. A restart turns a live grant into a plain bind at its real
  path, which is what every grant present at a launch is — so removing
  one of *those* takes the restart too, and its row says *until restart*
  meanwhile. Where the machine can't deliver a
  grant live — no `bindfs` or `fusermount3`, no FUSE, mounts that don't
  propagate, a directory elsewhere than under your home or one of those
  roots — the row says *after restart* (its tooltip says why), and
  whenever the box doesn't hold exactly what is granted, or a share
  changed, the chip offers **Restart
  to apply**: the session exits cleanly and
  resumes in the same tab, in the same home, with the new plan. (A session with nothing to
  resume yet, a fork whose ID Collins doesn't know, and a session running inside another session's box
  can't restart themselves; the chip says so instead.) Under the lists,
  **Session tools: 7 of 15 on** unfolds into a check per session tool:
  what *this* session may ask Collins to do. A check you change is this
  session's own switch — it holds whatever the defaults in Preferences
  come to say, reaches no other session, and goes when the session's
  transcript does — and *Use the defaults* drops them all. Switching a
  tool off is refused from the next call on; one switched on is refused
  no longer, and the session is told it exists when it next starts (the
  CLI reads its tool list once, at launch). A fork starts with its
  origin's switches. A sibling spawned by `start_session` starts on the
  defaults less whatever its parent was denied, so a session can't come
  by a tool through a sibling; what its parent was given beyond the
  defaults stays its parent's. A **Sandboxed
  shell** — from
  the chip, or *New sandboxed shell* in a panel tab's right-click menu —
  is a terminal panel tab running inside the same box (titled *Sandboxed
  shell N*, its scrollback kept like any shell's): the answer to "what can
  the agent see?", and the only kind of shell the agent's terminal tools
  reach. A shell keeps the box it was opened in, so one left over from
  before a *Restart to apply* stays on screen for you — with a line saying
  so — and leaves the agent's reach, which is the point of the restart.
  When the agent exits by itself and no tab shows the session, a sandboxed
  shell runs on in its box **without the directories you had allowed while
  the session ran**: they are unmounted as the agent goes, and a command
  working in one fails with I/O errors. After you resume the session it is a
  shell of the old box. Allowing a directory again reaches the new box and
  not that shell: close it and open another.
  Ctrl+J keeps opening your own shell. The
  CLI's user-level MCP servers and Remote Control run inside the box too,
  and its own *sandbox* setting turns itself off there (the two don't
  stack). Whether a session is sandboxed is remembered per session (a fork
  of one included), so resuming it rebuilds the same box with the same
  permission mode; a sandboxed session is never backgrounded (`/bg`) or
  re-attached — the CLI's daemon would run it outside the sandbox. *Sandbox new sessions* (Preferences → Sandbox) and
  *New sessions are sandboxed* in a project header's menu set the default,
  exactly like the worktree pair. Two preferences hand things over: *Share
  GitHub CLI login* (your token goes in as `GH_TOKEN`; without it `gh` is
  logged out and HTTPS pushes fail) and *Share SSH agent* (the agent inside
  can push as you, signing with keys it never sees: the agent of your
  login session, the same one the service's unsandboxed terminals get; off
  by default). *Tools a sandboxed
  session may call* holds a switch per session tool: the default for
  every sandboxed session that has no switch of its own for that tool,
  running ones included. A row is greyed, and says so, while its tool is
  switched off for every session under *Built-in MCP tools* — as the
  chip greys its check; the row keeps its value for when the tool comes
  back. The checkbox and the
  project-menu item appear only where bubblewrap is installed and user
  namespaces work; the Preferences group is always there, its switches
  insensitive and its status row saying which is missing — and, where a
  box can be built, whether allowed directories reach a running session
  or apply at the next restart, and why.
- **Folder trust is asked once, up front**: the first launch in a project
  the agent doesn't trust yet asks *Do you trust this folder?* before
  anything starts, and records the answer where the agent reads it, so the
  question isn't asked a second time inside the terminal. Trust covers
  everything under the folder, worktrees included.

![The new-chat screen: the project over its composer, a worktree checkbox and a model picker on the Send row, the unsent prompt already a Draft row in the sidebar](/img/new-chat.png)

## Bulk actions & housekeeping

- **Select mode** (sidebar menu → *Select multiple sessions*) to open, star,
  archive, or trash many sessions at once.
- **Archive** sessions you're done with (kept on disk; toggle *Show
  archived sessions* to see and restore them). Whole **projects** can be
  archived from their header's right-click menu.
- **Archiving a session stops it**, with its tab open or not, and so does
  trashing or deleting its transcript. The agent is asked to exit first and
  ended when it doesn't. The row stays, greyed out, until the session has
  stopped, then slides away. **Undo** brings the row back, not the running
  agent: open the session to resume it.
  - An idle session is archived without a question. One that is working asks
    first, *Cancel* or *Stop and Archive*. Archiving several, or a project,
    asks once and says how many running sessions it stops and how many of
    them are working; their rows leave together, right away.
  - Preferences → **When archiving or trashing a running session** set to
    *Never Ask* leaves those questions out. Unsaved files in the editor and a command
    running in a terminal panel are still asked about, and *Cancel* there
    archives nothing. A trash or a delete always asks.
  - Another Collins window that has the session open closes its tab. If that
    tab has unsaved files, the question comes up there.
  - A transcript goes to the trash only once nothing writes it any more, so
    a trash can be refused: because the session would not stop, because a
    session was `/clear`ed into this one, or because a session Collins has no
    ID for runs in the same project.
  - A session that runs on as a **background agent**, because you sent it there
    with `/bg`, is **always asked about**, *Never Ask* or not. Collins does not
    fully support `/bg` agents: it has the CLI stop the agent
    (`claude stop`), and the CLI may delete the agent's worktree with it,
    uncommitted changes and all. The question names the worktree and says
    whether anything there is uncommitted. Only once the agent has stopped is
    the session archived, trashed or deleted.
    - While another session works in that worktree, the agent is not stopped
      and nothing is archived. Another background agent the CLI still lists
      there counts, even a finished one: remove it in the CLI's agent view, or
      take *Archive Only*.
    - Unsaved files, and a command in a terminal panel, are asked about before
      the agent is stopped, by whichever window has the session's tab. *Cancel*
      in any of them stops nothing.
    - While the agent is being stopped Collins starts nothing in its worktree,
      and no new session with a worktree of its own in that repository, since
      the CLI may hand it that very one: try again in a moment. A `claude` you
      type in another terminal is not held off. The other way round, an agent is
      not stopped while a session you just started with a worktree in that
      repository is still on its way into it. Two such sessions are missed: one
      whose Claude Code stood at a question (folder trust, a login) for more than
      two minutes and is answered while the agent is being stopped, and one
      started just before the Collins service restarted.
    - When Collins can't tell whether the agent stopped, it may still be about to:
      an agent's worktree stays held off for up to two minutes, and the agent in
      it isn't asked to stop a second time meanwhile.
    - Where Collins can't stop it, or can't tell whether it stopped, it says
      so and offers *Archive Only*, which does nothing about the agent. A trash or
      a delete is never done under a running agent.
    - Archiving several asks once for all of them, and names the ones that
      stayed in the list. A project is archived only when every agent in it
      was stopped, and otherwise you are told which were and which weren't.
    - Background agents started outside Collins in a project's directory, which
      Collins has no session for, are left running when the project is archived.
  - What it can't stop yet: a session after **`/clear`**, when you archive the
    new row it writes to, and, with a Claude Code that has no `--session-id`, a
    **fork**; stop those from their tab, or with the stop button of the row that
    shows them running.
  - Sessions that an earlier version archived while they ran are left
    running. Collins tells you about them once, in a notification that lists
    them and offers *Stop Them*.
- **Archiving a session in a git worktree** first asks whether to move
  the worktree to the trash — *Keep Worktree*, *Trash Worktree*, or
  *Cancel*, which leaves the session where it is. Either answer archives
  the session; the move itself waits until the session has stopped (right
  away without a tab, after the tab's exit with one). Preferences → *When
  archiving a session in a git worktree* turns the question into *Always
  Trash* or *Never Trash*. The trash keeps the worktree whole, uncommitted
  changes and all, and the archive's **Undo** (the snackbar's button, or
  `Ctrl+Shift+Z`) brings it back along with the session; its branch stays
  put meanwhile. A worktree the session left, one the agent already reaped
  on exit, or one another tab or background agent is still working in is
  never offered, and bulk archives leave worktrees alone. Restoring the
  session some other way, or after a later archive has replaced the Undo,
  leaves the worktree in the trash (restore it from there by hand if it
  matters — resuming otherwise recreates it fresh from its branch, as
  always). Repositories on a filesystem GLib will not trash on (a tmpfs,
  say) get an error instead, and keep the worktree.
- **Archiving reaches claude.ai too** (on by default — Preferences →
  *Archive on claude.ai too*): a session you've remote-controlled from
  claude.ai, or teleported in from it, has a sibling on the web's session
  list, and archiving (or restoring) it here archives (or restores) that
  sibling as well, so the two lists stay in step. Best-effort: archiving
  locally never waits on the network, and a failure over there is logged,
  not surfaced. (Uses an undocumented CLI endpoint — see
  [How It Works](/guide/how-it-works#archiving-on-claude-ai).)
- **Delete archived sessions…** (sidebar menu) clears the lot in one go,
  and the confirmation spells out the damage first: how many transcripts,
  in which projects, and how many sessions it has to stop. Any dialog that would empty a project out offers to
  keep it in the sidebar as an empty header, so *New session here* still
  works.
- **Delete archived sessions automatically** (Preferences → *Session
  behavior* → *Delete archived sessions after*, a number and a unit: days,
  weeks, months or years; 0, the default, keeps them forever). Once a day
  Collins moves the transcript of every session archived at least that long
  ago to the system trash — recoverable, like *Move transcript to trash* —
  along with what the app kept for it. The clock runs from the moment a
  session was archived (restoring it resets the clock; sessions archived
  before this setting existed start theirs at the upgrade), a session that
  is still running waits for the next day, and a project this empties out
  is kept in the sidebar as an empty header. Sessions hidden only because
  their whole *project* is archived are left alone. A month counts as
  thirty days and a year as 365.
- **Export as Markdown…** (right-click) writes a session transcript to a
  readable Markdown file: the service renders the transcript and the
  window saves the text where you choose. **Move transcript to trash…** (recoverable) and
  **Delete permanently…** are the only actions that touch a transcript
  file, and always sit behind a confirmation.
- The row's menu also carries the small stuff: **Reveal transcript** (the
  `.jsonl` in your file manager), **Open In…** (the session's directory,
  in any app the desktop offers), **Open in new window**, **Rename to
  match PR**, and **Repair session link** for a row whose detached agent
  the app lost track of. Project headers get **Open on GitHub** where the
  checkout has a github.com remote.
- **Open in [Ghostty](https://ghostty.org)** resumes a session in an
  external Ghostty window instead of an embedded tab (shown when `ghostty`
  is on your `PATH`). It, **Reveal transcript** and **Open In…** are
  *local extras* (see *Sessions & terminals*): a window on the service's
  machine has them.

## Caffeine Mode

The coffee cup at the right of the header keeps the computer awake and the
screen on while an agent works unattended — click it to toggle; the cup
fills while it's on.

- **Right-click it for a timer**: *Until idle*, 1, 2, 3, 6 or 12 hours,
  or *Indefinitely* — so a long build can't leave the machine awake
  all week because you forgot. The time left counts down beside the cup.
- **Until idle**, the default, hands the deadline to the sessions instead
  of the clock: as long as any session is working, in a tab or running
  with none — the same barber pole the session list shows — the machine
  stays awake. An archived session doesn't count. Five
  minutes after the last one stops, Caffeine Mode dozes but stays armed: a
  session picking work back up — tomorrow morning included — takes hold of
  the machine again, until you click the cup off.
- **Over a remote connection**, *Until idle* counts the service's sessions the
  same way, so this computer stays awake while any of them works. While the
  connection is down no session counts, so the machine may sleep once those
  five minutes are over.
- **Keep screen on** decides how far "awake" goes: on holds the screen
  too; off (the default) lets the screen blank while the computer still
  can't sleep — for an overnight run you don't want lighting up the room.
- **On at launch**, by default: every launch arms Caffeine Mode on the
  Until-idle timer, so the machine stays up while a session works and
  dozes when none does. Preferences turn that off, or pick another
  duration for it.

## Multiple windows

Open additional windows from the New Session button's menu or with
`Ctrl+Shift+N`. Windows share one session list and state, and a session
only ever runs in one tab: clicking a session another window already has
open raises that window instead of resuming a copy. Each window shows one
session, so a second window is how to look at two at once.

**Move a running session to a window of its own** from its sidebar row's
right-click menu, when its window has another tab that
[stayed open](#one-session-a-window): the tab is lifted out and dropped into a fresh window
live — the agent keeps running, and its scrollback, panel, and editor come
along.

## Client access

When the window shows a service on [another machine](./remote), a session
runs there and knows nothing of the computer in front of you: the devices on its
network, the phone on its USB port, its tools. The **Client access** chip in the
session's footer, a small laptop, lends it one or both of two things:

- **Network**: the session's connections to the networks your computer is on
  go through your computer. Any program in the session reaches a device there
  by its address, with nothing to configure. The chip then reads *Client
  network* in the accent colour.
- **Commands**: the session can run commands on your computer. The chip then
  reads *Client access* in the warning colour.

Both are off until you tick them, and take effect at once. On the new-chat
screen they can be ticked before there is a session: the one *Send* starts has
the access from its first prompt on. A draft you come back to starts with both
off.

**It belongs to the session, not to its tab.** Switch to another session or
detach, and the access stays, with whatever it is running. The session's row in
the sidebar then wears the same small laptop, its tooltip says what the session
may do, and **Stop Client Access** in the row's right-click menu takes it back
from there. The status icon's menu says how many sessions have access, also
with every window closed to the panel. A session that starts another one (the
`start_session` tool) passes on what it has at that moment: the new session's
row has the mark from the start, and that is where you stop it. Ask for a new
session *without client network* and it starts as an ordinary one, outside the
network namespace, with Network off (Commands is passed on all the same).
Stopping the
first session leaves the ones it started with what they have; *Stop Client
Access* then says how many other sessions still have access.

Archiving a session, or its project, or trashing its transcript stops the
session, and the access ends with it; Undo brings the session back without
either. A session you opened from *Show archived sessions* keeps its access
while a tab shows it or the list does. When the agent has exited and another
window holds on to its shell, the access ends after half a minute, unless a tab
here shows that shell.

**Network stays with a session while it keeps running.** After the window has
lost the service and come back, or was quit and started again, a session that is
still running has it again by itself. Once the session ends, stopped, closed with
its tab, archived or trashed, from this window or another, Network is off, and
you tick it again after resuming. *Restart to enable* and *Restart to apply*
restart the agent in place and keep it. It is kept for the connection it was
ticked on: over another [connection](/guide/remote), to the same service too, you
tick it once more. (A copy of a service that answers at the same address with the same SSH
host key is the same service, as far as SSH can tell.)
**Commands is never remembered** past the connection: it
is off after a reconnect, when you connect to another service, and after a quit,
which says so in its dialog.

The chip is not shown in a window on the service's own machine, where a
session has all of this already.

### Network

```bash
curl http://192.168.1.20/          # a board on your desk
adb connect 192.168.1.31:5555      # a phone on your Wi-Fi
ssh -F /dev/null pi@192.168.1.40
```

`ssh` refuses the files of `/etc/ssh/ssh_config.d`, whose owner it can't see from
such a session, on a system that has any (Ubuntu and Fedora do). `-F` with a file
of your own, or with `/dev/null` for none, leaves them out.

The box names the networks it lends: the private ones your computer is on by
Ethernet or Wi-Fi, or your own list under
[Preferences → Client access](#preferences). An edit to that list applies at once
to the sessions that have Network, and a computer that changes networks stops
lending the old one and lends the new one within seconds.

**What it carries is TCP over IPv4.** Name lookups, everything else on UDP,
`ping` and IPv6 still leave from the service's machine, where the same private
range may be a different network. So reach a device by its address, not by a name
only your network knows. A device that announces itself by mDNS is found with
Commands: run the discovery tool on your computer
(`collins-client avahi-browse -rt _http._tcp`) and connect from the session to
the address it prints.

**A session is launched able to use it, or not.** Ticked on the new-chat screen,
the session is. In one that was launched plainly the box can't be ticked, and
*Restart to enable* exits the agent and resumes the conversation in the same tab.
While a session launched so is on its way, the box says so, in whichever window
you look at it, and offers no restart.
*Start new sessions ready for client network* in [Preferences](#preferences)
launches every new session so. That makes a session ready and lends it nothing:
you still tick **Network** to allow it. A box that is ticked can always be
unticked, also where it could not be ticked: in a session that was not launched
able to use the network, or while your computer is on no network.

The service's machine needs `pasta` (the `passt` package) and `nft` (the
`nftables` package), which Collins' packages recommend, Linux 6.5 or later, and a
system that lets your user make a network namespace. The box says what is missing, as `collins-service --check`
does. Ubuntu 24.04 with its own `passt` can't do it as shipped: it restricts user
namespaces, and that package has no AppArmor profile for `pasta`. A `passt` whose
package has one works, as 26.04's does.

A session launched this way differs from a plain one in a few ways:

- `sudo` and other setuid programs don't work in it, so nothing in it can make a
  FUSE mount either.
- A device that doesn't answer shows as a connection that opened and was reset.
- A program left running after the session ends has no network at all.
- The session's network is open to the other processes of your user on the
  service's machine.

**Lending a network also lends what your computer serves on it.** Your computer
has an address there too, so a session can reach what listens on that address: a
dev server on all interfaces, `sshd`, a database, a container's published port.
A firewall on your computer that filters only what comes in from the network does
not stop it. What listens on `localhost` alone stays out of reach.

#### A terminal on your network

A tab of the [terminal panel](#terminal-panel) is an ordinary shell of the
service's machine, also in a session that has Network. For one that is on the
session's network, so that what you type reaches your devices too, press **Open
Network Terminal** in the chip's popover, or pick *New network terminal* in the
menu of a panel tab. Both work while the session is able to use the network and
this window lends it.

The tab is called *Network* with a number, and has the chip's icon. `Ctrl+J` never
brings it up, and it can't be moved to another session's panel. Otherwise it is a
terminal like the others: it keeps running, with what runs in it, when you
switch to another session or quit the window, and it ends with a session that you
stop or archive. It carries what the session's network does and has the same
limits: TCP over IPv4 by address, and no `sudo`.

- **It is the network of one run of the agent.** When the agent restarts or
  leaves, the terminal has no network at all, not the internet either, and it
  stays that way after a resume. Its tab then says *(ended)*, and **Open New**
  above it opens another in the same folder; the old one closes, unless a command
  runs in it.
- **It never runs as an ordinary shell instead.** With no network to join, a
  reopened one shows its history and waits until there is one.
- Take the network back, and an open one stays: it reaches what the service's
  machine does, as the agent then does.
- A window of an older version shows one that another window opened as an ordinary
  terminal.

#### A terminal of your computer

**Open Local Terminal** in the chip's popover, or *New local terminal* in the menu
of a panel tab, opens your own shell on the computer you sit at, in your home
folder. It lends the session nothing, so it needs neither *Network* nor
*Commands*, and the agent's terminal tools can't read it or type in it.

It belongs to the tab and not to the session. Switching to another session closes
it, unless a command runs in it, which keeps the tab open; detaching, closing the
tab and quitting the window hang it up as closing any terminal does (what you
started with `nohup` runs on), and it isn't restored.
With the service on your own computer there is no such item: every panel terminal
is one.

### Commands

Ticking it grants the session your user account on this device: any command,
with no question before each one, for as long as the box is ticked. The
popover lists the last ten commands run here, each with its exit status, and
says when another one of your devices serves the session.

The session uses it through `collins-client`, a program on the `PATH` of
every session and its terminals:

```bash
collins-client uname -n    # your computer's name
collins-client adb devices # the phones it sees
collins-client sh -c 'cd ~/dev/alpha && make'
rsync -e 'collins-client --ssh' ./out/ client:Downloads/out/
```

`collins-client --ssh` takes the arguments `ssh` would, which is how `rsync`
copies files through it; the host name is anything you like, since there is
one place it can go. A sandboxed session can use it too: its box is around
what runs on the service's machine.

A command starts in your home directory. Its standard input, output and error
are carried over, its exit status is the session's to read, and it runs with
no terminal, so an interactive program has none to talk to. When a command
can't be run, `collins-client` always says so in a sentence on standard error
and exits with status 255. With the box unticked that is:

```
collins-client: the Collins window has not allowed commands on its machine (tick Commands on the session's Client access chip)
```

Unticking the box, *Stop Client Access*, the end of the session, a lost
connection and quitting Collins end what is running. A window that crashes or
is killed ends them too: a small helper process, started with the first command, outlives the window just
long enough to do it. What a command started and left running in the
background after it finished, or moved out of its own process group, is not
ended, as with `ssh`.

**When Network can't be used**, because the service's machine can't do it or for
what it doesn't carry, a command reaches a device all the same: run the tool on
your computer and let the session read its output, as in `collins-client curl
http://192.168.1.20/`. The *Networks* list is no bound on that: a session with
Commands reaches whatever your computer can.

Commands need Linux 6.5 or later on the service's machine (every release Collins
is packaged for has it); on an older kernel the popover has no Commands box.
Whoever runs the service can switch commands off for every client with *Commands
on clients* in [Preferences](#preferences).

## Session environment

Variables that a session and its terminals start with, one `NAME=value` to a
line. There are three lists, each over the one before:

1. **Session environment**, in [Preferences](#preferences): every session.
2. **Client network environment**, in Preferences: sessions launched able to use
   a [client's network](#network).
3. **Environment…**, in the right-click menu of a session's row or tab: that
   session alone.

```bash
# a comment
EDITOR=vi
PATH=/opt/tools/bin:/usr/local/bin:/usr/bin:/bin
DATA_DIR=/srv/{session}
PORT={port}
```

A value is used as it is written: no quotes, no `$VARIABLES`, no `~`. Two words
in braces are filled in. `{port}` is a free port on the service's machine, the
session's own and the same in its terminals; `{session}` is the session's ID, the
one it started with: a `/clear` does not change it in what already runs. A
variable that asks for one there isn't is left out.

In Preferences a list is one line, its variables separated by a semicolon and a
space, and it is saved whole or not at all. So a value with a semicolon before a
space, or at its end, can't be written there: put it in a session's own
*Environment…*, or in your shell's startup file.

`HOME`, `USER`, `LOGNAME`, `SHELL`, `XDG_RUNTIME_DIR` and Collins' own variables
can't be set. *Environment…* shows the lines it did not keep. One for `TERM`,
`COLORTERM` or `VTE_VERSION` does nothing, since they describe the terminal. A
`PATH` replaces the one there was, with `collins-client` still in front.

**A program has what it started with.** Every change reaches the next terminal you
open. When the agent takes it depends on the list:

- *Session environment* and the session's own: once the session is stopped and
  opened again. The footer's *Restart to apply* and *Restart to enable* keep the
  terminal the agent runs in, and those variables with it.
- *Client network environment*: each time the agent is started with a client's
  network, *Restart to enable* included. A session started without the network,
  or whose network could not be had, does not have it. After *Restart to enable*,
  open a new terminal for the panel to have it too. A `PATH` in this list is the
  agent's whole `PATH`, with `collins-client` in front, without what your shell's
  startup file adds: put a `PATH` in *Session environment* or in the session's own
  lines instead.

The port is picked anew when a session is stopped and opened again, and nothing
reserves it. A fork starts with none of its origin's own lines, and a session
another one starts with none of that one's. An agent sent to the background with
`/bg` has the environment of the CLI's own background process instead.

**In a [sandbox](#starting-sessions)** the variables are inside the box, so a
token in one is a token the sandboxed session has. They are also those of the
shell that starts the box: a `PATH`, `PYTHONPATH` or `LD_PRELOAD` that names a
folder the session can write to lets it out.

The service keeps the lists in `state.json`, as plain text in a file only you can
read.

### An adb server for each session

`adb connect` is made by the adb *server*, and a session finds the one that
already runs on the service's machine, outside its
[client network](#network). Give each session a server of its own, with this in
*Client network environment*:

```bash
ANDROID_ADB_SERVER_PORT={port}
```

Then, in a session with **Network** ticked, have the agent run:

```bash
adb start-server
adb connect 192.168.1.31:5555
```

Once the server runs, `adb` in the session's terminals talks to it. To start it
by hand, use a [Network terminal](#a-terminal-on-your-network), where any `adb` is
right whichever comes first. An ordinary terminal is outside the session's
network: a server started there reaches nothing on yours, and the agent's `adb`
uses it too, until `adb kill-server`.

**To pair a phone** that has *Wireless debugging* on, in a Network terminal:

1. On the phone, *Pair device with pairing code* shows an address with a port and
   a six-digit code. Run `adb pair 192.168.1.31:37251` with that port, and type
   the code.
2. Run `adb connect 192.168.1.31:40123` with the port on the *Wireless debugging*
   screen itself, which is another one.
3. `adb devices` lists the phone, for the agent as well.

`adb` can't find the phone by itself, since its discovery is not TCP: read both
ports off the phone, and don't use the QR code. With **Commands** ticked and `adb`
on your computer, `collins-client adb mdns services` lists them. The phone trusts
the key of the server it was paired with. All your sessions' servers share one,
but for a server that an agent in a [sandbox](#starting-sessions) started.

Run `adb kill-server` before you end the session, or the server stays behind with
no network.

## Web interface

The service can offer pages to a phone's browser over HTTPS, on a private
network: your LAN, or a VPN such as WireGuard or Tailscale. It is off until you
switch it on, and nothing of Collins is on a network before that. A paired phone
lists your projects and their sessions, starts and resumes them, and opens a running
one in the Claude app, which is where you type to it.

It is set up in Preferences → *Service* → **Web interface**:

- **Serve the web interface** starts it, on the machine the service runs on.
- **Listen on address** is one address of that machine on the private network,
  `192.168.1.20` say. `*` listens on every address the machine has, and
  `0.0.0.0` on every IPv4 one: that includes a public address, if it has one. A
  name, or a public address by itself, is refused. There is no plain HTTP.
- **Port**: 7443, or any other from 1024 up.
- **Allowed sources** lists who may connect: addresses and ranges, separated by
  spaces (`192.168.1.31 192.168.2.0/24`), or `*` for every address, public ones
  included: pairing is then all that keeps a stranger out. Whoever can reach the
  machine can also use up the 32 connections, or pause pairing with ten wrong codes
  (ten minutes, and a notification each time), so keep `*` for a machine that the
  internet does not reach. Empty, it is nobody. A connection
  from anywhere else is closed before it learns that Collins is there.
- **Names** are names the machine has on your network, if you use one in the
  address bar.

Below them, **Status** says whether it listens, at which address, and what is in
the way if it does not or if nobody is let in, with the certificate's fingerprint
and the day it runs out. `collins-service --check` has a `web:` line for a box with
no window. The certificate is made with `openssl` (3.0 or later), which the packages recommend: if
it was missing, install it and switch the web interface off and on again.

A phone needs two things, once each: to trust the certificate, and to be paired.

### Trust the certificate

Collins makes a certificate of its own for the address, and the phone has to be
told to trust what signed it, once. Android takes only a certificate authority's
certificate for that, so Collins makes an authority, has it sign the one
certificate, and throws the authority's key away without ever writing it to
disk: nothing is left that could sign for another site.

Open `https://192.168.1.20:7443/cert` on the phone and go past the warning
(*Trust this certificate* on the projects and pairing pages leads there too). The
page shows the certificate's fingerprint. Compare it with the one in Preferences
(*Status*), or the one `collins-service --web-pair` prints on the service's
machine, before you install anything.

- **Android**: *Download the certificate*, then in Settings search for *CA
  certificate*, choose *Install anyway* and pick the file. Firefox ignores it
  until *Use third party CA certificates* is on in its secret settings (tap the
  logo in *About Firefox* until they appear).
- **iPhone** (written from Apple's documentation, not tested on one):
  *Download the profile*, install it under *Profile Downloaded* in Settings,
  then switch it on under General → About → *Certificate Trust Settings*.

Open the page again and the warning is gone. Chrome can go on marking an address
as not secure after you went past its warning there; an incognito tab shows
whether the certificate is trusted. **Another address or other names
make a new certificate**: each phone has to trust the new one, and the old one can
be removed from it. *Status* says when it last changed.

Listening on `*` or `0.0.0.0`, the certificate is for every address the machine had
when it was made. Once a phone is paired it is not made again when the machine gets
another one, so that no phone has to trust a new one unasked: *Status* says that the
certificate is not for the new address, and a phone shows the warning there, until you
press **Renew certificate**.

The certificate lasts a little over two years, and *Status* warns from 30 days
before its end. **Renew certificate** in Preferences makes the next one, for the same
address: each phone shows the warning again until it trusts that one, and stays
paired. If it cannot be made, the old one goes on being served.

Don't run another HTTPS service that the phone trusts on the same address or
name, on whatever port: to a browser the two are one site in what matters for
cookies, and that service would be sent the one Collins gives the phone.

### Pair a phone

An allowed source gets the certificate's page and the pairing page, and nothing
else until its browser is paired. Press **Pair a phone** in Preferences, or on the
service's machine:

```bash
collins-service --web-pair
```

Either shows an address, a code, the certificate's fingerprint and a QR code. Scan
the QR code with the phone's camera (or open the address and type the code), give
the phone a name and press *Pair*. The code is good once, for ten minutes, and
opening the page does not use it up: the button does.

- `NO_COLOR=1 collins-service --web-pair` draws the QR code with no colours, for
  a dark terminal.
- **Every pairing is a notification**, in Collins' windows and in the bell's
  history: *A device was paired with the web interface from 192.168.1.31: Pixel*.
  With no window attached it runs the [notification
  command](#knowing-what-s-happening), if you have set one, and the next window
  that connects announces it. The name at the end is the phone's own choice.
- **If you did not just pair a phone, somebody else did: revoke it.** Preferences
  lists the **Paired phones**, the one seen last first, each with its name, when it
  was last seen, when it was paired and from which address, and a *Revoke*;
  *Revoke all* puts out every one. On the service's machine:

  ```bash
  collins-service --web-devices       # id, name, paired, last seen, from
  collins-service --web-unpair ID     # that one, or `all`
  ```

  A revoked phone is refused at its next request, whatever page it has open. Its
  browser keeps no page; it may keep the project icons it was shown for up to a
  week. The sessions it started run on. Switching the web interface off unpairs nobody: a
  paired phone is let in again when it is back on.
- **A revoke that could not be saved** (a full disk) still holds: the phone is out,
  Preferences and `--web-devices` say *A revoke is not saved yet*, and the service
  tries again every minute. If it stops first, it removes the list of phones, and
  every phone has to be paired again. Two gaps are left: a service that is killed,
  or crashes, before the revoke is saved, and one that stops when it can neither
  write nor remove the list (a disk gone read-only). Either starts again with the
  old list, and lets the phone back in. Revoke it again then.
- **Ten wrong codes pause pairing for ten minutes**, for everybody and for a right
  code too, which is a notification as well. A paired phone goes on working.
- **Unpair this phone** on its page ends its pairing there and then. The phone's
  name, when it was paired and from where are kept beside the certificate, in
  `devices.json`; the secret its browser holds is not, only a hash of it. There is
  room for 20 phones, and one that lost its cookie, or was paired before you
  changed the port, still counts and is still listed, until you revoke it.
- The phone's browser has to be a browser: a form that does not say it comes from
  Collins' own page is refused, so a script cannot pair, nor another site do
  anything with your phone's pairing.

### What the phone shows

- **Projects**, in the sidebar's order: *Favorites* if there are any, *Chats*, then
  your projects as you arranged them, each with when it was last active and how many
  of its sessions are open or unread. A project that ships a
  `project-icon.svg` wears it here and over its own page, as in the sidebar; the
  icon is read in the background, so a new one shows on a reload half a minute later.
- **A project's sessions**, newest first, thirty to a page. A favorite is under
  *Favorites*, as in the sidebar. What you archived is not listed, even while the
  window shows it, and neither is a draft. With nothing running, the form that starts a new
  one ([below](#start-a-session-from-the-phone)) is above them.
- **A running session** keeps its place in that order, in a card with a border. A tap opens
  it in Claude, and *Details* its page here; one with no link opens that page. While a
  project has one, the form is behind a **New session** button.
- **A session that isn't running** has gray text and no border, as in the sidebar.
- **A row with a border has a bar down its left edge**, gray at rest. On a session it is
  green when a finished run is unread and red when you interrupted it, and one that
  isn't running keeps those two, as in the sidebar. The row says *Unread* or
  *Interrupted* too.
- **A session at work** has the sidebar's barber pole down the edge of its row, and
  so does the row of a project with one in it, which says *Working* too. The stripes stand still on a phone
  set to reduce motion.
- **A session with pull requests** has the sidebar's mark before its title: one for
  all of them, saying what they are and what needs you.
- **A session**: its title, the beginning of its first prompt, its state, and every
  pull request linked to it, oldest first, each with its mark, state and checks. A tap opens one on GitHub.
  The status is the last one Collins fetched; loading a page doesn't ask GitHub.
- **Attachments**, a button on the session's page, lists what the window's
  [attachments panel](#attachments-panel) has: images the session showed or mentioned,
  and files it sent you. A tap opens an image, a video, a sound, a PDF, a web page or
  any text in a new tab; every row has a **Download** button, and a tap on any other
  kind of file downloads it. What a browser can play is up to the browser.
  An HTML report runs its own inline scripts and styles, but can't load anything or
  reach Collins, so one that loads its charts from a CDN, or pictures from
  files beside it, shows without them. A file over 50 MiB, or one that is no
  longer there, is listed and can't be opened.

A page is as it was when it loaded, the barber poles included: reload it to see what
changed.

**Open in Claude**, on the page of a running session that is under Remote Control, does
what a tap on its row does: the session opens on claude.ai, or in the Claude app if
the phone has it. Either marks the session as read, here and in every Collins window,
until its next run ends.
Remote Control is Claude Code's: `/config` in Claude Code can turn
it on for every session. The projects page has a line when your settings, or the
machine's managed ones, switch it off; it has none when nothing sets it, since Claude
Code's own default then decides and Collins cannot see it.

To keep it on the phone's home screen, pair the phone, open your projects, and choose
*Add to Home screen* (or *Install*) in the browser's menu; on an iPhone, *Share* →
*Add to Home Screen* (not tested on one).
It is called *Collins*, has its icon, and opens on your projects in a window of its
own, without the browser's bars. [Trust the certificate](#trust-the-certificate)
first: Chrome installs no page it warns about, and adds a plain shortcut instead,
which opens in a tab. If the app on an iPhone asks to be paired again (it may not share
Safari's cookies), type the code there: the QR code opens Safari.

### Start a session from the phone

A project's page has a **New session** form (behind a button while sessions run
there) with what the window's own screen asks:
the prompt, the model and the effort, *Sandboxed* where the service can make a
[sandbox](#starting-sessions), and *Worktree* in a git checkout. They start as they
do in the window: Claude Code's own defaults for that folder, and the project's for
the two boxes. The effort list follows the model.

- **Start** opens a page that waits for the session and ends with **Open in Claude**.
  A session with no Remote Control link after a minute says so, with what your
  settings have to say about it. The page is this phone's alone, and forgotten after
  half an hour; the session is in every window's sidebar from the start.
- **If no sandbox can be made** for a session that asked for one, it does not start,
  and its prompt becomes a draft: nobody at a phone sees the warning a window has in
  the terminal. A sandboxed session that cannot have its sandbox back is not resumed
  from the phone either. A Collins window says why.
- **A folder Claude Code does not trust yet** has to be trusted in the form first,
  with a box that is never ticked for you.
  A folder that has Claude Code's or Collins' own files in it (your home folder,
  say) can't be trusted from the phone: do that in a Collins window.
- **A prompt is not lost.** A form that is refused comes back as you wrote it, and
  what cannot be typed into the session (it never came up, or somebody was there
  first) becomes a draft of the project, in every window's sidebar. If the draft
  cannot be saved either, the page has the prompt for you to copy.
- **What you write is saved as you type**, a second after you stop and when you
  leave the page: [drafts](#drafts-on-the-phone).
- **Pressing *Start* twice starts one session.**
- If Claude Code asks something at its terminal before it takes a prompt, the
  phone can't answer: open the session in a Collins window. The prompt is typed
  after that.

**New chat**, on the *Chats* page, asks for the prompt, the model and the effort, and
gives the chat a folder of its own. **Resume** is on every session that is not
running, and brings it back as the window would, into its own sandbox if it has one.

#### Drafts on the phone

What is in a *New session* or *New chat* form is a **draft** until it is started: the
same drafts as the window's. One written on the phone is a *Draft* row in every
window's sidebar, and one written in a window is on its project's page, above the
sessions. A tap opens it in the form; *Delete* asks first.

- The line under *Start* says **Saved**, or why it is not. What you typed since the
  last *Saved* is on the page alone: if the page goes while there is no connection, so
  does that. *Start* does not leave the page while Collins does not answer.
- **Two writers on one draft make two drafts.** If a window (or another phone)
  changed the draft you are writing, your text goes on in a draft of its own, and
  the page says so. If a window writes over a text from the phone that it never
  showed, the phone's is kept as a separate draft and a notification says so. A
  draft that you open in a window, change and send, or discard from the sidebar,
  leaves no copy.
- A draft that was started or deleted somewhere else is not started again by a page
  that still has it: the text becomes a new draft, and *Start* starts that one.
- In a browser with scripting off there is a **Save draft** button instead.
- There is room for 50 drafts in a project and 200 in all, before the phone asks you
  to delete some.

Tried in Firefox on Linux; not measured in Chrome, and not tested on an iPhone.

#### Add a project from the phone

**Add project**, at the end of the projects, takes the whole path of a folder on the
service's machine (`~/dev/thing`), and can trust it for Claude Code. Folders that
hold Claude Code's own files (`~/.claude`) or Collins' (`~/.config/collins`, the
sandboxes) are refused, and so is everything in them and above them, your home folder
and `~/.config` included: trusting a folder trusts all that is below it. A window can
still add those.

### Who counts as an allowed source

What Collins sees is the address a connection comes *from*, so:

- **Behind NAT, everybody looks like the router.** Where a router or a VPN
  gateway rewrites addresses, a whole network arrives as one address, and
  allowing it allows all of them. Give the phone an address of its own
  (WireGuard and Tailscale do).
- **The machine itself is never let in by a range, nor by `*`.** Any address the service's
  machine holds counts as the machine itself, whichever interface it is on, and
  has to be listed by itself (`192.168.1.20`) or it is refused. That keeps the
  programs on that machine, a [sandboxed session](#starting-sessions)
  included, from reaching the pages because your LAN is on the list. To try the
  pages in a browser there, add the address.
- **A container with an address of its own is another host.** One on a bridge
  (Docker's `172.17.0.0/16`) connects from that address, which is not the
  machine's: allow such a range only if you mean its containers.
- On a system that lets a program use an address it does not have
  (`net.ipv4.ip_nonlocal_bind=1`), Collins cannot tell which are its own. It
  says so, and lets in only what is listed address by address.

A connection carries one page and lasts a minute at most (ten for an attachment), and 32 of them can be
open at once.

## A service that serves less

The window shows what its service serves. `collins-service` serves everything,
so on it you won't notice. Another program can serve the same API with less
([Implementing a server](/api/#implementing-a-server)), and what it doesn't list
is hidden rather than greyed out:

| Without | Gone from the window |
| --- | --- |
| `git` | The footer's branch, the git page and its toggle, *Git pull* and *Checkout* |
| `files` | The file tree, quick open, project icons, and the worktree box and *Git pull*, since whether a folder is a checkout is a question about its files. The editor stays, and its banner says the service has no files. A window on another machine can't browse the service's folders, so where it would pick one it asks you to type the path |
| `prs` | Pull request chips, pages and menus, the gh notice |
| `sandbox` | The *Sandboxed* checkbox and pin, the footer chip, the Preferences group |
| `tools` | The attachments panel, the session tool switches; a drop or an upload says no in a toast |
| `jobs` | *Clone repository…*, *Generate Icon*, new scratch chats, *Repair session link* |
| `usage` | The usage panel, the *Token use* group, *Generate Icon*; the model menus use a built-in list |
| `background` | The running rows of the CLI's own background agents, *Repair session link*, the background poll |
| `shells` | The terminal panel, its toggle and Ctrl+J |
| `composer` | Typing into the composer: keys go to the agent, Send and the model and effort menus type into an empty box only, and a closed draft is kept rather than put back |
| `internal` | *Restart service* and the CLI path row |
| `reach` | The footer's *Client access* chip and new Network terminals, the *Start new sessions ready for client network* and *Commands on clients* switches, the *Client access* group |
| `env` | *Environment…* on a session's row and tab, *Session environment* and *Client network environment* in Preferences |
| `web` | The Preferences group *Web interface* |

The one exception is a `collins-service` older than this window, which an
upgrade leaves running and which lists none of these. Nearly everything is
hidden then too, and a banner says *This service predates this window* with a
**Restart service** button.

## Preferences

Every preference is saved in one of two files under `~/.config/collins/`:
the ones that describe what Collins does for your sessions in `state.json`,
the ones that describe this computer's window in `ui-state.json` (see
[App state](./how-it-works#app-state)). The dialog shows the difference as
two pages, **This device** and **Service** (headed with the service's host
name and, under it, which server that is); a group that has settings of both kinds, such as *General*, *Session
behavior*, *Pull requests* and *Git*, appears on both under the same title.
The search covers both pages: each page's tab says how many settings it
matched, and the page showing is switched to the other one when it has no
match and the other has.

Terminal **font**, **scrollback** size, **easy copy & paste** (on by default),
a **terminal color theme** (Dracula, Solarized, Gruvbox, Nord, Catppuccin,
Tokyo Night, Monokai, One Dark…), the **composer's** switches (the typing
trigger, Enter behavior, the floating button),
the editor's **color scheme**, **font**, **line numbers**/**hidden
files** toggles, the width below which it shows a **single column** and the
screen width at or below which it **opens in a window** instead of a panel
(1600 px; 0 never), the
app's **Dark / Light Mode** (system / light / dark), the **Notifications**
group — the **In-app notifications** switch, the **Sound** picker (the
desktop theme's sounds, five bundled chimes, or a file of your own), the
card's **Card theme** pin (follow app / light / dark), **Bells from other
sessions**, and **Announce finished runs**, with the service's **Notification
command** and its *Send test* button on the *Service* page (the group has a
half on each page) — the
**language** (English, Magyar, Deutsch, Español, Français), the sidebar's
**Show folder paths in sidebar** and **Show Claude usage** toggles and its
**Project icon size**, a **Tab drag handles** switch (on; off, panel tabs
drag plainly and each panel gets a drag grip), a
**Token use** group directly under General that gathers everything that runs
Claude on your behalf — the **Session title model** and **Icon generation
model** pickers (each with a **None** option — it replaced the
*Auto-generate session titles* switch, and is the icon picker's default), an
**Auto-renew the Claude login** switch (on) for the throwaway run that repairs
an expired login — off, the usage panel just says to run `claude` yourself —
**Resume interrupted sessions** (*Reopen*, *Continue* or *Off*) for what a crash or a reboot
took, where *Continue* is the one choice that has Collins send your sessions a prompt
nobody asked for ([what it says and to whom](/guide/service#telling-them-to-go-on)), and which also says when the service, and so the sessions, come back if it does
not start with its machine, and
the **Model list** row, which is free — followed by a switch for each of the
**built-in MCP tools** the agent can call, the **status icon**, **Reopen the
last session**, a **Sandbox** group — **Sandbox new sessions**, **Skip
permission prompts inside**, **Share GitHub CLI login**, **Share SSH
agent**, **Let sandboxed sessions write settings and hooks**, and a
status row saying whether bubblewrap was found and whether allowed
directories reach a running session — what to do **when quitting with running sessions** (leave
running / ask / stop sessions / hide) and **when archiving or trashing a running session**
(ask / never ask; it is [stopped](#bulk-actions-housekeeping) either way), **Archive on claude.ai too**, **Delete
archived sessions after** (a number and a unit; 0 never), **Exact busy
tracking from the agent** (on: the sidebar's working indicator reads the
CLI's own progress announcements) with a **Poll for background sessions**
fallback (off), the service's two switches for
[client reach](/api/sessions#client-reach) on the *Service* page —
**Start new sessions ready for client network** (off: whether a new session is
launched ready to use the network of a client that [lends it](#client-access),
which still takes ticking *Network* on the session; on a service
that cannot make such a launch the switch is unavailable, with the reason
under it) and **Commands on clients** (on: whether a client may offer its
machine to a session for commands; off, the service asks no client to run
anything and ends the commands already running on clients, at once;
switched back on, it reaches each client the next time that client
connects) — the variables sessions start with (**Session environment** and
**Client network environment**, both empty: see
[Session environment](#session-environment)) — **Check for updates** (the once-a-day look at GitHub's latest release, through `gh` or
anonymously), a **Pull requests** group — the PR page's **Text size**,
whether a first prompt that links a pull request by URL **attaches it
to the session** (on; a bare "PR 183" is not enough), whether sessions are **renamed after their pull
requests** (off), and whether the marks are **refreshed at launch**
(on) — a **Git** group for the git page — the diff's **Layout** (automatic /
split / stacked), **Line numbers**, **Wrap long lines**, **Highlight
changed words** and **Hide whitespace changes**, **Show untracked
files**, **Commits per page**, and a **Default parent branch** to measure branches against when
git shows no stack and no pull request names one — a **Web interface**
group ([Web interface](#web-interface)) — a **Client access**
group, in a window connected to a service on another machine — its
**Networks** row is the subnets this device may lend a session, separated by
commas; empty, the row follows the device: the private networks it is on by
Ethernet or Wi-Fi, never a VPN's or a container's. **Detect** fills the row in
with those of the moment, and they are kept when you apply it, as a typed list
is: a kept list is fixed, wherever the device goes. It bounds
[Network](#client-access) and not Commands — and the **Footer
apps** list — reachable from
the sidebar menu or `Ctrl+,`.

A **search bar across the top** filters the whole screen as you type, and it
has the focus the moment preferences opens, so the way to a setting is to
type a word from it — a section heading, a word from a description
(*Ctrl+C*), or an option folded away inside a row (*Dracula*, *Magyar*).

The *Token use* rows and the tool switches are also the first thing a fresh
install sees: a **Before you start** dialog shows them once, before any of
those runs happens, along with the `claude` CLI in use — or, on a launch
that can't find one, the path box that asks where it is (see
[Getting Started](/guide/getting-started#first-run)).

![Preferences dialog](/img/preferences.png)
