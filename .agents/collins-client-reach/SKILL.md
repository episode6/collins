---
name: collins-client-reach
description: >-
  How client reach works in Collins: a session on a remote service running
  commands on the machine of the window that shows it (the Commands box), or
  using that machine's network (the Network box). Covers the relay on
  the service (service/reach.py), the reach socket a session's programs ask on
  (service/reachserver.py, reach.sock), collins-client and the environment it
  is found through (reachexec.py, reach-bin, COLLINS_REACH_SOCKET), the launch
  in a network namespace and its forwarder (reachrun.py, reachfwd.py, pasta,
  nftables, the probe, reach.restart), a panel shell in that namespace (reach-shell, reachrun.py --join,
  Pty.reach, joined and ended), the window's end that starts and ends the commands and dials the connections
  (reachclient.py), which networks it lends (reachroutes.py) and to which sessions again after a
  reconnect (reachnet.py), the guard
  process for a window that dies (reachguard.py), the footer's Client access
  chip (reachchip.py, reachstatus.py), the reach channel, offers, streams,
  windows and credit. Use when changing any of those modules, adding a
  view.attach or view.detach to the tab, a refusal reason or a way for a
  stream to end, or debugging
  "collins-client: not in a Collins session", "the Collins window has not
  allowed commands", "pasta is not installed", a session that reads
  "unavailable" or "failed", a chip that is missing or a command that outlived
  its window.
---

# Client reach

A session runs where the service is. **Client reach** lets the client that
shows it lend it something of its own machine: commands run there, or its
network. The design and its rulings are
`~/specs/collins/client-reach.md`; the contract is `docs/api/sessions.md`,
*Client reach*, whose rules 1 to 12 the spec calls R1 to R12. The page is MIT
and is what another client or server is written from, so a change of behaviour
moves the table, the page and the conformance kit with it (AGENTS.md).

```
window (reachclient)  <-- reach channel -->  ReachRelay  <-- reach.sock -->  collins-client
  set_session, _spawn     reach.open ...     (reach.py)     ExecEnd, records   in the session
  guard (reachguard)      0x05 frames                       (reachserver.py)
  _dial (reachroutes)                        TcpEnd, routes  <-- reach.sock -->  reachfwd
                                                                             in the namespace
```

What must stay true (the spec's invariants, §3.1): **the client decides** (the
service can switch nothing on; what the person ticked is read again at each
`reach.open`), everything is **off by default**, every stream **ends** with
its offer, its connections and its pty (never with a tab), a **local** client offers
nothing and shows nothing, nothing here can **stop a session launching**, and
the service keeps **no bytes** of a stream (its log has a command's `argv[0]`
and nothing after it, and at the stream's end the time it took and the bytes
each way as counts).

## What says what

| Surface | What it is |
| --- | --- |
| hello's caps | `reach` always; `reach-exec` while `reach_exec` is on **and** the kernel can pin a caller |
| `reach-shell` in the caps | always, with `reach`: this service knows a shell's `reach`. An older one drops the field and starts a plain shell, so nobody asks without the cap |
| a shell's `reach` | `joined`, or `ended` for good, in the `spawn` and `attach` replies, `pty.info`, `panel.list` and the shell's `pty` event; absent, an ordinary shell. The session's `ready` is another thing |
| `service.status`'s `reach` | the probe's verdict, or why the socket is not served (`ServiceCore.reach_status`). It speaks of the network alone: never read from it whether commands are served |
| the `reach` event | `ready` with the forwarder there; else `reason` `off`, `starting`, `unavailable` or `failed` |
| `reach.restart` | restarts, either way; the chip's *Restart to enable* asks for `ready: true` |
| Preferences' *Networks* (`reach_routes`) | read for each offer of a network, and while a session is lent one, at once on an edit and every 15 s. *Detect* fills the row and writes nothing: only the row's apply does, since a kept list is fixed and an empty one follows the device |
| `reach_net` (`AppState.set_reach_net`) | this device's record of the sessions it lends its network to, `reachnet`'s alone |
| `reach_sessions` | the service's, of which sessions launch able to route: another thing |
| Preferences' *Start new sessions ready for client network* | a switch where the probe says yes; else insensitive, with the service's words under it. It makes a session ready and lends nothing |

`ReachRelay.open_exec` never asks `ready`: commands need no namespace, no
`passt`, no probe.

**A window and a service of different versions** need nothing of their own. An
older window offers nothing and opens no reach channel, so nothing is lent; on
an older service there is no `reach` in the hello and no chip. Both ends go by
the caps and by `service.status`'s `reach`, never by a version, and a word that
is missing leaves the Network box insensitive.

## The relay (`service/reach.py`)

GTK-free, no Gio, no GLib: every effect is injected, so
`tests/test_reach_relay.py` runs it on fakes. It joins a client's end to a
`LocalEnd` and holds all the service's policy.

- **An offer** is per client and per agent pty. It needs no attach, before or
  ever, and a detach leaves it and its streams alone; it is ranked by when it
  was *made*. It is read from the primary alone, and an offer the table refuses
  **withdraws** (`offer_unread`): a withdrawal must not be lost to a field
  that did not fit. An offer sent on the sync channel withdraws the same way.
- **Who serves** (`_serving`) is picked per kind among the clients, attached or
  not, with an offer for the kind, a reach channel open now and, for `exec`, a
  hello that listed `reach-exec`: the active client if it is one, else the
  latest offer. A live stream never moves.
- **The event** goes to `_audience`: the attached clients and every one with an
  offer standing, which hears it whole on its first offer. A client that
  withdraws unattached is out of the audience before the event of it.
- **A child's `parent`** (`child_started`, from `SessionStarter` by
  `ServiceCore.reach_child`) is on one event, sent **before** the window is told
  to show the pty: a tab's `_reach_start` would otherwise have made the child's
  record first. The relay copies no offer. Whatever else comes to make a
  session on another's behalf says so the same way.
- **`_end` is the one way a stream ends**: forgotten first, so a second end
  does nothing. `LocalEnd.close(reason)` writes on what it holds after
  `CLEAN_CLOSES` (`eof`, `exit`) and drops it after everything else.
- **Credit** goes back only for what the `LocalEnd` has *written on*
  (`queued` at zero, `on_drained`), a quarter window at a time.
- **The core's wiring.** `ServiceCore._reach_sinks` says whose sink is whose,
  for every agent attach, offer or none (the session tools read it too:
  `_tab_client`, who has a session's tab);
  attached and active are read off the pty table, not kept twice. The relay
  is told by `_reach_tell`, which logs and never raises. A sink the pty server
  drops by itself never passes `_req_detach`: `PtyServer(on_detach=)` tells the
  relay that the client is not attached any more. `exec_switched` ends every live command when `reach_exec` goes off.
- **The event names one device for two kinds.** `snapshot`'s `device` is the
  network's server when somebody serves the network, else the commands'. So
  with the network served nobody can say who runs the commands, and the note
  under the Commands box then names no device (`reachstatus.serving`).
  `client_access`'s `device` is the same field.

## The reach socket (`service/reachserver.py`)

One JSON line in, one out, then records (a type byte, a u32 length, the
payload). `ExecEnd` is the `LocalEnd` over it.

- **Who asks is the kernel's word**, never the line's. `_reach_caller`: the
  agent's own process tree, else the one owner of the panel shells in the
  caller's ancestry (`SessionTools.find_shell_owner`). Never go from a shell to
  its session by the history key: a fork can share its origin's.
- **A program that left its shell's process tree is refused** (`session`): a
  daemon's double fork, `sshfs` (measured, 3.7.3). It is not a bug to work
  around here.
- **A caller is pinned** by a pidfd of the process that connected
  (`SO_PEERPIDFD`), taken at accept and polled *after* the lookup. The caller
  picks when its line comes, so a bare pid could be another session's by then.
  `os.pidfd_open(pid)` is no substitute: it pins whoever has the number now.
- **The kernel floor** (D26, and D36 for the network). Before Linux 6.5 there is
  no such pidfd, and then no commands at all: `pins_callers()` False means no
  socket, no helper, no `reach-exec`, whatever the setting says. A window
  therefore reads the **cap**, never the `reach_exec` setting. With no socket there is no forwarder
  either, so `reach_status` says "it needs Linux 6.5 or later" there.
- **`forwarder` and `tcp` name a pty, and the name is only checked, never
  believed**: the caller (the same pid and pidfd as above) has to stand where
  the holder of that pty's namespace does (`ServiceCore._reach_holder`,
  `proctree.is_reach_holder`). Three steps from the pty's shell, no more and no
  fewer: child of pasta (a session leader with no terminal, which tells it from
  the supervisor's other child, the session), child of this launch's supervisor
  (its argv names the `reach_config` in the session's options, and `reachrun.py`
  by the file's name alone, since an upgrade may have moved the file under a
  session that runs on), child of the shell. What can't be read is no holder. So no program
  of a session, boxed or not, is its forwarder, puts it out, or opens a
  connection past its check of the destination; and a launch that fell back, a
  CLI typed again by hand and a plain session have none. Anything between those
  processes (a wrapper around pasta, a fork in the supervisor) breaks it:
  `check_reach_launch.py` says so.
  The newest forwarder of a pty is the one told the routes. `tcp`'s `TcpEnd` is
  bytes with no records: end of stream is the close.
- **At most `CONNECTIONS_MAX` (128) silent and closing connections are held**,
  over all callers, since every box can open them. One more drops the one silent
  the longest, else the one closing the longest. The oldest goes, not the
  newest: refusing would let one program that connects and says nothing keep
  every session out. Streams and forwarders are neither counted nor dropped:
  counted, two busy ready sessions would fill the house for all. The relay
  bounds them (64 streams a pty), so nobody is turned away at the door, and
  `limit` is the relay's word alone.
- **A shell's owner** (`Pty.owner`) is the agent pty of the session whose
  `handle` its `spawn` or last `panel.key` named. No handle, no owner: refused.
  **A `panel.key` with a handle nobody has clears the owner**, and that is
  meant: the old owner may be a *live* session, and the client has just said the
  shell is another's (a page dragged to a tab whose session is not known yet).
  Handles are new after a service restart, so a window names its shells again
  when the handle moves (`TerminalTab._rekey_panel_shells`).
- **The socket has a directory of its own, bound into every box whole and
  read-only** (`mcptools.reach_socket_dir`). `mcp.sock`'s bind is not the
  model: a file's bind is one inode, so a box the keeper carries over a restart
  keeps the dead socket (that is so for `mcp.sock` today), and a box can
  `chmod` a socket bound read-write. A read-only bind still lets it connect.
  **Never put anything else in that directory**: every box reads it.
- **Known gap** (spec §7): a socket that failed to *bind* leaves `reach-exec`
  in the hello, since `reach_exec_allowed` reads the setting and the kernel. The
  window then shows a box that can run nothing; `client_access` says false.

## The helper (`reachexec.py`) and its environment

`collins-client` is a file `start_reach` writes at each service start, once the
socket is up (`mcptools.write_reach_bin`), running `reachexec.py` by its path
with `-I`. Standard library only, nothing of `collins` imported; the socket's
numbers are copied and held equal by `tests/test_reachexec.py`.

- `ServiceCore._spawn_env` gives **every** pty the directory first on `PATH`
  and `COLLINS_REACH_SOCKET`, boxes and shells of no session included. Who may
  use it is the socket's to say. `mcptools.reach_environment` also removes what
  an outer instance left (`COLLINS_REACH_BIN`), or a service started from a
  session's shell would hand its sessions the other service's socket. A `PATH`
  of the session's own variables goes behind the directory
  (`collins-terminal-tab`, A session's environment), which is also where
  `reach_session_env`, the list for sessions launched able to route, is.
- **A refusal reason needs a sentence** in `_REFUSALS`. A test holds the keys
  to `reach.REFUSALS` and the socket's own three, less the connection-only ones
  it lists. 255 is for what the helper could not do; everything else is the
  command's status.
- It keeps reading the socket when its own output is not read: up to
  `HOLD_MAX` (4 MiB) at once, then one read per `TRICKLE_S`, because the
  service gives up on a peer that takes nothing for `WRITE_S` after a clean end.
  So about 4 MiB may be credited past a reader that has stopped.
- It never half-closes (end of input is a record) and never sets a standard
  stream blocking: that flag is the shell's too.
- The agent hears of it by the `client_access` part of the MCP instructions,
  sent only where `ServiceCore.reach_bin` is set
  (`collins-session-mcp-tools`).

## The launch able to route (`reachrun.py`, `reachfwd.py`)

```
the pty's shell
└─ reachrun.py <config> -- CMD…          the supervisor (the user, outside)
   ├─ pasta …                            a session of its own, no terminal
   │  └─ reachrun.py --holder <config>   uid 0 of the namespace: reachfwd.serve
   └─ nsenter … unshare … CMD…           the session, the terminal's job
```

- **Beside, never above** (spec §2.6, D2). pasta in the terminal's foreground
  group dies of a Ctrl+C at a cooked-mode program and takes the network with it,
  and makes the session pid 1 of a pid namespace. Joined by pid, the session
  differs from a plain one in its user and network namespaces alone.
- **It fails soft, at every step.** Before the session is started, whatever goes
  wrong ends what was started, prints one line and execs the command as it was
  handed over. The two ends that are no fallback: a Ctrl+C before the session is
  up (130, as for any command), and a command that is not there (its own error).
- **It signals nothing at the end** (the user's answer to O2) but its own pasta.
  A daemon the session left behind lives on in a namespace with no way out.
- **A plain line is byte for byte what it was**
  (`tests/test_session.py`). The prefix is `Provider.reach_prefix`, outermost,
  before the sandbox's, and only when the options carry a config:
  `Session._settle_reach` writes one as the launch is typed or says why not
  (`reach_refused`), and removes the last. `reach_asked` is what was asked, the
  options what was typed. A first spawn's config is written once there is a pty
  to name, after the line is composed: when that fails, `reach_config_failed`
  makes it `unavailable` at once, and the launcher on the line falls back.
- **The decision** is `ServiceCore._reach_wanted`, in order: the request's
  `reach`; a resume's record (no record is plain, whatever the setting); a
  `--continue` is plain; a new session has `reach_new_sessions`. `start_session`
  passes its parent's `reach_asked` on, unless its `client_network` argument
  says; a child launched plainly (`off`) is not lent the network by the window
  (`child_started`), only the commands. A resume of a session the CLI's daemon
  runs (`claude attach`) is never launched so: the daemon has its own network.
  `reach.restart` is refused for one (`Session.can_restart`) with nothing
  recorded: it would only be attached to again. The next service knows one by
  its pty row's `attached`, and tells it `off` as this one did.
- **The config's `env`** is `reach_session_env` as `ServiceCore._reach_launch_env`
  has it, read at each launch. `reachrun.start_session` hands it to the session's
  `execve` and to nothing else: not pasta, the holder (`hold` drops it), the join
  tried first or a plain start. One that does not fit (`env_fits`, a
  value's bound in bytes) is a plain launch; one the kernel will not take
  (`E2BIG`) is a launch in the namespace without it, and one line that says so.
  No value is printed.
- **The config** (`reach.write_config`) names the tools as the probe found them,
  the socket and the pty, so it is written once the pty has its id, with the
  path settled before; a config that is missing is one more plain launch. No box
  may be given the directory (`sandboxplan`'s protected list). It lives as long
  as the launch; the start-up sweep spares the adopted sessions'.
- **The forwarder serves only what the redirect sent it.** A connection whose
  original destination is its own listener came another way (the namespace's
  loopback, pasta's from the machine's) and is reset unread; one outside its
  list too, on its own copy and not on what nft holds. While the control
  connection is down the list is empty and everything goes out natively. It
  holds at most `CONNECTIONS_MAX` and tries again every `RETRY_S`. What it will
  not serve it resets, never closes: an ordinary close is an empty answer that
  reads as whole.
- **The `reach` event is ahead of the rule**: it is sent as the routes are
  written to the forwarder, which then runs nft. For some tens of milliseconds a
  connection to an address just offered goes out natively, and one to an address
  just taken back is reset; it is never asked of the client, since `open_tcp`
  goes by the offer.
- **A cut is a reset** (`Forwarder._sync`): the service's end closed whole while
  the program's own direction is still open is an offer taken back or a window
  gone, never the device's end, and what is held for the program goes with it. A
  half-close is the device's end and is passed on as one; a cut after it is a
  reset all the same, made when it is seen (`next_look`, every `RETRY_S`) and not
  held back for the program: it still reads what had reached it, the end
  included, and its next write fails; what waited in the forwarder's socket is
  abandoned. What stays, and the page allows: a program that ended its own
  direction first reads a cut as an end. The forwarder's own end (`close`) resets every pair it holds.
- **`ready` is the forwarder being there**, nothing else, and that proves the
  namespace: only its holder can register, it does so with its rule loaded, and
  the supervisor starts the CLI only after a join worked. It does not prove that
  a connection gets through (the window allows it, the device answers it), nor
  stand against another program of the same user from outside the session. `ReadyWatch` gives a
  launch 10 s from when its CLI is seen up (or its forwarder lost), then says
  `failed` once.
- **`starting` is a launch with the launcher in its line and no forwarder yet**,
  a restart's too (`reach_launch_settled`), a forwarder lost while the CLI runs
  (`_reach_forwarder`), an adopted session whose CLI runs (`start_reach`), and the
  first sight of an agent whose forwarder is not there (`_reach_first_seen`): one
  that came and went before that reads `off` until then. It ends in `ready`, in
  `failed` by the watch, in `off` as the CLI leaves, or with the pty. Ask `_reach_owed`, never
  `reach_asked`: one attached to an agent of the daemon was asked and reads
  `off`. A reason is set while a forwarder is there to hide it, before one goes
  and after one came, or clients hear a word in between. **It has no clock before
  the CLI is seen**: a line that was never typed (`_held_off`), or whose CLI no
  poll saw, reads `starting` for as long as its shell lives. A clock from the
  launch would call a slow shell `failed` and offer the restart that starts it
  over. `ReadyWatch.expect` changes nothing on a wait that is pending or over: to
  begin a whole one again, `settle` it first, as the first sight does.
- **A restarted service** gets the forwarder back within 2 s: it reconnects,
  `_reach_adopted` reads the row. `start_reach` says `starting` of it before any
  client is told, and `failed` 10 s later of one whose forwarder stays away.
- **`proctree` knows the wrapper** (`argv_is_agent` reads the command after
  `--`), so busy, close and the shim's ancestry hold; the namespace's processes
  are ordinary descendants of the pty's shell.
- **The probe** (`reach.probe`) is the launch with nothing in it, once per
  service on a thread; who asks before it has landed waits until 2 s after its
  start. `pasta --help` says which options this pasta knows, since it ends at an
  unknown one.

What was measured (26.04's passt, and 24.04's where it says so), so that nobody
has to again:

- **pasta starts programs of `/bin` and `/usr/bin` alone** under Ubuntu's
  AppArmor profile, following links (`sleep` is not in them on 26.04), and
  scrubs their environment. Hence the holder through `/bin/sh -c 'exec "$0"
  "$@"'`. Under the same profile it can signal nobody: a `PR_SET_PDEATHSIG`
  never arrives when it dies.
- **`nsenter` without `--preserve-credentials` fails** ("setgroups failed"), and
  joined with it the caller is uid 0 there: `unshare -U --map-user` is what makes
  the session its user again.
- **The options** (`PASTA_FLAGS`). Without `--no-map-gw` the gateway's address is
  the service's machine, and the real router is out of reach. Without
  `--host-lo-to-ns-lo` a server the session binds to its `127.0.0.1` can't be
  reached from the machine's, which its own adb server has to be; 24.04's pasta
  lacks the option and does it anyway. The ports stay at pasta's `auto`: what
  the session binds is bound on the machine too, so two sessions still can't
  hold one port.
- **Ubuntu 24.04 with its own `passt` says no** ("clone: Operation not
  permitted"): the package has a profile for `passt` and none for `pasta`, and
  the system restricts user namespaces. The packages recommend it there all the
  same, and ship no profile of their own. A container needs its seccomp filter
  and AppArmor profile off and `/dev/net/tun`: CI's has none of it.
- **nft**: a rule ends at a newline or a `;`, never at the chain's brace alone; a
  set element that overlaps another fails the whole `nft -f -`, which is why the
  routes are collapsed first; `flush set` with `add element` in one run is fine.
- **Inside**, no setuid program works (`sudo`, `fusermount3`, so no `sshfs`),
  files readable through a supplementary group still are, and `bwrap` with its
  live grants works as outside.
- **An `adb` server already running on the machine is used by the session's
  `adb`**, and it dials from outside the namespace: nothing is routed.
- A ready launch costs about 46 ms and 47 MB resident (13 MB proportional).
- **`ssh` in the namespace** refuses a system-wide file of its config
  ("Bad owner or permissions on /etc/ssh/ssh_config.d/…"): root's files are
  nobody's there. `ssh -F /dev/null` works.

## A terminal in the namespace (`reachrun.py --join`)

```
the pty:  reachrun.py --join <config> <holder pid> <start> -- SHELL
            → nsenter … → unshare … → sh (closes the two) → SHELL     each execs the next
```

A panel shell of a session `ready` for the network, asked for with `spawn`'s
`reach` (`~/specs/collins/client-network-terminals.md`; the page's *A terminal
in the session's network*). What must stay true (its §3.1):

- **In the namespace or not started.** A person asked for that network by name,
  and a plain shell would look the same. `ServiceCore._reach_shell_refused` says
  no before anything is made (a sandboxed one, no session, not `ready`, nobody
  lending); from the fork on it is the launcher's. **`join` has no fallback**,
  the one role here with none: whatever goes wrong prints `JOIN_LINE` with the
  reason, waits for Enter and exits 69. A line that only appears for the blink
  before the page closes tells nobody anything.
- **Descriptors, not the pid.** `open_namespaces` opens the holder's user and
  network namespace, **then** reads its start time: still the holder's, so it was
  as they were opened, and what becomes of the number later changes nothing.
  Reading it first would prove nothing. `try_join` runs the same join with
  nothing in it, since after the exec there is nobody left to say why it failed.
- **The holder is remembered as its forwarder registers** (`_reach_holders`: pid
  and start time by agent pty), verified after the start time was read. Its
  connection going forgets nothing, since the namespace is the process's; one
  that cannot be verified drops its predecessor, which may be a launch on its way
  out. It registers no second time, so a spawn that finds the session `ready` and
  no living holder asks once more who its forwarder is. `_reach_holder_alive` is
  the question, at each spawn.
- **Two facts of a shell, never one from the other.** `Pty.reach` is the launch
  whose namespace it is in: written at the spawn, never moved. `Pty.owner` is
  whom its programs act for, and follows the session to its next agent
  (`take_over`), so `collins-client` in an `ended` one is the resumed session's.
  It is filed under its own session's id (`key_for`), the `history` of its
  `spawn` unread: a window can be a moment behind on that id. `PanelShells.stays`
  leaves out the part of a later `panel.key` that would file it under another
  session, or name another's agent; the reply is the same.
- **`ended` is the holder's process gone** (`_reach_shells_look`), not `ready`
  false: a restarting service loses every forwarder for a moment. **Seen** gone:
  `ended` is never taken back, so a read that fails for another reason (no
  descriptor left) ends nothing (`proctree.process_gone`), where a spawn in the
  same doubt is refused (`process_start_time`). A zombie is gone: it has left its
  namespaces, and only pasta, which may hang, reaps it. Looked for as a
  forwarder or an agent pty goes, once more 500 ms later (the holder goes with
  pasta, a little after its connection), and every `PROCESS_POLL_MS` while there
  is one to look at. That is a timer of the core's: the tracker's own poll stops
  with the last agent, which such a shell outlives. An adopted one is looked at
  before any client connects; a row whose `reach` can't be read is `ended`.
- **Its environment** has the session's variables as a `ready` session's shell
  does, `reach_session_env` included (`_session_env(…, ready=True)`), and never
  the namespace's two descriptors.
- **An ordinary shell is untouched**: its argv, its environment and its replies
  are byte for byte what they were (`tests/test_reach_core.py` holds it).

## The window's end (`reachclient.py`)

One `ReachClient` per app (`app.reach_client`), over the app's one link, for
its whole life. It is the trust boundary.

- `set_session(pty, session, net=, exec_=)` records and queues the offer, and
  never waits. It does nothing for a `local` client or without the family, and
  **records both as off while the link is down**, whatever was asked. `state`
  reads it back, `commands` is the in-memory log (50 rows), `forget` is for a
  pty that is over, never for a detach.
- **A record lives as long as the pty and the connection.** `has` says there is
  one, "lent nothing" included, `lent` lists the ptys with something on, and
  `on_change` is called with the pty at each move, **on the thread that made
  it**: the app lands it on the main loop.
- **`child_started`** gives a session that a lent one started the same record,
  read and made under one hold of `_lock`, so nothing is copied from a parent
  whose access has just ended. A pty that has a record keeps it. This is the one
  record nobody ticked, and it is made here because the service must not be able
  to widen what a person lent.
- **A child's record is its own** from then on (D31, the user's ruling: "each
  session has to be stopped separately"). Nothing its parent's record does later,
  off, on or gone, reaches it, so a stop of the first session leaves lent the
  ones it started. The window says how many still are (`_stop_client_access`'s
  toast, D42), and each has its mark and its own stop.
- **An exit with no tab.** `App._on_lent_pty_exited` hears the pty table. An exit
  with a status forgets. One with none is a CLI that left a living shell, or an
  exit nobody knows the status of: it asks `pty.info` and forgets on "no such
  pty". One that lives has no row to mark, but a shell's startup file can make
  the table say so of a child that is still starting, so the time is noted
  (`_lent_left`) and it is taken back `REACH_LEFT_S` later (30 s, the longest the
  service holds a pty whose CLI has not come up) if it is still out of the table
  and no tab shows it.
- **Threads.** The reactor owns the pipes, the offers, the channel's open
  (which blocks up to 10 s) and every start. An end asked for elsewhere sends
  its `SIGHUP` on the *caller's* thread before it returns, and each `SIGKILL`
  has a timer of its own: neither may ever wait for the reactor.
- **`_lock` and `_commands_lock` are never held together**, nor while anything
  blocks.
- **`_epoch`** moves when the channel or the link goes; whatever was queued
  under an older one is dropped. `_link_epoch` moves with the link alone and is
  what the reopen schedule is held to.
- **The channel failing alone is not the link's loss** (D23): its streams end,
  the offers stand, and it is opened again. `link_lost` (the link's `on_down`,
  on whatever thread closed it) empties every record: a pty's number means
  nothing on the next connection.
- **The reopen schedule** (`REACH_RETRY_S`, 2 s then every 10 s) starts over
  only when a channel that was open for `REACH_STEADY_S` closes (then the next
  open is at once), when the link goes, or when an offer's open fails with no
  try waiting. Never because an open *succeeded*: a service that accepts and
  closes would be asked in a loop. The stamp behind it is set only while
  `link.reach_open` is true, under `_lock`, since a close can land before
  `open_reach` has returned.
- It logs a command's `argv[0]` and a connection's address, never a payload or
  another argument.

**A command's life.** It starts in `_spawn` and nowhere else, called by
`_run_command` alone: the grant is read in `_opened`, again after the guard is
up, and again once the process is in the table (an end that came while it was
starting found nothing to hang up). It is a process group, and its leader is
left a zombie until the group has had its last signal, so `killpg` cannot reach
a stranger. A clean end is the leader exited **and** both outputs at their end.
What it left in the background then, or moved out of its group with `setsid`,
is not ended (D24), as with ssh. That the leader exited is a pidfd's word in the
selector (`_watch_exit`; where there is none, a look every `TICK_S`, 50 ms), and
its status is read with `waitid(WNOWAIT)` (`_leader_exit`), which leaves the
zombie.

**A new way to end a command** goes through `_hang_up_locked` (the `SIGHUP`, and
the `SIGKILL` behind it, always) and is reaped by `_reap_locked`. That is the
only reap, and it tells the guard first. A stray `popen.poll()`, or a `Popen`
let go, reaps early and frees the number.

**A connection's life.** `_dial` is the one place that connects, on the reactor.
What it dials is the address `_may_dial` parsed, written out again, never the
event's text, inside the routes of the pty's **last offer** (`record.routes`,
set in `_offer` just before the offer goes out, emptied the moment the network
goes off).

- **The check and the dial cannot be split by another thread.** The
  `_Connection` is in `_connections` before `_may_dial` is asked the last time,
  and `connect_ex` runs under `_commands_lock` unless it was cut. So a
  `set_session(net=False)` either is seen by the check or finds the entry, and
  when it has returned nothing leaves this device. Keep that order.
- **This device's own address on a lent network is dialled like any other, and
  the loopback is not** (D35, the user's ruling): `127.0.0.0/8` and `0.0.0.0/8`
  are in no offer, on either end, whatever the list says.
- **Every end from outside goes through `_hang_up(pty, kinds)`**, which cuts the
  connections of `net` (`shutdown`, on the asking thread) as it hangs up the
  commands of `exec`: the switch, `forget`, the link, the
  channel. **Only the reactor closes a socket** (`_drop`): a number closed on
  another thread could be another file's by the time the selector looks at it.
- **A clean close by the service is not the end of the bytes** (R8). `reach.close`
  with `eof` moves the stream to `_flushing`: its number is free on the wire, so
  no credit, frame or close may be sent for it, and its socket closes once what
  is held is written, or after `FLUSH_S` without progress. An end from outside
  cuts that short too, so the flush and `link_lost` never both close it.
- Nothing is watched for a socket that waits on the service alone. One whose far
  end hung up reads ready for ever.
- **The networks are followed while they are lent** (`_follow_networks`): a
  session whose last offer named others than the reactor reads now is offered
  them anew, which cuts what is outside on both sides. Due every
  `ROUTES_CHECK_S`, and at once by `routes_changed()`, which Preferences calls
  after a write. It runs before every job of a turn, so what the service asks
  for after an edit is held to it. Such an offer has no switches of its own: it
  says the record's, read right before it is sent, and nothing at all once the
  network is off. Never give it a copy taken earlier. With no session lent the
  network nothing is read and the reactor does not tick.
- **One place reads them**, `_current_routes`, on the reactor alone: `ip` twice,
  1 s each at worst, no stream's bytes moving meanwhile. The answer stands for
  `ROUTES_FRESH_S`, for a parent and its children; `routes_changed` and
  `link_lost` drop it, a read under way included. `networks()` is the last list
  read and `read_networks()` asks for one with nothing lent, both for a surface
  to show.
- **A read that failed (None) is not a device on no network (`[]`)**, and what it
  does depends on who asked. The look every `ROUTES_CHECK_S` leaves everything as
  it is, since a slow `ip` is no Wi-Fi gone; the fourth such look in a row
  (`ROUTES_UNREAD_MAX`) offers nothing to everybody, and the look right after an
  edit (`_edited`) does at once. An offer the person asked for names what the
  session has, so a tick of *Commands* cuts nothing; it is no look, so what it
  keeps still goes at the fourth. That list is the record's, read in the hold of
  the lock where a read's answer would be written, and `[]` while an edit waits
  for its look: never a copy from before the read, or a failed read could lend
  again what was switched off or taken off the list meanwhile. `[]` read is
  offered at once, whoever asked.

**`reachroutes.py`** keeps a route only if it is private, with no gateway, over
a device that is up, reads `ether` and has no `info_kind` (every software device
says one). It errs toward nothing: a VPN's route lent back would send the
service's neighbours' traffic through this device. `parse_routes` is
`service.reach.clean_routes` by another name, held equal by a test. A list the
person typed never falls back to the detection, not even one with nothing usable.

## The guard (`reachguard.py`)

For a window that dies without quitting. It is a process of its own that is
told what runs, and ends what is still listed when its stdin ends. (In
`ReachClient`, `_guard_held` is that process; `_guard(...)` is the reactor's
wrapper that logs an exception, and has nothing to do with it.)

- **When.** One per app process, from the first command to the quit, across
  lost links, reconnects and a switch of connection. Never before a first
  command and so never for a local client. No guard, no command: the open is
  refused `error`.
- **What it is told, and when.** `+ pid starttime` in the critical section that
  puts the command in the table; `- pid` always before the reap: in `_finish`
  before the service hears `exit`, or in `_reap_locked` after the `SIGKILL`.
  Between the hangup and the kill the group stays listed, so a window that dies
  in those 2 s still has it ended.
- **A guard is killed before its pipe is closed.** The end of that pipe *means*
  "the window died": a guard that was only stopped would read it later and end a
  living window's commands. `_lose_guard_locked` does both in that order and is
  the only way to give one up while the window lives; `_dismiss_guard` is the
  quit's, normally with nothing listed.
- **The pipe is the window's alone.** Never in a `pass_fds`, never inheritable:
  whoever else holds it keeps the guard from noticing the death. A program the
  window forks without an exec would, too.
- **Lost while commands run**: another is started at once and told of all of
  them; if none starts, `_see_to_guard` tries on `GUARD_RETRY_S`. That clock is
  its own, because the channel's (`_retry_at`) is reset with the link.
- **What it does not cover** (D27, accepted by the user *for now*; one seen in
  practice goes back to them): (1) the window dies between a command's start and
  the line that lists it; (2) one act kills guard and window but not the
  commands; (3) a guard died and the device cannot start another, until it can;
  (4) after the window died a group emptied and its number was reused, within
  the guard's 2 s, by a process that led a group and was itself reaped leaving a
  member.

## The surface (`reachchip.py`, `reachstatus.py`, `terminal.py`)

The footer's **Client access** chip decides nothing.

- **Only a box's own `toggled`, moved by the person, ever turns something
  on.** `sync()` draws with the handlers blocked, from
  `ReachClient.state(pty)`; a tick made as the link dies reads off
  again. No setting, no default, no restore passes `exec_=True`; `net=True` is
  passed by the box, by what it left on (`reachnet`), and by a tick held for
  Send. `tests/test_reachstatus.py` lists every call.
- **The Network box** is `reachstatus.network_box` and nothing the chip adds. In
  a session `ready: true` and the reason `starting` rank first (it routes, or is
  about to, whatever the service says of others), then `service.status`'s word (the reason, no button), then
  `ready: false` (*Restart to enable*), then this device's networks. All of
  that is about switching it **on**: a ticked box is always sensitive, or it
  would show access nobody could take back here. The restart lends nothing; the
  box is ticked by hand once it can be.
- **A session on its way is the service's to tell** (`reachstatus.starting`):
  no restart offered, a ticked box movable, the same in the tab that launched it,
  in one that attaches meanwhile and in another window. The window guesses nothing
  from what it asked. The one thing it adds: from the service's yes to *Restart to
  enable* the button is hidden (`ReachChip._restarting`) until an event says how
  that goes (`reachstatus.restart_told`: `ready`, or any reason but `off`, which
  is the old agent seen to have left, and but the one that stood at the click,
  which any other field that moves sends again). A restart the CLI never left for is given
  up by the service after 12 s with no event at all, so the button is back by the
  chip's own clock, `reachstatus.RESTART_WAIT_S`, which has to outlast that. In
  another tab or client the button can show for the moment of that `off`; a click
  there is refused (`can_restart`).
- ***Open Network Terminal*** is shown on a hello that can start one and works
  while `offers_shell` holds (`reachstatus.shell_offer`), which the tab's other
  ways in ask as well (`TerminalTab._shell_offer`). It opens after the popover has
  gone: the closing one puts the keyboard back where it was. What a page does with
  it is `PanelTerminal`'s and the dock's (`collins-panel-dock`). **A page that was
  refused asks again when `network_standing` moves**, the offer and what the last
  event says of who serves: the box is on here a moment before the service hears
  of it, and a spawn in that moment is refused as lent nothing. The four
  refusals are in `reachstatus.SHELL_REFUSALS` for the catalogue alone.
- ***Open Local Terminal*** (`localterminal.py`) is no part of client reach: the
  person's shell on their own device, a child of the window's, always sensitive
  where the chip shows. Gate it on no box, cap or link, and keep its `page_kind`
  `local`: everything that hands the agent a session's shells goes by `shell`. It
  ends with its tab, said by `TerminalTab._end_local_terminals` and not left to a
  finalize. `check_reach_shell_panel.py` holds it.
- **The networks it names** are `state`'s `routes` with the network on, and
  `networks()` before that and until the first offer is out (`offered_at`). It
  has them read (`read_networks`) as the popover opens and as a new-chat screen
  is built. It never runs `ip`.
- **A tick on the new-chat screen waits for its pty.** With no pty and
  `is_new_chat`, a box sets `ReachChip._ahead` or `_ahead_net`; the spawn's
  `_reach_start` spends them (`take_ahead`, once, only while the chip shows and
  the box could be moved), so the offer goes
  out before the service types the prompt. With Network the `spawn` says
  `reach: true`; without, it says nothing, and the service's setting decides.
  They are in memory alone: `forget`
  (the link lost, a refused spawn) drops them, and a draft never carries one.
- **What is left on is `reachnet.NetMemory`'s**, the one reader and writer of
  `reach_net` (a test holds both). It **files** a session that is lent the
  network once the table has its id, with its pty: a tick, a new chat's tick and
  a child's inheritance alike. It **forgets** in the person's own call and
  before the offer (`forget_pty`), or a link that died right after an untick
  would find the entry, and by the pty as well as by the session, since one
  `reachstatus.left_ptys` names is out of the table and has no session to go
  by; at the pty's end (`over`); and at the store's `archived`
  and in `_forget_on_device` (`forget_session`: the chain, both ways), since an
  archive need not end a run. An ending pty
  never files its session again (`_settled`). It is **shut** from the loss of a
  link, or a switch, to the end of the next `subscribe`: the table and the
  service's id are the old connection's until then.
- **An entry counts only over the connection it was filed on**: its `via` is
  `Connection.via` (target, remote app id, discovery command). The block is chosen by
  the `service_id` the peer sends and `follow` lends with nobody asked, so a
  machine that gives another's id, session and pty would be lent this network.
  Over another connection an entry, or one with no `via`, is not read, **nor
  removed as it is read**: what that machine says of its sessions must not
  delete what was left on for the first. A tick there files over it. The
  person's act and an archive (`forget_*`) remove any; `over` and `open` only
  what was filed over this one. **A forward copies no entry**
  (`forward_session`): a later id is filed by being lent on its own pty.
- **An entry is one run's: good for the pty it names and for no other**, in a tab
  (`stored(session, pty)`) as with none (`follow`). Numbers are not reused, so
  whatever ended the run (a stop, a tab's close, an archive or a trash, another
  client's too) needs no hook of its own: a device that hears the pty's exit
  drops the entry (`over`), and one that was away drops it at `open`, which goes
  by the table of agent ptys the snapshot has just filled. Not where that table
  is not `whole`: a service that cannot read its keeper (`service.status`'s
  `keeper_unread`), or did not answer, leaves out ptys that run on, and an entry
  that names one stands, lent nothing, until the next open. `over` is for a pty
  that is gone or being killed, **never for a CLI that left its shell** (a
  `pty-exited` with `table` and no status): a restart in the same pty
  (`reach.restart`, *Restart to apply*) is the same run, takes the row out of the
  table for a moment and keeps the tick. A reconnect inside that moment finds the
  pty out of the table and drops it, which errs toward off.
- **Every `view.attach` of the tab needs `_reach_start` after it.** With no
  record for the pty it says `exec_=False` and what was left on for that pty (a running pty, a reconnect, a spawn
  but for the ticks above); with one it only draws it, since what is lent outlives
  the tab. `_reach_forget` is for the pty's end (its exit, `release_pty`), **never
  for a detach**. (A panel shell's view has neither: a session is an agent pty.)
- **It must show with no tab** (rule 12). `App._sync_lent` lands every
  `on_change`: `RemoteStore.set_lent` puts the words on the rows through the pty
  table (`lent_ptys` follows the forward chain, and `pty:<id>` is a session with
  no id yet), and the sidebar's `LentMark`, *Stop Client Access* and the status
  icon's line follow.
- **What is lent needs a place that shows it** (D33). An archive, a trash and a
  delete end the session, and its pty's end is what takes the access (nothing of
  reach is told of the gesture). One opened from the shown archive runs while
  archived, and can lose its row and its tab: `App.withdraw_put_away` then takes back what it
  is lent, as *Stop Client Access* does, wherever such a place can go: the
  store's `archived` (which comes while the row still stands) and `refreshed`
  (which is when it has gone), the end of `_on_close_page` for a tab that
  detached, `_sync_lent` (something was lent) and `running-changed` (a pty got
  its session). **Never on `page-detached`**: a tab dragged to another window is in
  none for a moment. `reachstatus.put_away_ptys` decides, on the mirrors alone
  (`RemoteStore.is_put_away`, never `get_session`, which asks the service). An
  archive counts for the ids the conversation went on under, as `lent_ptys`
  does. A session the mirror does not know may have a row on its way: it is put
  away only by an archive of its own, or its project's (read off its pty's cwd)
  while the archive is hidden, when no row comes. A pty with no id is never
  taken back. A row folded away or filtered out by a search is still a
  row (the ruling on PR 739's review). A new road that hides a row or closes a tab without
  ending the session has to end in one of these.
- **Visible** (`_sync_reach_chip`) for a client that is not local, on a hello
  with `reach`. Without `reach-exec` its popover has no Commands box, note or
  log.
- **Who serves is the event's word, what is lent is `state`'s.** The event lags
  the box, so `reachstatus.serving` says nothing against it until `SETTLE_S`
  after the offer **went out** (`offered_at`), not after the tick: the offer can
  wait behind a channel that takes 10 s to fail.
- **When the link goes**, `App._on_connection_lost` empties the records
  (`link_lost`) and then has every chip say so: `MainWindow.reach_link_lost` →
  `TerminalTab.reach_link_lost` → `ReachChip.forget`, which drops the last
  `reach` event and draws again. `_reach_forget` ends in the same `forget`, so
  no chip names who served a pty that is gone.
- An offer that changes nothing on the service gets no event, so an open
  popover re-reads each second. That clock runs from `map` to `unmap`, never on
  `visible`: a tab closed with its popover open leaves it visible for good.
- An argv is the session's text: `shown_argv` replaces what does not print, and
  a label takes it as text, never as markup.

## Testing it

| What | Where |
| --- | --- |
| the relay, on fakes | `tests/test_reach_relay.py` |
| its wiring in the core, and a real program under a session's pty | `tests/test_reach_core.py` (`ASKER`) |
| the socket's end, on socketpairs | `tests/test_reachserver.py` |
| the helper | `tests/test_reachexec.py` |
| the launcher on stand-ins, its fallbacks / the forwarder on socketpairs | `tests/test_reachrun.py` / `tests/test_reachfwd.py` |
| the probe, a tool missing or refusing | `tests/test_reach_probe.py` |
| the launch and its restart: the line, the record, the soft failures | `tests/test_session.py`, `tests/test_reach_core.py` |
| **the launch for real**: a namespace, routes, a connection carried, a box, a restart, nothing left behind | `scripts/check_reach_launch.py` (exit 77, a skip with the probe's reason, where the probe says no: CI's container, always) |
| a shell in the namespace, on stand-ins: the join and each way it fails / who is refused, the holder, `ended`, the wire | `tests/test_reachrun.py` / `tests/test_reach_core.py`, `tests/test_shell_life.py`, `tests/test_ptyserver.py` |
| **the same for real**: the namespace it is in, a connection asked of the client, `collins-client` in it, a restart and a kill under it, a service restart, nothing left behind | `scripts/check_reach_shell.py` (77 likewise) |
| the window's page of one: opened, refused, ended, away and back, restored | `scripts/check_reach_shell_panel.py` (in CI too: the join is a stub) |
| the window's end: a fake link, real processes and sockets; `Live`, a real service | `tests/test_reach_client.py` (`Lan` maps the lent subnet to 127.0.0.1, which no offer may name) |
| which networks are lent, on canned `ip` output | `tests/test_reach_routes.py` |
| the guard against real deaths | `tests/test_reach_guard.py`, driving `tests/reach_window.py` |
| what is left on: filed, forgotten, lent again | `tests/test_reachnet.py` |
| the chip's words / the chip | `tests/test_reachstatus.py` / `scripts/check_reach_chip.py` |
| the whole road, a real box included | `scripts/check_reach_exec.py` |
| the published rules, from outside | the kit's `client reach` group (`collins-testing`) |

- **No test may depend on the host's kernel.** One that needs commands patches
  `reachserver.pins_callers` True: `monkeypatch`, or
  `start_service(stubs={"pins_callers": True})` in a check. That holds for a
  check that compares a session's MCP *instructions* too (`check_show_diff.py`):
  the `client_access` part comes and goes with it. The stub can only turn it
  on; for the other answer hand the service a `COLLINS_E2E_STUBS` module.
- **Nothing in CI makes a namespace** (O1: no job for it). Run
  `check_reach_launch.py`, `check_reach_shell.py` and `check_reach_probe.py` on a
  machine with `passt` after any change to the launcher, the forwarder or either
  join, and the kit's
  group, whose connection checks skip in CI with the same words. A check that
  needs one verdict or the other sets `COLLINS_PASTA` to a path that does not
  exist, or the stub `reach_probe`. A session reads `ready` with no namespace
  through `debug_reach_forwarder`, which does not outlive the service. Taking it
  away is a forwarder's loss like any other: `starting`, then `failed` after
  `READY_GRACE_S` where the session was launched able to route, `off` where it was
  not. `check_reach_chip.py`'s `grace` moves that bound on the service, long to
  hold a session at `starting` on a slow machine, short to see how it ends; it is
  read as the wait begins. A shell can be `joined` with no namespace too: the stub
  `reach_join_plain` (`ServiceCore._reach_join_argv`, the one seam) starts it where
  it is, for a session lent a network with a forwarder (`debug_reach_forwarder`)
  and a holder (`debug_reach_holder`, any process of the check's, whose end is
  `ended`).
- **A check whose window reconnects becomes local again**, and then has no chip
  and sends no offers: the reconnect proves itself. Replace `link.prove_local`
  (`check_reach_chip.py`), or call `e2e_service.drop_local` again after it
  (`check_reach_exec.py`).
- **The guard.** For the *order* of what it is told, the `guards` fixture
  (`FakeGuard`), whose one list also takes the signals and the frames. For a
  *death*, `reach_window.py`. No e2e check can kill a window: the check is the
  window. Read `_guard_held` under `_commands_lock`; the reactor may be
  replacing it.
- A process a test starts sleeps a number of seconds nothing else uses
  (`world.nap()`), so it can be found and ended. CI's container reaps no
  orphans: assert `dead(pid)`, gone or a zombie, of what a killed window left.
- The debug API's `debug_reach_*` (`collins-testing`) opens a stream with no
  program behind it; a refusal there is the relay's, not the socket's.

Related skills: `collins-terminal-tab` (the link, the tab), `collins-sandboxed-sessions`
(the box's binds), `collins-session-mcp-tools` (`client_access`, the
instructions, the message table), `collins-testing`.
