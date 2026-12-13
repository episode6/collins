---
name: capture-screenshots
description: >-
  How to capture screenshots of the Collins app for PR descriptions, docs, or
  demos: launch a throwaway instance alongside any real/debug instance (a
  freshly generated COLLINS_APP_ID and per-run scratch directories are
  mandatory, so concurrent agent sessions never collide), stage fake session
  data, and render the window to a PNG in-process — headlessly, so no window
  appears on the user's screen. Use whenever a UI change needs a screenshot of
  the running app, including before/after comparisons. Covers capturing only —
  embedding/hosting the image is handled by the separate publish-screenshots
  skill.
---

# Capturing Collins screenshots

## Rule 1: generate a fresh app identifier for every run

GTK applications are single-instance per application id. If an instance with
the same id is already running, launching "again" does not start a new process
— it just activates the existing window. Your staged demo data never appears,
and you may end up screenshotting someone else's sessions instead.

That applies to the user's installed `com.episode6.Collins` and the
`start-debug` instance `com.episode6.Collins.Debug` — but **also to other agent
sessions**, which are frequently capturing at the same time. A shared, fixed
e2e id collides exactly like the real one does, so derive a unique id per run
rather than hardcoding one:

```bash
E2E=$(mktemp -d)                                    # unique scratch tree, see Rule 2
RUN=r$(basename "$E2E" | tr -cd 'A-Za-z0-9')        # e.g. rtmp4mK9zQx1
export COLLINS_APP_ID=com.episode6.Collins.E2E.$RUN
```

The `r` prefix matters: a GApplication id element may not start with a digit,
and `mktemp` names sometimes do.

Never capture from the user's live instance (real or debug) — always launch a
dedicated e2e instance with staged data.

## Rule 2: isolate all data, in a per-run scratch tree

Point every data source at a scratch directory **created fresh for this run**
(`E2E=$(mktemp -d)` above — never a fixed path, which two concurrent runs would
fight over) so the run neither reads nor writes the user's real state:

```bash
export COLLINS_PROJECTS_DIR="$E2E/projects"     # session transcripts
export COLLINS_CLAUDE_CONFIG="$E2E/claude.json" # echo '{}' > it
export COLLINS_CHATS_DIR="$E2E/chats"           # throwaway chat working dirs
export COLLINS_UPLOADS_DIR="$E2E/uploads"       # drops and pastes; swept by the sessions the service knows
export COLLINS_KEEPER=none                      # no keeper: the capture's service ends its sessions when it stops
export XDG_CONFIG_HOME="$E2E/config"            # app state lives in config/collins/state.json
export XDG_STATE_HOME="$E2E/state"              # saved panel-terminal history
```

Redirecting `XDG_CONFIG_HOME` also hides `gh`'s credentials from the app, so a
footer PR chip captures as a bare `#72` with no CI glyph (Collins refreshes PR
status with `gh pr view`/`gh pr list`, which then fail auth). Add
`GH_CONFIG_DIR="$HOME/.config/gh"` when the shot is meant to show the glyph.

**`COLLINS_KEEPER=none` is not optional either** (PR-3.6). A capture builds
`App()` with no `e2e_service.start_service`, so the window spawns its
`collins-service` detached for the fresh app id, and that service would
spawn a `collins-keeper` detached too; neither is ever stopped, and the
keeper would hold the capture's shells for good (five such pairs were
found on the dev box after the first keeper-era captures). With the
keeper off the service forks its own ptys and ends every session when it
is stopped, as before the keeper.

**`COLLINS_CHATS_DIR` is not optional.** On its first scan every instance
reaps chat directories that none of the sessions it discovered point at. An
instance reading staged transcripts discovers no real chats, so it treats the
user's entire real chats root as orphaned — and "only empty ones" is no
safety net, because a live chat that hasn't written a file yet has an empty
directory. Omitting this override deletes the working directory out from
under the user's running chats.

**`COLLINS_UPLOADS_DIR` has the same shape of hazard.** The service removes
the upload directory of any session it does not know once it is a day old
(`uploads.sweep_orphans`), and an instance on staged transcripts knows none
of the user's sessions, so on the default root it would judge every real
`~/.local/share/collins/uploads/<id>/` an orphan. Three things stand in the
way, and none is a reason to drop the others: the service refuses the sweep
when the projects directory is overridden and `COLLINS_UPLOADS_DIR` is not
set (`uploads.sweep_refusal`, logged once; `XDG_DATA_HOME` does not count,
since a user may export it for real), `with-headless-display.sh` and
`scripts/run_e2e.py` export a scratch one when the caller set none, and the
recipe above sets it. A check that wants the sweep to run (none does yet)
must set `COLLINS_UPLOADS_DIR` itself. Never isolate a run by `HOME` alone:
with a scratch `HOME` and the user's own `XDG_DATA_HOME` inherited, the
service reads "the CLI's own" projects directory under the scratch home, the
refusal does not fire, and the sweep runs against the user's real uploads
root. Set `COLLINS_UPLOADS_DIR` whenever `HOME` is redirected.

## Rule 3: capture headlessly

Wrap the capture in `.agents/capture-screenshots/scripts/with-headless-display.sh`
so no window ever opens on the user's screen:

```bash
bash .agents/capture-screenshots/scripts/with-headless-display.sh \
  python3 .agents/capture-screenshots/scripts/capture.py <repo-root> "$E2E/shot.png"
```

It runs GNOME Shell in `--headless` mode on its own session bus and its own
Wayland display, renders there, and tears the whole thing down afterwards —
adding roughly two seconds of shell startup. Multiple runs can't collide: the
display name is unique per invocation. If a headless compositor isn't available
it warns and falls back to the current display, so the capture still succeeds,
just visibly.

**The command gets the headless display, not the headless bus.** The shell
has a session bus of its own, but the wrapped command still runs with the
user's `DBUS_SESSION_BUS_ADDRESS`. Anything that reaches "the compositor" over
D-Bus — `org.gnome.Mutter.RemoteDesktop` (synthesized keys and pointer),
`org.gnome.Shell.Screenshot`, `org.gnome.Mutter.ScreenCast` — therefore
reaches the **user's live desktop**: synthesized input is typed into whatever
they have focused. A script that needs those finds the headless shell by its
process (`gnome-shell --headless --wayland-display=$WAYLAND_DISPLAY`), reads
`DBUS_SESSION_BUS_ADDRESS` from its `/proc/<pid>/environ`, connects to that
address, and refuses to run when it is missing or equal to its own
(`scripts/spike_split_1_end_to_end.py`'s `headless_bus_address` is the
pattern).

`HEADLESS_SIZE` sets the virtual monitor (default `1920x1200`). Keep it
comfortably larger than the window you're capturing — the compositor constrains
a window to its monitor, so a monitor the same size as the window yields a
shrunken shot (a 1100×720 monitor gives a 1034×688 window).

Without this wrapper the window appears on the user's desktop and takes focus
for the whole settle period, interrupting whatever they're doing.

The wrapper also cuts the headless shell and the command off from audio
(`PULSE_SERVER`, `PIPEWIRE_REMOTE` and `CANBERRA_DRIVER` pointed at nothing).
A headless shell shares the user's sound server, so every compositor bell the
app rings — `check_notifications.py` rings a dozen a run — and every
notification sound it plays would otherwise come out of the user's speakers
with no window to explain them. `HEADLESS_AUDIO=1` keeps the sound for a run
whose point is to hear it.

## Staging demo data

`.agents/capture-screenshots/scripts/stage-demo-data.sh <dir>` — script paths
in this skill are from the repo root — writes a ready-made scene (two
projects, one favorited session, saved panel history for the first
alpha-widgets session `$U1`). Adapt it, or hand-roll following these rules:

- Transcripts live at `projects/<encoded-cwd>/<uuid>.jsonl`. The directory
  name is the session's cwd with every non-alphanumeric character replaced by
  `-` (e.g. `/home/me/dev/foo` → `-home-me-dev-foo`). Filenames must be
  UUID-shaped or they're ignored.
- Each transcript needs at least one line carrying `timestamp`, `cwd`, and a
  `user` message whose text doesn't start with `<`:

  ```json
  {"type":"user","timestamp":"2026-07-25T14:12:03Z","cwd":"/home/me/dev/foo","message":{"role":"user","content":"Fix the widget"}}
  ```

- `config/collins/state.json` controls presentation. Useful keys:
  - `names`: `{uuid: title}` — deterministic row titles for the screenshot.
  - `favorites` / `archived`: lists of uuids (a project whose sessions are all
    favorited or archived shows an empty header — count 0).
  - `expanded_groups`: groups start **collapsed**; list `"proj:<project-name>"`
    for each project plus `"fav:"` for favorites. (The fold state is the
    device's since PR-3.3: a fresh `ui-state.json` takes this list once, as
    its seed; an existing one keeps its own.)
  - `settings`: set `"welcome_seen": true` (otherwise the first-launch
    welcome dialog — collins/welcome.py — opens over every shot; leave it
    unset only to shoot that dialog), `"title_model": "none"` (otherwise
    the app spawns headless `claude` runs to title your fake sessions);
    `window_width`/`window_height` size the shot (1100×720 reads well) —
    but they are this device's settings, which live in `ui-state.json`
    (`device.settings`), not here: stage them there. A device key left in
    `state.json`'s `settings` is migrated over `ui-state.json`'s on the
    service's first start (a staged `state.json` has no `service_id`), so
    which size a shot gets would depend on a race; `capture-docs.py` moves
    any it finds into `ui-state.json` and its `--size` / `--set` write each
    key to the file its side reads.
- Saved panel-terminal history is plain text at
  `state/collins/panel_history/<uuid>.txt`; a session with a file there
  replays it when its tab's panel opens.

## Capturing

Compositor screenshot APIs are locked down on GNOME Wayland (the Shell D-Bus
call is AccessDenied for unprivileged callers, and no CLI grabbers are
installed), so don't fight the compositor: render the window in-process
instead. `.agents/capture-screenshots/scripts/capture.py` launches the app
from a given source tree, waits for the first paint, renders the window
widget tree via Gsk to a PNG, and quits:

Putting the three rules together — a complete, collision-free, invisible run:

```bash
E2E=$(mktemp -d)
RUN=r$(basename "$E2E" | tr -cd 'A-Za-z0-9')
bash .agents/capture-screenshots/scripts/stage-demo-data.sh "$E2E"

export COLLINS_APP_ID=com.episode6.Collins.E2E.$RUN
export COLLINS_PROJECTS_DIR="$E2E/projects"
export COLLINS_CLAUDE_CONFIG="$E2E/claude.json"
export COLLINS_CHATS_DIR="$E2E/chats"
export COLLINS_UPLOADS_DIR="$E2E/uploads"
export COLLINS_KEEPER=none
export XDG_CONFIG_HOME="$E2E/config"
export XDG_STATE_HOME="$E2E/state"

bash .agents/capture-screenshots/scripts/with-headless-display.sh \
  python3 .agents/capture-screenshots/scripts/capture.py <repo-root> "$E2E/shot.png"
```

Every later capture in the same run reuses that exported env, so the shots stay
comparable. Take the whole block as the starting point rather than reassembling
it — the pieces that look boilerplate (a unique id, `COLLINS_CHATS_DIR`, the
headless wrapper) are the ones with teeth.

Optional flags, for shots beyond the default sidebar-only window:

- `--open-session <uuid>`: wait for the store to discover that session, then
  open its tab. The tab spawns a real shell and types the provider CLI into
  it (`claude --resume <uuid>`), so with a staged fake uuid the top terminal
  shows the CLI's startup/trust prompt — fine when the shot is about the
  surrounding chrome, not the agent conversation.
- `--panel` (requires `--open-session`): also open the tab's secondary
  terminal panel — e.g. to demo restored panel history for a staged session.
- `--settle-ms <n>`: delay before the shot (default 2500).

Under the headless wrapper nothing appears on screen at all. Always **look at
the resulting PNG** before using it; a blank or half-populated frame means
the store hadn't settled (raise `--settle-ms`).

## Refreshing the docs screenshot set

One command recaptures every screenshot the docs site and the README embed:

```bash
bash .agents/capture-screenshots/scripts/refresh-docs-screenshots.sh <repo-root> [scene ...]
```

It stages the docs scene with
`.agents/capture-screenshots/scripts/stage-docs-data.sh <dir>` (three projects,
each a git checkout wearing a `project-icon.svg`; MCP config; a usage fixture;
transcripts with models, tokens and edited files; pull requests on the sidebar
rows via `session_prs`; an attachments gallery; and a `claude` shim in
`<dir>/bin` that clears the screen and renders demo output for `--resume`),
then runs `scripts/capture-docs.py <repo-root> <out.png> --scene NAME` once
per scene behind the headless wrapper, with the isolation env from above
**plus** `COLLINS_USAGE_FIXTURE=<dir>/usage-fixture.json`, `HOME=<dir>` (so
paths render as `~/dev/...`) and `PATH=<dir>/bin:$PATH` (so the typed command
is the shim). Scenes: `main-window`, `hero` (the README's
`data/screenshot.png`, also cropped to its sidebar column as `sidebar.png` —
not the docs site's `hero.png`, which is a copy of the `new-chat` shot),
`quick-switcher`,
`session-details`, `mcp-servers`, `preferences`, `terminal-panel`,
`composer`, `pr-page` (a fabricated `prdetail.fetch` reply — nothing reaches
GitHub), `pr-stack-rail` (the same scene with `--pr-stack`: the PR in a
five-PR stack, the neighbours' statuses staged in the window's cache, so
the page shows its stack rail), `editor-panel`, `editor-picker` (a PR shot: the editor with nothing
opened — with `--set editor_width=380`, below the `editor_narrow_width`
setting, that's the narrow pane's picker column; `editor-panel` at the same
width is its file view with the back button), `attachments-panel`,
`git-page` (the session's git page on its working tree — the staged
alpha-widgets checkout has a two-commit branch over `main`, an unstaged
edit, a staged one and an untracked file; shot at 2000×1100 on a
2560×1440 headless monitor so the compositor doesn't maximize it),
`git-page-notes` (the same page on the branch's diff, with an agent note
and a highlight landed through the page's own doors),
`notifications` (rows staged
straight through the app's notification center, the sheet opened from the
bell — no real bell rings), `notification-card` (the same rows, two of them
shown as in-app cards over the session through the window's card stack,
their auto-hide clocks stopped), `preferences-notifications` (a PR shot,
not a docs one: the Preferences dialog filtered to the Notifications
group), `connect-dialog` (the app menu's Connect to… over one staged ssh connection
written to `ui-state.json`, the add form filled in; Test and Connect are
never pressed, nothing reaches a network), `sized-for` (a second bare
`SocketLink` on another device attaches to the tab's pty and takes the size,
so the tab is pinned under its *Sized for* banner; the shim clears
scrollback too, or the redraw shows the typed command above it) and
`path-picker` (the service-side folder picker on `~/dev`, titled as the
sites title it; the entry is put back to `~/dev/` through the picker's quiet
setter once the listing has landed) — the remote guide's three —
`server-switcher` (the sidebar title's service quick switcher dropped down
over three staged ssh connections, on the home page and the remote guide;
the menu is its own surface, so `capture()` renders the popover apart and
pastes it under its anchor, autohide off so it maps without a grab — the
same `popover_shot` hook serves any scene that leaves a popover open
*pointing down, centred under its anchor*: the paste position is assumed,
not read, so a flipped or slid popover lands in the wrong place; an
unmapped one fails the shot; a third item `"right"` in `popover_shot` is
for one that opens beside its anchor, as a stack node's does:
`--pr-stack-actions`, a PR shot of the `pr-page` scene with the gh stack
extension staged and a node's popover open, and `--pr-stack-confirm`,
the question its *Merge up to* asks; `--pr-stack-hidden` stages three
members hidden below the rail, and `--pr-stack-menu` opens the header
button's right-click in the node popover's place, its *Merge stack and
archive session* row pressed with `--pr-stack-confirm`: the staged PR is
in the middle of its stack, so that question is the not-the-top warning),
`welcome` and `welcome-cli`
(the first-launch dialog with the CLI found, and with it not found — the
shot runs with `welcome_seen` set back to false, and the not-found one
hides the service's `claude` from remotecli and seeds `~/.local/bin/claude`
for the service's prefill), and `new-chat` (also copied to `hero.png`, the docs site's hero).
Name scenes to redo only those. `capture-docs.py` takes `--size WxH` and `--set KEY=JSON`,
which edit the staged `state.json`'s settings before launch — that is how one
staged tree serves every window size and panel width.

Two traps the driver already handles: `new-chat` runs last, because the draft
it writes to `state.json` would show as a Draft row in every scene shot after
it; and the shim's output is wrapped at ~58 columns, so the terminal beside a
PR page or editor doesn't rewrap it. Look at every PNG before committing.

## Before/after comparisons

Capture "before" from a temporary worktree of main — the first argument to
`capture.py` selects the source tree, and the staged data is shared:

```bash
git worktree add "$E2E/main-wt" origin/main
bash .agents/capture-screenshots/scripts/with-headless-display.sh \
  python3 .agents/capture-screenshots/scripts/capture.py \
    "$E2E/main-wt" "$E2E/before.png"   # + env as above
git worktree remove "$E2E/main-wt"
```

The worktree lives inside this run's own `$E2E`, so concurrent runs don't
collide there either — but do remove it, since the repo's worktree list is
shared.

Crop to the region that changed with Pillow (installed system-wide), e.g.
the sidebar is the leftmost ~417px at the default 1100×720 size:

```python
from PIL import Image
Image.open("shot.png").crop((0, 85, 417, 420)).save("shot-sidebar.png")
```

Publishing the PNGs somewhere embeddable is out of scope here — see the
global `publish-screenshots` skill.
