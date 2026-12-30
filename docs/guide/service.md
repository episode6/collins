# The service

Collins is two programs. **`collins-service`** runs your sessions: every
agent's pty, the terminal panel's shells, the sandboxes, the shared state
(`state.json`), the session tools' MCP socket, every `gh` and `git` call
Collins makes for you, and everything that spends tokens. **`collins`**,
the window, is a client of it: it connects over a Unix socket, renders each
session in a terminal and hosts the workbench around it. Quitting the
window, or losing it to a crash, ends nothing: the agents keep working on
the service, and the next window picks them up.

Nothing about the window looks different because of the split, by design.
What changed is what *quit* and *close* mean, below.

::: tip Same machine, or not
Both halves run as the same user. They usually share a machine; a service
on another machine is reached over ssh, with the socket forwarded — see
[A service on another machine](./remote).
:::

The window is not the only possible client. The protocol the socket speaks
is specified in [The service API](../api/), under the MIT license, for any
other tool that wants to drive a service.

## What runs where

| The service | The window |
| --- | --- |
| Agent processes, on ptys it holds; the screen model of record for each | A terminal per session, painted from the service's stream |
| `~/.claude`: transcripts, the CLI's trust entries, its login | The sidebar, composer, editor, git page, PR pages |
| `state.json`: names, favorites, archives, drafts, PR records, notifications, the pty table | `ui-state.json`: appearance, geometry, keybindings, panel layouts, `open_tabs` |
| Busy and finished-run detection, `/bg` handoffs, the agent list | Notification cards, sounds, the status icon, Caffeine Mode |
| The session tools' MCP socket, the sandboxes and their grants | Dialogs and what you type |
| `gh`, `git` reads for PRs, titles, usage, icon generation, login repair | The update check (it describes the window's package) |

The window never reads a session's state off its own terminal: busy, the
session a terminal belongs to, whether a prompt would land are the
service's facts, sent as events. The window keeps a mirror of the store and
of the settings that the service keeps current.

## Starting

You never start the service by hand. When the window starts it looks for the
service's socket (`$XDG_RUNTIME_DIR/collins/<app id>/api.sock`) and,
finding none, starts one: `systemctl --user start
collins-service.service` where `systemctl` exists and the unit is
installed, else it spawns `collins-service` itself, detached. The unit
ships in the `collins-service` package of every channel (the `.deb`, the
RPM, the PPA and the AUR; the window's `collins` package depends on it), at
`/usr/lib/systemd/user/collins-service.service` with the keeper's beside
it. For a pip or pipx install, `collins --install-desktop` writes both
units beside the launcher, and `collins-service --install-server-units`
writes only the units, needing no GTK, for a headless box
(`--uninstall-server-units` disables and removes them). Both point
`ExecStart` at the install's own commands. **The packages do not
enable it**: nothing runs until a window asks, and nothing starts at login.
To have it run from login, enable it yourself:

```bash
systemctl --user enable collins-service.service
```

When the socket takes longer than the window's wait, the window asks
systemd: a unit still starting (a slow cold start) or still stopping (a
graceful stop ahead of the start) is waited for, up to about 90 s in all;
one that is `failed` or stays `inactive` (a stale `ExecStart` from an
older install, a service exiting with an error), or is `active` with no
socket where the window looks (a unit running under another
`XDG_RUNTIME_DIR`), is not trusted again by that window, which spawns the
service itself from then on, says so once in a toast ("The Collins
service is running unmanaged"), and trusts the unit again the next time a
systemd-started service answers. `journalctl --user -u
collins-service.service` says why the unit failed.

A service spawned without the unit has no restart policy; one the unit
runs is restarted on failure. A source checkout (`data/install.sh`
installs the launcher and icons, no unit) spawns the service too: with no
`collins-service` on `PATH`, the window runs `python3 -m
collins.service.main` from its own checkout. With one on `PATH` (a
package or a pipx install), a bare `python3 -m collins` spawns that one,
which runs the installed code, not the checkout's; `./start-debug` puts
the checkout on `PYTHONPATH` so whichever `collins-service` it spawns
imports the checkout, and the debug launchers (`data/install.sh`'s hidden
entry, `scripts/install-debug-launcher.sh`'s Debug + Pull) run it. So a
debug launch ends the debug instance's running sessions, the keeper
included, unless the debug window is still open: then it only raises
the window (and Debug + Pull skips the pull). The debug instance
(`./start-debug`, app id `com.episode6.Collins.Debug`) always spawns its
own, with no unit, beside your real one: the script first stops any
service (and keeper) already running under the debug id, so the window
and the service it then spawns both run the checkout it was started from. It shares your config directory
and so your `state.json`: run the debug instance and the real one one at a
time.

A second `collins-service` for the same app id finds the first's lock and
exits 0.

A package upgrade never restarts a running service: the new window keeps
talking to the old service for as long as their protocols overlap. To
run the new service code, use **Restart service** (below). The first window
after an upgrade from a service older than v0.2.0 hides nearly everything, and
its banner has the button.

## Quitting, detaching and reopening

A tab is a view over a session's terminal on the service.

- **Detach** (the close dialog's default answer) closes the view and
  leaves the session running. The row becomes a *running row* (a grey guide
  line, the blue barber pole while the agent works); opening it attaches to the
  session as it stands, mid-turn included. **Opening another session**
  detaches the one the window shows, with no question: a window shows one
  session at a time. The [terminal panel's
  shells](./features#terminal-panel) run on with the session. A tab with
  unsaved editor changes or text you have not sent stays open instead, and a toast says so; see
  [One session a window](./features#one-session-a-window). A new session
  nobody used ends instead of being detached.
- **Exit Session** (the close dialog, the header's stop button, the stop
  button on any running session's sidebar row, with a tab or without) asks
  the agent to exit. A session you asked to stop (an exit, *Stop
  Sessions and Quit*) stops even if its window goes before the agent has
  left: the service runs the graceful exit and, when the agent ignores
  it, ends the session itself. Stopping a session from the sidebar ends it
  for every window connected to the service: one on another machine that has
  it open closes its tab, asking first about unsaved editor changes.
- **Archiving or trashing a session** stops it the same way, whichever
  window asks, and so does archiving its project; see
  [Bulk actions & housekeeping](./features#bulk-actions-housekeeping).
- **Quit** detaches every tab (unless *When quitting with running
  sessions* says otherwise). With sessions running, the quit dialog says
  so and offers *Quit*, *Stop Sessions and Quit* (each agent asked to exit
  first, as quitting always did before the service) and *Keep Running (Hide
  Window)*. The status icon's Quit detaches every session whatever the
  setting. Commands in the terminal panels run on too, but for one whose
  session's agent has exited: that one ends with its tab, and the dialog
  says so first. The status icon belongs to the window: it goes with it, though
  the sessions keep running. A New Thread whose first prompt was never
  sent, and a tab whose agent has already exited, end with the window:
  nothing of theirs is left to keep running.
- **Reopening.** The window records the tabs it has open on this service
  and the one in front (`open_tabs` and `last_active_session` in
  `ui-state.json`), and reopens the one in front at the next launch, and
  after a reconnect that finds the window empty: a session the service
  still runs is attached, one that ended meanwhile (a restart, a crash of
  the service) is resumed with `claude --resume`. A session with no ID yet
  is found again by its terminal for as long as that runs. A tab
  whose session ended and that stands on a question about unsaved changes
  does not keep the one in front from coming back. The others are running
  rows for as long as they run.
- A crash or `kill -9` of the window ends nothing.

A session counts as running only while its CLI runs: a shell left behind
after the agent exited is not a running row, and opening that session
resumes it. A shell with no agent in it that no window shows — a launch
whose `claude` never started, or a detached session whose agent has quit
on its own — is closed by the service rather than kept: it is no running
session, and nothing would ever attach to it. A fresh launch is given
time first: a shell whose `claude` has never been seen running is held for
30 s from the last sign of its startup (its spawn, or its startup file
still at work, with the typed command unread) and checked again at the
hold's end, so neither a slow `.zshrc` nor a detach or a crash of the window
right after Send closes a healthy launch; attaching cancels the check, and a
restart of the service begins the hold again. A session a window has just
asked for is that window's to show: if its `claude` ends at once, the shell
is kept until the window attaches, for 2 s at most. A `claude` stopped with Ctrl+Z
is kept as well, though no running row shows it. The service refuses to
spawn a second CLI on a session that is already running ("This session is
already running in the Collins service"); the window attaches instead.

A finish or a message that arrives while no window is open is in the bell
when the next window connects, unread, not on the desktop: nothing was
there to announce it, and the window does not announce it late. The two
exceptions are a phone [paired](./features#pair-a-phone) with the web interface
and what became of [sessions a crash or a reboot took](#after-a-crash-or-a-reboot).
With windows on several machines connected to one service, each announces
a session it has no tab for by its own rules, also while another of them
shows that session. A terminal bell is the exception: the service passes one
on only while no window has the session open, and otherwise it is the window
showing it that does, if *Bells from other sessions* is on there.
Set **Notification command** (`notify_command`, Preferences → *Service*) and
the service runs that program for each of them instead, with the
notification in `COLLINS_NOTIFY_*` environment variables: for a message at
once, for a finished run when the session has stood idle for the
**Finished-run delay** (`notify_finish_delay`, 10 s) with nothing still
running in the background (see
[Notifications](/guide/features#knowing-what-s-happening) and [A
service on another machine](./remote#notifications-while-you-are-away)).

If the connection drops while a window is open, the window shows a
"Reconnecting to the Collins service" banner, finds or restarts the
service with a growing backoff (1, 2, 5, 10, then every 30 s) and attaches
every tab again from the service's screen model. A window reconnecting
after a dropped link keeps its standing desktop notifications; only one
read elsewhere meanwhile comes down.

## Restarting and stopping

**A restart ends no session.** The service does not hold the sessions'
terminals itself: a second small program, **`collins-keeper`**, forks
every agent and panel shell on the service's behalf, stays their parent
and keeps a duplicate of every terminal's master. When the service stops,
whatever runs in those terminals keeps running: an agent mid-turn blocks
on its output for the moment the service is away, and the service that
starts next asks the keeper for its terminals, loads the screen it saved
for each (the screen model of record, written every few seconds and at
the stop), makes every program repaint, and picks up where the last one
stopped. For a sandboxed session it holds the box again, mounts its live
grants again and only then sweeps what nothing uses. What is lost is at
most the last read the dying service had taken and not yet shown, which
the repaint puts right.

**Restart service** (the main menu) says what the restart means for the
sessions (how many run, how many are working, that they keep running
through it and each open tab shows its own again once the service is
back; and that the `/bg` background agents keep running too: they belong
to the CLI's daemon, see below). *Restart Now* does it at once; *Restart
When Idle* has the service wait until no session is busy (it looks every
2 s), shown as "Restarting when idle" with a Cancel where the reconnect
banner goes. The service disconnects its windows first, so a window sees
the link go, reconnects to the new service and attaches every open tab
again. Without a keeper (none could be started, or `COLLINS_KEEPER=none`
in the service's environment) the restart is the old one: every
foreground session ends gracefully, is recorded as resumable, and each
open tab resumes its own once the service is back; the dialog says which.

A crash of the service ends nothing either: the keeper holds the
terminals, the next service adopts them. A crash of the **keeper** loses
nothing running (its children are reparented and run on, the service
reads them still) but their exit statuses: the service starts another
keeper and hands it the terminals, and such a session's end is reported
with no status. The `/bg` daemon and its agents hold no pty of the
service's and run on through any of it.

### After a crash or a reboot

When the machine goes down, or the keeper and the sessions are killed, nothing
is left to adopt. The service that starts next finds which sessions' agents
were running and resumes them itself, with no window needed. It writes down which
those are before anything else, waits until it has read the session list, and
then runs `claude --resume` for one session after the other, 20 at most: the
next starts once the last one's agent is up. It types nothing into them, unless you
[ask for that](#telling-them-to-go-on).

- **Which.** Those whose agent ran when the machine went down, or that a service
  with no keeper ended as it was shut down. Not one you had closed, archived
  (itself or its project) or trashed, nor a `/bg` agent, which is the CLI's own.
- **How.** As resuming it from the sidebar does: its sandbox, its worktree and its
  variables are there again, a permission mode it was started with is not. If a
  window opens the session first, that one is left alone, also while its agent is
  still starting; and one you resumed and closed again before its turn came stays
  closed.
- **Once in three hours.** A session that was resumed this way and goes down
  again within three hours is left stopped: it may be what takes the machine
  down. Open it by hand.
- **Not a list that has gone stale.** A service that stops before it is through
  leaves the rest to the next one, which starts nothing of a list over an hour old.
  (That is the list's age: however long the machine itself was down, its sessions
  come back.)
- **Not after an ordinary stop.** A restart of the service, *Stop Sessions and
  Quit*, or stopping both units on a machine that stays up brings nothing back.

**Resume interrupted sessions** (Preferences → *Token use*) is *Reopen*, the
default, *Off*, which leaves them all stopped, or *Continue*.

#### Telling them to go on

With *Continue*, the sessions that were in the middle of a turn, or had ended it to wait
on background work, are resumed and then sent one message, which starts a turn: **it
spends tokens with nobody watching**, on the session's own model. It says that the
session was interrupted and when, that whatever ran in the background is gone, to look
at the real state before repeating anything, and to pick up where it left off. It says
in its first line that Collins typed it. It puts no limit on what the agent does next;
permission prompts stop it as they always do, the session being resumed with your
default permission mode.

- **Only those at work, or waiting.** Not one that had finished its turn with nothing in
  the background, nor one that ended over a day ago. One counts as waiting when a
  background command or a background subagent it had started had neither reported back
  nor been stopped, a dev server left running included; its message says how many those
  were, and to start again what is still needed. A session you opened yourself after the
  crash is told too, if you have not said anything to it.
- **Once, and never behind you.** Anything typed into the session, or begun in its
  composer, by you or another client, any turn it has had since, or closing it, and the
  message is not sent. Having it open in a window is fine, a composer that came back
  with its draft included; opening the composer yourself, or a click into the terminal,
  counts as you. Two things Collins can't see: a prompt you are still writing in the
  Claude app on your phone, which counts once it is sent, and one in the composer of a
  window older than its service.
- **Not in a loop.** At most once in three hours for a session, a resume by itself
  counted.
- **Only into an empty prompt.** A session that shows a dialog for three minutes is
  left alone. If the message starts no turn within half a minute, it is not typed
  again, and you are told that the session was not asked. The same goes for a service
  that restarts in between: the next one sends nothing the last one still had to.

**Collins tells you what became of them**, in the
[notification history](./features#knowing-what-s-happening): how many were resumed, stopped
(with *Off*), left stopped because they went down again, or not resumed for some
other reason, with the names of the first three; and, with *Continue*, which were asked
to go on and which were not. One you opened, archived or
deleted yourself by then is not among them. The next window announces it, once.
With no window attached it goes to the
[notification command](./features#knowing-what-s-happening) too, as kind `interrupted`; the
sessions left stopped, or not asked to go on, because they went down again go there
even when one is, since something keeps ending them. The service's log says what became of each
(`journalctl --user -u collins-service.service`).

**To have them back without a window**, the service has to start with the machine.
By default it starts with the first window. Enable its unit, and lingering so that
it does not wait for a login:

```bash
systemctl --user enable collins-service.service
loginctl enable-linger "$USER"
```

`collins-service --check` says which of the two is missing, and so does the
*Resume interrupted sessions* row.

After a reboot the login keyring is locked until you log in with your password (or
unlock it by hand, on a machine that logs in by itself). `gh` keeps its login there,
so a session resumed before that finds it logged out, and
so does Collins. Unlock the keyring and it works again, with nothing to restart.

**The protocol mismatch dialog.** A service and a window speak the same
protocol or one apart; outside that the window refuses to connect and names
both versions. If the service is the older it offers *Restart Service* (the
service is sent SIGTERM) and *Quit*; if the service is newer, the dialog
asks you to upgrade Collins and the window quits. A restarted service that
still speaks another protocol gets the same ending.

To stop the service outright:

```bash
systemctl --user stop collins-service.service   # the unit
kill $(pgrep -f 'bin/collins-service')           # a spawned one
```

Either is SIGTERM, and with the keeper present **it stops the service
alone**: every session runs on under the keeper, blocked on its output,
until the next service adopts it (the next window starts one). To stop
every session for good, stop the keeper as well:

```bash
systemctl --user stop collins-keeper.service   # ends every session it holds
# a keeper the service spawned itself (no unit): its pid file names it
pid=$(cat "$XDG_RUNTIME_DIR"/collins/com.episode6.Collins/keeper.pid)
grep -q collins-keeper /proc/"$pid"/cmdline && kill "$pid"
```

The pid file is removed when the keeper exits by itself; one left by a
keeper that was killed can name any process by now, which is what the
`cmdline` check is for. Only one keeper runs per app id: a second one
started on the same socket (by hand, by a stall, by an upgrade) exits 0
on the first one's lock and changes nothing. A keeper that speaks an
older protocol than the service and still holds sessions is left alone,
and so is one that is there but does not answer: the service runs
without a keeper, touches none of those sessions' rows, saved screens,
sandbox plans or boxes, refuses to start a second copy of any of them
("running in a keeper this Collins service cannot read"), says so in the
*Restart service* dialog ("held by a keeper this service cannot take
over"), and stopping that keeper is the way on. Without any keeper
process at all the rows name sessions that are gone, and are dropped.

The keeper ends each child it holds (SIGHUP, then SIGKILL) and exits. A
service stopped with no keeper ends every foreground session the way
*Stop Sessions and Quit* does: each agent is asked to exit (the CLI's own
exit keystrokes, a worktree dialog answered, a bounded wait, then the
process ended for good), the session ids of those that were running are
recorded (`resume_on_start` in `state.json`), and the
service exits 0, so the unit does not restart it by itself; the next window
starts it again and finds the sessions resumable.
*Restart service* runs the same stop sequence (`service.restart`) and
exits as cleanly; the window that asked reconnects and starts it again.

Both units are `KillMode=process`: systemd signals the service (or the
keeper) alone, never the agents or the CLI's background daemon. A stop, a
restart or a package upgrade of the service therefore ends nothing: the
keeper holds the sessions' terminals, and `/bg` agents and the daemon
behind them were never the service's. The keeper's unit,
`collins-keeper.service`, ships beside the service's and is started by the
service on demand (never enabled by a package); where there is no
systemd, or no unit, the service spawns `collins-keeper` itself, detached.

The service's unit is ordered after the keeper's (`After=`), so a shutdown
or a reboot stops the service first and the keeper, with the sessions, after
it: the service has then recorded which sessions were running before any of
them ends. Units written by an older Collins lack that line. The packages
replace theirs; after a pip or pipx upgrade, run `collins --install-desktop`
or `collins-service --install-server-units` again.

## Where things live

| What | Where |
| --- | --- |
| The API socket | `$XDG_RUNTIME_DIR/collins/<app id>/api.sock` (0600, directory 0700) |
| Single-instance lock | `service.lock` beside it, held for the service's life |
| What a crash is told by | `service_runs`, `interruptions` and `auto_resumed` in `state.json`: the last run of the service, the sessions an interruption took, and when each was last resumed, or told to go on, by itself |
| The keeper's socket, pid and lock | `keeper.sock`, `keeper.pid` and `keeper.lock` beside it |
| Each terminal's saved screen | `~/.local/state/collins/pty/<app id>/<pty id>.model`, written every few seconds and at a stop, read by the next service, removed when the terminal ends |
| The local proof | `local-proof` beside it: 32 random bytes, 0600, minted at each start |
| With no `$XDG_RUNTIME_DIR` | `~/.local/state/collins/<app id>/` for the three above; a path too long for a Unix socket falls back to a 0700 directory under the temp directory |
| The session tools' socket | `mcp.sock` beside `api.sock` when `$XDG_RUNTIME_DIR` is set; under the temp directory (`/tmp/collins/<app id>/`) otherwise |
| The client reach socket | `sock/reach.sock` beside `mcp.sock` (0600, its directory 0700), where a program of a session asks for a command on a client; needs Linux 6.5 or later on the service's machine |
| `collins-client`, as a session's shells find it | `reach-bin/` under `~/.local/share/collins/<app id>/`, first on their `PATH`, rewritten at every start |
| The [web interface](./features#web-interface)'s certificate, its key, and the authority's certificate that phones trust (its key is kept nowhere) | `web/` under `~/.local/share/collins/<app id>/` (0700), made the first time it is switched on |
| The phones paired with it | `devices.json` in that directory (0600): a name, an address, two times and a hash each, never the secret the phone holds |
| Service state | `~/.config/collins/state.json` |
| This device's state, `open_tabs` | `~/.config/collins/ui-state.json` |

The proof is how the window finds out it shares the service's filesystem:
it computes the proof's path for its own app id, opens it without following
a symlink, requires a regular 0600 file of its own uid holding exactly 32
bytes, and sends the contents back. A service that merely *names* a path
gets nothing read. Nothing in the window is gated on it yet; it is the
check later phases hide local-only actions behind. The socket is not a
security boundary: every client is already trusted with a shell.

## `collins-service --check`

On a desktop the user manager has the desktop's environment and the
service inherits it. On a headless box two things need doing first, and
`--check` says which:

```
$ collins-service --check
service:      0.2.0, app id com.episode6.Collins
lingering:    off (on a headless box the service and its sessions end at the last logout; to keep them: loginctl enable-linger you)
start at boot: no (enable it: systemctl --user enable collins-service.service; without a login at boot also: loginctl enable-linger you)
resume:       reopen
runtime dir:  /run/user/1000
socket:       /run/user/1000/collins/com.episode6.Collins/api.sock (none)
shell:        /bin/bash (login profile and interactive rc read)
claude:       /home/you/.local/bin/claude
ssh agent:    /run/user/1000/gcr/ssh (from systemd; a sandbox gets it with Share SSH agent on)
bwrap:        /usr/bin/bwrap
reach:        pasta is not installed; pasta none; nft /usr/sbin/nft
web:          off
units:        /home/you/.local/share/systemd/user/collins-service.service
```

`start at boot:` says when the service starts by itself: *yes*, with the machine;
*at login*, its unit being enabled and lingering off; *no*, only with the first
window, with the commands that change it; or *unknown*, and why. `resume:` is the
*Resume interrupted sessions* setting (`off`, `reopen`, `continue`), which is what makes the
other matter: sessions come back when the service does
([After a crash or a reboot](#after-a-crash-or-a-reboot)). Neither makes `--check`
exit 1.

`shell:` names the shell the capture used and what it read: *login profile
and interactive rc read*; *login profile read; the interactive rc handed the
shell on* (with the fix, `~/.profile` or `~/.zprofile`, and "or did not
answer within 5 s" when the interactive shell was cut off at the limit);
*interactive rc read; the login profile did not answer*; or, when neither
answered, one of *no answer within 5 s*, *`shell` could not be run* (with
the reason: the shell is not installed) and *no PATH read from either
round*. In those three the service runs on its own environment. It never
makes `--check` exit 1.

`reach:` says whether a session here can be launched able to use the network
of the computer whose window shows it: *available*, or what is missing.
It takes `pasta` (the `passt` package) and `nft` (`nftables`), Linux 6.5 or
later, as commands do, and a system that lets your user make a network
namespace; the tools found are listed after it, `pasta` with the options it is given. Where it says no, a session's
[Client access](./features#client-access) chip can still lend it commands, and
it never makes `--check` exit 1.

`web:` is the [web interface](./features#web-interface), as the running
service sees it: *off*, *listening on https://…*, or what keeps it from
listening or from letting anybody in; *the service is not running* when there
is none to ask. For it `--check` connects to the running service as a client
named `collins-service --check` for a moment, which attaches to no session and
changes nothing. It never makes `--check` exit 1.

`collins-service --web-pair` is the other half of it: it starts the service if
none runs, and prints a code that [pairs a phone](./features#pair-a-phone), with
the certificate's fingerprint and a QR code. It exits 1, saying why, when the
web interface is not listening. `collins-service --web-devices` lists the phones
that are paired, and `collins-service --web-unpair ID` puts one of them
[out again](./features#pair-a-phone), or with `all` every one. Both start the
service too, and work with the web interface switched off.

`units:` names the file the user manager would load
`collins-service.service` from (your own under `~/.config/systemd/user/`
or `~/.local/share/systemd/user/` first, then a package's under
`/usr/lib/systemd/user/`). It says *none installed* when there is none, which
is a pipx install's state until `collins-service --install-server-units`
writes them; when the keeper's unit is missing beside the service's; when a
unit is masked; when a unit's `ExecStart` is a bare command name (what
`--install-desktop` writes when it finds no installed command) or names a
program that is no longer installed (a pipx venv removed or moved), which is
the *stale `ExecStart`* the window falls back from; and when your copy under
`~/.local/share/systemd/user/` is loaded ahead of a package's, so a package
upgrade's change to the unit does not reach you
(`--install-server-units` warns of that too, and
`--uninstall-server-units` goes back to the package's). Like lingering, it never makes `--check` exit 1: the window
spawns the service itself where there is no unit.

It exits 1 when `$XDG_RUNTIME_DIR` is unset or `claude` is not on the
login shell's `PATH`.

- **Lingering.** Without `loginctl enable-linger`, the user manager, the
  service and `$XDG_RUNTIME_DIR` go away at logout and do not exist at
  boot. On a headless box, `loginctl enable-linger` is the first step;
  the `lingering:` line names the command for your user while it is off,
  and says why it cannot tell (`no loginctl`, or `loginctl did not say`)
  when it reads `unknown`. Lingering is a note, not a requirement: it
  never makes `--check` exit 1. Where polkit wants an administrator for
  it, run the command with `sudo`.
  Without a runtime directory the keeper's lock falls back under
  `~/.local/state/collins/<app id>/` with the rest; on a home directory
  shared over NFS by two machines, Linux's NFS `flock` emulation can make
  one machine's keeper exit on the other's lock, which leaves that
  machine keeperless (its service then forks its own ptys and a restart
  ends them). A runtime directory, which every login session has, avoids it.
- **The CLI on `PATH`.** Shells spawn with the service's environment
  overlaid by a login-shell capture, which is what finds
  `~/.local/bin/claude` and your `PATH` on a box with no desktop. Once at
  start the service runs two shells at once, `$SHELL -lc 'env -0'` (the
  login profile: `~/.profile`, `~/.bash_profile`, `~/.zprofile`) and
  `$SHELL -lic 'env -0'` (that and the interactive rc: a `PATH` that
  `pipx ensurepath` put in `~/.bashrc` behind Debian's non-interactive
  guard), to one 5 s deadline, and fails soft to its own environment. A
  shell counts only when what it printed holds a `PATH`; the interactive
  one's variables overlay the login one's. An rc that hands the shell on
  (`exec zsh`, `exec fish`, auto-tmux) prints nothing under `-i`, so the
  login profile's answer stands, but a `PATH` set only in such an rc is
  not seen: put it in `~/.profile` or `~/.zprofile`. `--check`'s `shell:`
  line says which answered. The capture wins (your `PATH` order too), except `COLLINS_*`, `XDG_*`, `PYTHONPATH`, `HOME`, `USER` and
  systemd's own variables, which stay as the service was started with,
  and the service's own leading `PATH` entries stay first. `SSH_AUTH_SOCK`
  is found for you: see *The ssh agent* below. Every `claude` the service itself looks up (what the
  window's welcome asks about, the command a session starts with, titles,
  icons) is found on that same `PATH`, so a service started by
  `--print-socket` over a non-interactive ssh command finds the CLI that
  `--check` reports.

`collins-service --print-socket` starts the service if needed and prints the
socket's path. It starts it as a local window does: the default app id's
through `collins-service.service` when the unit is installed, detached
when it is not or its start fails.

## The ssh agent

Every terminal the service starts (agent sessions, new, resumed or forked,
and panel shells) gets the ssh agent of your logged-in session on the
service's machine as `SSH_AUTH_SOCK`, and so do the service's own git and
`gh` runs (a clone, the git page's push, pull and fetch, a project row's
pull). That holds however the service was started: by its systemd unit, by
the window, or by `--print-socket` over an ssh login that forwarded no
agent. A `SSH_AUTH_SOCK` your shell rc sets itself (the login-shell
capture) wins while it answers, keys or not. Otherwise the service looks
in this order and takes the first agent that holds a key, else the first
that answers:

1. that rc's `SSH_AUTH_SOCK`;
2. the systemd user manager's (`systemctl --user show-environment`), where
   GNOME's gcr agent, gnome-keyring and `ssh-agent.socket` put it;
3. the one the service was started with;
4. `gcr/ssh`, `keyring/ssh`, `openssh_agent` and `gnupg/S.gpg-agent.ssh`
   under `$XDG_RUNTIME_DIR`.

Only a socket of your own uid that accepts a connection is handed on; with
none the variable is left out. After the first look at start, the service
looks again in the background, never holding up a spawn: after every
spawn and once a minute. It connects to the agents only when something
moved (the systemd manager's value, the socket it chose gone) or ten
minutes have passed, so a socket-activated agent is not woken every
minute. After you log out and back in, or the agent restarts somewhere
else, a terminal opened after that look gets the new socket. A terminal
already running keeps the path it started with. `--check` prints an
`ssh agent:` line saying which it found.

Sandboxed sessions and sandboxed panel shells go without it by default,
since an agent in the box could authenticate as you: the box scrubs
`SSH_AUTH_SOCK`. Turn on *Share SSH agent* (Preferences → Sandbox) and the
same agent, looked for again at the box's launch, has its socket file bound
into the box and `SSH_AUTH_SOCK` set to it there. If none is found, nothing
is bound. Every other agent socket the service knows of (the one it was
started with, the other live candidates) is masked in the box whenever the
box's shared folders (`/tmp`, a grant) would reach it. A sandboxed
terminal's own environment never gets the found agent: what it inherits
is the service's start-up environment, which the box scrubs.

## Logging

`COLLINS_LOG=INFO` (or `DEBUG`) turns on the service's logging, to stderr:
under the unit that is the journal (`journalctl --user -u
collins-service`). A service spawned by the window sends its output to
`/dev/null` unless `COLLINS_LOG` is set in the window's environment, in
which case it inherits the window's stdout and stderr.

`./start-debug` logs at `INFO` by default (set `COLLINS_LOG` to choose
another level) and writes the window's, the service's and the keeper's
output, every line timestamped, to `~/.local/state/collins/debug.log`;
the previous run's file is kept as `debug.log.1`. At `INFO` the service
records, per pty, which client attached and detached, which client owns
its size, a resize it held because another client owns the size, a
redraw sent in place of a backlog, and a client whose ack window filled
(with a warning when it stays full for ten seconds while output keeps
coming, the trace of a frozen terminal). The window records the size
it did not send and a redraw it was sent unasked.

## Requirements

`libsoup` 3 (`gir1.2-soup-3.0`, `libsoup3`) carries the socket and is a
dependency of every package. The service imports no GTK: it runs on a box
with no display, and its package, `collins-service`, depends on PyGObject,
GLib and libsoup 3 alone (recommending `bubblewrap`, `bindfs` and `fuse3`
for sandboxed sessions, `openssl` for the
[web interface](./features#web-interface)'s certificate, and `passt` and
`nftables` for sessions that can use [a client's network](./features#network)).
Install it without the window on a headless box
([A service on another machine](./remote#install-the-service)).
